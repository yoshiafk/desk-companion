param(
    [string]$PhoneWifiIp = $env:DESK_COMPANION_PHONE_IP,
    [int]$Port = 8765
)

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$PcServer = Join-Path $Root "pc-server"
$PythonW = Join-Path $PcServer ".venv-win\Scripts\pythonw.exe"
$MainPy = Join-Path $PcServer "main.py"
$Adb = [System.IO.Path]::GetFullPath((Join-Path $Root "..\platform-tools\adb.exe"))

# 1. Start PC server tray service if not already running
$healthy = $false
try {
    $res = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
    if ($res.status -eq "ok") { $healthy = $true }
} catch {}

if (-not $healthy) {
    $taskExists = $false
    try {
        & schtasks.exe /query /tn "DeskCompanionServer" *> $null
        if ($LASTEXITCODE -eq 0) { $taskExists = $true }
    } catch {}

    if ($taskExists) {
        & schtasks.exe /run /tn "DeskCompanionServer" | Out-Null
    } elseif (Test-Path $PythonW) {
        Start-Process -FilePath $PythonW -ArgumentList "`"$MainPy`"" -WorkingDirectory $PcServer -WindowStyle Hidden
    }

    for ($i = 0; $i -lt 12; $i++) {
        Start-Sleep -Milliseconds 450
        try {
            $res = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
            if ($res.status -eq "ok") { $healthy = $true; break }
        } catch {}
    }
}

# 2. Ensure phone app is woken and launched (USB primary, Wi-Fi ADB fallback)
if (Test-Path $Adb) {
    $devs = & $Adb devices 2>$null
    $usbAttached = ($devs | Select-String -Pattern "\tdevice$" | Where-Object { $_ -notmatch ":5555\t" })
    if ($usbAttached) {
        & $Adb reverse "tcp:$Port" "tcp:$Port" | Out-Null
        & $Adb shell input keyevent KEYCODE_WAKEUP | Out-Null
        & $Adb shell am start -n "com.deskcompanion.app/.MainActivity" | Out-Null
    } else {
        # Unplugged fallback: try wireless ADB on port 5555
        if ($PhoneWifiIp) {
            & $Adb connect "$PhoneWifiIp`:5555" | Out-Null
            Start-Sleep -Milliseconds 500
            $wdevs = & $Adb devices 2>$null
            if ($wdevs | Select-String -Pattern "$PhoneWifiIp`:5555\tdevice") {
                & $Adb -s "$PhoneWifiIp`:5555" shell input keyevent KEYCODE_WAKEUP | Out-Null
                & $Adb -s "$PhoneWifiIp`:5555" shell am start -n "com.deskcompanion.app/.MainActivity" | Out-Null
            }
        }
    }
}
