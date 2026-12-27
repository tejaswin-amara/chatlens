"""Telegram event handlers for commands, announcements, and multimodal media."""

import asyncio
import contextlib
import enum
import json
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any

from telethon import TelegramClient, events

from src.config import settings
from src.parsing.ai_extractor import ai_extractor
from src.parsing.regex_parser import RegexParser
from src.parsing.schemas import ExtractedAcademicEvent
from src.timetable import (
    COURSE_INFO as COURSE_INFO,
)
from src.timetable import (
    PERIOD_TIMES as PERIOD_TIMES,
)
from src.timetable import (
    format_day_schedule,
)
from src.utils.circuit_breaker import workspace_circuit_breaker
from src.utils.deduplication import deduplicator
from src.utils.logging import get_logger
from src.workspace.calendar_sync import calendar_sync
from src.workspace.tasks_sync import tasks_sync

logger = get_logger(__name__)


class Decision(enum.Enum):
    DRY_RUN = "DRY_RUN"
    REVIEW = "REVIEW"
    CONFIRM = "CONFIRM"
    AUTO = "AUTO"


def decide(
    mode: str, source: str, event_intent: str, verdict: bool, timetable_ready: bool
) -> Decision:
    if mode == "dry":
        return Decision.DRY_RUN

    if not verdict:
        return Decision.REVIEW

    if mode == "live":
        if not timetable_ready and event_intent == "ROOM_OVERRIDE":
            return Decision.CONFIRM
        if source == "regex" and event_intent in ("ROOM_OVERRIDE", "TASK", "EXAM_DEADLINE"):
            return Decision.AUTO
        return Decision.CONFIRM

    return Decision.CONFIRM


async def extract(client: TelegramClient, msg) -> tuple[ExtractedAcademicEvent | None, str | None]:
    msg_text = msg.text or ""
    parsed_event: ExtractedAcademicEvent | None = None
    source = None

    is_voice = bool(
        msg.voice or (msg.document and "audio" in getattr(msg.document, "mime_type", ""))
    )
    is_media_file = bool(
        msg.photo or (msg.document and "pdf" in getattr(msg.document, "mime_type", ""))
    )

    if (is_voice or is_media_file) and not settings.spark_media:
        if msg_text.strip():
            parsed_event = RegexParser.parse(msg_text, msg.date)
            return (parsed_event, "regex") if parsed_event else (None, None)
        return None, None

    if is_voice:
        source = "gemini"
        file_size = getattr(getattr(msg, "file", None), "size", None)
        if isinstance(file_size, (int, float)) and file_size > 5_000_000:
            logger.warning("Voice message exceeds 5MB limit", size=file_size)
        else:
            try:
                voice_mime = (
                    getattr(msg.document, "mime_type", None) or "audio/ogg"
                    if (not msg.voice and msg.document)
                    else "audio/ogg"
                )
                media_bytes = await client.download_media(msg, file=bytes)
                if media_bytes:
                    parsed_event = await asyncio.to_thread(
                        ai_extractor.extract_from_voice,
                        media_bytes,
                        mime_type=voice_mime,
                        message_date=msg.date,
                    )
            except Exception as e:
                logger.error("Failed voice extraction", error=str(e))

    elif is_media_file:
        source = "gemini"
        file_size = getattr(getattr(msg, "file", None), "size", None)
        if isinstance(file_size, (int, float)) and file_size > 5_000_000:
            logger.warning("Media message exceeds 5MB limit", size=file_size)
        else:
            try:
                is_pdf = msg.document and "pdf" in getattr(msg.document, "mime_type", "")
                mime_type = "application/pdf" if is_pdf else "image/jpeg"
                media_bytes = await client.download_media(msg, file=bytes)
                if media_bytes:
                    parsed_event = await asyncio.to_thread(
                        ai_extractor.extract_from_media,
                        media_bytes,
                        mime_type=mime_type,
                        message_date=msg.date,
                    )
            except Exception as e:
                logger.error("Failed media vision extraction", error=str(e))

    elif msg_text.strip():
        parsed_event = RegexParser.parse(msg_text, msg.date)
        if parsed_event:
            source = "regex"
        else:
            source = "gemini"
            try:
                parsed_event = await asyncio.to_thread(
                    ai_extractor.extract_from_text, msg_text, msg.date
                )
            except Exception as e:
                logger.error("Failed AI text extraction", error=str(e))

    return parsed_event, source


def _get_sender_name(sender: object) -> str:
    if not sender:
        return "Unknown"
    first = getattr(sender, "first_name", "") or ""
    last = getattr(sender, "last_name", "") or ""
    name = f"{first} {last}".strip()
    raw = name or getattr(sender, "title", "") or getattr(sender, "username", "") or "Unknown"
    from src.utils.redaction import redact_pii

    return redact_pii(raw)


async def apply_event(
    parsed_event: ExtractedAcademicEvent,
    source_sender: str = "callback",
    message_text: str = "",
) -> tuple[str, list[str]]:
    details_list = []
    execution_status = "SUCCESS"

    requires_workspace = (
        (parsed_event.intent == "ROOM_OVERRIDE" and parsed_event.room)
        or parsed_event.intent in ("CLASS_CANCELLED", "HOLIDAY")
        or (parsed_event.intent in ("EXAM_DEADLINE", "TASK") or parsed_event.action_required)
    )

    if requires_workspace and not workspace_circuit_breaker.can_execute():
        logger.warning(
            "Workspace circuit breaker is OPEN; queueing event in pending",
            intent=parsed_event.intent,
        )
        import json

        event_dict = (
            parsed_event.model_dump()
            if hasattr(parsed_event, "model_dump")
            else parsed_event.__dict__
        )
        deduplicator.add_pending(json.dumps(event_dict, default=str))
        return "QUEUED_CIRCUIT_BREAKER", ["Queued in pending (circuit breaker active)"]

    try:
        if parsed_event.intent == "ROOM_OVERRIDE" and parsed_event.room:
            import src.timetable as tt
            from src.utils import clock

            target_dt = parsed_event.target_date or str(clock.today_ist())
            await asyncio.to_thread(
                calendar_sync.update_class_room,
                parsed_event.course_name,
                parsed_event.course_code,
                parsed_event.room,
                target_dt,
                parsed_event.period,
            )
            details_list.append("Google Calendar Patched")

            periods = tt.parse_periods(parsed_event.period or "")
            if not periods:
                deduplicator.record_override(
                    target_dt,
                    None,
                    parsed_event.course_code or "",
                    parsed_event.course_name or "",
                    parsed_event.room,
                    "OVERRIDE",
                    parsed_event.summary,
                )
            else:
                for p in periods:
                    deduplicator.record_override(
                        target_dt,
                        p,
                        parsed_event.course_code or "",
                        parsed_event.course_name or "",
                        parsed_event.room,
                        "OVERRIDE",
                        parsed_event.summary,
                    )
            details_list.append("Timetable Override Recorded")

        elif parsed_event.intent == "CLASS_CANCELLED":
            import src.timetable as tt
            from src.utils import clock

            target_dt = parsed_event.target_date or str(clock.today_ist())
            await asyncio.to_thread(
                calendar_sync.cancel_class,
                parsed_event.course_name,
                parsed_event.course_code,
                target_dt,
                parsed_event.period,
            )
            details_list.append("Google Calendar Class Cancelled")

            periods = tt.parse_periods(parsed_event.period or "")
            if not periods:
                deduplicator.record_override(
                    target_dt,
                    None,
                    parsed_event.course_code or "",
                    parsed_event.course_name or "",
                    None,
                    "CANCELLED",
                    parsed_event.summary,
                )
            else:
                for p in periods:
                    deduplicator.record_override(
                        target_dt,
                        p,
                        parsed_event.course_code or "",
                        parsed_event.course_name or "",
                        None,
                        "CANCELLED",
                        parsed_event.summary,
                    )
            details_list.append("Class Cancellation Recorded")

        elif parsed_event.intent == "HOLIDAY":
            from src.utils import clock

            target_dt = parsed_event.target_date or str(clock.today_ist())
            await asyncio.to_thread(
                calendar_sync.create_holiday_event,
                parsed_event.summary,
                target_dt,
            )
            details_list.append("Google Calendar Holiday Inserted")

        elif parsed_event.intent in ("EXAM_DEADLINE", "TASK") or parsed_event.action_required:
            conflict_found = False
            if parsed_event.target_date:
                import re

                milestone_pattern = re.compile(
                    r"(fee|re-check|last instruction|detention|mid-term|lab exam|sem-end)",
                    re.IGNORECASE,
                )
                if milestone_pattern.search(parsed_event.summary):
                    from src.academic_calendar import get_milestone_date, load_calendar

                    cal = load_calendar()
                    if cal:
                        match = milestone_pattern.search(parsed_event.summary)
                        if match:
                            milestone_match = match.group(1).lower()
                            from datetime import datetime

                            msg_dt = datetime.strptime(parsed_event.target_date, "%Y-%m-%d").date()
                            cal_date = get_milestone_date(milestone_match, msg_dt, cal)
                            if cal_date and cal_date != msg_dt:
                                conflict_found = True
                                execution_status = "CALENDAR_CONFLICT"
                                details_list.append(
                                    f"Conflict: Msg date {msg_dt}, Cal date {cal_date}"
                                )
                                from src.formatting.templates import render_calendar_conflict
                                from src.notify.bot import bot

                                conflict_msg = render_calendar_conflict(
                                    milestone_match=milestone_match,
                                    msg_dt=msg_dt,
                                    cal_date=cal_date,
                                )
                                await asyncio.to_thread(bot.send, conflict_msg)
                    else:
                        logger.warning("Calendar file missing, skipping guard")

            if not conflict_found:
                await asyncio.to_thread(
                    tasks_sync.create_task,
                    parsed_event.summary,
                    None,
                    parsed_event.target_date,
                    parsed_event.course_code,
                )
                details_list.append("Google Task Created")

        if requires_workspace:
            workspace_circuit_breaker.record_success()

    except Exception as e:
        execution_status = f"FAILED: {e}"
        logger.error("Workspace sync error", error=str(e))
        if workspace_circuit_breaker.is_rate_limit_error(e):
            should_notify = workspace_circuit_breaker.record_error(e)
            import json

            event_dict = (
                parsed_event.model_dump()
                if hasattr(parsed_event, "model_dump")
                else parsed_event.__dict__
            )
            deduplicator.add_pending(json.dumps(event_dict, default=str))
            details_list.append("Queued in pending (downstream rate limit)")
            if should_notify:
                from src.formatting.templates import render_circuit_breaker_alert
                from src.notify.bot import bot

                alert_msg = render_circuit_breaker_alert()
                try:
                    await asyncio.to_thread(bot.send, alert_msg)
                except Exception as alert_err:
                    logger.error(
                        "Failed to notify owner of circuit breaker trip", error=str(alert_err)
                    )

    from src.workspace.sheets_logger import sheets_logger

    try:
        await asyncio.to_thread(
            sheets_logger.append_audit_log,
            source_sender,
            message_text or parsed_event.summary,
            parsed_event.intent,
            execution_status,
            ", ".join(details_list) or (parsed_event.course_name or ""),
        )
    except Exception as e:
        logger.debug("Failed to append audit log in apply_event", error=str(e))

    return execution_status, details_list


async def process_message(client: TelegramClient, chat_id: int, msg) -> None:
    if not msg:
        return

    import hashlib
    import json
    import time

    import src.timetable as tt
    from src.notify.bot import bot
    from src.parsing.regex_parser import RegexParser
    from src.workspace.sheets_logger import sheets_logger

    start_time = time.time()
    msg_text = msg.text or ""

    chat_name = "Unknown"
    sender_name = "Unknown"
    chat = None
    try:
        chat = await msg.get_chat() if hasattr(msg, "get_chat") else getattr(msg, "chat", None)
        chat_name = getattr(chat, "title", None) or getattr(chat, "username", None) or str(chat_id)
    except Exception:
        chat_name = str(chat_id)

    sender = None
    try:
        sender = (
            await msg.get_sender() if hasattr(msg, "get_sender") else getattr(msg, "sender", None)
        )
        sender_name = _get_sender_name(sender)
    except Exception:
        sender_name = "Unknown"

    sender_id = getattr(sender, "id", None) or getattr(msg, "sender_id", 0) or 0
    is_owner = bool(settings.owner_chat_id and str(sender_id) == str(settings.owner_chat_id))

    from src.governance.audit import audit_logger
    from src.governance.guards import input_guard
    from src.governance.policy_engine import ActionTier, PolicyEngine, PolicyVerdict, policy_engine
    from src.utils import clock

    raw_date = getattr(msg, "date", None)
    msg_ts = raw_date.timestamp() if raw_date and hasattr(raw_date, "timestamp") else time.time()
    untrusted_input = input_guard.sanitize_and_wrap(
        channel_id=chat_id,
        sender_id=sender_id,
        text=msg_text,
        timestamp=msg_ts,
        is_owner=is_owner,
    )
    event_id = audit_logger.generate_event_id(
        chat_id, getattr(msg, "id", 0), untrusted_input.timestamp
    )

    if untrusted_input.quarantined:
        logger.warning(
            "untrusted_input_quarantined",
            chat_id=chat_id,
            msg_id=getattr(msg, "id", 0),
            reason=untrusted_input.quarantine_reason,
        )
        audit_logger.log_action(
            event_id=event_id,
            untrusted_input=untrusted_input,
            extracted_intent="INJECTION_BLOCKED",
            risk_tier=ActionTier.TIER_2_HIGH_RISK,
            policy_verdict=PolicyVerdict.QUARANTINED,
            approver_id="SYSTEM_AUTO",
            details=untrusted_input.quarantine_reason or "Prompt injection detected",
        )
        deduplicator.mark_processed(chat_id, msg.id, msg_text)
        if settings.bot_token and settings.owner_chat_id:
            from src.formatting.templates import render_security_quarantine_alert

            alert = render_security_quarantine_alert(
                chat_name=chat_name,
                chat_id=chat_id,
                sender_name=sender_name,
                sender_id=sender_id,
                reason=untrusted_input.quarantine_reason or "Prompt injection detected",
                snippet=untrusted_input.content[:100],
            )
            await asyncio.to_thread(bot.send, alert)
        return

    if msg_text.strip():
        date_str = (
            clock.to_ist(raw_date).strftime("%Y-%m-%d %H:%M")
            if raw_date and hasattr(raw_date, "strftime")
            else ""
        )
        deduplicator.store_chat_message(
            chat_id=chat_id,
            chat_name=chat_name,
            message_id=getattr(msg, "id", 0),
            sender_name=sender_name,
            text=untrusted_input.content.strip(),
            date=date_str,
            ts=msg_ts,
        )

    if deduplicator.is_duplicate(chat_id, msg.id, msg_text):
        logger.debug("Skipping duplicate message", chat_id=chat_id, msg_id=msg.id)
        return

    parsed_event, source = await extract(client, msg)

    if parsed_event and parsed_event.summary:
        is_inj, inj_reason = input_guard.detect_injection(parsed_event.summary)
        if is_inj:
            logger.warning(
                "extracted_summary_injection_quarantined",
                reason=inj_reason,
                chat_id=chat_id,
                msg_id=getattr(msg, "id", 0),
            )
            return

    if not parsed_event or parsed_event.intent == "UNKNOWN":
        deduplicator.mark_processed(chat_id, msg.id, msg_text)
        return

    # Canonicalize course
    c_name, c_code = RegexParser.canonical_course(
        parsed_event.course_name, parsed_event.course_code
    )
    parsed_event.course_name = c_name
    parsed_event.course_code = c_code

    # Event Fingerprint Deduplication (24h TTL)
    evt_key = (
        f"{parsed_event.intent}:{parsed_event.course_code}:{parsed_event.room}:"
        f"{parsed_event.target_date}:{parsed_event.period}"
    )
    if parsed_event.intent in ("TASK", "EXAM_DEADLINE"):
        evt_key += f":{parsed_event.summary}"

    evt_hash = hashlib.sha256(evt_key.encode("utf-8")).hexdigest()
    evt_dedupe_key = f"evt:{evt_hash}"

    if deduplicator.is_duplicate("system", "evt", evt_dedupe_key, ttl_seconds=86400):
        try:
            await asyncio.to_thread(
                sheets_logger.append_audit_log,
                f"{chat_name} ({sender_name})",
                msg_text or "[Multimodal Media]",
                parsed_event.intent,
                "DUPLICATE_EVENT",
                f"Fingerprint: {evt_hash[:8]}",
            )
        except Exception as e:
            logger.debug("Audit log failed for duplicate event", error=str(e))
        return

    timetable = tt.load()
    timetable_ready = timetable is not None and not timetable.meta.sample
    verdict = tt.validate(parsed_event, timetable)

    tt_validated_for_policy = verdict.ok and (
        timetable_ready or parsed_event.intent != "ROOM_OVERRIDE"
    )
    policy_res = policy_engine.evaluate(
        untrusted_input,
        intent=parsed_event.intent,
        source=source or "unknown",
        timetable_validated=tt_validated_for_policy,
        spark_mode=settings.spark_mode,
        action_payload=evt_key,
    )
    if settings.spark_mode == "dry" or policy_res.verdict == PolicyVerdict.REJECTED:
        decision = Decision.DRY_RUN
    elif not verdict.ok:
        decision = Decision.REVIEW
    elif policy_res.verdict == PolicyVerdict.CONFIRMATION_PENDING:
        decision = Decision.CONFIRM
    else:
        decision = Decision.AUTO

    if decision == Decision.DRY_RUN:
        execution_status = "DRY_RUN"
        details_list = ["Would execute"]
        deduplicator.mark_processed(chat_id, msg.id, msg_text)
        try:
            await asyncio.to_thread(
                sheets_logger.append_audit_log,
                f"{chat_name} ({sender_name})",
                msg_text or "[Multimodal Media]",
                parsed_event.intent,
                execution_status,
                ", ".join(details_list),
            )
        except Exception as e:
            logger.debug("Audit log failed for dry run", error=str(e))

        audit_logger.log_action(
            event_id=event_id,
            untrusted_input=untrusted_input,
            extracted_intent=parsed_event.intent,
            risk_tier=policy_engine.classify_action_tier(parsed_event.intent, source or "unknown"),
            policy_verdict=PolicyVerdict.REJECTED,
            approver_id="SYSTEM_AUTO",
            details="Dry run mode - external writes disabled",
        )

        from src.formatting.templates import render_event_receipt

        receipt = render_event_receipt(
            parsed_event=parsed_event,
            is_dry_run=True,
        )
        if settings.bot_token and settings.owner_chat_id:
            try:
                await asyncio.to_thread(bot.send, receipt)
            except Exception as e:
                logger.debug("Failed to send bot receipt", error=str(e))
        elif hasattr(client, "send_message"):
            try:
                await client.send_message("me", receipt)
            except Exception as e:
                logger.debug("Failed to send client receipt", error=str(e))

    elif decision == Decision.REVIEW:
        execution_status = "NEEDS_REVIEW"
        details_list = [f"Validation failed: {verdict.reason}"]
        from src.formatting.templates import render_review_notice

        text = render_review_notice(
            parsed_event=parsed_event,
            reason=verdict.reason or "",
            is_confirmation=False,
        )
        if settings.bot_token and settings.owner_chat_id:
            await asyncio.to_thread(bot.send, text, buttons=None)

        deduplicator.mark_processed(chat_id, msg.id, msg_text)
        try:
            await asyncio.to_thread(
                sheets_logger.append_audit_log,
                f"{chat_name} ({sender_name})",
                msg_text or "[Multimodal Media]",
                parsed_event.intent,
                execution_status,
                verdict.reason or "",
            )
        except Exception as e:
            logger.debug("Audit log failed for review", error=str(e))

    elif decision == Decision.CONFIRM:
        execution_status = "PENDING_CONFIRMATION"
        details_list = ["Awaiting owner"]
        wrapper = {
            "event": parsed_event.model_dump(),
            "source": source,
            "chat_id": chat_id,
            "event_id": event_id,
        }
        pid = deduplicator.add_pending(json.dumps(wrapper))

        from src.formatting.templates import render_review_notice

        text = render_review_notice(
            parsed_event=parsed_event,
            reason=verdict.reason or "",
            is_confirmation=True,
        )
        cb_ts = int(time.time())
        cb_sig = PolicyEngine.generate_state_token(str(pid), cb_ts)[:32]
        buttons = [
            {"text": "✅ Apply", "callback_data": f"ok:{pid}:{cb_ts}:{cb_sig}"},
            {"text": "❌ Ignore", "callback_data": f"no:{pid}:{cb_ts}:{cb_sig}"},
        ]
        if settings.bot_token and settings.owner_chat_id:
            await asyncio.to_thread(bot.send, text, buttons=buttons)

        deduplicator.mark_processed(chat_id, msg.id, msg_text)
        deduplicator.mark_processed("system", "evt", evt_dedupe_key)
        try:
            await asyncio.to_thread(
                sheets_logger.append_audit_log,
                f"{chat_name} ({sender_name})",
                msg_text or "[Multimodal Media]",
                parsed_event.intent,
                "PENDING_CONFIRMATION",
                f"Pending PID {pid}",
            )
        except Exception as e:
            logger.debug("Audit log failed for pending confirmation", error=str(e))

        audit_logger.log_action(
            event_id=event_id,
            untrusted_input=untrusted_input,
            extracted_intent=parsed_event.intent,
            risk_tier=policy_engine.classify_action_tier(parsed_event.intent, source or "unknown"),
            policy_verdict=PolicyVerdict.CONFIRMATION_PENDING,
            approver_id="SYSTEM_AUTO",
            details=f"Pending PID {pid}: {verdict.reason}",
        )

    else:  # Decision.AUTO
        execution_status, details_list = await apply_event(
            parsed_event,
            source_sender=f"{chat_name} ({sender_name})",
            message_text=msg_text or "[Multimodal Media]",
        )
        if not execution_status.startswith("FAILED"):
            deduplicator.mark_processed(chat_id, msg.id, msg_text)
            deduplicator.mark_processed("system", "evt", evt_dedupe_key)

        audit_logger.log_action(
            event_id=event_id,
            untrusted_input=untrusted_input,
            extracted_intent=parsed_event.intent,
            risk_tier=policy_engine.classify_action_tier(parsed_event.intent, source or "unknown"),
            policy_verdict=PolicyVerdict.ALLOWED,
            approver_id="SYSTEM_AUTO",
            details=f"Auto applied: {execution_status}",
        )

        from src.formatting.templates import render_event_receipt

        receipt = render_event_receipt(
            parsed_event=parsed_event,
            execution_status=execution_status,
            details_list=details_list,
            is_dry_run=False,
        )
        if settings.bot_token and settings.owner_chat_id:
            try:
                await asyncio.to_thread(bot.send, receipt)
            except Exception as e:
                logger.debug("Failed to send bot receipt", error=str(e))
        elif hasattr(client, "send_message"):
            try:
                await client.send_message("me", receipt)
            except Exception as e:
                logger.debug("Failed to send client receipt", error=str(e))

    try:
        deduplicator.add_outbox_event(
            event_type=f"academic.{parsed_event.intent.lower()}",
            payload={
                "chat_id": chat_id,
                "chat_name": chat_name,
                "sender_id": sender_id,
                "sender_name": sender_name,
                "msg_id": getattr(msg, "id", 0),
                "text": untrusted_input.content,
                "intent": parsed_event.intent,
                "course_name": parsed_event.course_name,
                "course_code": parsed_event.course_code,
                "room": parsed_event.room,
                "target_date": parsed_event.target_date,
                "period": parsed_event.period,
                "summary": parsed_event.summary,
                "decision": decision.value,
                "status": execution_status,
                "source": source or "unknown",
            },
        )
    except Exception as outbox_err:
        logger.debug("Failed to record outbox event", error=str(outbox_err))

    latency_ms = int((time.time() - start_time) * 1000)
    logger.info(
        "Processed message event",
        chat_id=chat_id,
        msg_id=msg.id,
        intent=parsed_event.intent,
        status=execution_status,
        latency_ms=latency_ms,
    )
    logger.debug(
        "Processed message details",
        chat_title=chat_name,
        sender_name=sender_name,
        text=msg_text,
    )


async def handle_bot_callback(query: dict) -> None:
    import json
    import time

    from src.config import settings
    from src.notify.bot import bot

    sender_id = query.get("from", {}).get("id")
    if settings.owner_chat_id and (not sender_id or str(sender_id) != str(settings.owner_chat_id)):
        return

    cb_id = query.get("id")
    msg_id = query.get("message", {}).get("message_id")
    data = query.get("data", "")

    try:
        await asyncio.to_thread(bot.answer_callback, cb_id, text="⏳ Processing...")
    except Exception as e:
        logger.debug("Failed to answer callback query", error=str(e))

    if data.startswith("cmd:"):
        cmd_name = data.split(":", 1)[1]
        synth_msg = {
            "chat": {"id": sender_id},
            "from": {"id": sender_id},
            "text": f"/{cmd_name}",
        }
        await handle_bot_command(synth_msg)
        return

    if not data.startswith("ok:") and not data.startswith("no:"):
        return

    from src.governance.audit import audit_logger
    from src.governance.policy_engine import PolicyEngine, PolicyVerdict

    parts = data.split(":")
    if len(parts) != 4:
        logger.warning("Rejected unsigned or malformed callback", cb_data=data)
        if msg_id:
            await asyncio.to_thread(
                bot.edit, int(msg_id), "⚠️ Invalid or unsigned callback request."
            )
        return

    action, pid_str, ts_str, sig = parts
    try:
        pid = int(pid_str)
        cb_ts: int | float = int(ts_str) if ts_str.isdigit() else float(ts_str)
    except ValueError:
        logger.warning("Rejected callback with non-numeric id/ts", cb_data=data)
        if msg_id:
            await asyncio.to_thread(bot.edit, int(msg_id), "⚠️ Malformed callback payload.")
        return

    if not PolicyEngine.verify_state_token(str(pid), cb_ts, sig, allow_short=True):
        logger.warning("Rejected callback with invalid HMAC signature", pid=pid)
        if msg_id:
            await asyncio.to_thread(
                bot.edit, int(msg_id), "⚠️ Invalid or tampered callback signature."
            )
        return

    row = deduplicator.get_pending(pid)
    if not row:
        if msg_id:
            await asyncio.to_thread(
                bot.edit, int(msg_id), "⚠️ This request has expired or was not found."
            )
        return

    event_json, status, created = row
    if time.time() - created > 86400:
        if msg_id:
            await asyncio.to_thread(bot.edit, int(msg_id), "⚠️ This request has expired.")
        return

    if status != "PENDING":
        if msg_id:
            await asyncio.to_thread(
                bot.edit, int(msg_id), f"⚠️ This request was already handled ({status})."
            )
        return

    wrapper = json.loads(event_json)
    audit_event_id = wrapper.get("event_id") or f"pending:{pid}"

    if action == "no":
        deduplicator.finish_pending(pid, "IGNORED")
        audit_logger.update_verdict(
            event_id=audit_event_id,
            verdict=PolicyVerdict.REJECTED,
            approver_id=str(sender_id),
            details="Rejected by human owner via Telegram inline callback",
        )
        if msg_id:
            await asyncio.to_thread(bot.edit, int(msg_id), "❌ Action ignored.")
        return

    if not deduplicator.claim_pending(pid):
        if msg_id:
            await asyncio.to_thread(bot.edit, int(msg_id), "⚠️ This request was already handled.")
        return

    event_dict = wrapper["event"]
    parsed_event = ExtractedAcademicEvent(**event_dict)

    execution_status, details_list = await apply_event(
        parsed_event,
        source_sender="Owner (Bot Callback)",
        message_text=parsed_event.summary,
    )

    if execution_status.startswith("FAILED"):
        deduplicator.finish_pending(pid, "FAILED")
        if msg_id:
            result_text = f"❌ Action failed: {parsed_event.intent}\nStatus: {execution_status}"
            await asyncio.to_thread(bot.edit, int(msg_id), result_text)
    else:
        deduplicator.finish_pending(pid, "APPROVED")
        audit_logger.update_verdict(
            event_id=audit_event_id,
            verdict=PolicyVerdict.ALLOWED,
            approver_id=str(sender_id),
            details=f"Approved by human owner via Telegram inline callback | {execution_status}",
        )
        if msg_id:
            result_text = (
                f"✅ Action applied: {parsed_event.intent}\n"
                f"Status: {execution_status}\nDetails: {', '.join(details_list)}"
            )
            await asyncio.to_thread(bot.edit, int(msg_id), result_text)


async def handle_undo_command(msg: dict) -> None:
    import json
    from typing import Any

    from src.config import settings
    from src.notify.bot import bot
    from src.workspace.calendar_sync import calendar_sync
    from src.workspace.tasks_sync import tasks_sync

    chat_id = msg.get("chat", {}).get("id") or msg.get("from", {}).get("id")
    if settings.owner_chat_id and chat_id and str(chat_id) != str(settings.owner_chat_id):
        return

    last = deduplicator.last_write()
    if not last:
        await asyncio.to_thread(bot.send, "⚠️ Nothing to undo.")
        return

    w_id, kind, event_id, prior_json_str = last
    prior = json.loads(prior_json_str)

    try:
        if kind == "patch":
            ext_props = prior.get("extendedProperties")
            if ext_props is None:
                ext_props = {"private": {"spark_override": None}}
            patch_body: dict[str, Any] = {
                "location": prior.get("location") or None,
                "reminders": prior.get("reminders") or {"useDefault": True},
                "extendedProperties": ext_props,
            }
            if "summary" in prior:
                patch_body["summary"] = prior["summary"]

            service = calendar_sync.auth.get_calendar_service()
            try:
                await asyncio.to_thread(
                    service.events()
                    .patch(calendarId=calendar_sync.calendar_id, eventId=event_id, body=patch_body)
                    .execute
                )
            except Exception as patch_err:
                err_msg = str(patch_err).lower()
                if "404" in err_msg or "not found" in err_msg or "deleted" in err_msg:
                    pass
                else:
                    raise
            deduplicator.mark_undone(w_id)
            await asyncio.to_thread(bot.send, f"✅ Undid patch on event `{event_id}`.")

        elif kind == "insert":
            if prior.get("source") == "calendar":
                service = calendar_sync.auth.get_calendar_service()
                try:
                    await asyncio.to_thread(
                        service.events()
                        .delete(calendarId=calendar_sync.calendar_id, eventId=event_id)
                        .execute
                    )
                except Exception as del_err:
                    err_msg = str(del_err).lower()
                    if "404" in err_msg or "not found" in err_msg or "deleted" in err_msg:
                        pass
                    else:
                        raise
                deduplicator.mark_undone(w_id)
                await asyncio.to_thread(bot.send, "✅ Deleted created calendar event.")
            elif prior.get("source") == "tasks":
                service = tasks_sync.auth.get_tasks_service()
                try:
                    await asyncio.to_thread(
                        service.tasks().delete(tasklist="@default", task=event_id).execute
                    )
                except Exception as del_err:
                    err_msg = str(del_err).lower()
                    if "404" in err_msg or "not found" in err_msg or "deleted" in err_msg:
                        pass
                    else:
                        raise
                deduplicator.mark_undone(w_id)
                await asyncio.to_thread(bot.send, "✅ Deleted created task.")
            else:
                deduplicator.mark_undone(w_id)
    except Exception as e:
        await asyncio.to_thread(bot.send, f"❌ Undo failed: {e}")


_active_client: TelegramClient | None = None
_background_tasks: set[asyncio.Task[Any]] = set()


def _track_background_task(task: asyncio.Task[Any]) -> None:
    _background_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        _background_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                logger.warning("Handler background task failed", error=str(exc))

    task.add_done_callback(_on_done)


async def handle_bot_command(msg: dict) -> None:
    from src.config import settings
    from src.notify.bot import bot
    from src.utils.deduplication import deduplicator

    chat_id = msg.get("chat", {}).get("id") or msg.get("from", {}).get("id")
    raw_text = (msg.get("text") or "").strip()

    # Clean leading emojis and whitespace from button taps (e.g. "📅 Today", "📊 Attendance")
    cleaned_text = re.sub(r"^[^\w/]+", "", raw_text).strip()
    lower_cleaned = cleaned_text.lower()

    button_map = {
        "today": "/today",
        "tomorrow": "/tomorrow",
        "timetable": "/timetable",
        "schedule": "/timetable",
        "courses": "/courses",
        "course": "/courses",
        "attendance": "/attendance",
        "deadlines": "/deadlines",
        "deadline": "/deadlines",
        "tasks": "/deadlines",
        "status": "/status",
        "bunk": "/bunk",
        "margins": "/bunk",
        "safe bunks": "/bunk",
        "briefing": "/briefing",
        "digest": "/briefing",
        "help": "/help",
        "menu": "/help",
        "marks": "/marks",
        "cgpa": "/cgpa",
        "fee": "/fee",
        "rescan": "/rescan",
        "scan": "/rescan",
        "exam": "/exam",
        "exams": "/exam",
        "viva": "/exam",
        "undo": "/undo",
        "sync": "/sync",
        "erp_sync": "/sync",
        "crawl": "/sync",
        "errors": "/errors",
        "index_summary": "/index_summary",
        "summary": "/index_summary",
        "index": "/index_summary",
    }

    if lower_cleaned in button_map:
        text = button_map[lower_cleaned]
    elif cleaned_text.startswith("/"):
        text = cleaned_text
    else:
        text = raw_text

    cmd = text.split()[0].lower().split("@")[0] if text else ""
    if cmd.startswith("/"):
        cmd = re.sub(r"[^\w/]+$", "", cmd)
    sender_id = msg.get("from", {}).get("id") or chat_id

    if cmd in ("/", "/start") and sender_id:
        deduplicator.meta_set(f"consent:{sender_id}", str(time.time()))

    if settings.owner_chat_id and (not chat_id or str(chat_id) != str(settings.owner_chat_id)):
        return

    recognized_commands = (
        "/",
        "/start",
        "/help",
        "/today",
        "/tomorrow",
        "/timetable",
        "/schedule",
        "/courses",
        "/course",
        "/briefing",
        "/digest",
        "/attendance",
        "/bunk",
        "/margins",
        "/deadlines",
        "/deadline",
        "/tasks",
        "/status",
        "/marks",
        "/cgpa",
        "/fee",
        "/quarantine",
        "/quarantined",
        "/quarantine_inspect",
        "/errors",
        "/rescan",
        "/scan",
        "/undo",
        "/ask",
        "/exam",
        "/exams",
        "/viva",
        "/sync",
        "/erp_sync",
        "/crawl",
        "/index_summary",
        "/summary",
    )
    if cmd.startswith("/") and cmd not in recognized_commands:
        import difflib

        fuzzy_candidates = tuple(c for c in recognized_commands if c not in ("/", "/undo", "/bunk"))
        close = difflib.get_close_matches(cmd, fuzzy_candidates, n=1, cutoff=0.75)
        if close:
            cmd = close[0]

    if cmd in ("/", "/start", "/help"):
        reply = (
            "👋 **ChatLens & SPARK PA Menu**\n\n"
            "📅 **Schedule & Classes**:\n"
            "• `/today` — Today's classes, rooms & status\n"
            "• `/tomorrow` — Tomorrow's schedule & upcoming classes\n"
            "• `/timetable` — Official weekly course timetable & rooms\n"
            "• `/courses` — Registered T05 courses, credits, and faculty\n"
            "• `/briefing` — Generate today's academic briefing\n\n"
            "📊 **Academic & ERP Records**:\n"
            "• `/attendance` — Live attendance & grouped LTPS breakdown\n"
            "• `/bunk` — Exact attendance bunk buffer calculator\n"
            "• `/marks` — In-sem internal marks & assessments\n"
            "• `/cgpa` — Official academic grades & transcript\n"
            "• `/fee` — Fee orders & payment receipts\n"
            "• `/sync` — On-demand ERP crawler & delta synchronization\n\n"
            "📝 **Assessments, Exams & Q&A**:\n"
            "• `/deadlines` — Upcoming task deadlines & academic milestones\n"
            "• `/exam` — In-sem lab exams & project defence schedules\n"
            "• `/index_summary` — Executive knowledge briefing across chats & documents\n"
            "• `/ask <question>` — Instant semantic answer (viva prep, Arduino code, rooms)\n\n"
            "⚙️ **System & Assistant Controls**:\n"
            "• `/status` — Live daemon & chat monitoring status\n"
            "• `/rescan` — Deep-scan course group messages & files (past 7 days)\n"
            "• `/quarantine` — View isolated prompt injection attempts\n"
            "• `/errors` — View recent scrubbed daemon & sync failures\n"
            "• `/undo` — Revert last applied calendar override\n"
            "• `/help` — Show all available options\n\n"
            "💬 *Tap any button below or ask a question directly!*"
        )
        await asyncio.to_thread(bot.send, reply)

    elif cmd == "/status":
        from src.formatting.templates import render_status_card
        from src.utils import clock

        reply = render_status_card(
            now_dt=clock.now_ist(),
            spark_mode=settings.spark_mode,
            chat_count=len(settings.allowed_chat_ids),
            model_name=settings.gemini_model,
            erp_user=settings.erp_username,
            owner_chat_id=settings.owner_chat_id or "N/A",
        )
        await asyncio.to_thread(bot.send, reply)

    elif cmd == "/today":
        from src.utils import clock
        from src.utils.deduplication import deduplicator

        today = clock.today_ist()
        today_str = today.strftime("%Y-%m-%d")
        now = clock.now_ist()
        schedule_text = format_day_schedule(today, now_dt=now)

        # Check for any active deadlines/tasks for today
        active_today = []
        for item in deduplicator.list_pending(limit=20):
            ev = item.get("event", {})
            if isinstance(ev, dict) and "event" in ev:
                ev = ev["event"]
            t_date = ev.get("target_date")
            if t_date == today_str or (not t_date and item.get("status") == "PENDING"):
                active_today.append(ev)

        if active_today:
            deadlines_block = ["\n\n🚨 **Active Deadlines & Assessments (from course chats)**:"]
            for ev in active_today:
                c_name = ev.get("course_name") or ev.get("course_code") or "Academic Notice"
                period = f" [{ev.get('period')}]" if ev.get("period") else ""
                summary = ev.get("summary") or "Assessment / Task"
                deadlines_block.append(f"• ⏰{period} **{c_name}**: {summary}")
            schedule_text += "\n".join(deadlines_block)

        # Check for high-stakes classes today (75% detention risk)
        try:
            from src.briefing import detect_high_stakes_classes

            cached_att = deduplicator.meta_get("erp_attendance_cache")
            if cached_att:
                att_rows = json.loads(cached_att)
                hs_classes = detect_high_stakes_classes(today, att_rows)
                if hs_classes:
                    hs_block = ["\n\n🚨 **High-Stakes Classes Today (75% Detention Risk)**:"]
                    for hs in hs_classes:
                        p_str = f" [P{hs['period']}]" if hs.get("period") else ""
                        r_str = f" in {hs['room']}" if hs.get("room") else ""
                        hs_block.append(
                            f"• ⚠️ **{hs['course']}**{p_str}{r_str}: {hs['current_pct']}% "
                            f"➔ drops to **{hs['projected_pct']}%** if missed!"
                        )
                    schedule_text += "\n".join(hs_block)
        except Exception as hs_err:
            logger.debug("Failed checking high stakes classes for today", error=str(hs_err))

        await asyncio.to_thread(bot.send, schedule_text)

    elif cmd == "/tomorrow":
        from src.utils import clock

        tomorrow = clock.today_ist() + timedelta(days=1)
        schedule_text = format_day_schedule(tomorrow, now_dt=None)
        await asyncio.to_thread(bot.send, schedule_text)

    elif cmd in ("/timetable", "/schedule"):
        from src.timetable import load as load_timetable
        from src.utils import clock

        today = clock.today_ist()
        now = clock.now_ist()
        schedule_text = format_day_schedule(today, now_dt=now)
        tt = load_timetable()
        term_str = tt.meta.term if tt and hasattr(tt, "meta") else "T05"
        reply = (
            f"📅 **Official Academic Timetable (KLEF {term_str} - S-10/S-11)**\n\n"
            f"{schedule_text}\n\n"
            f"💡 *Use `/today` or `/tomorrow` for live classes or `/exam` for lab dates.*"
        )
        await asyncio.to_thread(bot.send, reply)

    elif cmd in ("/courses", "/course"):
        from src.formatting.templates import get_standard_navigation_buttons, render_courses_card
        from src.timetable import COURSE_METADATA

        reply = render_courses_card(COURSE_METADATA, term="T05", cluster=4, total_credits=15)
        buttons = get_standard_navigation_buttons(include_courses=True)
        await asyncio.to_thread(bot.send, reply, buttons=buttons)

    elif cmd == "/attendance":
        from src.erp import klu_erp
        from src.formatting.templates import format_grouped_attendance

        await asyncio.to_thread(bot.send, "⏳ Fetching live attendance from KL ERP...")
        records = await klu_erp.get_attendance()
        if not records:
            await asyncio.to_thread(
                bot.send,
                "⚠️ Could not retrieve attendance from KL ERP.\n"
                "Please verify `ERP_USERNAME` and `ERP_PASSWORD` in `.env` or check portal status.",
            )
        else:
            report_text = format_grouped_attendance(records)
            await asyncio.to_thread(bot.send, report_text)

    elif cmd == "/marks":
        from src.erp import klu_erp

        await asyncio.to_thread(bot.send, "⏳ Fetching internal assessment marks from KL ERP...")
        marks = await klu_erp.get_marks()
        if not marks:
            await asyncio.to_thread(
                bot.send,
                "⚠️ No internal marks found or ERP unavailable.\n"
                "Ensure `ERP_USERNAME` and `ERP_PASSWORD` are configured.",
            )
        else:
            lines = ["📝 **Internal Assessment Marks (KL ERP)**:\n"]
            for m in marks[:15]:
                lines.append(
                    f"• **{m['course_name'] or m['course_code']}** — {m['component']}: "
                    f"**{m['secured_marks']} / {m['max_marks']}** ({m['percentage']}%)"
                )
            await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd == "/cgpa":
        from src.erp import klu_erp

        await asyncio.to_thread(
            bot.send, "⏳ Fetching official academic transcript & CGPA from KL ERP..."
        )
        records = await klu_erp.get_cgpa()
        if not records:
            await asyncio.to_thread(
                bot.send,
                "⚠️ No CGPA transcript found or ERP unavailable.\n"
                "Ensure `ERP_USERNAME` and `ERP_PASSWORD` are configured.",
            )
        else:
            lines = ["🎓 **Academic Grades & Transcript (KL ERP)**:\n"]
            for r in records[:18]:
                gp = r["grade_point"]
                lines.append(
                    f"• **{r['course_code']}** ({r['grade']}): {r['course_name']}\n"
                    f"   Grade Point: **{gp}** | Credits: {r['credits']} | Term: {r['semester']}"
                )
            await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd == "/fee":
        from src.erp import klu_erp

        parts = text.split()
        if len(parts) >= 2 and (parts[1].lower() in ("download", "receipt") or parts[1].isdigit()):
            if parts[1].lower() in ("download", "receipt") and len(parts) >= 3:
                order_id = parts[2].strip()
            else:
                order_id = parts[1].strip()

            await asyncio.to_thread(
                bot.send, f"⏳ Downloading fee receipt for Order `{order_id}` from KL ERP..."
            )
            receipt_bytes = None
            if hasattr(klu_erp, "download_fee_receipt"):
                try:
                    receipt_bytes = await klu_erp.download_fee_receipt(order_id)
                except Exception as down_err:
                    logger.warning(
                        "Failed to download fee receipt",
                        order_id=order_id,
                        error=str(down_err),
                    )

            if receipt_bytes:
                receipts_dir = "data/receipts"
                os.makedirs(receipts_dir, exist_ok=True)
                pdf_path = f"{receipts_dir}/fee_order_{order_id}.pdf"

                def _save_pdf(path: str, data: bytes) -> None:
                    with open(path, "wb") as f:
                        f.write(data)

                await asyncio.to_thread(_save_pdf, pdf_path, receipt_bytes)
                reply = (
                    f"✅ **Fee Receipt Downloaded**\n"
                    f"• Order ID: `{order_id}`\n"
                    f"• Size: {len(receipt_bytes)} bytes\n"
                    f"• Saved to: `{pdf_path}`"
                )
                await asyncio.to_thread(bot.send, reply)
            else:
                await asyncio.to_thread(
                    bot.send,
                    f"⚠️ Could not download fee receipt for order `{order_id}`.\n"
                    f"Please check portal status or verify the Order ID with `/fee`.",
                )
        else:
            await asyncio.to_thread(bot.send, "⏳ Fetching fee order details from KL ERP...")
            fees = await klu_erp.get_fee_orders()
            if not fees:
                await asyncio.to_thread(bot.send, "⚠️ No fee records found or ERP unavailable.")
            else:
                lines = ["💳 **Fee Orders & Receipts (KL ERP)**:\n"]
                for f in fees[:10]:
                    lines.append(
                        f"• **Order {f['order_id']}** ({f['term']}): {f['amount']} "
                        f"— `{f['status']}` ({f['date']})"
                    )
                lines.append("\n💡 *To download a receipt: `/fee download <order_id>`*")
                await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd in ("/sync", "/erp_sync", "/crawl"):
        from src.erp.sync import erp_sync_agent

        await asyncio.to_thread(
            bot.send, "⏳ Starting on-demand KLU ERP synchronization & delta analysis..."
        )
        res = await erp_sync_agent.sync_once(send_alerts=True)
        if res.get("success"):
            att_d = res.get("attendance_deltas", 0)
            marks_d = res.get("marks_deltas", 0)
            seat_d = res.get("seating_deltas", 0)
            tt_d = res.get("timetable_deltas", 0)
            if att_d == 0 and marks_d == 0 and seat_d == 0 and tt_d == 0:
                await asyncio.to_thread(
                    bot.send,
                    "✅ **ERP Sync Complete**\n"
                    "• Academic Term: `Y25 Trimester 5 (T05)`\n"
                    "• Status: All student records are up to date. No new deltas detected.\n"
                    "• Type `/attendance` or `/bunk` for current metrics.",
                )
        else:
            reason = res.get("reason") or res.get("error") or "Unknown error"
            await asyncio.to_thread(
                bot.send, f"⚠️ ERP Sync encountered an issue: `{reason}`. Cached metrics preserved."
            )

    elif cmd in ("/rescan", "/scan"):
        if _active_client:
            await asyncio.to_thread(
                bot.send, "🔄 Starting deep multimodal rescan of course groups (past 7 days)..."
            )
            count = await catch_up_chats(_active_client, days=7, full_rescan=True)
            await asyncio.to_thread(
                bot.send,
                f"✅ **Deep Rescan Complete**\n"
                f"• Messages & files processed: {count}\n"
                f"• Monitored chats: {len(settings.allowed_chat_ids)}\n"
                f"• Type `/today` to review your updated schedule.",
            )
        else:
            await asyncio.to_thread(bot.send, "⚠️ Telegram client not available for rescan.")

    elif cmd in ("/deadlines", "/deadline", "/tasks"):
        from src.academic_calendar import load_calendar
        from src.formatting.templates import get_standard_navigation_buttons, render_deadlines_card
        from src.utils import clock
        from src.utils.deduplication import deduplicator

        today = clock.today_ist()
        cal = load_calendar()
        milestones_list = []
        if cal:
            for term, term_dates in cal.terms.items():
                for m_name, m_date in term_dates.items():
                    if m_date >= today:
                        milestones_list.append((m_date, f"{m_name} ({term})"))
        milestones_list.sort(key=lambda x: x[0])

        pending_items = deduplicator.list_pending(limit=25)
        reply = render_deadlines_card(today, milestones_list, pending_items)
        buttons = get_standard_navigation_buttons()
        await asyncio.to_thread(bot.send, reply, buttons=buttons)

    elif cmd in ("/exam", "/exams", "/viva"):
        from src.academic_calendar import load_calendar

        cal = load_calendar()
        t05_events = (cal.events or {}).get("T05", []) if cal else []
        exam_milestones = ("mid-term", "lab exam", "sem-end lab exam", "sem-end")
        lines = ["📝 **Trimester 5 (T05) Exam & Assessment Schedule (S-10/S-11)**:\n"]
        found = False
        for ev in t05_events:
            if ev.milestone.lower() in exam_milestones:
                found = True
                date_range = (
                    f"{ev.start_date.strftime('%d %b %Y')} – {ev.end_date.strftime('%d %b %Y')}"
                    if ev.start_date != ev.end_date
                    else ev.start_date.strftime("%d %b %Y")
                )
                lines.append(f"• **{ev.name}**: `{date_range}`")
        if not found:
            lines.append("• No upcoming exam dates loaded; check `academic_calendar_2026_27.toml`.")
        lines.append(
            "\n💡 *Tip: Use `/ask <question>` for viva/exam prep or `/sync` for ERP seating.*"
        )
        await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd == "/ask":
        query_text = text[len(cmd) :].strip()
        if not query_text:
            msg_hint = "ℹ️ Please specify your question: `/ask <your question>`"
            await asyncio.to_thread(bot.send, msg_hint)
        else:
            from src.knowledge.retriever import knowledge_retriever

            initial_res = await asyncio.to_thread(bot.send, "💭 *Thinking...*")
            msg_id = (
                initial_res.get("result", {}).get("message_id")
                if isinstance(initial_res, dict)
                else None
            )

            ask_chunks: list[str] = []
            last_edit_ts = time.time()
            try:
                for chunk_text in knowledge_retriever.answer_stream(query_text):
                    ask_chunks.append(chunk_text)
                    now_ts = time.time()
                    if msg_id and (now_ts - last_edit_ts >= 0.35):
                        current_str = "".join(ask_chunks)
                        await asyncio.to_thread(
                            bot.edit, msg_id, f"💡 **Academic Intel Answer**:\n\n{current_str}"
                        )
                        last_edit_ts = now_ts

                final_answer = "".join(ask_chunks).strip()
                if msg_id:
                    await asyncio.to_thread(
                        bot.edit, msg_id, f"💡 **Academic Intel Answer**:\n\n{final_answer}"
                    )
                else:
                    await asyncio.to_thread(
                        bot.send, f"💡 **Academic Intel Answer**:\n\n{final_answer}"
                    )
            except Exception as e:
                logger.warning("Streaming ask failed, falling back to static", error=str(e))
                answer_text = await asyncio.to_thread(knowledge_retriever.answer, query_text)
                if msg_id:
                    await asyncio.to_thread(
                        bot.edit, msg_id, f"💡 **Academic Intel Answer**:\n\n{answer_text}"
                    )
                else:
                    await asyncio.to_thread(
                        bot.send, f"💡 **Academic Intel Answer**:\n\n{answer_text}"
                    )

    elif cmd == "/undo":
        await handle_undo_command(msg)

    elif cmd in ("/bunk", "/margins"):
        from src.briefing import format_bunk_calculator, simulate_bunk_impact
        from src.utils import clock
        from src.utils.deduplication import deduplicator

        cached_att = deduplicator.meta_get("erp_attendance_cache")
        records = None
        if cached_att:
            try:
                records = json.loads(cached_att)
            except Exception:
                records = None

        if not records:
            from src.erp import klu_erp

            await asyncio.to_thread(
                bot.send, "⏳ Calculating attendance bunk margins from KL ERP..."
            )
            records = await klu_erp.get_attendance()

        parts = text.split()
        if len(parts) >= 2 and records:
            sub = parts[1].strip().lower()
            if sub == "tomorrow":
                from src.timetable import get_effective_slots

                tomorrow = clock.today_ist() + timedelta(days=1)
                slots = get_effective_slots(tomorrow)
                t_str = tomorrow.strftime("%a, %d %b")
                if not slots:
                    await asyncio.to_thread(
                        bot.send,
                        f"🎉 No scheduled classes tomorrow ({t_str}). Enjoy your free day!",
                    )
                else:
                    course_counts: dict[str, int] = {}
                    for s in slots:
                        c_key = getattr(s, "course", "") or getattr(s, "course_code", "")
                        if c_key:
                            course_counts[c_key] = course_counts.get(c_key, 0) + 1

                    sim_results = [f"🔮 **Tomorrow Bunk Impact Simulation ({t_str})**:\n"]
                    for c_key, count in course_counts.items():
                        sim_text = simulate_bunk_impact(records, c_key, skip_count=count)
                        sim_results.append(sim_text)
                        sim_results.append("")
                    await asyncio.to_thread(bot.send, "\n".join(sim_results).strip())
            else:
                course_query = parts[1]
                skip_count = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 1
                sim_reply = simulate_bunk_impact(records, course_query, skip_count=skip_count)
                await asyncio.to_thread(bot.send, sim_reply)
        elif records:
            att_rows = [
                {
                    "course": r.get("course_name") or r.get("course_code"),
                    "code": r.get("course_code", ""),
                    "attended": r.get("attended"),
                    "held": r.get("conducted"),
                }
                for r in records
            ]
            reply = format_bunk_calculator(att_rows)
            await asyncio.to_thread(bot.send, reply)
            from src.erp import klu_erp

            _track_background_task(asyncio.create_task(klu_erp.get_attendance()))
        else:
            await asyncio.to_thread(bot.send, "⚠️ Could not retrieve attendance from KL ERP.")

    elif cmd in ("/briefing", "/digest"):
        from src.briefing import build_briefing, fetch_briefing_inputs
        from src.utils import clock

        await asyncio.to_thread(bot.send, "⏳ Compiling today's academic briefing...")
        inputs = await fetch_briefing_inputs()
        text_briefing = build_briefing(clock.now_ist(), *inputs)
        await asyncio.to_thread(bot.send, text_briefing)

    elif cmd == "/errors":
        from src.utils import clock

        failures = deduplicator.list_recent_failures(limit=10)
        if not failures:
            await asyncio.to_thread(
                bot.send, "✅ **Failure Ledger**: Zero recent failures recorded."
            )
        else:
            lines = [f"⚠️ **Recent Failure Ledger** ({len(failures)} latest scrubbed events):\n"]
            for item in failures:
                ts_str = datetime.fromtimestamp(item["ts"], tz=clock.IST).strftime("%d %b %H:%M")
                lines.append(
                    f"• `{ts_str}` **{item['component']}** (`{item['error_type']}`)\n"
                    f"  └ {item['message'][:160]}"
                )
            await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd in ("/quarantine", "/quarantined"):
        from src.governance.audit import audit_logger
        from src.governance.policy_engine import PolicyVerdict
        from src.utils import clock

        records = audit_logger.get_audit_trail(limit=5, verdict=PolicyVerdict.QUARANTINED.value)
        if not records:
            await asyncio.to_thread(
                bot.send, "🛡️ **Quarantine Console**: Zero quarantined messages. All clear!"
            )
        else:
            lines = [f"🛡️ **Quarantine Console** ({len(records)} recent isolated events):\n"]
            for r in records:
                ev_short = r["event_id"][:8]
                ts_str = datetime.fromtimestamp(r["timestamp"], tz=clock.IST).strftime(
                    "%d %b %H:%M"
                )
                lines.append(
                    f"• **ID `{ev_short}`** ({ts_str})\n"
                    f"  - Sender: `{r['sender_id']}` in Chat `{r['channel_id']}`\n"
                    f"  - Reason: {r['details']}\n"
                    f"  - Inspect: `/quarantine_inspect {r['event_id']}`"
                )
            await asyncio.to_thread(bot.send, "\n".join(lines))

    elif cmd.startswith("/quarantine_inspect"):
        from src.governance.audit import audit_logger

        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await asyncio.to_thread(bot.send, "ℹ️ Usage: `/quarantine_inspect <event_id>`")
        else:
            target_id = parts[1].strip()
            rec = None
            if len(target_id) < 64:
                all_rec = audit_logger.get_audit_trail(limit=50)
                for r in all_rec:
                    if r["event_id"].startswith(target_id):
                        rec = r
                        break
            else:
                rec = audit_logger.get_record(target_id)

            from src.utils import clock

            if not rec:
                await asyncio.to_thread(bot.send, f"⚠️ Quarantine record `{target_id}` not found.")
            else:
                ts_val = datetime.fromtimestamp(rec["timestamp"], tz=clock.IST).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                info = (
                    f"🔍 **Quarantine Record Inspection**\n\n"
                    f"• **Event ID**: `{rec['event_id']}`\n"
                    f"• **Timestamp**: `{ts_val}`\n"
                    f"• **Trust Tier**: `{rec['source_trust_tier']}`\n"
                    f"• **Verdict**: `{rec['policy_verdict']}`\n"
                    f"• **Risk Tier**: `{rec['risk_tier']}`\n"
                    f"• **Channel**: `{rec['channel_id']}` | **Sender**: `{rec['sender_id']}`\n"
                    f"• **Details**: {rec['details']}\n"
                    f"• **Raw Fingerprint**: `{rec['raw_fingerprint']}`"
                )
                await asyncio.to_thread(bot.send, info)

    elif cmd in ("/index_summary", "/summary"):
        from src.utils import clock

        summary_lines = ["📑 **Executive Knowledge & Index Summary**\n"]

        # 1. Critical Deadlines & Exam Dates
        summary_lines.append("📌 **Critical Deadlines & Exam Dates**:")
        with contextlib.suppress(Exception):
            cal_docs = deduplicator.search_knowledge_docs("exam milestone end sem", limit=3)
            for cd in cal_docs:
                first_line = cd["text"].splitlines()[0]
                summary_lines.append(f"• {first_line} `{cd['source']}`")

        pending = deduplicator.list_pending(limit=5)
        for p in pending:
            ev = p.get("event", {})
            if ev.get("target_date"):
                summary_lines.append(
                    f"• **{ev.get('course_name', 'Task')}**: {ev.get('summary', 'Deadline')} "
                    f"due on **{ev.get('target_date')}** `[Pending]`"
                )

        # 2. Room & Timetable Overrides
        summary_lines.append("\n🏢 **Room & Timetable Overrides**:")
        today_str = clock.today_ist().strftime("%Y-%m-%d")
        overrides = deduplicator.get_overrides(today_str)
        if overrides:
            for ov in overrides:
                c_name = ov.get("course_name", "Course")
                period = ov.get("period", "?")
                room = ov.get("room", "TBD")
                st = ov.get("status", "OVERRIDE")
                summary_lines.append(
                    f"• **{c_name}** (Period {period}): Room **{room}** ({st}) `[Override]`"
                )
        else:
            summary_lines.append("• No room overrides active for today `[Official Timetable]`")

        # 3. In-Sem Assessments & Faculty Notices
        summary_lines.append("\n📚 **In-Sem Assessments & Faculty Notices**:")
        recent_notices = deduplicator.list_recent_chat_notices(limit=4)
        if recent_notices:
            for n in recent_notices:
                snippet = n["text"].replace("\n", " ")[:90]
                summary_lines.append(f"• {snippet}... `{n['source']}`")
        else:
            summary_lines.append("• Zero new faculty notices recorded `[Chats]`")

        await asyncio.to_thread(bot.send, "\n".join(summary_lines))

    else:
        if not text.startswith("/"):
            from src.knowledge.retriever import knowledge_retriever

            initial_res = await asyncio.to_thread(bot.send, "💭 *Thinking...*")
            msg_id = (
                initial_res.get("result", {}).get("message_id")
                if isinstance(initial_res, dict)
                else None
            )

            try:
                answer_text = await asyncio.to_thread(knowledge_retriever.answer, text)
                if msg_id:
                    await asyncio.to_thread(bot.edit, msg_id, answer_text)
                else:
                    await asyncio.to_thread(bot.send, answer_text)
            except Exception as e:
                logger.warning("Conversational chatbot answer failed", error=str(e))
                err_msg = "⚠️ Could not retrieve answer at this time."
                if msg_id:
                    await asyncio.to_thread(bot.edit, msg_id, err_msg)
                else:
                    await asyncio.to_thread(bot.send, err_msg)
        else:
            await asyncio.to_thread(
                bot.send,
                f'🤖 Received: "{text}"\nUse `/help` for commands or `/today` for your schedule.',
            )


async def catch_up_chats(client: TelegramClient, days: int = 7, full_rescan: bool = False) -> int:
    from src.governance.guards import input_guard
    from src.utils import clock

    total_scanned = 0
    cutoff = clock.now_ist() - timedelta(days=days)

    for chat_id in settings.allowed_chat_ids:
        try:
            last_id = deduplicator.get_chat_state(chat_id)
            if last_id is None and not full_rescan:
                messages = await client.get_messages(chat_id, limit=1)
                if messages:
                    deduplicator.update_chat_state(chat_id, messages[0].id)
                continue

            if last_id is None or full_rescan:
                messages = await client.get_messages(chat_id, limit=200)
                msgs_to_process = list(reversed(messages))
            else:
                messages = await client.get_messages(
                    chat_id, min_id=last_id, reverse=True, limit=200
                )
                msgs_to_process = list(messages)

            if len(messages) == 200:
                logger.warning("Catch-up truncated at 200 messages", chat_id=chat_id)

            for msg in msgs_to_process:
                is_out = getattr(msg, "out", False)
                raw_txt = getattr(msg, "text", None)
                txt = raw_txt if isinstance(raw_txt, str) else ""
                if txt.strip() and not is_out:
                    m_date = getattr(msg, "date", None)
                    d_str = (
                        clock.to_ist(m_date).strftime("%Y-%m-%d %H:%M")
                        if m_date and hasattr(m_date, "strftime")
                        else ""
                    )
                    m_ts = (
                        m_date.timestamp()
                        if m_date and hasattr(m_date, "timestamp")
                        else time.time()
                    )
                    sender_id = getattr(msg, "sender_id", 0) or 0
                    is_owner = bool(
                        settings.owner_chat_id and str(sender_id) == str(settings.owner_chat_id)
                    )
                    wrapped = input_guard.sanitize_and_wrap(
                        channel_id=chat_id,
                        sender_id=sender_id,
                        text=txt,
                        timestamp=m_ts,
                        is_owner=is_owner,
                    )
                    if not wrapped.quarantined:
                        deduplicator.store_chat_message(
                            chat_id=chat_id,
                            chat_name=str(chat_id),
                            message_id=getattr(msg, "id", 0),
                            sender_name="",
                            text=wrapped.content.strip(),
                            date=d_str,
                            ts=m_ts,
                        )
                if getattr(msg, "date", None) and msg.date >= cutoff and not is_out:
                    await process_message(client, chat_id, msg)
                    total_scanned += 1
                if hasattr(msg, "id"):
                    deduplicator.update_chat_state(chat_id, msg.id)

        except Exception as e:
            logger.warning("Failed to catch up chat", chat_id=chat_id, error=str(e))

    return total_scanned


def register_handlers(client: TelegramClient) -> None:
    global _active_client
    _active_client = client

    @client.on(events.NewMessage(pattern=r"^(?:/task|todo:)\s+(.+)", chats="me", outgoing=True))
    async def handle_task_command(event: events.NewMessage.Event) -> None:
        task_text = event.pattern_match.group(1)
        if not task_text:
            await event.respond("⚠️ Usage: `/task <description of task>`")
            return

        try:
            created = await asyncio.to_thread(tasks_sync.create_task, title=task_text)
            task_id = created.get("id", "N/A")
            await event.respond(f"✅ **Task Created:** {task_text}\nTask ID: `{task_id}`")
        except Exception as e:
            await event.respond(f"❌ Failed to create task: {e}")

    @client.on(events.NewMessage(chats=settings.allowed_chat_ids))
    @client.on(events.MessageEdited(chats=settings.allowed_chat_ids))
    async def handle_incoming_message(event: events.NewMessage.Event) -> None:
        if event.out or not event.message:
            return
        if event.message.text and event.message.text.startswith("/"):
            return

        await process_message(client, event.chat_id, event.message)
        deduplicator.update_chat_state(event.chat_id, event.message.id)
