from src.utils.logging import _scrub_secrets, _sentry_before_send


def test_sentry_before_send():
    # bot token regex scrubbing
    event = {
        "logentry": {"message": "Called with bot1234:ABCDEF-xyz"},
        "exception": {"values": [{"value": "HTTP 401 bot123:abc_def"}]},
        "extra": {"msg_text": "Hello world", "message_text": "Hello again"},
    }

    result = _sentry_before_send(event, None)

    assert result["logentry"]["message"] == "Called with ***"
    assert result["exception"]["values"][0]["value"] == "HTTP 401 ***"
    assert "msg_text" not in result["extra"]
    assert "message_text" not in result["extra"]


def test_sentry_before_send_aiza():
    fake_key = "AIza" + "SyFakeTestKey1234567890abcdefghijkl"
    event = {
        "logentry": {"message": f"Called with {fake_key}"},
        "exception": {"values": [{"value": f"HTTP 401 {fake_key}"}]},
        "extra": {},
    }

    result = _sentry_before_send(event, None)
    assert result["logentry"]["message"] == "Called with ***"
    assert result["exception"]["values"][0]["value"] == "HTTP 401 ***"


def test_structlog_scrub_secrets():
    fake_key = "AIza" + "SyFakeTestKey1234567890abcdefghijkl"
    event_dict = {
        "event": "Using bot12345678:1234567890-ABCDEFGHIJKLMNOPQR",
        "error": f"Failed with {fake_key}",
        "level": "info",
    }

    result = _scrub_secrets(None, None, event_dict)
    assert result["event"] == "Using ***"
    assert result["error"] == "Failed with ***"


def test_sentry_no_leak_of_message():
    event = {"extra": {"msg_text": "Private contents"}}
    result = _sentry_before_send(event, None)
    assert "msg_text" not in result.get("extra", {})


def test_structlog_no_side_effects_on_clean_logs():
    event_dict = {
        "event": "Routine operation complete",
        "level": "info",
        "extra_info": "Some generic text",
    }
    result = _scrub_secrets(None, None, event_dict)
    assert result["event"] == "Routine operation complete"


def test_forbidden_id_scrubbing_and_zero_disclosure():
    raw_aadhaar_space = "2345 6789 0123"
    raw_aadhaar_dash = "9876-5432-1098"
    raw_rrn = "950101-1234567"
    raw_mynumber = "1234 5678 9012"
    raw_phone_dash = "123-456-7890"
    raw_phone_solid = "9876543210"
    raw_phone_intl = "+91 98765 43210"

    event_dict = {
        "event": (
            f"Student with Aadhaar {raw_aadhaar_space}, RRN {raw_rrn}, phone {raw_phone_dash}"
        ),
        "metadata": {
            "aadhaar_alt": raw_aadhaar_dash,
            "jp_id": raw_mynumber,
            "contact": raw_phone_solid,
            "intl_phone": raw_phone_intl,
        },
    }

    result = _scrub_secrets(None, None, event_dict)

    # 1. Check placeholders
    assert "[Aadhaar Redacted]" in result["event"]
    assert "[RRN Redacted]" in result["event"]
    assert "[PHONE]" in result["event"]
    assert "[Aadhaar Redacted]" in result["metadata"]["aadhaar_alt"]
    assert "[MyNumber Redacted]" in result["metadata"]["jp_id"]
    assert "[PHONE]" in result["metadata"]["contact"]
    assert "[PHONE]" in result["metadata"]["intl_phone"]

    # 2. Strict Zero-Disclosure verification: zero raw digits in output
    for sensitive_id in [
        raw_aadhaar_space,
        raw_aadhaar_dash,
        raw_rrn,
        raw_mynumber,
        raw_phone_dash,
        raw_phone_solid,
        raw_phone_intl,
    ]:
        assert sensitive_id not in str(result)
        # Ensure digits sequence is not present
        digits_only = "".join(filter(str.isdigit, sensitive_id))
        assert digits_only not in str(result)


def test_phone_number_scrubbing_formats():
    event_dict = {
        "us_phone": "Call (123) 456-7890 immediately",
        "intl_phone": "Reach +1-123-456-7890 or +91 9876543210",
        "in_phone_split": "Emergency: 98765 43210 or 98765-43210",
    }
    result = _scrub_secrets(None, None, event_dict)
    assert result["us_phone"] == "Call [PHONE] immediately"
    assert result["intl_phone"] == "Reach [PHONE] or [PHONE]"
    assert result["in_phone_split"] == "Emergency: [PHONE] or [PHONE]"


def test_sentry_before_send_scrubs_secrets_and_raw_message_fields():
    from src.utils.logging import _sentry_before_send

    event = {
        "logentry": {"message": "Failed for 2520090104 token bot12345678:ABCdef1234567890abcdef"},
        "exception": {
            "values": [{"value": "Key AIzaSyDummyKey1234567890123456789012 failed for a@b.com"}]
        },
        "extra": {
            "msg_text": "Private student text",
            "message_text": "Another raw body",
            "sender_name": "Alice",
            "chat_title": "Group",
            "safe_id": 42,
        },
    }
    scrubbed = _sentry_before_send(event, {})
    assert scrubbed is not None
    assert "2520090104" not in str(scrubbed)
    assert "bot12345678" not in str(scrubbed)
    assert "AIzaSyDummyKey" not in str(scrubbed)
    assert "a@b.com" not in str(scrubbed)
    for dropped in ("msg_text", "message_text", "sender_name", "chat_title"):
        assert dropped not in scrubbed["extra"]
    assert scrubbed["extra"]["safe_id"] == 42


def test_stdlib_redacting_filter_and_httpx_silenced():
    import logging

    from src.utils.logging import _RedactingFilter, configure_logging

    configure_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    filt = _RedactingFilter()
    rec = logging.LogRecord(
        name="httpx",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request: POST %s %s",
        args=("https://api.telegram.org/bot12345678:ABCdef_XYZ123/getUpdates", '"HTTP/1.1 200 OK"'),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    assert "ABCdef_XYZ123" not in rec.getMessage()
    assert "https://api.telegram.org/***/getUpdates" in rec.getMessage()


def test_configure_logging_structlog_and_stdlib_json_pipeline(monkeypatch):
    import io
    import json
    import logging
    import sys

    import structlog

    from src.config import settings
    from src.utils.logging import configure_logging, get_logger

    monkeypatch.setattr(settings, "sentry_dsn", None)
    monkeypatch.setattr(settings, "telemetry_url", None)
    monkeypatch.setattr(settings, "log_level", "INFO")

    root_logger = logging.getLogger()
    saved_handlers = list(root_logger.handlers)
    saved_filters = list(root_logger.filters)
    saved_level = root_logger.level

    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)

    try:
        root_logger.handlers.clear()
        root_logger.filters.clear()
        structlog.reset_defaults()

        configure_logging()

        fake_bot = "bot12345678:ABCdef_XYZ1234567890"
        fake_key = "AIza" + "SyDummyPipelineKey1234567890abcdef"

        s_log = get_logger("tests.pipeline.structlog")
        s_log.info(
            f"Dispatched with {fake_bot} and {fake_key}",
            msg_text="Private student message",
            sender_name="Alice",
            chat_title="CS Group",
            safe_id=42,
        )

        std_log = logging.getLogger("tests.pipeline.stdlib")
        std_log.warning("Stdlib warn for %s using %s", fake_bot, fake_key)

        lines = [line for line in buf.getvalue().strip().splitlines() if line.strip()]
        assert len(lines) >= 2

        parsed_struct = json.loads(lines[0])
        assert parsed_struct["level"] == "info"
        assert parsed_struct["safe_id"] == 42
        assert "timestamp" in parsed_struct
        assert "***" in parsed_struct["event"]
        for leaked in (fake_bot, fake_key, "Private student message", "Alice", "CS Group"):
            assert leaked not in lines[0]
        for dropped in ("msg_text", "sender_name", "chat_title"):
            assert dropped not in parsed_struct

        parsed_std = json.loads(lines[1])
        assert parsed_std["level"] == "warning"
        assert "***" in parsed_std["event"]
        assert fake_bot not in lines[1]
        assert fake_key not in lines[1]
    finally:
        root_logger.handlers[:] = saved_handlers
        root_logger.filters[:] = saved_filters
        root_logger.setLevel(saved_level)
        structlog.reset_defaults()


def test_sentry_before_send_log_scrubs_body_and_attributes():
    from src.utils.logging import _sentry_before_send_log

    fake_bot = "bot99887766:SecretToken_ABCDEF12345"
    fake_key = "AIza" + "SySentryLogKey1234567890abcdefghij"
    entry = {
        "body": f"Failed calling {fake_bot} with {fake_key} for user@example.com",
        "attributes": {
            "msg_text": "Private message body",
            "sender_name": "Bob",
            "chat_title": "Secret Chat",
            "message_text": "Raw text",
            "nested": {"token": fake_bot, "list": [fake_key, "ok"]},
            "intent": "ROOM_OVERRIDE",
        },
    }

    scrubbed = _sentry_before_send_log(entry, {})
    assert isinstance(scrubbed, dict)
    assert fake_bot not in scrubbed["body"]
    assert fake_key not in scrubbed["body"]
    assert "user@example.com" not in scrubbed["body"]
    assert "***" in scrubbed["body"]
    assert "[EMAIL]" in scrubbed["body"]

    attrs = scrubbed["attributes"]
    for dropped in ("msg_text", "sender_name", "chat_title", "message_text"):
        assert dropped not in attrs
    assert attrs["intent"] == "ROOM_OVERRIDE"
    assert attrs["nested"]["token"] == "***"
    assert attrs["nested"]["list"] == ["***", "ok"]

    assert _sentry_before_send_log("non-dict", {}) == "non-dict"


def test_failure_ledger_handler_persists_scrubbed_errors(tmp_path, monkeypatch):
    import logging

    from src.config import settings
    from src.utils.deduplication import deduplicator
    from src.utils.logging import _FailureLedgerHandler

    custom_db = str(tmp_path / "ledger_test.db")
    monkeypatch.setattr(settings, "spark_db", custom_db)
    monkeypatch.setattr(deduplicator, "db_path", None)

    handler = _FailureLedgerHandler(level=logging.ERROR)
    fake_bot = "bot11223344:SecretBotToken_987654"
    fake_key = "AIza" + "SyLedgerKey1234567890abcdefghijkl"

    info_rec = logging.LogRecord(
        name="src.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Routine info",
        args=(),
        exc_info=None,
    )
    handler.emit(info_rec)
    assert deduplicator.list_recent_failures() == []

    try:
        raise ValueError(f"Bad request to {fake_bot}")
    except ValueError as err:
        exc_info = (type(err), err, err.__traceback__)

    err_rec = logging.LogRecord(
        name="src.erp.sync",
        level=logging.ERROR,
        pathname=__file__,
        lineno=2,
        msg=f"Sync crashed for {fake_bot} with {fake_key}",
        args=(),
        exc_info=exc_info,
    )
    handler.emit(err_rec)

    rows = deduplicator.list_recent_failures(limit=10)
    assert len(rows) == 1
    assert rows[0]["component"] == "src.erp.sync"
    assert rows[0]["error_type"] == "ValueError"
    assert "***" in rows[0]["message"]
    assert fake_bot not in rows[0]["message"]
    assert fake_key not in rows[0]["message"]


async def test_install_global_exception_hooks_captures_loop_exception(monkeypatch):
    import asyncio

    from src.config import settings
    from src.utils.deduplication import deduplicator
    from src.utils.logging import configure_logging, install_global_exception_hooks

    monkeypatch.setattr(settings, "sentry_dsn", None)
    monkeypatch.setattr(settings, "telemetry_url", None)
    configure_logging()

    loop = asyncio.get_running_loop()
    orig_handler = loop.get_exception_handler()
    fake_bot = "bot55667788:LoopToken_XYZ1234567"
    fake_key = "AIza" + "SyLoopHookKey1234567890abcdefghijk"

    try:
        install_global_exception_hooks(loop)
        registered = loop.get_exception_handler()
        assert registered is not None
        assert registered is not orig_handler

        loop.call_exception_handler(
            {
                "message": f"Task exploded with {fake_bot}",
                "exception": RuntimeError(f"boom {fake_key}"),
            }
        )

        rows = deduplicator.list_recent_failures(limit=5)
        assert any(r["component"] == "src.global_exceptions" for r in rows)
        joined = " ".join(r["message"] for r in rows)
        assert fake_bot not in joined
        assert fake_key not in joined
        assert "***" in joined
    finally:
        loop.set_exception_handler(orig_handler)


def test_sentry_before_send_scrubs_formatted_breadcrumbs_and_frame_vars():
    from src.utils.logging import _is_safe_http_endpoint, _sentry_before_send

    fake_bot = "bot77665544:FrameToken_Secret9988"
    event = {
        "logentry": {
            "message": f"msg {fake_bot}",
            "formatted": f"formatted {fake_bot}",
            "params": [fake_bot],
        },
        "exception": {
            "values": [
                {
                    "value": f"ValueError {fake_bot}",
                    "stacktrace": {
                        "frames": [
                            {"filename": "bot.py", "vars": {"token": fake_bot}},
                        ]
                    },
                }
            ]
        },
        "breadcrumbs": {
            "values": [
                {"message": f"crumb {fake_bot}", "data": {"msg_text": "secret", "url": fake_bot}}
            ]
        },
        "extra": {},
    }

    scrubbed = _sentry_before_send(event, {})
    assert scrubbed is not None
    assert fake_bot not in str(scrubbed)
    assert "secret" not in str(scrubbed)
    assert "vars" not in scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert scrubbed["logentry"]["formatted"] == "formatted ***"
    assert scrubbed["breadcrumbs"]["values"][0]["message"] == "crumb ***"

    assert _is_safe_http_endpoint("https://telemetry.example.com/v1/logs") is True
    assert _is_safe_http_endpoint("http://127.0.0.1:4318/v1/logs") is True
    assert _is_safe_http_endpoint("http://localhost:4318/v1/logs") is True
    assert _is_safe_http_endpoint("http://evil.example.com/v1/logs") is False
    assert _is_safe_http_endpoint("file:///etc/passwd") is False


def test_configure_logging_stdlib_exc_info_scrubbed_and_sentry_init_no_locals(monkeypatch):
    import io
    import json
    import logging
    import sys
    from unittest.mock import patch

    import structlog

    from src.config import settings
    from src.utils.logging import configure_logging

    monkeypatch.setattr(settings, "sentry_dsn", "https://abc@o1.ingest.sentry.io/1")
    monkeypatch.setattr(settings, "telemetry_url", None)
    monkeypatch.setattr(settings, "log_level", "INFO")

    root_logger = logging.getLogger()
    saved_handlers = list(root_logger.handlers)
    saved_filters = list(root_logger.filters)
    saved_level = root_logger.level
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)

    try:
        root_logger.handlers.clear()
        root_logger.filters.clear()
        structlog.reset_defaults()

        with patch("src.utils.logging.sentry_sdk.init") as mock_init:
            configure_logging()
            mock_init.assert_called_once()
            assert mock_init.call_args.kwargs["include_local_variables"] is False
            assert mock_init.call_args.kwargs["send_default_pii"] is False
            assert mock_init.call_args.kwargs["enable_logs"] is True

        fake_bot = "bot33445566:ExcSecret_ABC12345"
        try:
            raise ValueError(f"boom {fake_bot}")
        except ValueError:
            logging.getLogger("tests.std.exc").error("Stdlib crash", exc_info=True)

        lines = [line for line in buf.getvalue().strip().splitlines() if line.strip()]
        assert lines
        parsed = json.loads(lines[-1])
        assert fake_bot not in lines[-1]
        assert "ValueError: boom ***" in parsed.get("exception", "")
    finally:
        root_logger.handlers[:] = saved_handlers
        root_logger.filters[:] = saved_filters
        root_logger.setLevel(saved_level)
        structlog.reset_defaults()
