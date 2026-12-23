"""ChatLens configuration, shared helpers, and PII redaction."""

import os
import re
import sqlite3
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

if not (os.getenv("PYTEST_CURRENT_TEST") or os.getenv("TESTING") == "1"):
    load_dotenv()

try:
    from google import genai as _genai
except ImportError:
    _genai = None  # type: ignore

IST = ZoneInfo("Asia/Kolkata")
EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 768

GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
TELEGRAM_API_ID: str | None = os.getenv("TELEGRAM_API_ID") or None
TELEGRAM_API_HASH: str | None = os.getenv("TELEGRAM_API_HASH") or None
TELEGRAM_SESSION_STRING: str | None = os.getenv("TELEGRAM_SESSION_STRING") or None
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite"
MAX_UPLOAD_BYTES: int = int(os.getenv("MAX_UPLOAD_BYTES") or 50 * 1024 * 1024)

_REAL_CLIENT_CLS = getattr(_genai, "Client", None)
_GENAI_CLIENTS: dict[str, Any] = {}

_SECRET_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:bot)?\d{8,12}:[A-Za-z0-9_-]{20,45}\b"), "[TOKEN]"),
    (re.compile(r"\b[AF]Iza[0-9A-Za-z\-_]{30,40}\b"), "[TOKEN]"),
    (re.compile(r"\bAQ\.[A-Za-z0-9_-]{25,}\b"), "[TOKEN]"),
    (re.compile(r"\b(?:ghp|github_pat|sk)-[A-Za-z0-9_-]{10,}\b"), "[TOKEN]"),
    (re.compile(r"(?:Bearer\s+|token=)[A-Za-z0-9_\-\.]{8,}", re.IGNORECASE), "[TOKEN]"),
    (re.compile(r"https?://[^\s<>\"')\]}]+"), "[URL]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"\b\d{6}[ -]?[1-8]\d{6}\b"), "[RRN Redacted]"),
    (re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b"), "[Aadhaar Redacted]"),
    (re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b"), "[MyNumber Redacted]"),
    (re.compile(r"\b2\d{9}\b"), "[ID]"),
    (
        re.compile(
            r"(?<!\d)(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}|\d{5}[-.\s]\d{5})(?!\d)"
        ),
        "[PHONE]",
    ),
    (re.compile(r"(?<!\d)(?:\+91[-.\s]?)?[6-9]\d{9}(?!\d)"), "[PHONE]"),
]


def redact_pii(text: str) -> str:
    """Deterministically scrub tokens, URLs, emails, roll numbers, forbidden IDs, and phones."""
    if not text:
        return ""
    res = text
    for pattern, placeholder in _SECRET_SUBS:
        res = pattern.sub(placeholder, res)
    return res


def now_ist() -> datetime:
    """Return current timezone-aware datetime in IST (Asia/Kolkata)."""
    return datetime.now(IST)


def today_ist() -> date:
    """Return current calendar date in IST (Asia/Kolkata)."""
    return now_ist().date()


def get_genai_client(api_key: str | None = None, genai_mod: Any = None) -> Any:
    """Return a shared Google GenAI client for the active API key."""
    key = api_key if api_key is not None else (os.getenv("GEMINI_API_KEY") or GEMINI_API_KEY)
    if not key:
        return None
    mod = genai_mod if genai_mod is not None else _genai
    client_cls = getattr(mod, "Client", None)
    if client_cls is None:
        return None
    if _REAL_CLIENT_CLS is not None and client_cls is _REAL_CLIENT_CLS:
        client = _GENAI_CLIENTS.get(key)
        if client is None:
            client = client_cls(api_key=key)
            _GENAI_CLIENTS[key] = client
        return client
    return client_cls(api_key=key)


def resolve_spark_db_path() -> str:
    """Resolve relative SPARK_DB against CWD or repo root."""
    db_path = os.getenv("SPARK_DB") or "spark.db"
    if not os.path.isabs(db_path):
        candidate = os.path.join(os.getcwd(), db_path)
        if not os.path.exists(candidate):
            repo_candidate = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(__file__))), db_path
            )
            if os.path.exists(repo_candidate):
                return repo_candidate
        return candidate
    return db_path


def spark_connect(db_path: str | None = None, *, readonly: bool = True) -> sqlite3.Connection:
    """Open a SPARK SQLite connection with busy_timeout=5000ms."""
    resolved = db_path or resolve_spark_db_path()
    if readonly:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(resolved, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _scrub_sentry_value(val: Any) -> Any:
    if isinstance(val, str):
        return redact_pii(val)
    if isinstance(val, dict):
        return {k: _scrub_sentry_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_sentry_value(item) for item in val]
    return val


def scrub_sentry_event(event: dict[str, Any], _hint: Any = None) -> dict[str, Any] | None:
    """Scrub PII, secrets, raw message payloads, and auth headers before Sentry upload."""
    if isinstance(event.get("logentry"), dict) and "message" in event["logentry"]:
        event["logentry"]["message"] = redact_pii(str(event["logentry"]["message"]))

    exc_block = event.get("exception")
    if isinstance(exc_block, dict) and isinstance(exc_block.get("values"), list):
        for exc in exc_block["values"]:
            if isinstance(exc, dict) and "value" in exc:
                exc["value"] = redact_pii(str(exc["value"]))

    if isinstance(event.get("extra"), dict):
        for key in ("msg_text", "message_text", "sender_name", "chat_title"):
            event["extra"].pop(key, None)
        event["extra"] = _scrub_sentry_value(event["extra"])

    req = event.get("request")
    if isinstance(req, dict):
        if isinstance(req.get("headers"), dict):
            for hdr in list(req["headers"].keys()):
                if hdr.lower() in {"authorization", "cookie", "set-cookie", "x-api-key"}:
                    req["headers"][hdr] = "[Filtered]"
        if "data" in req:
            req["data"] = _scrub_sentry_value(req["data"])

    return event


def init_sentry() -> bool:
    """Initialize Sentry SDK for ChatLens backend when SENTRY_DSN is configured."""
    dsn = (os.getenv("SENTRY_DSN") or "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        return False

    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=0.1,
        include_local_variables=False,
        send_default_pii=False,
        before_send=scrub_sentry_event,  # type: ignore[arg-type]
    )
    return True
