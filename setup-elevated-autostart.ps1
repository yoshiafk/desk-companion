param(
    [switch]$Uninstall,
    [string]$TaskName = "DeskCompanionServer"
)

$ErrorActionPreference = "Stop"

# Re-launch elevated once if not already Administrator
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -TaskName `"$TaskName`""
    if ($Uninstall) { $argList += " -Uninstall" }
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argList
    exit 0
}

function Convert-MappedDriveToUnc {
    param([string]$Path)
    if ($Path -match "^([A-Za-z]):\\(.*)$") {
        $driveLetter = $Matches[1]
        $rest = $Matches[2]
        $psDrive = Get-PSDrive -Name $driveLetter -ErrorAction SilentlyContinue
        if ($psDrive -and $psDrive.DisplayRoot -and $psDrive.DisplayRoot.StartsWith("\\")) {
            return Join-Path $psDrive.DisplayRoot $rest
        }
    }
    return $Path
}

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[OK] Removed scheduled task '$TaskName'." -ForegroundColor Green
    } else {
        Write-Host "[INFO] Scheduled task '$TaskName' was not found." -ForegroundColor Yellow
    }
    Start-Sleep -Seconds 2
    exit 0
}

$Root = Split-Path -Parent $PSCommandPath
$PcServer = Convert-MappedDriveToUnc (Join-Path $Root "pc-server")
$PythonW = Join-Path $PcServer ".venv-win\Scripts\pythonw.exe"
$MainPy = Join-Path $PcServer "main.py"

# Fallback UNC path when elevated token cannot resolve per-user mapped drive Z:
if (-not (Test-Path $PythonW) -and $PcServer -match "^[A-Za-z]:\\home\\(.+)$") {
    $uncCandidate = "\\wsl.localhost\Ubuntu\home\$($Matches[1])"
    if (Test-Path (Join-Path $uncCandidate ".venv-win\Scripts\pythonw.exe")) {
        $PcServer = $uncCandidate
        $PythonW = Join-Path $PcServer ".venv-win\Scripts\pythonw.exe"
        $MainPy = Join-Path $PcServer "main.py"
    }
}

if (-not (Test-Path $PythonW)) {
    throw "Could not find pythonw.exe at: $PythonW"
}
if (-not (Test-Path $MainPy)) {
    throw "Could not find main.py at: $MainPy"
}

# 1. Remove duplicate non-elevated Startup shortcut if present
$startupCmd = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\DeskCompanion.cmd"
if (Test-Path $startupCmd) {
    Remove-Item $startupCmd -Force
    Write-Host "[OK] Removed old non-elevated Startup shortcut." -ForegroundColor Green
}

# 2. Stop any currently running non-elevated pc-server instances so port 8765 is free
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -match "desk-companion" -and $_.CommandLine -match "main\.py" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
Start-Sleep -Milliseconds 600

# 3. Register elevated interactive logon scheduled task
$action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$MainPy`"" -WorkingDirectory $PcServer
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$trigger.Delay = "PT3S"
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $taskPrincipal `
    -Settings $settings `
    -Description "Desk Companion PC Server (runs elevated at logon for zero-UAC window restore and launch)" `
    -Force | Out-Null

# 4. Start immediately and verify /health
Start-ScheduledTask -TaskName $TaskName
$ok = $false
for ($i = 0; $i -lt 12; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $res = Invoke-RestMethod -Uri "http://127.0.0.1:8765/health" -TimeoutSec 2
        if ($res.status -eq "ok") {
            $ok = $true
            break
        }
    } catch {}
}

if ($ok) {
    Write-Host "[OK] Elevated task '$TaskName' installed and running at http://127.0.0.1:8765" -ForegroundColor Green
    Write-Host "     WorkingDirectory: $PcServer" -ForegroundColor Gray
} else {
    Write-Host "[WARN] Task '$TaskName' registered and started, but /health did not respond within 6s." -ForegroundColor Yellow
}
Start-Sleep -Seconds 3
