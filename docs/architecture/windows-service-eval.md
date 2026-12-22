# ADR Candidate Evaluation: Windows Service Wrapper (`winsw`) vs. PowerShell Supervisor

- **Date**: 2026-12-18
- **Status**: Informational Evaluation (`scripts/run_daemon.ps1` + `scripts/watchdog.ps1` retained)
- **Scope**: 24/7 SPARK PA daemon supervision on Windows (`Invariant 8`)

## Context
The SPARK PA daemon runs as a headless 24/7 Python process (`python -m src.main`) on Windows via `scripts/run_daemon.ps1` and a 2-minute Task Scheduler watchdog (`scripts/watchdog.ps1`). Exit code `0` means clean shutdown, exit code `2` means unrecoverable config/auth failure (must NOT restart), and any other non-zero exit code triggers backoff restart.

## Options Compared

| Criterion | Option 1 (Current): PowerShell Supervisor + `watchdog.ps1` | Option 2: `winsw/winsw` XML Windows Service Wrapper |
|---|---|---|
| **Binary / Supply Chain** | Zero external binaries; plain text `.ps1` checked by Ruff/tests | Requires downloading/pinning `WinSW-x64.exe` (~2 MB binary outside PyPI/uv) |
| **Exit Code `2` Halt (`Invariant 8`)** | Enforced via `logs/spark_daemon.halt2` sentinel + `run_daemon.ps1` break | Supported natively via `<onfailure action="none" exitcode="2"/>` + `<onfailure action="restart"/>` |
| **Log Rotation** | Built-in `>10 MB` `.1` rotation in `scripts/run_daemon.ps1` | Built-in `<log mode="roll-by-size">` |
| **Privileges / CI Testing** | User-space (no Administrator/SCM install required); directly tested by `tests/test_run_daemon.py` & `tests/test_adversarial_undo_watchdog.py` | Requires LocalSystem/Administrator SCM registration; harder to unit-test in CI |
| **Windows App Control (`os error 4551`)** | `powershell.exe` is OS-signed and permitted | Unsigned/third-party `.exe` can be blocked by Windows App Control unless signed/allowlisted |

## Recommendation
**Retain Option 1 (`scripts/run_daemon.ps1` + `scripts/watchdog.ps1`)** for user-space Windows execution under Ponytail minimalism: it requires zero external unsigned binaries, avoids Windows App Control blocks, already implements exit code `2` halt protection (`logs/spark_daemon.halt2`) and 10 MB log rotation, and is covered by automated supervisor tests. Revisit `winsw/winsw` only if deploying to a managed Windows Server requiring Session 0 Service Control Manager (SCM) startup without user logon.
