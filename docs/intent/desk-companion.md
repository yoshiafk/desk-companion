# Desk Companion — Intent Statement

- **Outcome:** A custom, set-and-forget **landscape desk companion (`1560×720`)** mounted on the stand under the main ViewSonic monitor, combining **live PC telemetry** (Ryzen 7 5700X CPU, NVIDIA RTX 4070 GPU, RAM), **media & audio control** (Now Playing, play/pause/skip, Master Volume, Mic Mute), and a **customizable quick-action strip** (audio output toggle, Gaming/Coding shortcuts).
- **User:** Single user sitting at the single-monitor Windows PC while gaming and programming.
- **Why now:** Repurposed an unusable HDC clone into a clean, rooted **Android 12.1 (MT6762, 6 GB RAM, 52 GB free)** device with working ADB, root, dual-band Wi-Fi, Bluetooth, and sensors.
- **Success:** Turning on the PC automatically brings up the dark, glanceable fullscreen deck with live PC stats and instant tap controls (zero Alt-Tabbing), sleeps/dims when the PC locks or sleeps, seamlessly works over USB or local Wi-Fi if unplugged, and runs reliably 24/7 without manual fussing.
- **Constraint:** **USB (`adb reverse`) primary + local Wi-Fi LAN fallback**, starts silently with Windows, keeps the `1560×720` UI uncluttered and readable at arm's length, and enforces a **50–60% root battery charge cap** on the phone so staying plugged in 24/7 doesn't swell the battery.
- **Out of scope:** No TWRP, no GApps/Play Store, no cloud/remote-internet access, no dragging tiny Windows desktop windows onto it (not a second monitor), and no third-party paywalled deck apps.

## Chosen Architecture
- **Android client (`android-app/`):** Pure Native **Kotlin + Android Views** (XML + custom `Canvas` arc gauges + native `SeekBar`) for rock-solid 60 fps on Cortex-A53 / PowerVR GE8320, predictable 24/7 memory stability (no WebView/Chromium renderer leak), and native access to light/proximity sensors, haptics, boot auto-start, and root battery charge limiting.
- **Windows host service (`pc-server/`):** Lightweight Python 3.11 background service + system tray icon serving live telemetry (`psutil`, `nvidia-smi`), Windows Core Audio (`pycaw`), GSMTC media control (`winrt`), `adb reverse` USB auto-management, and server-driven `config.json` hot-reload over WebSocket.
