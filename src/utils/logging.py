"""Structured JSON logging configuration and Sentry initialization."""

import asyncio
import atexit
import contextlib
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from typing import Any
from urllib.parse import urlparse

import httpx
import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.types import Event, Hint
from structlog.types import EventDict, WrappedLogger

from src.config import settings
from src.utils.redaction import (
    AADHAAR_RE,
    BEARER_TOKEN_RE,
    BOT_TOKEN_RE,
    EMAIL_RE,
    GEMINI_API_KEY_RE,
    GITHUB_TOKEN_RE,
    GOOGLE_API_KEY_RE,
    MYNUMBER_RE,
    OPENAI_KEY_RE,
    PHONE_GENERAL_RE,
    ROLL_NO_RE,
    RRN_RE,
    apply_redaction_rules,
)

_LOG_REDACTION_RULES = (
    (BOT_TOKEN_RE, "***"),
    (re.compile(r"\bbot\d+:[\w-]+"), "***"),
    (GOOGLE_API_KEY_RE, "***"),
    (GEMINI_API_KEY_RE, "***"),
    (GITHUB_TOKEN_RE, "***"),
    (OPENAI_KEY_RE, "***"),
    (BEARER_TOKEN_RE, "***"),
    (RRN_RE, "[RRN Redacted]"),
    (AADHAAR_RE, "[Aadhaar Redacted]"),
    (MYNUMBER_RE, "[MyNumber Redacted]"),
    (ROLL_NO_RE, "[ID]"),
    (PHONE_GENERAL_RE, "[PHONE]"),
    (EMAIL_RE, "[EMAIL]"),
)

_PII_EXTRA_KEYS = ("msg_text", "message_text", "sender_name", "chat_title", "raw_text", "text")
_FAILURE_LOCAL = threading.local()
_HOOKS_INSTALLED = False


def _is_safe_http_endpoint(url: Any) -> bool:
    """Allow https:// anywhere, or http:// strictly on loopback hosts."""
    if not isinstance(url, str) or not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    if parsed.scheme == "http":
        host = (parsed.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    return False


def _redact_str(val: str) -> str:
    return apply_redaction_rules(val, _LOG_REDACTION_RULES)


def _scrub_value(val: Any) -> Any:
    if isinstance(val, str):
        return _redact_str(val)
    if isinstance(val, dict):
        cleaned = {}
        for k, v in val.items():
            if k in _PII_EXTRA_KEYS:
                continue
            cleaned[k] = _scrub_value(v)
        return cleaned
    if isinstance(val, list):
        return [_scrub_value(item) for item in val]
    return val


def _scrub_secrets(logger: WrappedLogger, method_name: str, event_dict: EventDict) -> EventDict:
    for key in _PII_EXTRA_KEYS:
        event_dict.pop(key, None)
    for k, v in list(event_dict.items()):
        event_dict[k] = _scrub_value(v)
    return event_dict


def _sentry_before_send(event: Event, hint: Hint) -> Event | None:
    if "logentry" in event and event["logentry"]:
        logentry = dict(event["logentry"])
        for field in ("message", "formatted"):
            if logentry.get(field) is not None:
                logentry[field] = _redact_str(str(logentry[field]))
        if logentry.get("params") is not None:
            logentry["params"] = _scrub_value(logentry["params"])
        event["logentry"] = logentry  # type: ignore[typeddict-item]

    if "exception" in event and "values" in event["exception"] and event["exception"]["values"]:
        for exc in event["exception"]["values"]:
            if "value" in exc and exc["value"] is not None:
                exc["value"] = _redact_str(str(exc["value"]))
            stacktrace = exc.get("stacktrace")
            if isinstance(stacktrace, dict) and isinstance(stacktrace.get("frames"), list):
                for frame in stacktrace["frames"]:
                    if isinstance(frame, dict):
                        frame.pop("vars", None)

    if "breadcrumbs" in event and isinstance(event["breadcrumbs"], dict):
        crumbs = event["breadcrumbs"].get("values")
        if isinstance(crumbs, list):
            for crumb in crumbs:
                if isinstance(crumb, dict):
                    if crumb.get("message") is not None:
                        crumb["message"] = _redact_str(str(crumb["message"]))
                    if isinstance(crumb.get("data"), dict):
                        crumb["data"] = _scrub_value(crumb["data"])

    if "extra" in event and isinstance(event["extra"], dict):
        for key in _PII_EXTRA_KEYS:
            event["extra"].pop(key, None)
        event["extra"] = _scrub_value(event["extra"])

    return event


def _sentry_before_send_log(log_entry: Any, hint: Hint) -> Any:
    """Scrub secrets and raw message PII from Sentry Log payloads."""
    if not isinstance(log_entry, dict):
        return log_entry

    if "body" in log_entry and log_entry["body"] is not None:
        log_entry["body"] = _redact_str(str(log_entry["body"]))

    attrs = log_entry.get("attributes")
    if isinstance(attrs, dict):
        for key in _PII_EXTRA_KEYS:
            attrs.pop(key, None)
        for k, v in list(attrs.items()):
            attrs[k] = _scrub_value(v)
    return log_entry


class _RedactingFilter(logging.Filter):
    """Defense-in-depth filter ensuring stdlib loggers (e.g. httpx) never leak tokens/PII."""

    def filter(self, record: logging.LogRecord) -> bool:
        with contextlib.suppress(Exception):
            if isinstance(record.msg, dict):
                record.msg = _scrub_secrets(None, "", dict(record.msg))  # type: ignore[arg-type]
                return True
            rendered = record.getMessage()
            redacted = _redact_str(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        return True


def _extract_record_message(record: logging.LogRecord) -> str:
    if isinstance(record.msg, dict):
        event = record.msg.get("event") or record.msg
        err = record.msg.get("error") or record.msg.get("exception")
        base = f"{event}: {err}" if err else str(event)
        return _redact_str(base)
    return _redact_str(record.getMessage())


class _FailureLedgerHandler(logging.Handler):
    """Persist ERROR/CRITICAL stdlib log records to the SQLite failure_log table."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.ERROR:
            return
        if getattr(_FAILURE_LOCAL, "active", False):
            return
        _FAILURE_LOCAL.active = True
        try:
            from src.utils.deduplication import deduplicator

            if record.exc_info and record.exc_info[0]:
                exc_type = record.exc_info[0].__name__
            elif isinstance(record.msg, dict) and record.msg.get("exception"):
                exc_line = str(record.msg["exception"]).strip().splitlines()[-1]
                exc_type = exc_line.split(":", 1)[0][:120] or record.levelname
            else:
                exc_type = record.levelname
            with contextlib.suppress(Exception):
                deduplicator.record_failure(
                    component=record.name or "root",
                    error_type=exc_type,
                    message=_extract_record_message(record),
                )
        finally:
            _FAILURE_LOCAL.active = False


class _OtlpHttpHandler(logging.Handler):
    """Lightweight buffered JSON log shipper for TELEMETRY_URL (OTLP/HTTP JSON)."""

    def __init__(self, url: str, token: str | None = None) -> None:
        super().__init__(level=logging.INFO)
        self.url = url
        self.token = token
        self._buffer: deque[dict[str, Any]] = deque(maxlen=200)
        self._lock = threading.Lock()
        self._flushing = False
        self._last_flush = time.monotonic()
        if _is_safe_http_endpoint(url):
            atexit.register(self.flush)

    def emit(self, record: logging.LogRecord) -> None:
        if not _is_safe_http_endpoint(self.url):
            return
        payload = {
            "ts": record.created,
            "level": record.levelname,
            "logger": record.name,
            "body": _extract_record_message(record),
        }
        spawn_flush = False
        with self._lock:
            self._buffer.append(payload)
            due = len(self._buffer) >= 20 or (time.monotonic() - self._last_flush) >= 5.0
            if due and not self._flushing:
                self._flushing = True
                self._last_flush = time.monotonic()
                spawn_flush = True
        if spawn_flush:
            threading.Thread(target=self._flush_loop, daemon=True).start()

    def _flush_loop(self) -> None:
        try:
            self.flush()
        finally:
            with self._lock:
                self._flushing = False

    def flush(self) -> None:
        if not _is_safe_http_endpoint(self.url):
            return
        with self._lock:
            if not self._buffer:
                return
            batch = list(self._buffer)
            self._buffer.clear()
            self._last_flush = time.monotonic()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with contextlib.suppress(Exception), httpx.Client(timeout=5.0) as client:
            client.post(self.url, json={"logs": batch}, headers=headers)


def capture_cron_checkin(
    slug: str,
    status: str,
    *,
    check_in_id: str | None = None,
    duration: float | None = None,
) -> str | None:
    """Emit a Sentry Crons check-in when SENTRY_DSN is configured."""
    dsn = settings.sentry_dsn
    if not isinstance(dsn, str) or not dsn:
        return None
    with contextlib.suppress(Exception):
        from sentry_sdk.crons import capture_checkin

        return capture_checkin(
            monitor_slug=slug,
            check_in_id=check_in_id,
            status=status,
            duration=duration,
        )
    return None


def install_global_exception_hooks(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Capture uncaught main-thread, worker-thread, and asyncio task exceptions."""
    global _HOOKS_INSTALLED
    log = get_logger("src.global_exceptions")

    def _has_dsn() -> bool:
        return isinstance(settings.sentry_dsn, str) and bool(settings.sentry_dsn)

    if not _HOOKS_INSTALLED:
        orig_excepthook = sys.excepthook
        orig_threading_hook = threading.excepthook

        def _sys_hook(exc_type: type[BaseException], exc_val: BaseException, exc_tb: Any) -> None:
            if issubclass(exc_type, KeyboardInterrupt):
                orig_excepthook(exc_type, exc_val, exc_tb)
                return
            log.critical(
                "Uncaught exception",
                error=_redact_str(str(exc_val)),
                exc_info=(exc_type, exc_val, exc_tb),
            )
            if _has_dsn():
                with contextlib.suppress(Exception):
                    sentry_sdk.capture_exception(exc_val)
            orig_excepthook(exc_type, exc_val, exc_tb)

        def _thread_hook(args: threading.ExceptHookArgs) -> None:
            if args.exc_type is not None and issubclass(args.exc_type, SystemExit):
                return
            log.error(
                "Uncaught thread exception",
                thread=args.thread.name if args.thread else "unknown",
                error=_redact_str(str(args.exc_value or "")),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            if _has_dsn() and args.exc_value is not None:
                with contextlib.suppress(Exception):
                    sentry_sdk.capture_exception(args.exc_value)
            orig_threading_hook(args)

        sys.excepthook = _sys_hook
        threading.excepthook = _thread_hook
        _HOOKS_INSTALLED = True

    if loop is not None:

        def _loop_handler(_active_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            exc = context.get("exception")
            msg = _redact_str(str(context.get("message") or "Asyncio loop exception"))
            log.error("Unhandled asyncio exception", error=msg, exc_info=exc)
            if _has_dsn() and exc is not None:
                with contextlib.suppress(Exception):
                    sentry_sdk.capture_exception(exc)

        loop.set_exception_handler(_loop_handler)


def configure_logging() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(line_buffering=True)
    raw_level = settings.log_level if isinstance(settings.log_level, str) else "INFO"
    log_level = getattr(logging, raw_level.upper(), logging.INFO)

    shared_pre_chain: list[Any] = [
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", key="timestamp"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _scrub_secrets,
    ]
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_pre_chain,
        processors=[
            _scrub_secrets,
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    if not any(getattr(h, "_chatlens_stream_handler", False) for h in root_logger.handlers):
        # Replace default basicConfig StreamHandler if present, keeping test caplog handlers intact.
        for existing in list(root_logger.handlers):
            if type(existing) is logging.StreamHandler:
                root_logger.removeHandler(existing)
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler._chatlens_stream_handler = True  # type: ignore[attr-defined]
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    if not any(isinstance(f, _RedactingFilter) for f in root_logger.filters):
        root_logger.addFilter(_RedactingFilter())
    for handler in root_logger.handlers:
        if not any(isinstance(f, _RedactingFilter) for f in handler.filters):
            handler.addFilter(_RedactingFilter())

    if not any(isinstance(h, _FailureLedgerHandler) for h in root_logger.handlers):
        root_logger.addHandler(_FailureLedgerHandler(level=logging.ERROR))

    if (
        isinstance(settings.telemetry_url, str)
        and _is_safe_http_endpoint(settings.telemetry_url)
        and not any(isinstance(h, _OtlpHttpHandler) for h in root_logger.handlers)
    ):
        tok = (
            settings.telemetry_token.get_secret_value()
            if settings.telemetry_token and hasattr(settings.telemetry_token, "get_secret_value")
            else None
        )
        root_logger.addHandler(_OtlpHttpHandler(settings.telemetry_url, token=tok))

    # Prevent httpx/httpcore from logging raw request URLs (which embed BOT_TOKEN) at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", key="timestamp"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _scrub_secrets,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    if isinstance(settings.sentry_dsn, str) and settings.sentry_dsn:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            integrations=[
                LoggingIntegration(
                    level=logging.INFO,
                    event_level=logging.ERROR,
                    sentry_logs_level=logging.INFO,
                    capture_sentry_logs=True,
                )
            ],
            traces_sample_rate=0.1,
            include_local_variables=False,
            send_default_pii=False,
            enable_logs=True,
            release=os.getenv("SENTRY_RELEASE", "chatlens-cloud"),
            environment=os.getenv("ENVIRONMENT", "production"),
            before_send=_sentry_before_send,
            before_send_log=_sentry_before_send_log,
        )


get_logger = structlog.get_logger
