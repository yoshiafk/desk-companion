# Desk Companion

Custom, set-and-forget landscape (`1560×720`) desk companion turning a rooted Android 12.1 phone into a live PC telemetry, media/audio controller, and quick-action deck over **USB (`adb reverse`) primary + local Wi-Fi LAN fallback**.

## Layout

- `docs/intent/desk-companion.md` — confirmed product intent and architectural decisions
- `pc-server/` — Windows Python 3.11 background service & system tray icon (`psutil`, `nvidia-smi`, `pycaw`, `winrt` GSMTC, `websockets`, `adb` auto-reverse)
- `android-app/` — Pure Native Kotlin + Android Views app (XML + custom `Canvas` gauges, server-driven `config.json` pages, USB→Wi-Fi failover, sensors, root battery charge cap)
- `config.example.json` — copy to `config.json` to customize quick-action pages (live-reloaded over WebSocket with zero APK rebuilds)

## Running the PC Server

```powershell
cd pc-server
.\.venv-win\Scripts\python.exe main.py
```

Pass `--headless` to run without a system tray icon (useful for testing).

## Security & Network Mode

- **Default (loopback-only):** `config.example.json` sets `"bind_host": "127.0.0.1"`, which restricts the WebSocket server to USB (`adb reverse`) with zero LAN exposure.
- **Optional Wi-Fi LAN fallback:** Add `"bind_host": "0.0.0.0"` and a shared `"auth_token"` (or set the `DESK_COMPANION_TOKEN` environment variable) in your local `config.json`. Clients can authenticate via the `X-Desk-Token` header, `Authorization: Bearer <token>`, or `?token=<token>`. Pass `-PhoneWifiIp` or set `DESK_COMPANION_PHONE_IP` when invoking `launch-companion.ps1`.
- **Elevated autostart:** `setup-elevated-autostart.ps1` registers an elevated scheduled task so PC actions can manage elevated windows. Only enable `"bind_host": "0.0.0.0"` on a trusted private LAN with an `auth_token` configured.
