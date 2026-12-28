"""Unit and integration tests for PowerShell daemon runner and healthcheck logic.

Tests scripts/run_daemon.ps1 and F3.1-F3.3 requirements:
- PowerShell 5.1 syntax and parameter compatibility.
- Single-instance detection with Get-CimInstance Win32_Process (no Get-Process.CommandLine).
- Parameters: -Background, -HealthCheck, -Status, -Stop.
- HealthCheck validation: running process, SQLite integrity, heartbeat freshness (< 180s).
- Exit code 2 halt2 sentinel protocol for run_daemon.ps1 and watchdog.ps1.
- Startup debounce unit tests for src.main.should_send_startup_notify.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.utils.deduplication import MessageDeduplicator
from tests.helpers import (
    preserve_daemon_lifecycle_fixture,
    run_ps_command,
    run_ps_script,
    wait_for_daemon_running,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "run_daemon.ps1"
WATCHDOG_SCRIPT = REPO_ROOT / "scripts" / "watchdog.ps1"
HALT2_FILE = REPO_ROOT / "logs" / "spark_daemon.halt2"

# Skip PowerShell execution tests on non-Windows platforms and serialize across xdist
pytestmark = [
    pytest.mark.skipif(
        sys.platform != "win32",
        reason="PowerShell supervisor tests are specific to Windows environments",
    ),
    pytest.mark.xdist_group("spark_supervisor"),
    pytest.mark.timeout(120),
]


@pytest.fixture(scope="module", autouse=True)
def preserve_daemon_lifecycle():
    """Ensure the production daemon is safely preserved and restored after tests finish."""
    yield from preserve_daemon_lifecycle_fixture()


# ==============================================================================
# 1. Script Syntax & AST Compatibility Tests
# ==============================================================================


def test_run_daemon_syntax_valid_powershell_5_1():
    """Verify scripts/run_daemon.ps1 parses cleanly under PowerShell 5.1 AST."""
    ps_code = f"""
    $errors = $null
    $tokens = $null
    [System.Management.Automation.Language.Parser]::ParseFile(
        '{str(SCRIPT_PATH).replace("\\", "\\\\")}',
        [ref]$tokens,
        [ref]$errors
    )
    if ($errors -and $errors.Count -gt 0) {{
        $errors | ForEach-Object {{ Write-Error $_.Message }}
        exit 1
    }} else {{
        Write-Output "SYNTAX_OK"
        exit 0
    }}
    """
    res = run_ps_command(ps_code)
    assert res.returncode == 0, f"PowerShell parse errors:\n{res.stderr}"
    assert "SYNTAX_OK" in res.stdout


def test_run_daemon_strict_process_matching():
    """Verify run_daemon.ps1 matches `-m src.main` and ignores unrelated `src.main` args."""
    decoy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(15)", "pytest_decoy_src.main"],
        cwd=str(REPO_ROOT),
    )
    target = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        res = wait_for_daemon_running(target)
        assert str(target.pid) in res.stdout
        assert str(decoy.pid) not in res.stdout
    finally:
        decoy.kill()
        decoy.wait()
        target.kill()
        target.wait()


def test_run_daemon_parameters_defined():
    """Verify parameters -Background, -HealthCheck, -Status, -Stop, -Backoff are defined."""
    ps_code = f"""
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        '{str(SCRIPT_PATH).replace("\\", "\\\\")}',
        [ref]$null,
        [ref]$null
    )
    $params = $ast.ParamBlock.Parameters | ForEach-Object {{ $_.Name.VariablePath.UserPath }}
    $expected = @("Background", "HealthCheck", "Status", "Stop", "Backoff", "Database")
    foreach ($p in $expected) {{
        if ($params -notcontains $p) {{
            Write-Error "Missing parameter: $p"
            exit 1
        }}
    }}
    Write-Output "PARAMS_OK"
    exit 0
    """
    res = run_ps_command(ps_code)
    assert res.returncode == 0, f"Parameter check failed:\n{res.stderr}"
    assert "PARAMS_OK" in res.stdout


# ==============================================================================
# 2. -Status Action Tests
# ==============================================================================


def test_status_when_daemon_stopped():
    """Verify -Status returns exit 0 and reports STOPPED when no daemon is active."""
    run_ps_script(["-Stop"])
    res = run_ps_script(["-Status"])
    assert res.returncode == 0
    assert "ChatLens PA Daemon Status" in res.stdout
    assert "Daemon Process : STOPPED" in res.stdout
    assert "Database Path" in res.stdout


def test_status_when_daemon_running():
    """Verify -Status returns exit 0 and reports RUNNING with PID when daemon is active."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        res = wait_for_daemon_running(proc)
        assert res.returncode == 0
        assert "ChatLens PA Daemon Status" in res.stdout
        assert "Daemon Process : RUNNING" in res.stdout
        assert str(proc.pid) in res.stdout
    finally:
        proc.kill()
        proc.wait()


# ==============================================================================
# 3. -Stop Action Tests
# ==============================================================================


def test_stop_when_no_process_running():
    """Verify -Stop handles clean state gracefully without error."""
    res = run_ps_script(["-Stop"])
    assert res.returncode == 0
    assert (
        "No running ChatLens daemon process found" in res.stdout
        or "stopped successfully" in res.stdout
    )


def test_stop_terminates_running_process():
    """Verify -Stop finds and terminates running python daemon process gracefully."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time, pathlib; stop = pathlib.Path('logs/spark_daemon.stop'); "
            "[time.sleep(0.05) for _ in range(600) if not stop.exists()]",
            "-m",
            "src.main",
        ],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        assert proc.poll() is None  # Process is running

        res = run_ps_script(["-Stop"])
        assert res.returncode == 0
        assert "stopped successfully" in res.stdout

        # Verify process was terminated
        stopped = False
        for _ in range(30):
            if proc.poll() is not None:
                stopped = True
                break
            time.sleep(0.05)
        assert stopped, "Daemon process was not stopped by -Stop"
    finally:
        if proc.poll() is None:
            proc.kill()


def test_stop_force_kill_when_unresponsive():
    """Verify -Stop force-terminates when daemon ignores graceful stop file."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        assert proc.poll() is None

        # Use -GraceTimeout 1 to quickly exercise the force-kill fallback
        res = run_ps_script(["-Stop", "-GraceTimeout", "1"])
        assert res.returncode == 0
        assert "stopped successfully" in res.stdout
        assert "terminating remaining processes" in res.stdout

        stopped = False
        for _ in range(30):
            if proc.poll() is not None:
                stopped = True
                break
            time.sleep(0.05)
        assert stopped, "Unresponsive daemon was not force-terminated"
    finally:
        if proc.poll() is None:
            proc.kill()


def test_stop_removes_pid_file(tmp_path):
    """Verify -Stop removes logs/spark_daemon.pid."""
    logs_dir = REPO_ROOT / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    pid_file = logs_dir / "spark_daemon.pid"
    pid_file.write_text("999999", encoding="ascii")

    res = run_ps_script(["-Stop"])
    assert res.returncode == 0
    assert not pid_file.exists(), "PID file was not cleaned up by -Stop"


# ==============================================================================
# 4. -HealthCheck Action Tests
# ==============================================================================


def test_healthcheck_fails_when_daemon_stopped():
    """Health check must exit 1 when python daemon is not running."""
    res = run_ps_script(["-HealthCheck"])
    assert res.returncode == 1
    assert "Health check failed: ChatLens daemon python process is not running" in res.stdout


def test_healthcheck_fails_when_database_missing(tmp_path):
    """Health check must exit 1 when specified database does not exist."""
    missing_db = tmp_path / "missing.db"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(missing_db)])
        assert res.returncode == 1
        assert "does not exist" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_fails_when_database_corrupted(tmp_path):
    """Health check must exit 1 when SQLite integrity check fails."""
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"not a valid sqlite database file header garbage")

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(corrupt_db)])
        assert res.returncode == 1
        assert "integrity check failed" in res.stdout.lower() or "error" in res.stdout.lower()
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_fails_when_heartbeat_missing(tmp_path):
    """Health check must exit 1 when meta table has no heartbeat or startup timestamp."""
    test_db = tmp_path / "empty_meta.db"
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 1
        assert "stale or missing" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_fails_when_heartbeat_stale(tmp_path):
    """Health check must exit 1 when heartbeat timestamp is older than 180s."""
    test_db = tmp_path / "stale_meta.db"
    stale_ts = str(time.time() - 300)  # > 180s
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_heartbeat', ?)", (stale_ts,))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 1
        assert "stale or missing" in res.stdout
        assert "STALE" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_passes_when_heartbeat_fresh(tmp_path):
    """Health check must exit 0 when daemon is running, DB intact, and heartbeat < 180s."""
    test_db = tmp_path / "fresh_meta.db"
    fresh_ts = str(time.time() - 45)  # 45s ago
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_heartbeat', ?)", (fresh_ts,))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 0
        assert "Health check passed" in res.stdout
        assert "FRESH" in res.stdout
        assert "last_heartbeat" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_passes_with_fresh_startup_notify_ts(tmp_path):
    """Health check must pass using last_startup_notify_ts if heartbeat hasn't run yet."""
    test_db = tmp_path / "startup_fresh.db"
    fresh_ts = str(time.time() - 30)  # 30s ago
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_startup_notify_ts', ?)", (fresh_ts,))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 0
        assert "Health check passed" in res.stdout
        assert "FRESH" in res.stdout
        assert "last_startup_notify_ts" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_selects_most_recent_timestamp(tmp_path):
    """Health check selects the most recent of startup vs heartbeat timestamps."""
    test_db = tmp_path / "dual_ts.db"
    old_startup = str(time.time() - 3600)  # 1 hour ago
    fresh_heartbeat = str(time.time() - 60)  # 1 min ago
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_startup_notify_ts', ?)", (old_startup,))
    conn.execute("INSERT INTO meta VALUES ('last_heartbeat', ?)", (fresh_heartbeat,))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 0
        assert "Health check passed" in res.stdout
        assert "last_heartbeat" in res.stdout
    finally:
        proc.kill()
        proc.wait()


# ==============================================================================
# 5. -Background Action Tests
# ==============================================================================


def test_background_duplicate_suppression():
    """Verify -Background suppresses launch if a daemon process is already running."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-Background"])
        assert res.returncode == 0
        assert "already running with PID" in res.stdout
        assert "Exiting duplicate" in res.stdout
    finally:
        proc.kill()
        proc.wait()


# ==============================================================================
# 6. Startup Debounce & SQLite Meta Table Unit Tests (F3.1 - F3.2)
# ==============================================================================


def test_meta_table_crud_and_concurrency(tmp_path):
    """Verify MessageDeduplicator meta_get and meta_set CRUD functionality."""
    db_path = str(tmp_path / "meta_test.db")
    dedup = MessageDeduplicator(db_path=db_path)

    # Initial state is None
    assert dedup.meta_get("last_startup_notify_ts") is None

    # Set value
    now_ts = "1792736174.5"
    dedup.meta_set("last_startup_notify_ts", now_ts)
    assert dedup.meta_get("last_startup_notify_ts") == now_ts

    # Update value
    new_ts = "1792737074.5"
    dedup.meta_set("last_startup_notify_ts", new_ts)
    assert dedup.meta_get("last_startup_notify_ts") == new_ts


@pytest.mark.timeout(90)
@pytest.mark.xdist_group("spark_supervisor")
def test_supervisor_exit_code_2_writes_halt2_sentinel():
    """Supervisor must write logs/spark_daemon.halt2 on exit code 2 and watchdog must abort."""
    stop_marker = REPO_ROOT / "logs" / "spark_daemon.stop"
    run_ps_script(["-Stop"])
    try:
        ps_test = """
        function Get-CimInstance { return $null }
        function uv {
            $global:LASTEXITCODE = 2
        }
        & .\\scripts\\run_daemon.ps1 -Backoff 1
        """
        res = run_ps_command(ps_test, timeout=30)
        assert res.returncode == 0
        assert "exit code 2" in res.stdout
        assert HALT2_FILE.exists(), "run_daemon.ps1 did not create spark_daemon.halt2 on exit 2"

        wd_res = run_ps_script([], timeout=30, script_path=WATCHDOG_SCRIPT)
        assert wd_res.returncode == 2
        assert "Halt sentinel" in wd_res.stdout
    finally:
        run_ps_script(["-Stop"])
        HALT2_FILE.unlink(missing_ok=True)
        stop_marker.unlink(missing_ok=True)


def test_debounce_evaluation_scenarios(tmp_path, monkeypatch):
    """Direct unit test for src.main.should_send_startup_notify."""
    from src.main import should_send_startup_notify

    db_path = str(tmp_path / "debounce_logic.db")
    dedup = MessageDeduplicator(db_path=db_path)
    monkeypatch.setattr("src.utils.deduplication.deduplicator", dedup)

    t0 = 1000000.0

    # 1. First boot -> notification allowed
    assert should_send_startup_notify(t0, debounce_seconds=900.0) is True
    dedup.meta_set("last_startup_notify_ts", str(t0))

    # 2. Rapid restart after 60s (< 900s) -> notification suppressed
    assert should_send_startup_notify(t0 + 60, debounce_seconds=900.0) is False

    # 3. Restart at 899s (< 900s) -> notification suppressed
    assert should_send_startup_notify(t0 + 899, debounce_seconds=900.0) is False

    # 4. Restart at 900s (boundary) -> notification allowed
    assert should_send_startup_notify(t0 + 900, debounce_seconds=900.0) is True

    # 5. Restart at 901s (> 900s) -> notification allowed
    assert should_send_startup_notify(t0 + 901, debounce_seconds=900.0) is True
    dedup.meta_set("last_startup_notify_ts", str(t0 + 901))

    # 6. Corrupted timestamp recovery
    dedup.meta_set("last_startup_notify_ts", "corrupt_garbage_not_a_float")
    assert should_send_startup_notify(t0 + 950, debounce_seconds=900.0) is True


def test_healthcheck_fails_when_bot_poll_stale(tmp_path):
    """Health check must exit 1 with STALE_POLL when heartbeat is fresh but poll ts > 180s."""
    test_db = tmp_path / "stale_poll_meta.db"
    now = time.time()
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_heartbeat', ?)", (str(now - 10),))
    conn.execute("INSERT INTO meta VALUES ('last_bot_poll_ok_ts', ?)", (str(now - 300),))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 1
        assert "STALE_POLL" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_healthcheck_passes_when_heartbeat_and_poll_fresh(tmp_path):
    """Health check must exit 0 when both last_heartbeat and last_bot_poll_ok_ts < 180s."""
    test_db = tmp_path / "fresh_both_meta.db"
    now = time.time()
    conn = sqlite3.connect(test_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('last_heartbeat', ?)", (str(now - 10),))
    conn.execute("INSERT INTO meta VALUES ('last_bot_poll_ok_ts', ?)", (str(now - 15),))
    conn.commit()
    conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "-m", "src.main"],
        cwd=str(REPO_ROOT),
    )
    try:
        wait_for_daemon_running(proc)
        res = run_ps_script(["-HealthCheck", "-Database", str(test_db)])
        assert res.returncode == 0
        assert "Health check passed" in res.stdout
        assert "FRESH" in res.stdout
        assert "last_bot_poll_ok_ts" in res.stdout
    finally:
        proc.kill()
        proc.wait()


def test_autostart_and_watchdog_syntax_and_contracts():
    """Verify register_autostart.ps1 and watchdog.ps1 parse under PS 5.1 AST and match contract."""
    register_script = REPO_ROOT / "scripts" / "register_autostart.ps1"
    for script in (register_script, WATCHDOG_SCRIPT):
        escaped = str(script).replace("\\", "\\\\")
        ps_code = f"""
        $errors = $null
        $tokens = $null
        [System.Management.Automation.Language.Parser]::ParseFile(
            '{escaped}',
            [ref]$tokens,
            [ref]$errors
        ) | Out-Null
        if ($errors -and $errors.Count -gt 0) {{
            $errors | ForEach-Object {{ Write-Error $_.Message }}
            exit 1
        }}
        Write-Output "SYNTAX_OK"
        """
        res = run_ps_command(ps_code)
        assert res.returncode == 0, f"Parse errors in {script.name}:\n{res.stderr}"
        assert "SYNTAX_OK" in res.stdout

    reg_text = register_script.read_text(encoding="utf-8")
    assert "-Continuous" in reg_text
    assert "ChatLens-PA-HealthCheck" in reg_text
    assert "StopAtDurationEnd = $false" in reg_text

    wd_text = WATCHDOG_SCRIPT.read_text(encoding="utf-8")
    assert '$TaskName = "ChatLens-PA-Daemon"' in wd_text
    assert "Start-ScheduledTask -TaskName $TaskName" in wd_text
    assert wd_text.index("-HealthCheck") < wd_text.index("Test-Path $Halt2File")
