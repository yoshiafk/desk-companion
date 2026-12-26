# Desk Companion Design Direction

**Design Read:** Dedicated landscape (`1560x720`) hardware desk instrument and editorial lyric console for a single gaming/coding user under a 2K monitor, in a **Sumi-e Gallery (Open Editorial Canvas)** style (**Warm Obsidian Ink + Warm Ivory Paper + Celadon Sage**), dial **`ENERGY 2 / RHYTHM 3 / MOTION 2`**.

## Dials
- **ENERGY: 2 (Balanced)** - quiet warm matte surfaces and hairline rules stay calm so Celadon Sage, editorial serif titles, live artwork atmospheric wash, and semantic states read effortlessly from arm's length.
- **RHYTHM: 3 (Asymmetric / Varied)** - three structurally distinct zones (`24%` open editorial telemetry rail separated by `1dp` warm stone hairlines, `47%` open borderless center lyric & floating media stage with clamped `14%` radial artwork wash, `29%` open matte plinth deck with underline tabs and `18dp` stone-matte pads).
- **MOTION: 2 (Purposeful)** - frame-0 `ACTION_DOWN` tactile press feedback (20 ms scale + rim flash + `VIRTUAL_KEY` haptic), 650 ms smooth artwork wash cross-fade, 280 ms synced lyric transitions (halted when paused/idle), and 16 ms sequence-gated volume feedback with zero snapback. Honors `ANIMATOR_DURATION_SCALE == 0`.

## Palette (Sumi-e Gallery, Verified WCAG AA)
Open matte canvas separated by whisper-thin `1dp` `#2A2824` warm stone hairlines instead of heavy stacked boxes:
- **Ground `#111110`** - warm obsidian ink canvas behind all three zones.
- **Surface `#181715`** - subtle matte tonal plinth (video stage, mixer drawer, locked bar, boot capsules).
- **Elevated `#22201D`** - hover/pressed accent and subtle interactive fills.
- **Pad `#171614`** (pressed `#24221F`) - quiet matte `18dp` shortcut pads with `1dp` `#262420` rim so real app icons float cleanly.
- **Hairline `#2A2824`** - single-pixel warm stone rules dividing the top strip, telemetry sections, and the 3 zones.
- **Primary Ink `#EDE8DF`** (warm ivory paper, ~15.5:1), **Secondary Ink `#9E988D`** (muted stone, ~6.4:1), **Dim/Prev Lyric `#857F75`** (warm ash, ~4.7:1).
- **Primary Accent: Celadon Sage `#8FB9A8`** (~9.0:1 on `#111110`) - active tab underline, CPU delicate ink sparkline, VRAM `2.5dp` bar, active media timeline, and Workstation Locked indicator.
- **Semantic States (muted harmonized tones):**
  - Live/Safe (`USB`, `Mic LIVE`, `Audio ON`, charging): `#7CC4A6` on `#15221D`.
  - Wi-Fi Fallback (`WIFI`): `#84B3CC` on `#152026`.
  - Warning (charge-capped battery, thermal >= 72C): `#D9B675` on `#241E14`.
  - Alert (`OFFLINE`, `Mic MUTED`, `Audio MUTED`, battery <= 25%, thermal >= 82C): `#E07A7A` on `#271717`.
- **Scoped Media Atmospheric Wash (Zone 2 only):** `AmbientWashView` casts a clamped `14%` peak radial wash extracted from live GSMTC album artwork or poster colors (fallback `#8FB9A8`), leaving all ink typography comfortably above WCAG AA.

## Editorial Typography & Hierarchy
- **`serif`** - active synced lyric line (`18sp`), Now-Playing track/show title (`17sp`), video subtitle (`14sp`), lock screen date (`15sp`), and boot emblem title (`16sp`).
- **`sans-serif-light` + tabular numerals (`tnum`)** - oversized telemetry values (`26sp` CPU/GPU %, `16sp` temps), top clock (`14.5sp`), and lock/sleep clocks (`76sp`/`68sp`).
- **`sans-serif-medium` with airy tracking (`0.10-0.14`)** - quiet uppercase micro-labels (`CPU`, `RTX 4070`, `RAM`, `VRAM`, `GAMING`, `CODING`, `LOCK`).

## Deliberate Radius Hierarchy (R-11)
- **`20dp` locked bottom bar** - gentle outer curve matching the phone bezel.
- **`18dp` matte shortcut pads** - approachable ceramic/stone key feel without pill overload.
- **`16dp` video stage, mixer drawer, & boot capsules** - proportional soft containers only where functional grouping helps.
- **`13dp` album art (`8dp` on locked bar)** - inner concentric curve.
- **`999dp` slim hairline sliders & play ring** - `2.5dp` RAM/VRAM/media bars, `3dp` volume track, `12dp`/`10dp` ivory dot thumbs, borderless Prev/Next/-10s/+10s controls, and a single `1.2dp` ring around Play/Pause.

## Iconography & Sparklines
- Rounded-geometry vector icons across transport, audio, mic, CPU, and lock controls eliminate sharp 90-degree miter tips.
- `SparklineView` uses midpoint quadratic Bezier smoothing with rounded stroke caps and a soft gradient fill for fluid live waveforms.

## Dedicated Workstation Locked Screen
- When Windows locks (`Win+L` or `Lock PC` pad), the phone switches immediately to `lockedOverlay`, blocking all shortcut touches while showing a large tabular clock, capsule status tags, floating `CPU`/`GPU` temp bar (plus live FPS when gaming), and safe circular `Play/Pause` control. Unlocking happens exclusively on Windows.

## Next-Gen Interactive Features
- **Smart Auto-Profile & Running App Indicators:** Zone 3 automatically flips between `GAMING` and `CODING` from the active Windows foreground app (with 60s manual-tap override and long-press `PIN` lock); running apps display a subtle `14dp x 3dp` `999dp` Glacier Blue pill at the bottom edge of their pad.
- **Per-App Audio Mixer Drawer:** Tapping the circular sliders button beside the volume readout swaps the center lyric/transport area into a 4-channel live mixer (`Master` + top 3 active apps, grouping multi-PID apps like Discord into one instant `< 0.15 ms` cached COM handle) with real app icons and tap-icon-to-mute.
- **Scrubbable Media Timeline & Tap-Lyric-to-Seek:** Native WinRT GSMTC playback seek (`100 ns` ticks) lets you scrub the `SeekBar` inside the floating Now-Playing card or tap any synced lyric line directly.
- **Network Throughput, Ping & 1% Low FPS:** Top bar displays a compact `↓MB/s · ms` capsule (`#94A3B8` on `#181F2C`); GPU pod upgrades from wattage to `FPS · 1%` during games.
- **Smart PC-Idle Auto-Dim & Delta WebSocket Stream:** After 5 minutes of zero PC input (`GetLastInputInfo`), the screen dims to `4%` with a calm dark clock veil and wakes immediately on mouse/keyboard activity; `telemetry_fast` sends delta-only JSON payloads (~65% smaller at 4 Hz).
- **Steam Installed Games Drawer & Multi-Page Deck:** Tapping `Steam` inside `GAMING` swaps Zone 3 into a live-scanned Steam games grid (`Back`, installed games with real icons and active running pills, and `Open Steam`). When a profile or drawer exceeds 6 pads, a compact `‹ 1 / 2 ›` capsule pager appears below the grid alongside horizontal swipe.
- **Direct-PC USB Charge Boost & Status Indicator:** `BatteryCapController` clears stuck `0` thermal clamps (`chg1_current`, `input_current`) and enables `usb_unlimited` (`1 0`) on the AW32257 charger IC so PC USB 3.x ports actively charge past the `620 mA` table floor, pausing at the `60%` battery cap (`CAP`) and displaying `+` while actively charging.
- **Universal Multi-Source Media Stage & Top-Bar Global Lock:** Enumerates all GSMTC sessions with play-priority arbitration and a tappable source switcher pill (`YOUTUBE · 1/2`). Music sources display square album art, synced lyrics (or clean Track Focus fallback), and 3-button transport; video/streaming sources (YouTube, Netflix, Twitch, VLC, browser video) skip lyric lookups and render a `16:9` Cinema Companion Card (with letterbox trimming, DRM slate fallback, `-MM:SS left`, `Ends HH:MM` / `LIVE STREAM`), plus 5-button `[ Prev | -10s | Play | +10s | Next ]` transport. Moving `LOCK` into a global top-right capsule keeps both `GAMING` and `CODING` strictly `2x3` (6 pads).
- **PC Power-Sync & Console Boot Sequence:** A hidden Win32 window hook (`WM_QUERYENDSESSION` / `WM_ENDSESSION`) detects real Windows shutdowns even under `pythonw.exe`, triggering a `1.1s` horizon collapse animation and descending chime before entering pitch-black deep standby (`KEYCODE_SLEEP`, keeping the `50% - 60%` battery health cap active). On PC startup or USB reconnect, `AdbManager` automatically wakes the screen and launches a `2.4s` 60 fps boot sequence (`ConsoleBootOverlayView`) with a synthesized 48 kHz stereo chime (`ConsoleSoundEngine`), live hardware handshake pills (`USB LINK`, `CPU`, `GPU`, `AUDIO`), tap-to-skip, and reduced-motion support.
