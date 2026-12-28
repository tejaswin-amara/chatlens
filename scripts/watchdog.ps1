# ChatLens SPARK 24/7 Autonomous Watchdog & Health Guardian
# Periodically executed by Windows Task Scheduler (ChatLens-PA-HealthCheck, every 5 minutes)
# Inspects daemon process, database integrity, and heartbeat/poll freshness.
# Automatically resurrects the daemon via ChatLens-PA-Daemon (or -Background fallback).

[CmdletBinding()]
param(
    [switch]$ForceRestart,
    [switch]$Quiet
)

$ScriptDir = Split-Path -Parent $PSCommandPath
if (-not $ScriptDir) {
    $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
}
$RepoRoot = if ($ScriptDir) { Split-Path -Parent $ScriptDir } else { (Get-Location).Path }
Set-Location $RepoRoot

$DaemonScript = Join-Path $RepoRoot "scripts\run_daemon.ps1"
$LogFile = Join-Path $RepoRoot "logs\watchdog.log"
$Halt2File = Join-Path $RepoRoot "logs\spark_daemon.halt2"
$Timestamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")

function Rotate-LogIfOversized {
    param(
        [string]$Path,
        [long]$MaxBytes = 10485760
    )
    if ((Test-Path $Path) -and ((Get-Item $Path).Length -gt $MaxBytes)) {
        Move-Item -Path $Path -Destination "$Path.1" -Force -ErrorAction SilentlyContinue
    }
}

if (-not (Test-Path "logs")) {
    New-Item -ItemType Directory -Path "logs" -Force | Out-Null
}

# 1. Run official HealthCheck first so a live healthy daemon is never masked by stale halt2
$HealthOutput = & powershell -NoProfile -ExecutionPolicy Bypass -File "$DaemonScript" -HealthCheck 2>&1
$HealthExit = $LASTEXITCODE

if ($HealthExit -eq 0 -and (-not $ForceRestart)) {
    if (Test-Path $Halt2File) {
        Remove-Item -Path $Halt2File -Force -ErrorAction SilentlyContinue
    }
    if (-not $Quiet) {
        Write-Host "[$Timestamp] [WATCHDOG] OK: $HealthOutput" -ForegroundColor Green
    }
    exit 0
}

# 2. Respect exit-code-2 halt sentinel when unhealthy/stopped (Invariant 8)
if (Test-Path $Halt2File) {
    $HaltMsg = "[$Timestamp] [WATCHDOG] Halt sentinel ($Halt2File) detected after exit code 2. Aborting resurrection."
    Write-Host $HaltMsg -ForegroundColor Red
    Rotate-LogIfOversized -Path $LogFile
    $HaltMsg | Out-File -FilePath $LogFile -Append -Encoding utf8
    exit 2
}

# 3. HealthCheck failed or ForceRestart requested - Resurrect daemon!
$LogMsg = "[$Timestamp] [WATCHDOG] Daemon unhealthy or stopped (code $HealthExit). Resurrecting daemon..."
Write-Host $LogMsg -ForegroundColor Yellow
Rotate-LogIfOversized -Path $LogFile
$LogMsg | Out-File -FilePath $LogFile -Append -Encoding utf8

# Ensure stale PID file or dead processes are cleaned
& powershell -NoProfile -ExecutionPolicy Bypass -File "$DaemonScript" -Stop 2>&1 | Out-Null
Start-Sleep -Seconds 1

# Relaunch via ChatLens-PA-Daemon Scheduled Task so Task Scheduler stays the single process owner
$TaskName = "ChatLens-PA-Daemon"
$DaemonTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($DaemonTask -and $DaemonTask.State -ne "Disabled") {
    Start-ScheduledTask -TaskName $TaskName
} else {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$DaemonScript" -Background
}

Start-Sleep -Seconds 3
$VerifyOutput = & powershell -NoProfile -ExecutionPolicy Bypass -File "$DaemonScript" -Status
"[$Timestamp] [WATCHDOG] Resurrected: $VerifyOutput" | Out-File -FilePath $LogFile -Append -Encoding utf8
Write-Host "[$Timestamp] [WATCHDOG] Daemon resurrected successfully." -ForegroundColor Green
exit 0
