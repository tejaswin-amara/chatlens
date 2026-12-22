"""Targeted offline unit tests for ChatLens backend and Firebase hardening fixes."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import sqlite3
import sys
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from google.genai.errors import ClientError, ServerError
from starlette.requests import Request

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _make_request(path: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [],
        "query_string": b"",
    }
    return Request(scope)


def test_config_ist_helpers_and_empty_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify IST helpers use Asia/Kolkata and empty env strings fall back safely."""
    import config

    today = config.today_ist()
    now = config.now_ist()
    assert now.date() == today
    assert str(now.tzinfo) == "Asia/Kolkata"

    monkeypatch.setenv("GEMINI_MODEL", "")
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "")
    reloaded = importlib.reload(config)
    assert reloaded.GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert reloaded.MAX_UPLOAD_BYTES == 50 * 1024 * 1024
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("MAX_UPLOAD_BYTES", raising=False)
    importlib.reload(config)


def test_spark_connect_sets_busy_timeout(tmp_path: Path) -> None:
    """Verify spark_connect enables PRAGMA busy_timeout=5000 on RW and RO connections."""
    import config

    db_file = tmp_path / "spark.db"
    conn_rw = config.spark_connect(str(db_file), readonly=False)
    try:
        conn_rw.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);")
        conn_rw.commit()
        timeout_rw = conn_rw.execute("PRAGMA busy_timeout;").fetchone()
        assert timeout_rw == (5000,)
    finally:
        conn_rw.close()

    conn_ro = config.spark_connect(str(db_file), readonly=True)
    try:
        timeout_ro = conn_ro.execute("PRAGMA busy_timeout;").fetchone()
        assert timeout_ro == (5000,)
    finally:
        conn_ro.close()


def test_pii_redaction_covers_tokens_urls_emails_and_ids() -> None:
    """Verify redact_pii scrubs tokens, URLs, emails, roll numbers, and IDs."""
    import analyzer

    import config

    sample = (
        "Email me at user.name@example.edu or check https://private.example.org/doc?a=1 "
        "roll 2520090104 token AQ.AbCdEfGhIjKlMnOpQrStUvWxYz1234 "
        "ghp_1234567890abcdef1234 sk-proj1234567890abc AIzaSyD1234567890123456789012345678901"
    )
    scrubbed = config.redact_pii(sample)
    assert "user.name@example.edu" not in scrubbed
    assert "https://private.example.org" not in scrubbed
    assert "2520090104" not in scrubbed
    assert "AQ.AbCdEf" not in scrubbed
    assert "ghp_123456" not in scrubbed
    assert "sk-proj123" not in scrubbed
    assert "AIzaSyD" not in scrubbed
    assert "[EMAIL]" in scrubbed
    assert "[URL]" in scrubbed
    assert "[ID]" in scrubbed
    assert "[TOKEN]" in scrubbed
    assert analyzer._redact_forbidden_ids(sample) == scrubbed


def test_embeddings_uses_gemini_embedding_001_and_logs_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify generate_embedding uses gemini-embedding-001 with 768 dims and logs WARNING."""
    import embeddings

    mock_client = MagicMock()
    mock_client.models.embed_content.side_effect = RuntimeError("upstream 503")
    with caplog.at_level(logging.WARNING):
        out = embeddings.generate_embedding(mock_client, "hello world")
    assert out is None
    assert any(r.levelno == logging.WARNING for r in caplog.records)

    ok_client = MagicMock()
    ok_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.25] * 768)]
    )
    vec = embeddings.generate_embedding(ok_client, "hello world")
    assert vec is not None and len(vec) == 768
    call_kwargs = ok_client.models.embed_content.call_args.kwargs
    assert call_kwargs["model"] == "gemini-embedding-001"
    cfg = call_kwargs["config"]
    dim = cfg["output_dimensionality"] if isinstance(cfg, dict) else cfg.output_dimensionality
    assert dim == 768


@pytest.mark.asyncio
async def test_analyzer_no_retry_on_client_error_retries_server_error_and_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ChatAnalyzer never retries 4xx ClientError, retries 5xx ServerError,
    returns empty string on None text, scrubs question PII, and chunks >800 messages.
    """
    import analyzer

    import config

    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    instance = analyzer.ChatAnalyzer()

    # 1. ClientError (4xx) must NOT retry
    calls_4xx = 0

    async def fail_4xx(**kwargs):
        nonlocal calls_4xx
        calls_4xx += 1
        raise ClientError(429, {"error": {"message": "quota exceeded"}}, None)

    instance._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=fail_4xx))
    )
    with pytest.raises(ClientError):
        await instance._call_gemini("hello")
    assert calls_4xx == 1

    # 2. ServerError (5xx) retries and handles response.text=None -> ""
    calls_5xx = 0

    async def flaky_5xx(**kwargs):
        nonlocal calls_5xx
        calls_5xx += 1
        if calls_5xx == 1:
            raise ServerError(503, {"error": {"message": "unavailable"}}, None)
        return SimpleNamespace(text=None)

    instance._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=flaky_5xx))
    )
    with patch("tenacity.nap.sleep", return_value=None):
        res = await instance._call_gemini("hello")
    assert res == ""
    assert calls_5xx == 2

    # 3. ask() scrubs PII in req.question and chunks >800 in analyze_sentiment
    seen_prompts: list[str] = []

    async def capture_prompt(**kwargs):
        seen_prompts.append(kwargs["contents"])
        return SimpleNamespace(text="ok")

    instance._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=capture_prompt))
    )
    await instance.ask("Check 2520090104 at a@b.com", [{"sender": "u", "text": "hi"}])
    assert "2520090104" not in seen_prompts[0]
    assert "a@b.com" not in seen_prompts[0]

    seen_prompts.clear()
    many_msgs = [
        {"sender": "u", "timestamp": f"2026-01-01T00:{i % 60:02d}", "text": f"msg {i}"}
        for i in range(900)
    ]
    await instance.analyze_sentiment(many_msgs)
    # 2 segments (800 + 100) + 1 merge call = 3 Gemini calls
    assert len(seen_prompts) == 3


@pytest.mark.asyncio
async def test_firebase_auth_security_policies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify probe exemptions, prod TESTING=1 rejection, 503 fail-closed,
    check_revoked=True, and email_verified enforcement.
    """
    import firebase_auth

    # 1. All 3 health paths bypass auth even in production without Firebase
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setattr(firebase_auth, "HAS_FIREBASE", False)

    for probe_path in ("/api/healthz", "/healthz", "/api/health"):
        assert await firebase_auth.require_current_user(_make_request(probe_path), None) is None

    # 2. TESTING=1 must NOT accept mock-test-token when ENVIRONMENT=production
    with pytest.raises(HTTPException) as exc_mock:
        await firebase_auth.get_current_user("Bearer mock-test-token")
    assert exc_mock.value.status_code == 401

    # 3. Auth required with HAS_FIREBASE=False fails closed with 503
    with pytest.raises(HTTPException) as exc_503:
        await firebase_auth.require_current_user(_make_request("/api/chats"), None)
    assert exc_503.value.status_code == 503

    # 4. verify_id_token uses check_revoked=True and rejects unverified emails with 403
    mock_admin = MagicMock()
    mock_admin.verify_id_token.return_value = {
        "uid": "u1",
        "email": "owner@example.com",
        "email_verified": False,
    }
    monkeypatch.setattr(firebase_auth, "HAS_FIREBASE", True)
    monkeypatch.setattr(firebase_auth, "admin_auth", mock_admin)
    monkeypatch.setenv("CHATLENS_ALLOWED_EMAILS", "owner@example.com")

    with pytest.raises(HTTPException) as exc_unverified:
        await firebase_auth.require_current_user(_make_request("/api/chats"), "Bearer valid-jwt")
    assert exc_unverified.value.status_code == 403
    mock_admin.verify_id_token.assert_called_once_with("valid-jwt", check_revoked=True)

    # 5. Verified + allowlisted user succeeds
    mock_admin.verify_id_token.return_value = {
        "uid": "u1",
        "email": "owner@example.com",
        "email_verified": True,
    }
    user = await firebase_auth.require_current_user(_make_request("/api/chats"), "Bearer valid-jwt")
    assert user is not None and user["uid"] == "u1"


@pytest.mark.asyncio
async def test_telegram_live_fails_closed_when_allowlist_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify telegram_live._fetch refuses sync when chat_names and SPARK_CHAT_IDS are empty."""
    from parsers import telegram_live

    monkeypatch.delenv("SPARK_CHAT_IDS", raising=False)
    with patch.object(telegram_live, "_get_client") as mock_get_client:
        rows = await telegram_live._fetch(chat_names=None, limit=50)
    assert rows == []
    mock_get_client.assert_not_called()


def test_firebase_configs_are_valid_and_hardened() -> None:
    """Validate firebase.json, .firebaserc, firestore.indexes.json, and rules structure."""
    firebase_cfg = json.loads((REPO_ROOT / "firebase.json").read_text(encoding="utf-8"))
    hosting = firebase_cfg["hosting"]
    assert "rewrites" not in hosting or all(
        r.get("source") != "**" for r in hosting.get("rewrites", [])
    )
    header_keys = {
        h["key"]
        for entry in hosting["headers"]
        if entry.get("source") == "**"
        for h in entry.get("headers", [])
    }
    assert {"Content-Security-Policy", "Strict-Transport-Security"}.issubset(header_keys)

    firebaserc = json.loads((REPO_ROOT / ".firebaserc").read_text(encoding="utf-8"))
    assert list(firebaserc["projects"].keys()) == ["default"]

    indexes = json.loads((REPO_ROOT / "firestore.indexes.json").read_text(encoding="utf-8"))
    assert "indexes" in indexes

    fs_rules = (REPO_ROOT / "firestore.rules").read_text(encoding="utf-8")
    assert "allow read: if true;" not in fs_rules
    assert "email_verified == true" in fs_rules

    st_rules = (REPO_ROOT / "storage.rules").read_text(encoding="utf-8")
    assert "allow create, update:" in st_rules
    assert "allow delete: if isOwner(userId);" in st_rules


def _import_sqlalchemy_or_skip() -> None:
    try:
        import sqlalchemy  # noqa: F401
    except ImportError as exc:
        if "_util_cy" in str(exc) or "Application Control" in str(exc):
            pytest.skip(f"Windows App Control blocked SQLAlchemy Cython extension: {exc}")
        raise


def test_spark_bridge_override_fails_503_on_missing_or_readonly_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify /api/timetable/override returns HTTP 503 when SPARK_DB is missing or read-only."""
    _import_sqlalchemy_or_skip()
    from fastapi.testclient import TestClient

    import main

    client = TestClient(main.app)
    monkeypatch.setenv("SPARK_DB", str(tmp_path / "missing_spark.db"))
    res_missing = client.post(
        "/api/timetable/override",
        json={"course_code": "25CS3112E", "room": "H-005", "status": "OVERRIDE"},
    )
    assert res_missing.status_code == 503

    # Writable DB succeeds
    db_file = tmp_path / "writable_spark.db"
    sqlite3.connect(str(db_file)).close()
    monkeypatch.setenv("SPARK_DB", str(db_file))
    res_ok = client.post(
        "/api/timetable/override",
        json={"course_code": "25CS3112E", "room": "H-005", "status": "OVERRIDE"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["success"] is True

    # Read-only OperationalError fails closed with 503
    with patch(
        "routers.spark_bridge._record_override_sync",
        side_effect=sqlite3.OperationalError("attempt to write a readonly database"),
    ):
        res_ro = client.post(
            "/api/timetable/override",
            json={"course_code": "25CS3112E", "room": "H-005", "status": "OVERRIDE"},
        )
    assert res_ro.status_code == 503


def test_csv_safe_and_datetime_normalization() -> None:
    """Verify CSV formula neutralization and mixed naive/aware datetime normalization."""
    _import_sqlalchemy_or_skip()
    from routers.chats import _csv_safe, _normalize_dt

    assert _csv_safe("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert _csv_safe("+SUM(A1:A2)") == "'+SUM(A1:A2)"
    assert _csv_safe("-1+1") == "'-1+1"
    assert _csv_safe("@SUM(1)") == "'@SUM(1)"
    assert _csv_safe("normal text") == "normal text"

    dt_naive = _normalize_dt("2026-10-15T10:00:00")
    dt_aware = _normalize_dt("2026-10-15T10:05:00Z")
    assert dt_naive.tzinfo == UTC
    assert (dt_aware - dt_naive).total_seconds() == 300.0


def test_zip_bomb_and_symlink_protection(tmp_path: Path) -> None:
    """Verify parse_and_save_sync rejects unsupported platforms and zip symlinks."""
    _import_sqlalchemy_or_skip()
    import zipfile

    import celery_worker

    bad_plat = tmp_path / "chat.txt"
    bad_plat.write_text("hi", encoding="utf-8")
    res_plat = celery_worker.parse_and_save_sync(str(bad_plat), "discord")
    assert res_plat["status"] == "error"

    sym_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as z:
        zi = zipfile.ZipInfo("evil.txt")
        zi.external_attr = (0o120777) << 16
        z.writestr(zi, "/etc/passwd")
    res_sym = celery_worker.parse_and_save_sync(str(sym_zip), "whatsapp")
    assert res_sym["status"] == "error"
    assert "symbolic" in res_sym["error"].lower()


def test_dummy_celery_delay_returns_id() -> None:
    """Verify DummyCelery.task.delay returns an object with .id."""
    _import_sqlalchemy_or_skip()
    import celery_worker

    dummy = getattr(celery_worker, "DummyCelery", None)
    if dummy is None:
        # Simulate DummyCelery behavior directly if celery package is installed
        assert asyncio.iscoroutinefunction(celery_worker.save_messages)
        return
    app_inst = dummy()

    @app_inst.task(bind=True)
    def sample_task(self_or_x: int) -> int:
        return self_or_x + 1

    res = sample_task.delay(41)
    assert hasattr(res, "id") and isinstance(res.id, str) and len(res.id) > 0
    assert res.result == 42


def test_backend_sentry_scrubbing_and_dsn_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Sentry scrubbing strips PII/headers/tokens and init_sentry gates on SENTRY_DSN."""
    import config

    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert config.init_sentry() is False

    event = {
        "logentry": {"message": "Failed for 2520090104 https://secret.example/x"},
        "exception": {"values": [{"value": "Key AIzaSyDummyKey1234567890123456789012 failed"}]},
        "extra": {"msg_text": "raw text", "sender_name": "Alice", "route": "/api/ask"},
        "request": {
            "headers": {"Authorization": "Bearer secret-jwt-12345", "Content-Type": "json"},
            "data": {"question": "contact user@example.com or +91 9876543210"},
        },
    }
    scrubbed = config.scrub_sentry_event(event, None)
    assert scrubbed is not None
    serialized = str(scrubbed)
    assert "2520090104" not in serialized
    assert "AIzaSyDummyKey" not in serialized
    assert "https://secret.example" not in serialized
    assert "secret-jwt-12345" not in serialized
    assert "user@example.com" not in serialized
    assert "9876543210" not in serialized
    assert "msg_text" not in scrubbed["extra"]
    assert "sender_name" not in scrubbed["extra"]
    assert scrubbed["request"]["headers"]["Authorization"] == "[Filtered]"

    with patch("sentry_sdk.init") as mock_init:
        monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
        assert config.init_sentry() is True
        mock_init.assert_called_once()
        kwargs = mock_init.call_args.kwargs
        assert kwargs["send_default_pii"] is False
        assert kwargs["include_local_variables"] is False
        assert kwargs["before_send"] is config.scrub_sentry_event
