import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from src.config import settings
from src.governance.audit import audit_logger
from src.notify.bot import bot
from src.utils import clock
from src.utils.deduplication import deduplicator


@pytest.fixture(autouse=True)
def prevent_telegram_network(monkeypatch: pytest.MonkeyPatch):
    """Ensure no test ever sends real network requests to Telegram API."""
    mock_resp = MagicMock()
    mock_resp.read.return_value = b'{"ok": true, "result": []}'
    mock_resp.__enter__.return_value = mock_resp

    orig_urlopen = urllib.request.urlopen

    def safe_urlopen(req, *args, **kwargs):
        url = getattr(req, "full_url", str(req))
        if "api.telegram.org" in url:
            return mock_resp
        return orig_urlopen(req, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", safe_urlopen)


@pytest.fixture(scope="session", autouse=True)
def ensure_frontend_out_fixture():
    """Ensure frontend/out has minimal static structure so E2E tests pass if not pre-built."""
    out_dir = Path("chatlens-v2/frontend/out")
    created = False
    if not out_dir.exists():
        created = True
        static_dir = out_dir / "_next" / "static" / "chunks"
        static_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text(
            "<!doctype html><html><head><title>ChatLens</title></head>"
            '<body><div id="root">ChatLens</div></body></html>',
            encoding="utf-8",
        )
        (static_dir / "main.js").write_text("console.log('chatlens');", encoding="utf-8")
        (static_dir / "main.css").write_text("body { margin: 0; }", encoding="utf-8")
    yield
    if created and out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolate_spark_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ensure every test runs with an isolated temporary SQLite database and offline defaults."""
    db_file = str(tmp_path / "spark_test.db")
    monkeypatch.setattr(settings, "spark_db", db_file)
    monkeypatch.setenv("SPARK_DB", db_file)
    deduplicator.db_path = db_file
    deduplicator._ensure_db()
    audit_logger.db_path = db_file
    audit_logger._ensure_schema()

    # Unconditionally isolate host .env settings and loopback proxy overrides
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setattr(settings, "owner_chat_id", 12345678)
    monkeypatch.setattr(settings, "bot_token", SecretStr("bot123:mock_test_token"))
    monkeypatch.setattr(settings, "google_sheet_id", "")
    monkeypatch.setattr(settings, "google_calendar_id", "primary")
    monkeypatch.setattr(settings, "erp_username", "")
    monkeypatch.setattr(settings, "erp_password", SecretStr(""))
    monkeypatch.setattr(bot, "token", "bot123:mock_test_token")
    monkeypatch.setattr(bot, "base_url", "https://api.telegram.org/botbot123:mock_test_token")

    yield
    deduplicator.db_path = None
    audit_logger.db_path = None


@pytest.fixture
def frozen_clock(monkeypatch):
    def _freeze(iso: str):
        fixed = datetime.fromisoformat(iso)
        monkeypatch.setattr(clock, "now_ist", lambda: fixed.astimezone(clock.IST))

    return _freeze


@pytest.fixture(scope="session", autouse=True)
def preserve_production_daemon():
    """Universal safety net: ensure the host daemon is never left terminated by test execution."""
    if sys.platform != "win32":
        yield
        return

    repo_root = Path(__file__).resolve().parent.parent
    run_daemon_script = repo_root / "scripts" / "run_daemon.ps1"

    def check_running() -> bool:
        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(run_daemon_script),
            "-Status",
        ]
        try:
            res = subprocess.run(  # noqa: S603, S607
                cmd, cwd=str(repo_root), capture_output=True, text=True, timeout=45, check=False
            )
            return res.returncode == 0 and "Daemon Process : RUNNING" in res.stdout
        except (subprocess.TimeoutExpired, Exception):
            return False

    was_running = check_running()
    yield
    if was_running and not check_running():
        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(run_daemon_script),
            "-Background",
        ]
        try:
            subprocess.run(  # noqa: S603, S607
                cmd, cwd=str(repo_root), capture_output=True, text=True, timeout=45, check=False
            )
        except (subprocess.TimeoutExpired, Exception):  # noqa: S110
            pass
