"""Main daemon lifecycle runner for ChatLens PA Bot background worker."""

import asyncio
import contextlib
import inspect
import json
import os
import re
import signal
import sys
from pathlib import Path
from typing import Any

import httpx
from telethon.errors import (
    AuthKeyUnregisteredError,
    FloodWaitError,
    SessionExpiredError,
    SessionRevokedError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)

from src.config import settings
from src.ingestion.handlers import catch_up_chats, register_handlers
from src.ingestion.telegram_client import create_telegram_client
from src.utils.logging import (
    _is_safe_http_endpoint,
    _redact_str,
    capture_cron_checkin,
    configure_logging,
    get_logger,
    install_global_exception_hooks,
)

logger = get_logger(__name__)

_CLOUD_SYNC_TIMEOUT = 10.0
_FIRESTORE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _cloud_sync_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if settings.spark_state_sync_token and hasattr(
        settings.spark_state_sync_token, "get_secret_value"
    ):
        tok = settings.spark_state_sync_token.get_secret_value()
        if isinstance(tok, str) and tok:
            headers["Authorization"] = f"Bearer {tok}"
    return headers


def _firestore_sync_target() -> tuple[str, str] | None:
    proj = getattr(settings, "spark_firestore_project", None)
    if not isinstance(proj, str) or not _FIRESTORE_ID_RE.match(proj.strip()):
        return None
    doc = getattr(settings, "spark_firestore_doc", "default")
    doc_id = (
        doc.strip() if isinstance(doc, str) and _FIRESTORE_ID_RE.match(doc.strip()) else "default"
    )
    return proj.strip(), doc_id


def _firestore_doc_url(project: str, doc_id: str) -> str:
    return (
        f"https://firestore.googleapis.com/v1/projects/{project}"
        f"/databases/(default)/documents/spark_state/{doc_id}"
    )


def _firestore_headers(project: str) -> dict[str, str]:
    import google.auth
    import google.auth.transport.requests

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/datastore"])
    if not creds.valid or not creds.token:
        creds.refresh(google.auth.transport.requests.Request())
    return {
        "Authorization": f"Bearer {creds.token}",
        "Content-Type": "application/json",
        "x-goog-user-project": project,
    }


def _to_firestore_value(val: Any) -> dict[str, Any]:
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, dict):
        return {"mapValue": {"fields": {str(k): _to_firestore_value(v) for k, v in val.items()}}}
    if isinstance(val, list):
        return {"arrayValue": {"values": [_to_firestore_value(v) for v in val]}}
    return {"stringValue": str(val)}


def _from_firestore_value(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return None
    if "nullValue" in raw:
        return None
    if "booleanValue" in raw:
        return bool(raw["booleanValue"])
    if "integerValue" in raw:
        return int(raw["integerValue"])
    if "doubleValue" in raw:
        return float(raw["doubleValue"])
    if "stringValue" in raw:
        return str(raw["stringValue"])
    if "mapValue" in raw:
        fields = raw["mapValue"].get("fields", {})
        return (
            {str(k): _from_firestore_value(v) for k, v in fields.items()}
            if isinstance(fields, dict)
            else {}
        )
    if "arrayValue" in raw:
        vals = raw["arrayValue"].get("values", [])
        return [_from_firestore_value(v) for v in vals] if isinstance(vals, list) else []
    return None


async def _hydrate_cloud_state() -> None:
    from src.utils.deduplication import deduplicator

    fs_target = _firestore_sync_target()
    if fs_target is not None:
        project, doc_id = fs_target
        try:
            headers = await asyncio.to_thread(_firestore_headers, project)
            async with httpx.AsyncClient(timeout=_CLOUD_SYNC_TIMEOUT) as client:
                resp = await client.get(_firestore_doc_url(project, doc_id), headers=headers)
                if resp.status_code == 404:
                    logger.info("No existing Firestore SPARK snapshot found", project=project)
                    return
                resp.raise_for_status()
                fields = resp.json().get("fields", {})
            payload = {str(k): _from_firestore_value(v) for k, v in fields.items()}
            applied = await asyncio.to_thread(deduplicator.import_cloud_snapshot, payload)
            logger.info("Hydrated SPARK state from Firestore", project=project, entries=applied)
        except Exception as exc:
            logger.warning("Firestore state hydration skipped", error=_redact_str(str(exc)))
        return

    url = settings.spark_state_sync_url
    if not isinstance(url, str) or not _is_safe_http_endpoint(url):
        return

    try:
        async with httpx.AsyncClient(timeout=_CLOUD_SYNC_TIMEOUT) as client:
            resp = await client.get(url, headers=_cloud_sync_headers())
            resp.raise_for_status()
            payload = resp.json()
        applied = await asyncio.to_thread(deduplicator.import_cloud_snapshot, payload)
        logger.info("Hydrated SPARK state from cloud snapshot", entries=applied)
    except Exception as exc:
        logger.warning("Cloud state hydration skipped", error=_redact_str(str(exc)))


async def _sync_cloud_state() -> None:
    from src.utils.deduplication import deduplicator

    fs_target = _firestore_sync_target()
    if fs_target is not None:
        project, doc_id = fs_target
        try:
            snapshot = await asyncio.to_thread(deduplicator.export_cloud_snapshot)
            headers = await asyncio.to_thread(_firestore_headers, project)
            body = {"fields": {str(k): _to_firestore_value(v) for k, v in snapshot.items()}}
            async with httpx.AsyncClient(timeout=_CLOUD_SYNC_TIMEOUT) as client:
                resp = await client.patch(
                    _firestore_doc_url(project, doc_id), json=body, headers=headers
                )
                resp.raise_for_status()
        except Exception as exc:
            logger.warning("Firestore state sync failed", error=_redact_str(str(exc)))
        return

    url = settings.spark_state_sync_url
    if not isinstance(url, str) or not _is_safe_http_endpoint(url):
        return

    try:
        snapshot = await asyncio.to_thread(deduplicator.export_cloud_snapshot)
        async with httpx.AsyncClient(timeout=_CLOUD_SYNC_TIMEOUT) as client:
            resp = await client.put(url, json=snapshot, headers=_cloud_sync_headers())
            resp.raise_for_status()
    except Exception as exc:
        logger.warning("Cloud state sync failed", error=_redact_str(str(exc)))


def build_healthz_payload(started_monotonic: float) -> tuple[int, dict[str, object]]:
    """Build /healthz HTTP status and scrubbed JSON metrics payload."""
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    now_ts = clock.now_ist().timestamp()
    uptime_s = round(max(0.0, asyncio.get_running_loop().time() - started_monotonic), 1)

    def _age_for(key: str) -> float | None:
        raw = deduplicator.meta_get(key)
        if not raw:
            return None
        try:
            return round(now_ts - float(raw), 1)
        except (ValueError, TypeError):
            return None

    hb_age = _age_for("last_heartbeat")
    poll_age = _age_for("last_bot_poll_ok_ts")

    erp_slots = 0
    tt_raw = deduplicator.meta_get("erp_timetable_cache")
    if tt_raw:
        with contextlib.suppress(ValueError, TypeError):
            parsed = json.loads(tt_raw)
            if isinstance(parsed, list):
                erp_slots = len(parsed)

    recent_errors = deduplicator.count_recent_failures(window_seconds=3600.0)
    degraded = False
    if uptime_s > 60.0:
        if hb_age is None or hb_age > 180.0:
            degraded = True
        if settings.bot_token and settings.owner_chat_id and (poll_age is None or poll_age > 180.0):
            degraded = True

    status_code = 503 if degraded else 200
    return status_code, {
        "status": "degraded" if degraded else "ok",
        "uptime_s": uptime_s,
        "last_heartbeat_age_s": hb_age,
        "last_bot_poll_age_s": poll_age,
        "erp_slots": erp_slots,
        "recent_error_count": recent_errors,
    }


async def _run_health_server(stop_event: asyncio.Event, started_monotonic: float) -> None:
    raw_port = (
        settings.port
        if isinstance(settings.port, int) and not isinstance(settings.port, bool)
        else 7860
    )
    port = raw_port

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            with contextlib.suppress(Exception):
                req_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                parts = req_line.decode("ascii", errors="ignore").split()
                path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"
                if path not in ("/", "/healthz"):
                    body = b'{"error":"not_found"}'
                    status = "404 Not Found"
                else:
                    code, payload = build_healthz_payload(started_monotonic)
                    body = json.dumps(payload).encode("utf-8")
                    status = "200 OK" if code == 200 else "503 Service Unavailable"
                header = (
                    f"HTTP/1.1 {status}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(header + body)
                await asyncio.wait_for(writer.drain(), timeout=2.0)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)

    try:
        server = await asyncio.start_server(_handle, host="0.0.0.0", port=port)  # noqa: S104
    except OSError as exc:
        logger.error("Failed to bind health probe HTTP server", port=port, error=str(exc))
        await stop_event.wait()
        return

    logger.info("Health probe HTTP server listening", port=port)
    try:
        await stop_event.wait()
    finally:
        server.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server.wait_closed(), timeout=2.0)


async def bot_callback_poll() -> None:
    if not settings.bot_token or not settings.owner_chat_id:
        return

    from src.ingestion.handlers import (
        handle_bot_callback,
        handle_bot_command,
        handle_undo_command,
    )
    from src.notify.bot import BotConflictError, BotError, BotRateLimitedError, bot
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    await asyncio.to_thread(bot.delete_webhook)
    await asyncio.to_thread(bot.set_my_commands)
    await asyncio.to_thread(bot.set_my_commands, scope={"type": "all_private_chats"})
    if settings.owner_chat_id:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                bot.set_my_commands,
                scope={"type": "chat", "chat_id": int(str(settings.owner_chat_id))},
            )

    saved_offset = deduplicator.meta_get("telegram_bot_update_offset")
    offset = int(saved_offset) if saved_offset and saved_offset.isdigit() else 0
    logger.info(
        "Bot callback polling started (async long-poll, timeout=25s)",
        initial_offset=offset,
    )

    # ponytail: local PC long-polling pauses during OS sleep; upgrade to Cloudflare
    # Workers webhook (@cloudflare/think/messengers/telegram) for 24/7 sleep-free uptime.
    poll_timeout = 25
    poll_client: httpx.AsyncClient | None = None
    consecutive_errors = 0
    backoff = 1.0

    async def _reset_poll_client() -> None:
        nonlocal poll_client, consecutive_errors
        if poll_client is not None:
            with contextlib.suppress(Exception):
                await poll_client.aclose()
            poll_client = None
        consecutive_errors = 0

    def _scrub_err(err: BaseException) -> str:
        text = str(err)
        scrubber = getattr(bot, "_scrub_token", None)
        if callable(scrubber):
            return str(scrubber(text))
        token_val = getattr(bot, "token", None)
        if token_val:
            return text.replace(str(token_val), "***")
        return text

    try:
        while True:
            try:
                if poll_client is None:
                    poll_client = bot.create_poll_client(poll_timeout=poll_timeout)

                try:
                    updates = await asyncio.wait_for(
                        bot.get_updates_async(offset, timeout=poll_timeout, client=poll_client),
                        timeout=40.0,
                    )
                except BotConflictError:
                    logger.warning("Bot 409 Conflict. Another instance is running.")
                    await asyncio.sleep(5)
                    continue
                except BotRateLimitedError as rate_err:
                    await asyncio.sleep(min(rate_err.retry_after, 60))
                    continue
                except (TimeoutError, httpx.TimeoutException):
                    consecutive_errors += 1
                    logger.debug(
                        "get_updates_async timed out, cycling loop",
                        consecutive_errors=consecutive_errors,
                    )
                    if consecutive_errors >= 3:
                        logger.warning(
                            "Resetting bot poll HTTP client after consecutive timeouts",
                            consecutive_errors=consecutive_errors,
                        )
                        await _reset_poll_client()
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue
                except (BotError, httpx.HTTPError) as net_err:
                    consecutive_errors += 1
                    logger.error(
                        "Bot callback polling error",
                        error=_scrub_err(net_err),
                        consecutive_errors=consecutive_errors,
                    )
                    if consecutive_errors >= 3:
                        logger.warning(
                            "Resetting bot poll HTTP client after consecutive errors",
                            consecutive_errors=consecutive_errors,
                        )
                        await _reset_poll_client()
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

                if not isinstance(updates, dict) or updates.get("ok") is not True:
                    consecutive_errors += 1
                    logger.error(
                        "Bot callback polling received invalid response",
                        consecutive_errors=consecutive_errors,
                    )
                    if consecutive_errors >= 3:
                        await _reset_poll_client()
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

                consecutive_errors = 0
                backoff = 1.0
                deduplicator.meta_set("last_bot_poll_ok_ts", str(clock.now_ist().timestamp()))

                results = updates.get("result") or []
                for up in results:
                    update_id = up.get("update_id", offset)

                    if "callback_query" in up:
                        cb = up["callback_query"]
                        logger.info(
                            "Bot callback query received",
                            cb_id=cb.get("id"),
                            data=cb.get("data"),
                            sender_id=cb.get("from", {}).get("id"),
                        )
                        try:
                            await handle_bot_callback(cb)
                        except Exception as cb_err:
                            logger.error(
                                "Bot callback execution error",
                                error=str(cb_err),
                                exc_info=True,
                            )
                            cb_id = cb.get("id")
                            if cb_id:
                                try:
                                    await asyncio.to_thread(
                                        bot.answer_callback,
                                        cb_id,
                                        text="⚠️ Action failed.",
                                    )
                                except Exception as ack_err:
                                    logger.debug(
                                        "Failed to acknowledge callback", error=str(ack_err)
                                    )
                    elif "message" in up:
                        m = up["message"]
                        text = (m.get("text") or "").strip()
                        sender_id = m.get("from", {}).get("id") or m.get("chat", {}).get("id")
                        if settings.owner_chat_id and str(sender_id) != str(settings.owner_chat_id):
                            continue
                        cmd_name = text.split()[0] if text else "empty"
                        logger.info("Bot command received", sender_id=sender_id, cmd=cmd_name)
                        try:
                            if text.startswith("/undo"):
                                await handle_undo_command(m)
                            else:
                                await handle_bot_command(m)
                        except Exception as cmd_err:
                            logger.error(
                                "Bot command execution error",
                                cmd=cmd_name,
                                error=str(cmd_err),
                                exc_info=True,
                            )
                            if sender_id:
                                try:
                                    err_name = type(cmd_err).__name__
                                    await asyncio.to_thread(
                                        bot.send,
                                        f"⚠️ Could not execute `{cmd_name}`: {err_name}",
                                        chat_id=sender_id,
                                    )
                                except Exception as send_err:
                                    logger.debug(
                                        "Failed to send error notification", error=str(send_err)
                                    )
                    offset = max(offset, update_id + 1)
                    deduplicator.meta_set("telegram_bot_update_offset", str(offset))

                if results:
                    await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                consecutive_errors += 1
                logger.error(
                    "Bot callback polling error",
                    error=_scrub_err(e),
                    consecutive_errors=consecutive_errors,
                )
                if consecutive_errors >= 3:
                    await _reset_poll_client()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
    finally:
        await _reset_poll_client()


async def run_briefing() -> None:
    import asyncio

    from src.briefing import build_briefing, fetch_briefing_inputs, next_run
    from src.notify.bot import bot
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    def _is_sent_today(today_str: str) -> bool:
        return deduplicator.meta_get("briefing_last_date") == today_str

    def _mark_sent_today(today_str: str) -> None:
        deduplicator.meta_set("briefing_last_date", today_str)

    while True:
        now = clock.now_ist()
        target = next_run(now)
        sleep_sec = max(1.0, (target - now).total_seconds())
        await asyncio.sleep(sleep_sec)

        today_str = clock.today_ist().strftime("%Y-%m-%d")
        if _is_sent_today(today_str):
            continue

        max_retries = 3
        backoff_sec = 300
        for retry in range(max_retries):
            started_mono = asyncio.get_running_loop().time()
            checkin_id = capture_cron_checkin("daily-briefing", "in_progress")
            try:
                inputs = await fetch_briefing_inputs()
                text = build_briefing(clock.now_ist(), *inputs)
                for attempt in range(2):
                    try:
                        await asyncio.to_thread(bot.send, text)
                        _mark_sent_today(today_str)
                        await asyncio.to_thread(deduplicator.prune_expired)
                        elapsed = max(0.0, asyncio.get_running_loop().time() - started_mono)
                        capture_cron_checkin(
                            "daily-briefing",
                            "ok",
                            check_in_id=checkin_id,
                            duration=elapsed,
                        )
                        logger.info("Daily briefing dispatched and database pruned")
                        break
                    except Exception as send_err:
                        if attempt == 1:
                            raise send_err
                        await asyncio.sleep(5)
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Failed to build or send briefing", error=str(e), retry=retry)
                elapsed = max(0.0, asyncio.get_running_loop().time() - started_mono)
                capture_cron_checkin(
                    "daily-briefing",
                    "error",
                    check_in_id=checkin_id,
                    duration=elapsed,
                )
                if retry < max_retries - 1:
                    await asyncio.sleep(backoff_sec)


async def run_heartbeat() -> None:
    import time

    from src.utils import clock
    from src.utils.deduplication import deduplicator

    last_sheets_sync = 0.0

    while True:
        try:
            now_ist_ts = clock.now_ist().timestamp()
            # 1. Local SQLite heartbeat: update every 60s so healthcheck verifies responsiveness
            deduplicator.meta_set("last_heartbeat", str(now_ist_ts))
            logger.debug("Local heartbeat logged")

            # 1b. Warn if bot polling heartbeat is stale
            if settings.bot_token and settings.owner_chat_id:
                last_poll_raw = deduplicator.meta_get("last_bot_poll_ok_ts")
                if last_poll_raw:
                    try:
                        age = now_ist_ts - float(last_poll_raw)
                        if age > 180:
                            logger.warning("Bot polling heartbeat stale", age_s=round(age, 1))
                    except (ValueError, TypeError):
                        pass

            # 2. External Google Sheets heartbeat, Sentry Cron & cloud sync (900s)
            now_ts = time.time()
            if now_ts - last_sheets_sync >= 900:
                last_sheets_sync = now_ts
                try:
                    from src.workspace.sheets_logger import sheets_logger

                    await asyncio.wait_for(
                        asyncio.to_thread(sheets_logger.log_heartbeat),
                        timeout=20.0,
                    )
                except TimeoutError:
                    logger.warning("Google Sheets heartbeat timed out", timeout_s=20)
                except Exception as sheets_err:
                    logger.warning("Failed to log Google Sheets heartbeat", error=str(sheets_err))
                capture_cron_checkin("spark-heartbeat", "ok")
                await _sync_cloud_state()

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Failed to record heartbeat", error=str(e))
        await asyncio.sleep(60)


async def run_reminders() -> None:
    """Proactively check for upcoming same-day academic deadlines and assessments every 60s."""
    import asyncio

    from src.notify.bot import bot
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    while True:
        try:
            today_str = clock.today_ist().strftime("%Y-%m-%d")
            now = clock.now_ist()

            for item in deduplicator.list_pending(limit=None):
                try:
                    ev = item.get("event", {})
                    if isinstance(ev, dict) and "event" in ev:
                        ev = ev["event"]

                    t_date = (ev.get("target_date") or "").split("T")[0]
                    if t_date == today_str:
                        item_id = item.get("id")
                        meta_key = f"reminded:pending:{item_id}:{today_str}"
                        if not deduplicator.meta_get(meta_key):
                            c_name = (
                                ev.get("course_name") or ev.get("course_code") or "Academic Notice"
                            )
                            period = ev.get("period") or "Today"
                            summary = ev.get("summary") or "Assessment / Deadline"
                            intent = ev.get("intent", "NOTICE")

                            from src.formatting.templates import render_proactive_reminder

                            text = render_proactive_reminder(
                                course_name=c_name,
                                course_code=ev.get("course_code"),
                                period=period,
                                summary=summary,
                                intent=intent,
                            )
                            if settings.bot_token and settings.owner_chat_id:
                                await asyncio.to_thread(bot.send, text)
                            deduplicator.meta_set(meta_key, str(now.timestamp()))
                            logger.info(
                                "Proactive reminder dispatched", item_id=item_id, course=c_name
                            )
                except Exception as item_err:
                    logger.warning(
                        "Failed processing reminder item",
                        item_id=item.get("id"),
                        error=str(item_err),
                    )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("Reminder check cycle error", error=str(e))

        await asyncio.sleep(60)


BACKOFF_START, BACKOFF_MAX = 2.0, 60.0


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    import asyncio
    import contextlib

    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def _probe_client_liveness(
    client,
    stop: asyncio.Event,
    interval: float = 1800.0,
    probe_timeout: float = 15.0,
) -> None:
    while not stop.is_set():
        await _sleep_or_stop(stop, interval)
        if stop.is_set():
            return
        try:
            is_conn_attr = getattr(client, "is_connected", True)
            is_conn = is_conn_attr() if callable(is_conn_attr) else is_conn_attr
            if not is_conn:
                logger.warning("Telethon liveness probe detected disconnected client")
                return
            await asyncio.wait_for(client.get_me(), timeout=probe_timeout)
        except asyncio.CancelledError:
            raise
        except Exception as probe_err:
            logger.warning(
                "Telethon liveness probe failed; forcing reconnect",
                error=str(probe_err),
            )
            if hasattr(client, "disconnect"):
                with contextlib.suppress(Exception):
                    res = client.disconnect()
                    if asyncio.iscoroutine(res):
                        await res
            return


async def _listen(
    client,
    stop: asyncio.Event,
    *,
    liveness_interval: float = 1800.0,
    liveness_timeout: float = 15.0,
) -> None:
    listen = asyncio.create_task(client.run_until_disconnected())
    waiter = asyncio.create_task(stop.wait())
    tasks = [listen, waiter]
    get_me = getattr(client, "get_me", None)
    if callable(get_me) and inspect.iscoroutinefunction(get_me):
        probe = asyncio.create_task(
            _probe_client_liveness(
                client,
                stop,
                interval=liveness_interval,
                probe_timeout=liveness_timeout,
            )
        )
        tasks.append(probe)
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if listen in done:
            listen.result()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _watch_stop_file(stop_event: asyncio.Event) -> None:
    import asyncio
    from pathlib import Path

    stop_file = Path("logs/spark_daemon.stop")
    while not stop_event.is_set():
        exists = await asyncio.to_thread(stop_file.exists)
        if exists:
            logger.info("Graceful shutdown stop file detected. Halting daemon...")
            stop_event.set()
            with contextlib.suppress(OSError):
                await asyncio.to_thread(stop_file.unlink)
            break
        await asyncio.sleep(0.5)


async def supervise(name: str, job, stop: asyncio.Event) -> None:
    import asyncio

    backoff = BACKOFF_START
    while not stop.is_set():
        try:
            await job()
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("Background job crashed", job=name, error=str(e), backoff_s=backoff)
            await _sleep_or_stop(stop, backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)


def _install_signal_handlers(loop, stop_event: asyncio.Event) -> None:
    def _signal_handler() -> None:
        logger.info("Shutdown signal received (SIGINT/SIGTERM). Stopping daemon...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except (NotImplementedError, AttributeError):
            try:
                signal.signal(sig, lambda *_: _signal_handler())
            except (ValueError, OSError, AttributeError):
                pass


_UNSET = object()


def should_send_startup_notify(
    now_ts: float,
    last_notify: str | None | object = _UNSET,
    debounce_seconds: int | float | None = None,
) -> bool:
    """Return True if startup notification is outside the restart debounce window."""
    if last_notify is _UNSET:
        from src.utils.deduplication import deduplicator

        last_val = deduplicator.meta_get("last_startup_notify_ts")
    else:
        last_val = last_notify  # type: ignore[assignment]

    if not last_val:
        return True

    if debounce_seconds is None:
        raw_window = getattr(settings, "startup_debounce_seconds", 900)
        if not isinstance(raw_window, (int, float)) or hasattr(raw_window, "assert_called"):
            debounce_sec = 900.0
        else:
            debounce_sec = float(raw_window)
    else:
        debounce_sec = float(debounce_seconds)

    try:
        elapsed = now_ts - float(last_val)
    except ValueError:
        return True

    if elapsed < debounce_sec:
        logger.info(
            "Startup notification suppressed (debounced within 900s)",
            elapsed_s=elapsed,
        )
        return False
    return True


async def run_daemon(*, client=None, stop_event=None, handle_signals=True) -> int:
    configure_logging()
    logger.info("Starting ChatLens Enterprise PA Bot Daemon")

    try:
        settings.validate_required()
    except ValueError as e:
        logger.critical("Configuration validation failed", error=str(e))
        return 2

    if client is None:
        client = create_telegram_client()

    loop = asyncio.get_running_loop()
    install_global_exception_hooks(loop)
    started_monotonic = loop.time()
    if stop_event is None:
        stop_event = asyncio.Event()

    if handle_signals:
        _install_signal_handlers(loop, stop_event)

    await _hydrate_cloud_state()
    if isinstance(settings.erp_username, str) and settings.erp_username:
        from src.erp.captcha_onnx import DEFAULT_MODEL_PATH, ensure_onnx_model

        raw_model = settings.captcha_onnx_model_path
        model_path = Path(
            raw_model if isinstance(raw_model, str) and raw_model else DEFAULT_MODEL_PATH
        )
        await asyncio.to_thread(ensure_onnx_model, model_path)

    register_handlers(client)

    from src.erp.sync import run_erp_sync
    from src.utils.deduplication import deduplicator

    deduplicator.prune_expired()
    background_tasks: set[asyncio.Task[object]] = set()

    def _track_task(task: asyncio.Task[object]) -> None:
        background_tasks.add(task)

        def _done(t: asyncio.Task[object]) -> None:
            background_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    logger.warning("Background task failed", error=str(exc))

        task.add_done_callback(_done)

    jobs = [
        asyncio.create_task(supervise("briefing", run_briefing, stop_event)),
        asyncio.create_task(supervise("heartbeat", run_heartbeat, stop_event)),
        asyncio.create_task(supervise("reminders", run_reminders, stop_event)),
        asyncio.create_task(supervise("erp_sync", lambda: run_erp_sync(stop_event), stop_event)),
        asyncio.create_task(
            supervise("stop_file", lambda: _watch_stop_file(stop_event), stop_event)
        ),
    ]
    if settings.bot_token and settings.owner_chat_id:
        jobs.append(asyncio.create_task(supervise("bot_poll", bot_callback_poll, stop_event)))
    health_enabled = (
        isinstance(settings.enable_health_server, bool) and settings.enable_health_server
    ) or bool(os.getenv("PORT"))
    if health_enabled:
        jobs.append(
            asyncio.create_task(
                supervise(
                    "health_server",
                    lambda: _run_health_server(stop_event, started_monotonic),
                    stop_event,
                )
            )
        )

    startup_sent = False
    backoff = BACKOFF_START
    consecutive_connection_failures = 0
    try:
        while not stop_event.is_set():
            try:
                logger.info("Connecting Telethon StringSession client...")
                await client.connect()

                if not await client.is_user_authorized():
                    logger.critical("Telethon session is unauthorized.")
                    return 2

                consecutive_connection_failures = 0

                if not startup_sent:
                    from src.timetable import load as load_timetable
                    from src.utils import clock
                    from src.utils.deduplication import deduplicator

                    now_ts = clock.now_ist().timestamp()
                    should_notify = should_send_startup_notify(now_ts)

                    loaded_tt = load_timetable()
                    tt_status = (
                        "loaded"
                        if (
                            getattr(loaded_tt, "path", None)
                            and not getattr(loaded_tt, "sample", True)
                        )
                        else "missing/sample"
                    )
                    msg = (
                        f"🚀 SPARK started: mode={settings.spark_mode}, "
                        f"{len(settings.allowed_chat_ids)} chats, timetable {tt_status}"
                    )
                    if should_notify and settings.bot_token and settings.owner_chat_id:
                        from src.notify.bot import bot

                        try:
                            await asyncio.to_thread(bot.send, msg, buttons=[])
                            deduplicator.meta_set("last_startup_notify_ts", str(now_ts))
                        except Exception as err:
                            logger.warning("Failed to send startup notification", error=str(err))
                    startup_sent = True

                _track_task(asyncio.create_task(catch_up_chats(client)))
                backoff = BACKOFF_START
                logger.info("ChatLens PA Bot is live and listening for events")

                await _listen(client, stop_event)

                if not stop_event.is_set():
                    logger.warning("Telegram client disconnected cleanly. Reconnecting...")
                    if hasattr(client, "disconnect"):
                        with contextlib.suppress(Exception):
                            res = client.disconnect()
                            if asyncio.iscoroutine(res):
                                await res
                    await _sleep_or_stop(stop_event, backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX)
            except FloodWaitError as e:
                logger.warning("FloodWait encountered during connect", seconds=e.seconds)
                await _sleep_or_stop(stop_event, e.seconds)
            except AuthKeyUnregisteredError:
                logger.critical("Unrecoverable AuthKeyUnregisteredError")
                return 2
            except SessionRevokedError:
                logger.critical("Unrecoverable SessionRevokedError")
                return 2
            except SessionExpiredError:
                logger.critical("Unrecoverable SessionExpiredError")
                return 2
            except UserDeactivatedError:
                logger.critical("Unrecoverable UserDeactivatedError")
                return 2
            except UserDeactivatedBanError:
                logger.critical("Unrecoverable UserDeactivatedBanError")
                return 2
            except Exception as e:
                logger.error("Transient error in connection loop", error=str(e))
                if hasattr(client, "disconnect"):
                    with contextlib.suppress(Exception):
                        res = client.disconnect()
                        if asyncio.iscoroutine(res):
                            await res
                consecutive_connection_failures += 1
                if consecutive_connection_failures % 30 == 0:
                    logger.warning(
                        "Telegram network unreachable; continuing retry loop...",
                        failures=consecutive_connection_failures,
                    )
                await _sleep_or_stop(stop_event, backoff)
                backoff = min(backoff * 2, BACKOFF_MAX)

        return 0
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Daemon interrupted by user/signal. Exiting cleanly.")
        stop_event.set()
        return 0
    finally:
        stop_event.set()
        for t in list(background_tasks):
            t.cancel()
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        with contextlib.suppress(Exception):
            await _sync_cloud_state()
        if client and hasattr(client, "is_connected"):
            is_conn = (
                client.is_connected() if callable(client.is_connected) else client.is_connected
            )
            if is_conn and hasattr(client, "disconnect"):
                res = client.disconnect()
                if asyncio.iscoroutine(res):
                    await res


def main() -> None:
    import asyncio

    try:
        code = asyncio.run(run_daemon())
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Daemon interrupted via signal. Exiting cleanly.")
        code = 0
    except Exception as e:
        logger.critical("Fatal daemon crash", error=str(e), exc_info=True)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
