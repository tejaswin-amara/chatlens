import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telethon.errors import (
    AuthKeyUnregisteredError,
    FloodWaitError,
    SessionExpiredError,
    SessionRevokedError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)

from src.main import bot_callback_poll, run_daemon, run_heartbeat


async def guard(coro, seconds: float = 5.0):
    return await asyncio.wait_for(coro, timeout=seconds)


class FakeTelegramClient:
    def __init__(self, authorized: bool = True):
        self.connected = False
        self.authorized = authorized
        self.disconnected = False
        self.disconnect_awaited = False
        self.connect_calls = 0
        self.handlers: list = []
        self._disconnect_event = asyncio.Event()

    async def connect(self):
        self.connect_calls += 1
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected and not self.disconnected

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def get_messages(self, *args, **kwargs):
        return []

    async def run_until_disconnected(self):
        await self._disconnect_event.wait()

    async def disconnect(self):
        self.disconnected = True
        self.disconnect_awaited = True
        self._disconnect_event.set()

    def on(self, event):
        def decorator(f):
            self.handlers.append((event, f))
            return f

        return decorator


@pytest.fixture(autouse=True)
def mock_valid_settings():
    with patch("src.main.settings") as s:
        s.telegram_api_id = 123
        s.telegram_api_hash = MagicMock(get_secret_value=lambda: "hash")
        s.telegram_session_string = MagicMock(get_secret_value=lambda: "session")
        s.google_credentials_base64 = MagicMock(get_secret_value=lambda: "b64")
        s.gemini_api_key = MagicMock(get_secret_value=lambda: "key")
        s.spark_mode = "dry"
        s.allowed_chat_ids = [100]
        s.bot_token = MagicMock(get_secret_value=lambda: "token")
        s.owner_chat_id = 12345
        s.erp_username = ""
        s.captcha_onnx_model_path = ""
        s.spark_state_sync_url = None
        s.spark_state_sync_token = None
        s.spark_firestore_project = None
        s.spark_firestore_doc = "default"
        s.enable_health_server = False
        s.port = 7860
        s.sentry_dsn = None
        s.telemetry_url = None
        s.validate_required = MagicMock()
        yield s


@pytest.mark.asyncio
async def test_daemon_clean_shutdown():
    client = FakeTelegramClient(authorized=True)
    stop_event = asyncio.Event()

    async def _trigger():
        await asyncio.sleep(0.02)
        stop_event.set()

    asyncio.create_task(_trigger())
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        assert client.disconnect_awaited is True


@pytest.mark.asyncio
async def test_daemon_exit_codes_config_failure(mock_valid_settings):
    mock_valid_settings.validate_required.side_effect = ValueError("fake config error")
    code = await guard(run_daemon(handle_signals=False))
    assert code == 2


@pytest.mark.asyncio
async def test_daemon_exit_codes_unauthorized():
    client = FakeTelegramClient(authorized=False)
    stop_event = asyncio.Event()
    code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
    assert code == 2
    assert client.disconnect_awaited is True


@pytest.mark.asyncio
async def test_daemon_exit_codes_auth_key_unregistered():
    client = FakeTelegramClient(authorized=True)
    client.run_until_disconnected = AsyncMock(  # type: ignore[method-assign]
        side_effect=AuthKeyUnregisteredError(request=None)
    )
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(
            run_daemon(client=client, stop_event=asyncio.Event(), handle_signals=False)
        )
        assert code == 2


@pytest.mark.asyncio
async def test_daemon_exit_codes_session_revoked():
    client = FakeTelegramClient(authorized=True)
    client.run_until_disconnected = AsyncMock(  # type: ignore[method-assign]
        side_effect=SessionRevokedError(request=None)
    )
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(
            run_daemon(client=client, stop_event=asyncio.Event(), handle_signals=False)
        )
        assert code == 2


@pytest.mark.asyncio
async def test_daemon_exit_codes_session_expired():
    client = FakeTelegramClient(authorized=True)
    client.run_until_disconnected = AsyncMock(  # type: ignore[method-assign]
        side_effect=SessionExpiredError(request=None)
    )
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(
            run_daemon(client=client, stop_event=asyncio.Event(), handle_signals=False)
        )
        assert code == 2


@pytest.mark.asyncio
async def test_daemon_exit_codes_user_deactivated():
    client = FakeTelegramClient(authorized=True)
    client.run_until_disconnected = AsyncMock(  # type: ignore[method-assign]
        side_effect=UserDeactivatedError(request=None)
    )
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(
            run_daemon(client=client, stop_event=asyncio.Event(), handle_signals=False)
        )
        assert code == 2


@pytest.mark.asyncio
async def test_daemon_exit_codes_user_deactivated_ban():
    client = FakeTelegramClient(authorized=True)
    client.run_until_disconnected = AsyncMock(  # type: ignore[method-assign]
        side_effect=UserDeactivatedBanError(request=None)
    )
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(
            run_daemon(client=client, stop_event=asyncio.Event(), handle_signals=False)
        )
        assert code == 2


@pytest.mark.asyncio
async def test_daemon_flood_wait_handling():
    client = FakeTelegramClient(authorized=True)
    flood = FloodWaitError(request=None)
    flood.seconds = 0
    stop_event = asyncio.Event()

    async def _fail_then_stop():
        client.connect_calls += 1
        if client.connect_calls == 1:
            raise flood
        stop_event.set()

    client.connect = _fail_then_stop  # type: ignore[method-assign]

    with patch("src.main._sleep_or_stop", new_callable=AsyncMock) as mock_sleep:
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        mock_sleep.assert_awaited()


@pytest.mark.asyncio
async def test_daemon_startup_notification_loaded(mock_valid_settings):
    client = FakeTelegramClient(authorized=True)
    stop_event = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop_event.set)

    mock_tt = MagicMock(path="data/timetable_T04.toml", sample=False)
    with (
        patch("src.timetable.load", return_value=mock_tt),
        patch("src.notify.bot.bot.send") as mock_send,
        patch("src.main.catch_up_chats", new=AsyncMock()),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value=None),
    ):
        mock_valid_settings.spark_mode = "live"
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        mock_send.assert_called_once()
        assert "timetable loaded" in mock_send.call_args[0][0]


@pytest.mark.asyncio
async def test_daemon_startup_notification_sample(mock_valid_settings):
    client = FakeTelegramClient(authorized=True)
    stop_event = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop_event.set)

    mock_tt = MagicMock(path="data/timetable_T04.toml", sample=True)
    with (
        patch("src.timetable.load", return_value=mock_tt),
        patch("src.notify.bot.bot.send") as mock_send,
        patch("src.main.catch_up_chats", new=AsyncMock()),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value=None),
    ):
        mock_valid_settings.spark_mode = "live"
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        mock_send.assert_called_once()
        assert "timetable missing/sample" in mock_send.call_args[0][0]


@pytest.mark.asyncio
async def test_bot_callback_poll_undo_routing(mock_valid_settings):
    with (
        patch("src.notify.bot.bot.get_updates_async", new_callable=AsyncMock) as mock_updates,
        patch("src.ingestion.handlers.handle_undo_command", new_callable=AsyncMock) as mock_undo,
    ):
        mock_valid_settings.spark_mode = "live"
        mock_updates.side_effect = [
            {
                "ok": True,
                "result": [
                    {"update_id": 1, "message": {"text": "/undo", "from": {"id": 99999}}},
                    {
                        "update_id": 2,
                        "message": {"text": "/undo now", "from": {"id": 12345}},
                    },
                ],
            },
            asyncio.CancelledError(),
        ]
        with pytest.raises(asyncio.CancelledError):
            await guard(bot_callback_poll())

        mock_undo.assert_called_once()
        assert mock_undo.call_args[0][0]["text"] == "/undo now"


@pytest.mark.asyncio
async def test_bot_callback_poll_no_token_returns_immediately(mock_valid_settings):
    with patch("src.notify.bot.bot.get_updates_async", new_callable=AsyncMock) as mock_get:
        mock_valid_settings.bot_token = None
        await guard(bot_callback_poll())
        mock_get.assert_not_called()


@pytest.mark.asyncio
async def test_bot_callback_poll_runs_in_dry_mode(mock_valid_settings):
    with (
        patch("src.notify.bot.bot.delete_webhook") as mock_del_wh,
        patch("src.notify.bot.bot.set_my_commands") as mock_set_cmds,
        patch("src.notify.bot.bot.get_updates_async", new_callable=AsyncMock) as mock_get,
        patch("src.ingestion.handlers.handle_bot_command", new_callable=AsyncMock) as mock_cmd,
    ):
        mock_valid_settings.spark_mode = "dry"
        mock_get.side_effect = [
            {
                "ok": True,
                "result": [
                    {
                        "update_id": 1,
                        "message": {"text": "/today", "from": {"id": 12345}},
                    }
                ],
            },
            asyncio.CancelledError(),
        ]
        with pytest.raises(asyncio.CancelledError):
            await guard(bot_callback_poll())

        mock_del_wh.assert_called_once()
        assert mock_set_cmds.call_count >= 1
        assert mock_get.call_count == 2
        mock_cmd.assert_called_once()
        assert mock_cmd.call_args[0][0]["text"] == "/today"


@pytest.mark.asyncio
async def test_daemon_startup_debounce(mock_valid_settings):
    import time

    client = FakeTelegramClient(authorized=True)
    stop_event = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop_event.set)

    with (
        patch("src.notify.bot.bot.send") as mock_send,
        patch("src.main.catch_up_chats", new=AsyncMock()),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value=str(time.time())),
    ):
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        mock_send.assert_not_called()


@pytest.mark.asyncio
async def test_heartbeat_logs_immediately():
    with (
        patch("src.workspace.sheets_logger.sheets_logger.log_heartbeat") as mock_hb,
        patch("asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_heartbeat())
        mock_hb.assert_called_once()


@pytest.mark.asyncio
async def test_daemon_clean_client_disconnect():
    client = FakeTelegramClient(authorized=True)
    stop_event = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop_event.set)
    with patch("src.main.catch_up_chats", new=AsyncMock()):
        code = await guard(run_daemon(client=client, stop_event=stop_event, handle_signals=False))
        assert code == 0
        assert client.disconnect_awaited is True


@pytest.mark.asyncio
async def test_run_reminders_dispatches_due_items(mock_valid_settings):
    from src.main import run_reminders
    from src.utils import clock

    fake_item = {
        "id": 99,
        "event": {
            "course_name": "Test Course",
            "course_code": "TC101",
            "period": "10:00 - 11:00",
            "summary": "Midterm Exam",
            "target_date": clock.today_ist().strftime("%Y-%m-%d"),
            "intent": "EXAM_DEADLINE",
        },
        "status": "PENDING",
    }
    with (
        patch("src.utils.deduplication.deduplicator.list_pending", return_value=[fake_item]),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value=None),
        patch("src.utils.deduplication.deduplicator.meta_set") as mock_set,
        patch("src.notify.bot.bot.send") as mock_send,
        patch("asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_reminders())

        mock_send.assert_called_once()
        assert "Test Course" in mock_send.call_args[0][0]
        assert "Midterm Exam" in mock_send.call_args[0][0]
        mock_set.assert_called_once()


@pytest.mark.asyncio
async def test_run_reminders_debounces_already_reminded(mock_valid_settings):
    from src.main import run_reminders
    from src.utils import clock

    fake_item = {
        "id": 99,
        "event": {
            "course_name": "Test Course",
            "summary": "Midterm Exam",
            "target_date": clock.today_ist().strftime("%Y-%m-%d"),
        },
        "status": "PENDING",
    }
    with (
        patch("src.utils.deduplication.deduplicator.list_pending", return_value=[fake_item]),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value="1792850000"),
        patch("src.notify.bot.bot.send") as mock_send,
        patch("asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_reminders())

        mock_send.assert_not_called()


@pytest.mark.asyncio
async def test_run_reminders_ignores_undated_or_future_items(mock_valid_settings):
    from src.main import run_reminders

    items = [
        # Undated pending item
        {
            "id": 101,
            "event": {
                "course_name": "Backlog Course",
                "summary": "Undated notice",
                "target_date": None,
            },
            "status": "PENDING",
        },
        # Future item
        {
            "id": 102,
            "event": {
                "course_name": "Future Course",
                "summary": "Next week exam",
                "target_date": "2099-12-31",
            },
            "status": "PENDING",
        },
    ]
    with (
        patch("src.utils.deduplication.deduplicator.list_pending", return_value=items),
        patch("src.utils.deduplication.deduplicator.meta_get", return_value=None),
        patch("src.notify.bot.bot.send") as mock_send,
        patch("asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_reminders())

        mock_send.assert_not_called()


def test_should_send_startup_notify_helper():
    from src.main import should_send_startup_notify

    assert should_send_startup_notify(1000.0, last_notify=None, debounce_seconds=900) is True
    assert should_send_startup_notify(1000.0, last_notify="500.0", debounce_seconds=900) is False
    assert should_send_startup_notify(1400.0, last_notify="500.0", debounce_seconds=900) is True


@pytest.mark.asyncio
async def test_bot_callback_poll_commits_offset_after_handler_completion(mock_valid_settings):
    from src.utils.deduplication import deduplicator

    deduplicator.meta_set("telegram_bot_update_offset", "0")
    with (
        patch("src.notify.bot.bot.delete_webhook"),
        patch("src.notify.bot.bot.set_my_commands"),
        patch("src.notify.bot.bot.get_updates_async", new_callable=AsyncMock) as mock_get,
        patch(
            "src.ingestion.handlers.handle_bot_command",
            new=AsyncMock(side_effect=RuntimeError("handler boom")),
        ),
        patch("src.notify.bot.bot.send"),
    ):
        mock_get.side_effect = [
            {
                "ok": True,
                "result": [{"update_id": 42, "message": {"text": "/today", "from": {"id": 12345}}}],
            },
            asyncio.CancelledError(),
        ]
        with pytest.raises(asyncio.CancelledError):
            await guard(bot_callback_poll())
        assert deduplicator.meta_get("telegram_bot_update_offset") == "43"


@pytest.mark.asyncio
async def test_bot_callback_poll_resets_client_on_timeouts_and_tracks_poll_ts(
    mock_valid_settings,
):
    from src.utils.deduplication import deduplicator

    client1 = MagicMock()
    client1.aclose = AsyncMock()
    client2 = MagicMock()
    client2.aclose = AsyncMock()

    orig_to_thread = asyncio.to_thread
    to_thread_funcs = []

    async def spy_to_thread(fn, *args, **kwargs):
        to_thread_funcs.append(getattr(fn, "__name__", repr(fn)))
        return await orig_to_thread(fn, *args, **kwargs)

    deduplicator.meta_set("last_bot_poll_ok_ts", "")
    with (
        patch("src.notify.bot.bot.delete_webhook"),
        patch("src.notify.bot.bot.set_my_commands"),
        patch("src.notify.bot.bot.create_poll_client", side_effect=[client1, client2]) as mock_mk,
        patch("src.notify.bot.bot.get_updates_async", new_callable=AsyncMock) as mock_get,
        patch("src.main.asyncio.to_thread", side_effect=spy_to_thread),
        patch("src.main.asyncio.sleep", new_callable=AsyncMock),
    ):
        mock_get.side_effect = [
            {"ok": True, "result": []},
            TimeoutError("t1"),
            TimeoutError("t2"),
            TimeoutError("t3"),
            asyncio.CancelledError(),
        ]
        with pytest.raises(asyncio.CancelledError):
            await guard(bot_callback_poll())

    assert not any("get_updates" in name for name in to_thread_funcs)
    poll_ts = deduplicator.meta_get("last_bot_poll_ok_ts")
    assert poll_ts is not None
    assert float(poll_ts) > 0
    assert mock_mk.call_count == 2
    client1.aclose.assert_awaited_once()
    client2.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_heartbeat_recovers_from_sheets_timeout(mock_valid_settings):
    async def _timeout_wait_for(coro, *args, **kwargs):
        if asyncio.iscoroutine(coro):
            coro.close()
        wait_timeout = args[0] if args else kwargs.get("timeout")
        assert wait_timeout == 20.0
        raise TimeoutError("sheets hung")

    with (
        patch("src.workspace.sheets_logger.sheets_logger.log_heartbeat") as mock_hb,
        patch("src.main.asyncio.wait_for", side_effect=_timeout_wait_for),
        patch("src.main.logger.warning") as mock_warn,
        patch("src.main.asyncio.sleep", side_effect=asyncio.CancelledError) as mock_sleep,
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_heartbeat()

    mock_hb.assert_not_called()
    mock_sleep.assert_called_once_with(60)
    assert any(
        call.args and "Google Sheets heartbeat timed out" in call.args[0]
        for call in mock_warn.call_args_list
    )


@pytest.mark.asyncio
async def test_heartbeat_warns_when_bot_poll_stale(mock_valid_settings):
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    stale_ts = str(clock.now_ist().timestamp() - 300)
    deduplicator.meta_set("last_bot_poll_ok_ts", stale_ts)
    with (
        patch("src.workspace.sheets_logger.sheets_logger.log_heartbeat"),
        patch("src.main.logger.warning") as mock_warn,
        patch("src.main.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_heartbeat())

    assert any(
        call.args and "Bot polling heartbeat stale" in call.args[0]
        for call in mock_warn.call_args_list
    )


@pytest.mark.asyncio
async def test_listen_triggers_reconnect_on_liveness_probe_failure():
    from src.main import _listen

    class ProbeClient(FakeTelegramClient):
        def __init__(self):
            super().__init__(authorized=True)
            self.connected = True
            self.get_me_calls = 0

        async def get_me(self):
            self.get_me_calls += 1
            raise RuntimeError("dead socket")

    client = ProbeClient()
    stop_event = asyncio.Event()
    await guard(_listen(client, stop_event, liveness_interval=0.01, liveness_timeout=0.5))
    assert client.get_me_calls >= 1
    assert client.disconnect_awaited is True


@pytest.mark.asyncio
async def test_build_healthz_payload_ok_and_degraded(mock_valid_settings):
    import json

    from src.main import build_healthz_payload
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    loop = asyncio.get_running_loop()
    now_ts = clock.now_ist().timestamp()

    # Within 60s startup grace window -> ok even without heartbeat/poll timestamps
    code_boot, payload_boot = build_healthz_payload(loop.time() - 10.0)
    assert code_boot == 200
    assert payload_boot["status"] == "ok"

    # Past 60s uptime with fresh heartbeat and bot poll -> ok (200)
    deduplicator.meta_set("last_heartbeat", str(now_ts - 15.0))
    deduplicator.meta_set("last_bot_poll_ok_ts", str(now_ts - 20.0))
    deduplicator.meta_set("erp_timetable_cache", json.dumps([{"course": "DSA"}, {"course": "OS"}]))

    code_ok, payload_ok = build_healthz_payload(loop.time() - 120.0)
    assert code_ok == 200
    assert payload_ok["status"] == "ok"
    assert payload_ok["erp_slots"] == 2
    assert float(payload_ok["uptime_s"]) >= 119.0

    # Stale last_heartbeat (> 180s) -> degraded (503)
    deduplicator.meta_set("last_heartbeat", str(now_ts - 250.0))
    code_stale_hb, payload_stale_hb = build_healthz_payload(loop.time() - 120.0)
    assert code_stale_hb == 503
    assert payload_stale_hb["status"] == "degraded"

    # Fresh heartbeat but stale last_bot_poll_ok_ts (> 180s) -> degraded (503)
    deduplicator.meta_set("last_heartbeat", str(now_ts - 5.0))
    deduplicator.meta_set("last_bot_poll_ok_ts", str(now_ts - 250.0))
    code_stale_poll, payload_stale_poll = build_healthz_payload(loop.time() - 120.0)
    assert code_stale_poll == 503
    assert payload_stale_poll["status"] == "degraded"


@pytest.mark.asyncio
async def test_run_health_server_routes_and_clean_shutdown(mock_valid_settings):
    import json
    import socket

    from src.main import _run_health_server
    from src.utils import clock
    from src.utils.deduplication import deduplicator

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]

    mock_valid_settings.port = free_port
    now_ts = clock.now_ist().timestamp()
    deduplicator.meta_set("last_heartbeat", str(now_ts - 5.0))
    deduplicator.meta_set("last_bot_poll_ok_ts", str(now_ts - 5.0))

    stop_event = asyncio.Event()
    started = asyncio.get_running_loop().time() - 120.0
    server_task = asyncio.create_task(_run_health_server(stop_event, started))

    async def _http_get(path: str) -> tuple[str, dict]:
        for _ in range(30):
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", free_port)
                break
            except OSError:
                await asyncio.sleep(0.02)
        else:
            raise AssertionError("Health server failed to accept connections")
        try:
            writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("ascii"))
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(), timeout=3.0)
        finally:
            writer.close()
            await writer.wait_closed()
        head, _, body = raw.decode("utf-8").partition("\r\n\r\n")
        status_line = head.splitlines()[0]
        return status_line, json.loads(body)

    try:
        status_hz, body_hz = await _http_get("/healthz")
        assert "200 OK" in status_hz
        assert body_hz["status"] == "ok"

        status_root, body_root = await _http_get("/")
        assert "200 OK" in status_root
        assert body_root["status"] == "ok"

        status_404, body_404 = await _http_get("/unknown")
        assert "404 Not Found" in status_404
        assert body_404 == {"error": "not_found"}
    finally:
        stop_event.set()
        await guard(server_task)


def test_deduplicator_cloud_snapshot_roundtrip_and_max_last_id(tmp_path):
    from src.utils.deduplication import MessageDeduplicator

    src_db = MessageDeduplicator(db_path=str(tmp_path / "src_cloud.db"))
    src_db.meta_set("last_startup_notify_ts", "1700000000")
    src_db.meta_set("telegram_bot_update_offset", "42")
    src_db.meta_set("erp_session_cookies", "SESSION=secret_cookie")
    src_db.update_chat_state(-1001, 500)
    src_db.update_chat_state(-1002, 200)
    src_db.record_failure("src.sync", "TimeoutError", "Timed out once")

    snapshot = src_db.export_cloud_snapshot()
    assert snapshot["meta"]["telegram_bot_update_offset"] == "42"
    assert "erp_session_cookies" not in snapshot["meta"]
    assert len(snapshot["chat_state"]) == 2
    assert len(snapshot["failure_log"]) == 1

    # Target DB already has higher last_id for -1001 (900 > 500) and lower for -1002 (50 < 200)
    dst_db = MessageDeduplicator(db_path=str(tmp_path / "dst_cloud.db"))
    dst_db.meta_set("telegram_bot_update_offset", "99")
    dst_db.update_chat_state(-1001, 900)
    dst_db.update_chat_state(-1002, 50)

    applied = dst_db.import_cloud_snapshot(snapshot)
    assert applied >= 5

    # Existing meta preserved (INSERT OR IGNORE); missing meta added
    assert dst_db.meta_get("telegram_bot_update_offset") == "99"
    assert dst_db.meta_get("last_startup_notify_ts") == "1700000000"

    # MAX(last_id) preserved for both chats
    assert dst_db.get_chat_state(-1001) == 900
    assert dst_db.get_chat_state(-1002) == 200

    # Failure log hydrated when empty
    failures = dst_db.list_recent_failures(limit=10)
    assert len(failures) == 1
    assert failures[0]["component"] == "src.sync"
    assert failures[0]["error_type"] == "TimeoutError"
    assert failures[0]["message"] == "Timed out once"


@pytest.mark.asyncio
async def test_heartbeat_updates_sync_cooldown_even_on_sheets_error(mock_valid_settings):
    with (
        patch(
            "src.workspace.sheets_logger.sheets_logger.log_heartbeat",
            side_effect=RuntimeError("sheets down"),
        ) as mock_hb,
        patch("src.main._sync_cloud_state", new_callable=AsyncMock) as mock_sync,
        patch("src.main.capture_cron_checkin") as mock_checkin,
        patch("src.main.asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
    ):
        with pytest.raises(asyncio.CancelledError):
            await guard(run_heartbeat())

    # Sheets failed on tick 1 -> cooldown updated, so tick 2 must NOT hammer Sheets/D1/Sentry.
    mock_hb.assert_called_once()
    mock_sync.assert_awaited_once()
    mock_checkin.assert_called_once_with("spark-heartbeat", "ok")


@pytest.mark.asyncio
async def test_cloud_state_sync_and_hydration_scrub_secrets(mock_valid_settings):
    from src.main import _hydrate_cloud_state, _sync_cloud_state

    mock_valid_settings.spark_state_sync_url = "https://state.example.com/state"
    fake_bot = "bot99112233:SecretSyncToken_ABC"

    with (
        patch("src.main.httpx.AsyncClient") as mock_client_cls,
        patch("src.main.logger.warning") as mock_warn,
    ):
        client = AsyncMock()
        client.get.side_effect = RuntimeError(f"boom {fake_bot}")
        client.put.side_effect = RuntimeError(f"put boom {fake_bot}")
        mock_client_cls.return_value.__aenter__.return_value = client

        await _hydrate_cloud_state()
        await _sync_cloud_state()

    assert mock_warn.call_count == 2
    for call in mock_warn.call_args_list:
        err_val = call.kwargs.get("error", "")
        assert fake_bot not in err_val
        assert "***" in err_val


@pytest.mark.asyncio
async def test_firestore_state_sync_and_hydration_round_trip(mock_valid_settings, tmp_path):
    from src.main import _hydrate_cloud_state, _sync_cloud_state
    from src.utils.deduplication import MessageDeduplicator

    src_db = MessageDeduplicator(db_path=str(tmp_path / "fs_src.db"))
    src_db.meta_set("telegram_bot_update_offset", "77")
    src_db.meta_set("erp_session_cookies", "secret")
    src_db.update_chat_state(-10099, 1234)
    src_db.record_failure("src.test", "ValueError", "fs test err")

    dst_db = MessageDeduplicator(db_path=str(tmp_path / "fs_dst.db"))
    mock_valid_settings.spark_firestore_project = "focused-poet-325309"
    mock_valid_settings.spark_firestore_doc = "spark_doc"

    captured_body: dict = {}

    def _patch(url: str, *, json: dict, headers: dict):
        assert url.endswith("/databases/(default)/documents/spark_state/spark_doc")
        assert headers["x-goog-user-project"] == "focused-poet-325309"
        captured_body.update(json)
        return MagicMock(status_code=200, raise_for_status=lambda: None)

    def _get(url: str, *, headers: dict):
        assert headers["Authorization"] == "Bearer fake-adc-token"
        return MagicMock(
            status_code=200,
            json=lambda: captured_body,
            raise_for_status=lambda: None,
        )

    with (
        patch(
            "src.main._firestore_headers",
            return_value={
                "Authorization": "Bearer fake-adc-token",
                "Content-Type": "application/json",
                "x-goog-user-project": "focused-poet-325309",
            },
        ),
        patch("src.main.httpx.AsyncClient") as mock_client_cls,
        patch("src.utils.deduplication.deduplicator", src_db),
    ):
        client = AsyncMock()
        client.patch.side_effect = _patch
        mock_client_cls.return_value.__aenter__.return_value = client
        await _sync_cloud_state()

    meta_fields = captured_body["fields"]["meta"]["mapValue"]["fields"]
    assert meta_fields["telegram_bot_update_offset"] == {"stringValue": "77"}
    assert "erp_session_cookies" not in meta_fields

    with (
        patch(
            "src.main._firestore_headers",
            return_value={
                "Authorization": "Bearer fake-adc-token",
                "Content-Type": "application/json",
                "x-goog-user-project": "focused-poet-325309",
            },
        ),
        patch("src.main.httpx.AsyncClient") as mock_client_cls,
        patch("src.utils.deduplication.deduplicator", dst_db),
    ):
        client = AsyncMock()
        client.get.side_effect = _get
        mock_client_cls.return_value.__aenter__.return_value = client
        await _hydrate_cloud_state()

    assert dst_db.meta_get("telegram_bot_update_offset") == "77"
    assert dst_db.get_chat_state(-10099) == 1234
    assert dst_db.list_recent_failures(limit=5)[0]["message"] == "fs test err"


@pytest.mark.asyncio
async def test_firestore_hydration_handles_404_and_scrubs_errors(mock_valid_settings):
    from src.main import _hydrate_cloud_state

    mock_valid_settings.spark_firestore_project = "focused-poet-325309"
    mock_valid_settings.spark_firestore_doc = "default"
    fake_bot = "bot99112233:SecretFirestore_XYZ"

    with (
        patch("src.main._firestore_headers", return_value={"Authorization": "Bearer tok"}),
        patch("src.main.httpx.AsyncClient") as mock_client_cls,
        patch("src.main.logger.info") as mock_info,
        patch("src.main.logger.warning") as mock_warn,
    ):
        client = AsyncMock()
        client.get.return_value = MagicMock(status_code=404)
        mock_client_cls.return_value.__aenter__.return_value = client
        await _hydrate_cloud_state()
        mock_info.assert_any_call(
            "No existing Firestore SPARK snapshot found", project="focused-poet-325309"
        )

        client.get.side_effect = RuntimeError(f"fs boom {fake_bot}")
        await _hydrate_cloud_state()

    err_val = mock_warn.call_args.kwargs.get("error", "")
    assert fake_bot not in err_val
    assert "***" in err_val
