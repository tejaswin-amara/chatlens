# ChatLens Enterprise SPARK PA Daemon Permanent 24/7 Autostart Manager
# Registers ChatLens-PA-Daemon (AtLogOn + Continuous + auto-restart) and
# ChatLens-PA-HealthCheck (5-minute self-healing watchdog via scripts\watchdog.ps1),
# and removes legacy triple-redundant autostart entries (VBS, HKCU Run, ChatLens-SPARK-Watchdog).

[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$Status,
    [switch]$StartNow,
    [switch]$RemoveWatchdog
)

$ScriptDir = if ($PSScriptRoot) {
    $PSScriptRoot
} else {
    Split-Path -Parent $MyInvocation.MyCommand.Definition
}
$RepoRoot = if ($ScriptDir) { Split-Path -Parent $ScriptDir } else { (Get-Location).Path }
$ScriptPath = Join-Path $RepoRoot "scripts\run_daemon.ps1"
$WatchdogPath = Join-Path $RepoRoot "scripts\watchdog.ps1"
$TaskName = "ChatLens-PA-Daemon"
$HealthTaskName = "ChatLens-PA-HealthCheck"

# Legacy autostart entries cleaned up during install/uninstall
$StartupFolder = [Environment]::GetFolderPath("Startup")
$LegacyVbsPath = Join-Path $StartupFolder "ChatLens-SPARK-Daemon.vbs"
$LegacyRegistryKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$LegacyRegistryValueName = "ChatLens-SPARK-Daemon"
$LegacyTaskName = "ChatLens-SPARK-Watchdog"

function Remove-LegacyAutostart {
    if (Test-Path $LegacyVbsPath) {
        Remove-Item $LegacyVbsPath -Force -ErrorAction SilentlyContinue
        Write-Host "[+] Removed legacy Startup folder launcher ($LegacyVbsPath)." -ForegroundColor Green
    }

    $RegEntry = Get-ItemProperty -Path $LegacyRegistryKey -Name $LegacyRegistryValueName -ErrorAction SilentlyContinue
    if ($RegEntry) {
        Remove-ItemProperty -Path $LegacyRegistryKey -Name $LegacyRegistryValueName -ErrorAction SilentlyContinue
        Write-Host "[+] Removed legacy HKCU Run registry entry ($LegacyRegistryValueName)." -ForegroundColor Green
    }

    $LegacyTask = Get-ScheduledTask -TaskName $LegacyTaskName -ErrorAction SilentlyContinue
    if ($LegacyTask) {
        Unregister-ScheduledTask -TaskName $LegacyTaskName -Confirm:$false -ErrorAction SilentlyContinue
        schtasks.exe /delete /tn "$LegacyTaskName" /f 2>&1 | Out-Null
        Write-Host "[+] Removed legacy Scheduled Task ($LegacyTaskName)." -ForegroundColor Green
    }
}

if ($Status) {
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host "  ChatLens PA Daemon Autostart Status     " -ForegroundColor Cyan
    Write-Host "==========================================" -ForegroundColor Cyan

    $TaskObj = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $TaskObj) {
        Write-Host "  Scheduled Task ($TaskName) : Not Installed" -ForegroundColor Gray
    } else {
        $TaskActive = [bool]($TaskObj.State -ne "Disabled")
        Write-Host "  Scheduled Task ($TaskName) : $($TaskObj.State)" -ForegroundColor $(if ($TaskActive) { "Green" } else { "Red" })
    }

    $HealthTaskObj = Get-ScheduledTask -TaskName $HealthTaskName -ErrorAction SilentlyContinue
    if (-not $HealthTaskObj) {
        Write-Host "  Scheduled Task ($HealthTaskName) : Not Installed" -ForegroundColor Gray
    } else {
        $HealthTaskActive = [bool]($HealthTaskObj.State -ne "Disabled")
        Write-Host "  Scheduled Task ($HealthTaskName) : $($HealthTaskObj.State)" -ForegroundColor $(if ($HealthTaskActive) { "Green" } else { "Red" })
    }

    $VbsExists = Test-Path $LegacyVbsPath
    $RegExists = [bool](Get-ItemProperty -Path $LegacyRegistryKey -Name $LegacyRegistryValueName -ErrorAction SilentlyContinue).$LegacyRegistryValueName
    $LegacyTaskExists = [bool](Get-ScheduledTask -TaskName $LegacyTaskName -ErrorAction SilentlyContinue)
    Write-Host "  Legacy Startup VBS  : $VbsExists" -ForegroundColor $(if ($VbsExists) { "Yellow" } else { "Gray" })
    Write-Host "  Legacy HKCU Run     : $RegExists" -ForegroundColor $(if ($RegExists) { "Yellow" } else { "Gray" })
    Write-Host "  Legacy Watchdog Task: $LegacyTaskExists" -ForegroundColor $(if ($LegacyTaskExists) { "Yellow" } else { "Gray" })

    & powershell -NoProfile -ExecutionPolicy Bypass -File "$ScriptPath" -Status
    exit 0
}

if ($RemoveWatchdog) {
    Write-Host "[*] Removing legacy Windows Scheduled Watchdog Task..." -ForegroundColor Cyan
    Unregister-ScheduledTask -TaskName $LegacyTaskName -Confirm:$false -ErrorAction SilentlyContinue
    schtasks.exe /delete /tn "$LegacyTaskName" /f 2>&1 | Out-Null
    Write-Host "[+] Removed legacy Windows Scheduled Watchdog Task ($LegacyTaskName)." -ForegroundColor Green
    exit 0
}

if ($Uninstall) {
    Write-Host "[*] Removing ChatLens PA Daemon autostart..." -ForegroundColor Cyan
    if (Get-ScheduledTask -TaskName $HealthTaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $HealthTaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $HealthTaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "[+] Removed Scheduled Task ($HealthTaskName)." -ForegroundColor Green
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "[+] Removed Scheduled Task ($TaskName)." -ForegroundColor Green
    }
    Remove-LegacyAutostart

    # Also stop running daemon
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$ScriptPath" -Stop
    Write-Host "[+] Daemon autostart uninstalled successfully." -ForegroundColor Green
    exit 0
}

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  Configuring ChatLens PA Daemon Scheduled Task Autostart " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Remove any legacy triple-redundant autostart entries
Remove-LegacyAutostart

# 2. Register ChatLens-PA-Daemon Scheduled Task with -Continuous supervisor loop
# ponytail: local PC daemon pauses during Windows sleep; upgrade to Cloudflare Workers
# webhook (@cloudflare/think/messengers/telegram) when sleep-independent 24/7 uptime is needed.
$ActionArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ScriptPath`" -LogToFile -Continuous"
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ActionArgs -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Write-Host "[+] Registered Windows Scheduled Task ($TaskName, AtLogOn, Continuous, RestartCount=3, battery-safe)." -ForegroundColor Green

# 3. Register ChatLens-PA-HealthCheck (5-minute self-healing watchdog)
$HealthActionArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$WatchdogPath`" -Quiet"
$HealthAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $HealthActionArgs -WorkingDirectory $RepoRoot
$HealthTriggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)
$HealthTriggerRepeat.Repetition.StopAtDurationEnd = $false
$HealthSettings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 3) `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $HealthTaskName -Action $HealthAction -Trigger $HealthTriggerRepeat -Settings $HealthSettings -Force | Out-Null
Write-Host "[+] Registered Windows Scheduled Task ($HealthTaskName, every 5 min, battery-safe)." -ForegroundColor Green

# 4. Clear any stale halt2 sentinel and start the daemon task now
$Halt2File = Join-Path $RepoRoot "logs\spark_daemon.halt2"
if (Test-Path $Halt2File) {
    Remove-Item -Path $Halt2File -Force -ErrorAction SilentlyContinue
}
Write-Host "[*] Starting $TaskName..." -ForegroundColor Cyan
Start-ScheduledTask -TaskName $TaskName

Start-Sleep -Seconds 3
& powershell -NoProfile -ExecutionPolicy Bypass -File "$ScriptPath" -Status
