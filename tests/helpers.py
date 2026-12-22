"""Shared offline test helpers for SQLAlchemy async mocks and PowerShell supervisor harnesses."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_DAEMON_SCRIPT = REPO_ROOT / "scripts" / "run_daemon.ps1"


class AsyncSessionMock:
    """Async wrapper around a synchronous SQLAlchemy Session for offline testing."""

    def __init__(self, sync_session: Session) -> None:
        self._s = sync_session
        self.bind = sync_session.bind

    async def execute(self, stmt: Any) -> Any:
        return self._s.execute(stmt)

    async def scalar(self, stmt: Any) -> Any:
        return self._s.scalar(stmt)

    async def commit(self) -> None:
        self._s.commit()

    async def rollback(self) -> None:
        self._s.rollback()

    async def close(self) -> None:
        pass


def create_in_memory_backend_overrides(base_metadata: Any) -> tuple[Any, Any, Any]:
    """Build an isolated StaticPool SQLite engine plus FastAPI/Celery async session overrides."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    base_metadata.create_all(engine)
    db_lock = threading.Lock()

    def override_get_db() -> Generator[AsyncSessionMock, None, None]:
        with db_lock:
            session = Session(engine)
            try:
                yield AsyncSessionMock(session)
            finally:
                session.close()

    @asynccontextmanager
    async def override_async_session_local():
        with db_lock:
            session = Session(engine)
            try:
                yield AsyncSessionMock(session)
            finally:
                session.close()

    return engine, override_get_db, override_async_session_local


def run_ps_script(
    args: list[str],
    timeout: float = 30.0,
    script_path: Path = RUN_DAEMON_SCRIPT,
) -> subprocess.CompletedProcess[str]:
    """Execute a repository PowerShell script with execution policy bypass."""
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        *args,
    ]
    return subprocess.run(  # noqa: S603, S607
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def run_ps_command(command: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    """Execute an inline PowerShell command in the repository root."""
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        command,
    ]
    return subprocess.run(  # noqa: S603, S607
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def wait_for_daemon_running(
    proc: subprocess.Popen[Any] | None = None,
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    """Poll run_daemon.ps1 -Status until the target daemon PID is reported RUNNING."""
    deadline = time.time() + timeout
    last_res = None
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"Child process exited prematurely with code {proc.returncode}")
        res = run_ps_script(["-Status"])
        last_res = res
        if res.returncode == 0 and "Daemon Process : RUNNING" in res.stdout:
            if proc is None or str(proc.pid) in res.stdout:
                return res
        time.sleep(0.1)
    stdout_snip = last_res.stdout if last_res else "None"
    pid_info = f"Process {proc.pid}" if proc is not None else "Daemon process"
    raise TimeoutError(
        f"{pid_info} did not become visible to supervisor within {timeout}s.\n"
        f"Last status:\n{stdout_snip}"
    )


def preserve_daemon_lifecycle_fixture() -> Generator[None, None, None]:
    """Preserve and restore a pre-existing host daemon across supervisor test modules."""
    if sys.platform != "win32":
        yield
        return
    status_proc = run_ps_script(["-Status"])
    was_running = "RUNNING" in status_proc.stdout
    yield
    if was_running:
        run_ps_script(["-Background"])
