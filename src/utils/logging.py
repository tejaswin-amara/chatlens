"""Structured JSON logging configuration and Sentry initialization."""

import contextlib
import logging
import re
import sys
from typing import Any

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


def _redact_str(val: str) -> str:
    return apply_redaction_rules(val, _LOG_REDACTION_RULES)


def _scrub_value(val: Any) -> Any:
    if isinstance(val, str):
        return _redact_str(val)
    if isinstance(val, dict):
        return {k: _scrub_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_value(item) for item in val]
    return val


def _scrub_secrets(logger: WrappedLogger, method_name: str, event_dict: EventDict) -> EventDict:
    for k, v in list(event_dict.items()):
        event_dict[k] = _scrub_value(v)
    return event_dict


def _sentry_before_send(event: Event, hint: Hint) -> Event | None:
    if "logentry" in event and event["logentry"]:
        logentry = dict(event["logentry"])
        if "message" in logentry:
            logentry["message"] = _redact_str(str(logentry["message"]))
        event["logentry"] = logentry  # type: ignore[typeddict-item]

    if "exception" in event and "values" in event["exception"] and event["exception"]["values"]:
        for exc in event["exception"]["values"]:
            if "value" in exc:
                exc["value"] = _redact_str(str(exc["value"]))

    if "extra" in event and isinstance(event["extra"], dict):
        event["extra"].pop("msg_text", None)
        event["extra"].pop("message_text", None)
        event["extra"].pop("sender_name", None)
        event["extra"].pop("chat_title", None)

    return event


class _RedactingFilter(logging.Filter):
    """Defense-in-depth filter ensuring stdlib loggers (e.g. httpx) never leak tokens/PII."""

    def filter(self, record: logging.LogRecord) -> bool:
        with contextlib.suppress(Exception):
            rendered = record.getMessage()
            redacted = _redact_str(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        return True


def configure_logging() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(line_buffering=True)
    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level)
    root_logger = logging.getLogger()
    if not any(isinstance(f, _RedactingFilter) for f in root_logger.filters):
        root_logger.addFilter(_RedactingFilter())
    for handler in root_logger.handlers:
        if not any(isinstance(f, _RedactingFilter) for f in handler.filters):
            handler.addFilter(_RedactingFilter())
    # Prevent httpx/httpcore from logging raw request URLs (which embed BOT_TOKEN) at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            _scrub_secrets,
            structlog.processors.TimeStamper(fmt="iso", key="timestamp"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    if settings.sentry_dsn:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
            traces_sample_rate=0.1,
            include_local_variables=False,
            send_default_pii=False,
            before_send=_sentry_before_send,
        )


get_logger = structlog.get_logger
