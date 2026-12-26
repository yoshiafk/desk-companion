from __future__ import annotations

import asyncio
import base64
import colorsys
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import io
import os
import re
import time
from typing import Any

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
from PIL import Image
from pycaw.pycaw import AudioUtilities, EDataFlow, ERole, IAudioEndpointVolume, IMMDeviceEnumerator

from icon_extractor import extract_action_icon_b64
from media_enricher import MediaEnricher

_IGNORED_AUDIO_EXES = {
    "audiodg.exe",
    "system",
    "svchost.exe",
    "shellexperiencehost.exe",
    "explorer.exe",
    "searchhost.exe",
    "rtkuwp.exe",
    "nvidia share.exe",
    "nvidia overlay.exe",
    "msedgewebview2.exe",
    "icldphotos.exe",
    "icloudphotos.exe",
    "msrdc.exe",
}

_APP_LABELS = {
    "discord.exe": "Discord",
    "spotify.exe": "Spotify",
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave",
    "antigravity.exe": "Antigravity",
    "code.exe": "VS Code",
    "steam.exe": "Steam",
    "whatsapp.root.exe": "WhatsApp",
    "df_garena_launcher.exe": "Delta Force",
    "deltaforceclient-win64-shipping.exe": "Delta Force",
    "deltaforce.exe": "Delta Force",
}


def _friendly_app_label(exe_low: str) -> str:
    if exe_low in _APP_LABELS:
        return _APP_LABELS[exe_low]
    stem = exe_low[:-4] if exe_low.endswith(".exe") else exe_low
    return stem.replace("_", " ").replace(".", " ").title()[:14] or "App"

# Windows undocumented IPolicyConfig COM interface for switching default playback device
CLSID_POLICY_CONFIG_CLIENT = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")
IID_POLICY_CONFIG = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
CLSID_MM_DEVICE_ENUMERATOR = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

DEFAULT_ACCENT_HEX = "#8FB9A8"
DEFAULT_AMBIENT_HEX = "#1A2420"
SURFACE_RGB = (24, 23, 21)  # #181715 Sumi-e Gallery

_BROWSER_EXE_LABELS = {
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave",
    "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi",
}

_KNOWN_APP_MAP: list[tuple[str, str, str]] = [
    ("spotify", "Spotify", "music"),
    ("applemusic", "Apple Music", "music"),
    ("apple music", "Apple Music", "music"),
    ("itunes", "iTunes", "music"),
    ("tidal", "Tidal", "music"),
    ("foobar2000", "foobar2000", "music"),
    ("aimp", "AIMP", "music"),
    ("musicbee", "MusicBee", "music"),
    ("deezer", "Deezer", "music"),
    ("soundcloud", "SoundCloud", "music"),
    ("netflix", "Netflix", "video"),
    ("primevideo", "Prime Video", "video"),
    ("prime video", "Prime Video", "video"),
    ("disneyplus", "Disney+", "video"),
    ("disney+", "Disney+", "video"),
    ("twitch", "Twitch", "video"),
    ("bilibili", "Bilibili", "video"),
    ("vlc", "VLC", "video"),
    ("mpv", "mpv", "video"),
    ("potplayer", "PotPlayer", "video"),
    ("mpc-hc", "MPC", "video"),
    ("mpc-be", "MPC", "video"),
    ("zunemusic", "Media Player", "music"),
    ("zunevideo", "Media Player", "video"),
]

_TITLE_PLATFORM_RULES: list[tuple[str, str, str]] = [
    ("youtube music", "YouTube Music", "music"),
    ("music.youtube", "YouTube Music", "music"),
    ("spotify", "Spotify", "music"),
    ("soundcloud", "SoundCloud", "music"),
    ("apple music", "Apple Music", "music"),
    ("tidal", "Tidal", "music"),
    ("netflix", "Netflix", "video"),
    ("twitch", "Twitch", "video"),
    ("disney+", "Disney+", "video"),
    ("disney plus", "Disney+", "video"),
    ("prime video", "Prime Video", "video"),
    ("bilibili", "Bilibili", "video"),
    ("youtube", "YouTube", "video"),
]

_PLATFORM_FALLBACK_PALETTES: dict[str, tuple[str, str]] = {
    "netflix": ("#E07A7A", "#241717"),
    "youtube": ("#E07A7A", "#241717"),
    "youtube music": ("#E07A7A", "#241717"),
    "twitch": ("#B8A3D9", "#1E1B24"),
    "vlc": ("#D9B675", "#241E14"),
    "mpv": ("#D9B675", "#241E14"),
    "potplayer": ("#D9B675", "#241E14"),
    "mpc": ("#D9B675", "#241E14"),
}

_browser_titles_cache: tuple[float, dict[str, list[str]]] = (0.0, {})


def _platform_fallback_palette(platform: str) -> tuple[str, str]:
    key = (platform or "").strip().lower()
    return _PLATFORM_FALLBACK_PALETTES.get(key, (DEFAULT_ACCENT_HEX, DEFAULT_AMBIENT_HEX))


def _list_browser_titles(force: bool = False) -> dict[str, list[str]]:
    """Collect visible window titles grouped by browser executable, cached for 1.0s."""
    global _browser_titles_cache
    now = time.monotonic()
    cached_ts, cached_map = _browser_titles_cache
    if not force and (now - cached_ts) < 1.0:
        return cached_map
    out: dict[str, list[str]] = {}
    if os.name == "nt":
        try:
            import psutil

            pid_to_exe: dict[int, str] = {}
            for p in psutil.process_iter(["pid", "name"]):
                n = (p.info.get("name") or "").strip().lower()
                if n in _BROWSER_EXE_LABELS:
                    pid_to_exe[int(p.info["pid"])] = n

            if pid_to_exe:
                u32 = ctypes.windll.user32
                enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

                def _cb(hwnd: int, _lp: int) -> bool:
                    if not u32.IsWindowVisible(hwnd):
                        return True
                    pid = wintypes.DWORD(0)
                    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    exe = pid_to_exe.get(int(pid.value))
                    if not exe:
                        return True
                    buf = ctypes.create_unicode_buffer(512)
                    if u32.GetWindowTextW(hwnd, buf, 512) > 0:
                        t = buf.value.strip()
                        if t:
                            out.setdefault(exe, []).append(t)
                    return True

                u32.EnumWindows(enum_proc(_cb), 0)
        except Exception:
            pass
    _browser_titles_cache = (now, out)
    return out


def _detect_browser_exe(app_id: str) -> str:
    low = (app_id or "").strip().lower()
    base = low.split("!")[0].replace("/", "\\").split("\\")[-1]
    if base in _BROWSER_EXE_LABELS:
        return base
    for exe in _BROWSER_EXE_LABELS:
        stem = exe[:-4]
        if stem in low:
            return exe
    return ""


def _friendly_aumid_name(app_id: str) -> str:
    raw = (app_id or "").strip()
    if not raw:
        return "Media"
    left = raw.split("!")[0].replace("/", "\\").split("\\")[-1]
    if left.lower().endswith(".exe"):
        left = left[:-4]
    if "_" in left:
        left = left.split("_")[0]
    parts = [p for p in re.split(r"[.\s]+", left) if p and p.lower() != "exe"]
    name = parts[-1] if parts else left
    if name.lower() == "msedge":
        return "Edge"
    return name[:18].title() if name.islower() else name[:18]


def _classify_media_source(
    app_id: str,
    title: str,
    artist: str,
    album: str,
    subtitle: str,
    thumb_size: tuple[int, int] | None = None,
    browser_titles: dict[str, list[str]] | None = None,
) -> tuple[str, str]:
    """Return (platform_label, media_kind) where media_kind is 'music' or 'video'.
    Never relies on winrt.windows.media.MediaPlaybackType and never emits 'EXE'."""
    low_id = (app_id or "").strip().lower()
    title_low = (title or "").strip().lower()
    meta_blob = " ".join((artist or "", album or "", subtitle or "")).lower()

    # 1) Known dedicated desktop / UWP players
    for token, label, kind in _KNOWN_APP_MAP:
        if token in low_id:
            return label, kind

    # 2) Browsers: match tab titles first, then metadata hints, then thumbnail geometry
    browser_exe = _detect_browser_exe(low_id)
    if browser_exe:
        titles_map = browser_titles if browser_titles is not None else _list_browser_titles()
        win_titles = titles_map.get(browser_exe, [])
        # Prefer windows matching the active media title
        matched_wins = [w for w in win_titles if len(title_low) >= 4 and title_low[:20] in w.lower()]
        ordered_wins = matched_wins + [w for w in win_titles if w not in matched_wins]
        for wt in ordered_wins:
            wt_low = wt.lower()
            for token, label, kind in _TITLE_PLATFORM_RULES:
                if token in wt_low:
                    return label, kind
        for token, label, kind in _TITLE_PLATFORM_RULES:
            if token in meta_blob or token in title_low:
                return label, kind
        fallback_name = _BROWSER_EXE_LABELS.get(browser_exe, "Browser")
        if thumb_size and thumb_size[1] > 0:
            ratio = thumb_size[0] / float(thumb_size[1])
            if ratio >= 1.18:
                return fallback_name, "video"
            if 0.88 <= ratio <= 1.14 and (album or "").strip():
                return fallback_name, "music"
        return fallback_name, "video"

    # 3) Unknown native player
    label = _friendly_aumid_name(app_id)
    if thumb_size and thumb_size[1] > 0:
        ratio = thumb_size[0] / float(thumb_size[1])
        if ratio >= 1.18:
            return label, "video"
        if 0.88 <= ratio <= 1.14 and (album or "").strip():
            return label, "music"
    return label, ("music" if (album or "").strip() else "video")


class IPolicyConfig(IUnknown):
    _iid_ = IID_POLICY_CONFIG
    _methods_ = [
        COMMETHOD([], HRESULT, "GetMixFormat", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["out"], ctypes.c_void_p, "ppFormat")),
        COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], wintypes.BOOL, "bDefault"), (["out"], ctypes.c_void_p, "ppFormat")),
        COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], wintypes.LPCWSTR, "pwstrDeviceId")),
        COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "pEndpointFormat"), (["in"], ctypes.c_void_p, "mixFormat")),
        COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], wintypes.BOOL, "bDefault"), (["out"], ctypes.c_void_p, "pmftDefaultPeriod"), (["out"], ctypes.c_void_p, "pmftMinimumPeriod")),
        COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "pmftPeriod")),
        COMMETHOD([], HRESULT, "GetShareMode", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["out"], ctypes.c_void_p, "pMode")),
        COMMETHOD([], HRESULT, "SetShareMode", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "mode")),
        COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "key"), (["out"], ctypes.c_void_p, "pv")),
        COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "key"), (["in"], ctypes.c_void_p, "pv")),
        COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], ctypes.c_uint, "eRole")),
        COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], wintypes.LPCWSTR, "pwstrDeviceId"), (["in"], wintypes.BOOL, "bVisible")),
    ]


def _srgb_channel_to_linear(c: int) -> float:
    s = c / 255.0
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return (
        0.2126 * _srgb_channel_to_linear(r)
        + 0.7152 * _srgb_channel_to_linear(g)
        + 0.0722 * _srgb_channel_to_linear(b)
    )


def contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def compute_clamped_palette(img: Image.Image) -> tuple[str, str]:
    """Extract dominant vibrant cover color clamped strictly for WCAG AA contrast on #121316."""
    small = img.convert("RGB").resize((32, 32), Image.Resampling.BILINEAR)
    quant = small.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []

    best_score = -1.0
    best_rgb: tuple[int, int, int] | None = None
    for count, idx in counts:
        base = idx * 3
        if base + 2 >= len(palette):
            continue
        r, g, b = palette[base], palette[base + 1], palette[base + 2]
        _, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s < 0.22 or v < 0.18:
            continue
        score = count * (s ** 1.5)
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)

    if best_rgb is None:
        return DEFAULT_ACCENT_HEX, DEFAULT_AMBIENT_HEX

    h, l, s = colorsys.rgb_to_hls(best_rgb[0] / 255.0, best_rgb[1] / 255.0, best_rgb[2] / 255.0)
    s = max(0.50, min(0.82, s))

    def _hsl_rgb(lightness: float) -> tuple[int, int, int]:
        rr, gg, bb = colorsys.hls_to_rgb(h, lightness, s)
        return (
            max(0, min(255, int(round(rr * 255)))),
            max(0, min(255, int(round(gg * 255)))),
            max(0, min(255, int(round(bb * 255)))),
        )

    # Search lightness so contrast against #121316 sits in [5.4, 9.0] (>= WCAG AA 4.5:1)
    lo, hi = 0.35, 0.78
    accent_rgb = _hsl_rgb(max(lo, min(hi, l)))
    cr = contrast_ratio(accent_rgb, SURFACE_RGB)
    if cr < 5.4:
        for _ in range(18):
            mid = (lo + hi) * 0.5
            cand = _hsl_rgb(mid)
            if contrast_ratio(cand, SURFACE_RGB) < 5.6:
                lo = mid
            else:
                hi = mid
                accent_rgb = cand
    elif cr > 9.0:
        for _ in range(18):
            mid = (lo + hi) * 0.5
            cand = _hsl_rgb(mid)
            if contrast_ratio(cand, SURFACE_RGB) > 8.6:
                hi = mid
            else:
                lo = mid
                accent_rgb = cand

    # Guarantee floor even for extreme hues
    if contrast_ratio(accent_rgb, SURFACE_RGB) < 5.2:
        for step in range(40, 86):
            cand = _hsl_rgb(step / 100.0)
            if contrast_ratio(cand, SURFACE_RGB) >= 5.4:
                accent_rgb = cand
                break

    # Ambient wash: 18% blend of accent over #121316 so white text stays > 11:1
    ambient_rgb = (
        int(round(SURFACE_RGB[0] * 0.82 + accent_rgb[0] * 0.18)),
        int(round(SURFACE_RGB[1] * 0.82 + accent_rgb[1] * 0.18)),
        int(round(SURFACE_RGB[2] * 0.82 + accent_rgb[2] * 0.18)),
    )
    return _rgb_to_hex(accent_rgb), _rgb_to_hex(ambient_rgb)


class AudioController:
    """Thread-safe Windows Core Audio controller with cached COM interfaces on one STA thread."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="AudioCOM",
            initializer=self._init_com,
        )
        self._enumerator: Any = None
        self._render_vol: Any = None
        self._render_id: str = ""
        self._capture_vol: Any = None
        self._capture_id: str = ""
        self._cached_devices: list[dict[str, str]] = []
        self._cached_output_name: str = "Unknown"
        self._last_dev_refresh_ts: float = 0.0
        self._cached_master_vol: int = 0
        self._cached_master_muted: bool = False
        self._cached_mic_muted: bool = False
        self._mic_present: bool = False
        self._app_sessions: dict[str, dict[str, Any]] = {}
        self._last_sessions_ts: float = 0.0

    @staticmethod
    def _init_com() -> None:
        try:
            comtypes.CoInitialize()
        except OSError:
            pass

    def _run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return self._executor.submit(fn, *args, **kwargs).result(timeout=5.0)

    def _ensure_enumerator(self) -> Any:
        if self._enumerator is None:
            self._enumerator = comtypes.CoCreateInstance(
                CLSID_MM_DEVICE_ENUMERATOR,
                IMMDeviceEnumerator,
                comtypes.CLSCTX_ALL,
            )
        return self._enumerator

    def _get_default_endpoint_id(self, flow: EDataFlow, role: ERole = ERole.eMultimedia) -> str:
        try:
            enumerator = self._ensure_enumerator()
            device = enumerator.GetDefaultAudioEndpoint(flow.value, role.value)
            return str(device.GetId() or "")
        except Exception:
            return ""

    def _acquire_endpoint(self, flow: EDataFlow, role: ERole = ERole.eMultimedia) -> tuple[Any, str]:
        enumerator = self._ensure_enumerator()
        device = enumerator.GetDefaultAudioEndpoint(flow.value, role.value)
        dev_id = device.GetId()
        iface = device.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        vol = iface.QueryInterface(IAudioEndpointVolume)
        return vol, dev_id

    def _ensure_render_vol(self, force: bool = False) -> Any:
        cur_id = self._get_default_endpoint_id(EDataFlow.eRender, ERole.eMultimedia)
        if force or self._render_vol is None or (cur_id and cur_id != self._render_id):
            self._render_vol, self._render_id = self._acquire_endpoint(EDataFlow.eRender, ERole.eMultimedia)
            self._last_dev_refresh_ts = 0.0
        return self._render_vol

    def _ensure_capture_vol(self, force: bool = False) -> Any:
        cur_id = self._get_default_endpoint_id(EDataFlow.eCapture, ERole.eCommunications)
        role = ERole.eCommunications if cur_id else ERole.eMultimedia
        if not cur_id:
            cur_id = self._get_default_endpoint_id(EDataFlow.eCapture, ERole.eMultimedia)
        if force or self._capture_vol is None or (cur_id and cur_id != self._capture_id):
            self._capture_vol, self._capture_id = self._acquire_endpoint(EDataFlow.eCapture, role)
        return self._capture_vol

    def _refresh_devices_impl(self) -> None:
        devices: list[dict[str, str]] = []
        try:
            for d in AudioUtilities.GetAllDevices():
                if d.id and "{0.0.0.00000000}." in d.id and str(d.state) == "AudioDeviceState.Active":
                    devices.append({"id": d.id, "name": d.FriendlyName or "Audio Device"})
        except Exception:
            pass
        self._cached_devices = devices
        self._last_dev_refresh_ts = time.monotonic()
        name = "Unknown"
        for d in devices:
            if d["id"] == self._render_id:
                name = d["name"]
                break
        self._cached_output_name = name

    def _set_master_volume_fast_impl(self, level: int) -> dict[str, Any]:
        level = max(0, min(100, int(level)))
        for attempt in range(2):
            try:
                vol = self._ensure_render_vol(force=(attempt == 1))
                vol.SetMasterVolumeLevelScalar(level / 100.0, None)
                if level > 0 and self._cached_master_muted:
                    vol.SetMute(0, None)
                    self._cached_master_muted = False
                self._cached_master_vol = level
                return {
                    "master_volume": self._cached_master_vol,
                    "master_muted": self._cached_master_muted,
                }
            except Exception:
                self._render_vol = None
                self._enumerator = None
        return {
            "master_volume": self._cached_master_vol,
            "master_muted": self._cached_master_muted,
        }

    def _get_fast_state_impl(self, refresh_devices: bool = False) -> dict[str, Any]:
        for attempt in range(2):
            try:
                vol = self._ensure_render_vol(force=(attempt == 1))
                self._cached_master_vol = max(0, min(100, int(round(vol.GetMasterVolumeLevelScalar() * 100))))
                self._cached_master_muted = bool(vol.GetMute())
                break
            except Exception:
                self._render_vol = None
                self._enumerator = None

        for attempt in range(2):
            try:
                mvol = self._ensure_capture_vol(force=(attempt == 1))
                self._cached_mic_muted = bool(mvol.GetMute())
                self._mic_present = True
                break
            except Exception:
                self._capture_vol = None
                self._mic_present = False

        if (
            refresh_devices
            or self._cached_output_name == "Unknown"
            or (time.monotonic() - self._last_dev_refresh_ts) >= 5.0
        ):
            self._refresh_devices_impl()

        return {
            "master_volume": self._cached_master_vol,
            "master_muted": self._cached_master_muted,
            "mic_muted": self._cached_mic_muted,
            "mic_present": self._mic_present,
            "output_name": self._cached_output_name,
            "output_id": self._render_id,
        }

    def _toggle_master_mute_impl(self) -> dict[str, Any]:
        for attempt in range(2):
            try:
                vol = self._ensure_render_vol(force=(attempt == 1))
                new_mute = 0 if vol.GetMute() else 1
                vol.SetMute(new_mute, None)
                self._cached_master_muted = bool(new_mute)
                break
            except Exception:
                self._render_vol = None
                self._enumerator = None
        return {
            "master_volume": self._cached_master_vol,
            "master_muted": self._cached_master_muted,
            "mic_muted": self._cached_mic_muted,
        }

    def _toggle_mic_mute_impl(self) -> dict[str, Any]:
        for attempt in range(2):
            try:
                mvol = self._ensure_capture_vol(force=True)
                new_mute = 0 if mvol.GetMute() else 1
                seen_ids: set[str] = set()
                for role in (ERole.eConsole, ERole.eMultimedia, ERole.eCommunications):
                    try:
                        rvol, rid = self._acquire_endpoint(EDataFlow.eCapture, role)
                        if rid in seen_ids:
                            continue
                        seen_ids.add(rid)
                        rvol.SetMute(new_mute, None)
                    except Exception:
                        pass
                self._cached_mic_muted = bool(mvol.GetMute())
                self._mic_present = True
                break
            except Exception:
                self._capture_vol = None
                self._capture_id = ""
                if attempt == 1:
                    self._enumerator = None
        return {
            "master_volume": self._cached_master_vol,
            "master_muted": self._cached_master_muted,
            "mic_muted": self._cached_mic_muted,
        }

    def _cycle_output_device_impl(self) -> dict[str, Any]:
        self._refresh_devices_impl()
        devs = self._cached_devices
        if len(devs) >= 2:
            idx = next((i for i, d in enumerate(devs) if d["id"] == self._render_id), -1)
            next_dev = devs[(idx + 1) % len(devs)]
            try:
                pc = comtypes.CoCreateInstance(
                    CLSID_POLICY_CONFIG_CLIENT,
                    IPolicyConfig,
                    comtypes.CLSCTX_ALL,
                )
                for role in (ERole.eConsole.value, ERole.eMultimedia.value, ERole.eCommunications.value):
                    pc.SetDefaultEndpoint(next_dev["id"], role)
            except Exception:
                pass
            self._render_vol = None
            self._render_id = ""
        return self._get_fast_state_impl(refresh_devices=True)

    def set_master_volume_fast(self, level: int) -> dict[str, Any]:
        return self._run(self._set_master_volume_fast_impl, level)

    def get_fast_state(self, refresh_devices: bool = False) -> dict[str, Any]:
        return self._run(self._get_fast_state_impl, refresh_devices)

    def get_state(self) -> dict[str, Any]:
        return self.get_fast_state(refresh_devices=False)

    def set_master_volume(self, level: int) -> dict[str, Any]:
        return self.set_master_volume_fast(level)

    def toggle_master_mute(self) -> dict[str, Any]:
        return self._run(self._toggle_master_mute_impl)

    def toggle_mic_mute(self) -> dict[str, Any]:
        return self._run(self._toggle_mic_mute_impl)

    def cycle_output_device(self) -> dict[str, Any]:
        return self._run(self._cycle_output_device_impl)

    def _refresh_app_sessions_impl(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self._app_sessions and (now - self._last_sessions_ts) < 3.0:
            return
        grouped: dict[str, dict[str, Any]] = {}
        try:
            for s in AudioUtilities.GetAllSessions():
                proc = s.Process
                if proc is None:
                    continue
                try:
                    exe_low = (proc.name() or "").strip().lower()
                except Exception:
                    continue
                if not exe_low or exe_low in _IGNORED_AUDIO_EXES:
                    continue
                sav = s.SimpleAudioVolume
                if sav is None:
                    continue
                entry = grouped.get(exe_low)
                if entry is None:
                    exe_path = ""
                    try:
                        exe_path = proc.exe() or ""
                    except Exception:
                        exe_path = ""
                    try:
                        vol = max(0, min(100, int(round(sav.GetMasterVolume() * 100))))
                        muted = bool(sav.GetMute())
                    except Exception:
                        vol = 100
                        muted = False
                    icon_b64 = ""
                    if exe_low == "discord.exe":
                        icon_b64 = extract_action_icon_b64({"type": "url", "target": "discord://"}) or ""
                    elif exe_path:
                        icon_b64 = extract_action_icon_b64({"type": "launch", "target": exe_path}) or ""
                    grouped[exe_low] = {
                        "id": exe_low,
                        "label": _friendly_app_label(exe_low),
                        "volume": vol,
                        "muted": muted,
                        "icon_png": icon_b64,
                        "handles": [sav],
                    }
                else:
                    entry["handles"].append(sav)
        except Exception:
            pass
        self._app_sessions = grouped
        self._last_sessions_ts = now

    def _get_mixer_impl(self, force: bool = False, fg_exe: str = "") -> list[dict[str, Any]]:
        self._get_fast_state_impl(refresh_devices=False)
        self._refresh_app_sessions_impl(force=force)
        channels: list[dict[str, Any]] = [
            {
                "id": "__master__",
                "label": "Master",
                "volume": self._cached_master_vol,
                "muted": self._cached_master_muted,
                "icon_png": "",
            }
        ]
        fg_low = (fg_exe or "").strip().lower()

        def _rank(k: str) -> tuple[int, int, int, int, int, str]:
            return (
                0 if (fg_low and k == fg_low) else 1,
                0 if "deltaforce" in k else 1,
                0 if k == "discord.exe" else 1,
                0 if k == "spotify.exe" else 1,
                0 if k in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe") else 1,
                k,
            )

        for key in sorted(self._app_sessions.keys(), key=_rank)[:3]:
            entry = self._app_sessions[key]
            # Refresh current volume/mute from primary handle quickly
            try:
                sav = entry["handles"][0]
                entry["volume"] = max(0, min(100, int(round(sav.GetMasterVolume() * 100))))
                entry["muted"] = bool(sav.GetMute())
            except Exception:
                pass
            channels.append({
                "id": entry["id"],
                "label": entry["label"],
                "volume": entry["volume"],
                "muted": entry["muted"],
                "icon_png": entry["icon_png"],
            })
        return channels

    def _set_app_volume_fast_impl(self, app_key: str, level: int) -> dict[str, Any]:
        level = max(0, min(100, int(level)))
        key = (app_key or "__master__").strip().lower()
        if key == "__master__":
            res = self._set_master_volume_fast_impl(level)
            return {"app": "__master__", "volume": res["master_volume"], "muted": res["master_muted"]}

        entry = self._app_sessions.get(key)
        if entry is None:
            self._refresh_app_sessions_impl(force=True)
            entry = self._app_sessions.get(key)
        if entry is None:
            return {"app": key, "volume": level, "muted": False}

        scalar = level / 100.0
        muted = bool(entry.get("muted", False))
        ok_any = False
        for sav in entry["handles"]:
            try:
                sav.SetMasterVolume(scalar, None)
                if level > 0 and muted:
                    sav.SetMute(0, None)
                ok_any = True
            except Exception:
                pass
        if not ok_any:
            self._refresh_app_sessions_impl(force=True)
            entry = self._app_sessions.get(key)
            if entry is not None:
                for sav in entry["handles"]:
                    try:
                        sav.SetMasterVolume(scalar, None)
                        if level > 0 and entry.get("muted", False):
                            sav.SetMute(0, None)
                    except Exception:
                        pass
        if entry is not None:
            entry["volume"] = level
            if level > 0:
                entry["muted"] = False
            muted = bool(entry.get("muted", False))
        return {"app": key, "volume": level, "muted": muted}

    def _toggle_app_mute_impl(self, app_key: str) -> dict[str, Any]:
        key = (app_key or "__master__").strip().lower()
        if key == "__master__":
            res = self._toggle_master_mute_impl()
            return {"app": "__master__", "volume": res["master_volume"], "muted": res["master_muted"]}
        entry = self._app_sessions.get(key)
        if entry is None:
            self._refresh_app_sessions_impl(force=True)
            entry = self._app_sessions.get(key)
        if entry is None:
            return {"app": key, "volume": 100, "muted": False}

        new_mute = not bool(entry.get("muted", False))
        mute_int = 1 if new_mute else 0
        for sav in entry["handles"]:
            try:
                sav.SetMute(mute_int, None)
            except Exception:
                pass
        entry["muted"] = new_mute
        return {"app": key, "volume": int(entry.get("volume", 100)), "muted": new_mute}

    def get_mixer(self, force: bool = False, fg_exe: str = "") -> list[dict[str, Any]]:
        return self._run(self._get_mixer_impl, force, fg_exe)

    def set_app_volume_fast(self, app_key: str, level: int) -> dict[str, Any]:
        return self._run(self._set_app_volume_fast_impl, app_key, level)

    def toggle_app_mute(self, app_key: str) -> dict[str, Any]:
        return self._run(self._toggle_app_mute_impl, app_key)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)


class MediaController:
    def __init__(self) -> None:
        self._enricher = MediaEnricher()
        self._art_track_key: str = ""
        self._art_b64: str = ""
        self._art_accent: str = DEFAULT_ACCENT_HEX
        self._art_ambient: str = DEFAULT_AMBIENT_HEX
        self._art_aspect: str = "square"
        self._art_thumb_size: tuple[int, int] | None = None
        self._session_play_since: dict[str, float] = {}
        self._session_last_status: dict[str, str] = {}
        self._session_pos_cache: dict[str, tuple[int, int]] = {}
        self._last_active_session_id: str = ""
        self._manual_session_id: str = ""
        self._manual_override_ts: float = 0.0
        self._selected_session_id: str = ""
        self._last_media_state: dict[str, Any] = self._empty_state()

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "title": "",
            "artist": "",
            "album": "",
            "episode_title": "",
            "app": "",
            "platform": "",
            "media_kind": "music",
            "status": "stopped",
            "position_ms": 0,
            "duration_ms": 0,
            "updated_at_ms": 0,
            "can_seek": True,
            "can_next": True,
            "can_prev": True,
            "session_index": 1,
            "session_count": 0,
        }

    @staticmethod
    def _art_key(session_id: str, artist: str, title: str, watch_id: str = "") -> str:
        t = title.strip().lower()
        a = artist.strip().lower()
        s = session_id.strip().lower()
        w = watch_id.strip().lower()
        if w:
            return f"{s}::wid:{w}::{t}"
        return f"{s}::{a}::{t}" if t else ""

    def _encode_artwork_bytes(
        self, raw: bytes, platform: str = ""
    ) -> tuple[str, str, str, str, tuple[int, int] | None]:
        fb_accent, fb_ambient = _platform_fallback_palette(platform)
        is_video_plat = platform.lower() in ("netflix", "youtube", "twitch", "vlc", "mpv", "potplayer", "mpc")
        if not raw:
            return "", fb_accent, fb_ambient, "wide" if is_video_plat else "square", None
        try:
            with Image.open(io.BytesIO(raw)) as src:
                rgb = src.convert("RGB")
                accent, ambient = compute_clamped_palette(rgb)
                w, h = rgb.size
                ratio = (w / float(h)) if h > 0 else 1.0
                if ratio > 1.15:
                    aspect = "wide"
                    # Trim 4:3 letterbox black bars common on YouTube hqdefault.jpg (480x360)
                    if 1.24 <= ratio <= 1.42:
                        target_h = max(1, int(round(w * 9.0 / 16.0)))
                        if target_h < h:
                            top = (h - target_h) // 2
                            rgb = rgb.crop((0, top, w, top + target_h))
                    thumb = rgb.resize((320, 180), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    thumb.save(out, format="JPEG", quality=84, optimize=True)
                else:
                    aspect = "square"
                    side = min(w, h)
                    left = (w - side) // 2
                    top = (h - side) // 2
                    cropped = rgb.crop((left, top, left + side, top + side))
                    thumb = cropped.resize((128, 128), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    thumb.save(out, format="JPEG", quality=82, optimize=True)
                b64 = base64.b64encode(out.getvalue()).decode("ascii")
            return b64, accent, ambient, aspect, (w, h)
        except Exception:
            return "", fb_accent, fb_ambient, "wide" if is_video_plat else "square", None

    async def _extract_artwork_and_accent(
        self, thumbnail_ref: Any, platform: str = ""
    ) -> tuple[str, str, str, str, tuple[int, int] | None]:
        if thumbnail_ref is None:
            return self._encode_artwork_bytes(b"", platform=platform)
        try:
            from winrt.windows.storage.streams import DataReader

            stream = await thumbnail_ref.open_read_async()
            size = int(stream.size)
            if size <= 0 or size > 10_000_000:
                return self._encode_artwork_bytes(b"", platform=platform)
            reader = DataReader(stream)
            loaded = await reader.load_async(size)
            n = int(loaded)
            if n <= 0:
                return self._encode_artwork_bytes(b"", platform=platform)
            buf = bytearray(n)
            reader.read_bytes(buf)
            return self._encode_artwork_bytes(bytes(buf), platform=platform)
        except Exception:
            return self._encode_artwork_bytes(b"", platform=platform)

    def get_latest_artwork_payload(self) -> dict[str, Any]:
        return {
            "type": "artwork",
            "track_key": self._art_track_key,
            "image_b64": self._art_b64,
            "accent": self._art_accent,
            "ambient": self._art_ambient,
            "aspect": self._art_aspect,
        }

    def _select_session(
        self,
        sessions: list[Any],
        current_session: Any | None,
        fg_exe: str = "",
    ) -> tuple[Any | None, int, int]:
        """Choose the active GSMTC session using play priority, foreground tie-break, and manual override."""
        if not sessions:
            return None, 1, 0

        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        now = time.monotonic()
        fg_low = (fg_exe or "").strip().lower()
        cur_id = (current_session.source_app_user_model_id or "") if current_session is not None else ""

        records: list[tuple[str, Any, str]] = []
        present_ids: set[str] = set()
        for s in sessions:
            sid = (s.source_app_user_model_id or "").strip()
            if not sid:
                continue
            pb = s.get_playback_info()
            st = "stopped"
            if pb is not None:
                if pb.playback_status == PlaybackStatus.PLAYING:
                    st = "playing"
                elif pb.playback_status == PlaybackStatus.PAUSED:
                    st = "paused"
            prev_st = self._session_last_status.get(sid)
            if st == "playing" and prev_st != "playing":
                self._session_play_since[sid] = now
            elif st == "playing" and sid not in self._session_play_since:
                self._session_play_since[sid] = now - 1.0
            self._session_last_status[sid] = st
            present_ids.add(sid)
            records.append((sid, s, st))

        if not records:
            return None, 1, 0

        # Prune stale tracking for closed sessions
        for stale_id in [k for k in self._session_last_status if k not in present_ids]:
            self._session_last_status.pop(stale_id, None)
            self._session_play_since.pop(stale_id, None)
            self._session_pos_cache.pop(stale_id, None)
        if self._manual_session_id and self._manual_session_id not in present_ids:
            self._manual_session_id = ""

        # Release manual override if another session freshly starts playing AFTER the manual pick
        if self._manual_session_id:
            newer_playing = any(
                sid != self._manual_session_id
                and st == "playing"
                and self._session_play_since.get(sid, 0.0) > self._manual_override_ts
                for sid, _s, st in records
            )
            if newer_playing:
                self._manual_session_id = ""

        chosen_idx = -1
        if self._manual_session_id:
            chosen_idx = next((i for i, (sid, _s, _st) in enumerate(records) if sid == self._manual_session_id), -1)

        if chosen_idx < 0:
            playing = [(i, sid) for i, (sid, _s, st) in enumerate(records) if st == "playing"]
            if playing:
                def _play_rank(item: tuple[int, str]) -> tuple[int, float]:
                    _i, sid = item
                    fg_match = 1 if (fg_low and (fg_low in sid.lower() or (fg_low.endswith(".exe") and fg_low[:-4] in sid.lower()))) else 0
                    return (fg_match, self._session_play_since.get(sid, 0.0))
                chosen_idx = max(playing, key=_play_rank)[0]
            elif self._last_active_session_id in present_ids:
                chosen_idx = next(i for i, (sid, _s, _st) in enumerate(records) if sid == self._last_active_session_id)
            elif cur_id in present_ids:
                chosen_idx = next(i for i, (sid, _s, _st) in enumerate(records) if sid == cur_id)
            else:
                chosen_idx = 0

        chosen_sid, chosen_session, _ = records[chosen_idx]
        self._selected_session_id = chosen_sid
        self._last_active_session_id = chosen_sid
        return chosen_session, chosen_idx + 1, len(records)

    def _read_timeline(self, sid: str, tl: Any, status_str: str) -> tuple[int, int, int]:
        pos_ms = 0
        dur_ms = 0
        now_ms = int(time.time() * 1000)
        updated_at_ms = now_ms
        if tl is not None:
            start_s = 0.0
            try:
                if tl.start_time is not None:
                    start_s = max(0.0, tl.start_time.total_seconds())
            except Exception:
                start_s = 0.0
            try:
                raw_pos_s = tl.position.total_seconds() if tl.position is not None else 0.0
                pos_ms = max(0, int(round((raw_pos_s - start_s) * 1000)))
            except Exception:
                pos_ms = 0
            try:
                raw_end_s = tl.end_time.total_seconds() if tl.end_time is not None else 0.0
                dur_ms = max(0, int(round((raw_end_s - start_s) * 1000)))
            except Exception:
                dur_ms = 0
            lut_ok = False
            try:
                if tl.last_updated_time is not None:
                    ts_ms = int(tl.last_updated_time.timestamp() * 1000)
                    # Reject invalid Windows epoch/negative timestamps
                    if ts_ms > 1_000_000_000_000:
                        updated_at_ms = ts_ms
                        lut_ok = True
            except Exception:
                lut_ok = False
            if not lut_ok:
                prev = self._session_pos_cache.get(sid)
                if prev is not None and prev[0] == pos_ms and status_str == "playing":
                    updated_at_ms = prev[1]
                else:
                    self._session_pos_cache[sid] = (pos_ms, now_ms)
                    updated_at_ms = now_ms
            else:
                self._session_pos_cache[sid] = (pos_ms, updated_at_ms)
        return pos_ms, dur_ms, updated_at_ms

    async def get_state(self, fg_exe: str = "") -> dict[str, Any]:
        empty = self._empty_state()
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as SessionManager,
                GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
            )

            mgr = await SessionManager.request_async()
            sessions = list(mgr.get_sessions() or [])
            current = mgr.get_current_session()
            session, session_idx, session_count = self._select_session(sessions, current, fg_exe=fg_exe)
            if session is None:
                self._art_track_key = ""
                self._art_b64 = ""
                self._art_accent = DEFAULT_ACCENT_HEX
                self._art_ambient = DEFAULT_AMBIENT_HEX
                self._art_aspect = "square"
                self._art_thumb_size = None
                self._last_media_state = empty
                return empty

            sid = (session.source_app_user_model_id or "").strip()
            info = await session.try_get_media_properties_async()
            pb = session.get_playback_info()
            tl = session.get_timeline_properties()
            status_str = "stopped"
            can_seek = True
            can_next = True
            can_prev = True
            if pb is not None:
                if pb.playback_status == PlaybackStatus.PLAYING:
                    status_str = "playing"
                elif pb.playback_status == PlaybackStatus.PAUSED:
                    status_str = "paused"
                ctrl = getattr(pb, "controls", None)
                if ctrl is not None:
                    can_seek = bool(getattr(ctrl, "is_playback_position_enabled", True))
                    can_next = bool(getattr(ctrl, "is_next_enabled", True))
                    can_prev = bool(getattr(ctrl, "is_previous_enabled", True))

            pos_ms, dur_ms, updated_at_ms = self._read_timeline(sid, tl, status_str)
            title = (getattr(info, "title", "") or "").strip()
            artist = (getattr(info, "artist", "") or "").strip()
            album = (getattr(info, "album_title", "") or "").strip()
            subtitle = (getattr(info, "subtitle", "") or "").strip()

            browser_exe = _detect_browser_exe(sid)
            browser_titles = _list_browser_titles() if browser_exe else None
            platform, media_kind = _classify_media_source(
                sid, title, artist, album, subtitle, self._art_thumb_size if self._art_track_key == self._art_key(sid, artist, title) else None, browser_titles
            )

            # Enrich missing Netflix/YouTube metadata & official artwork via UIA + public title pages
            thumbnail_ref = getattr(info, "thumbnail", None)
            episode_title = ""
            watch_id = ""
            enriched_art_bytes = b""
            if platform in ("Netflix", "YouTube") and (title.lower() in ("", "netflix") or thumbnail_ref is None):
                enriched = await asyncio.to_thread(
                    self._enricher.resolve_for_session,
                    sid,
                    browser_exe,
                    platform,
                    title,
                    artist,
                    dur_ms,
                    thumbnail_ref is not None,
                )
                if enriched:
                    watch_id = str(enriched.get("watch_id") or "")
                    if enriched.get("show_title"):
                        title = str(enriched["show_title"])
                    if enriched.get("subtitle"):
                        artist = str(enriched["subtitle"])
                    if enriched.get("episode_label"):
                        album = str(enriched["episode_label"])
                    if enriched.get("episode_title"):
                        episode_title = str(enriched["episode_title"])
                    if enriched.get("artwork_bytes"):
                        enriched_art_bytes = bytes(enriched["artwork_bytes"])

            key = self._art_key(sid, artist, title, watch_id=watch_id)
            if key != self._art_track_key:
                if not key:
                    self._art_track_key = ""
                    self._art_b64 = ""
                    self._art_accent = DEFAULT_ACCENT_HEX
                    self._art_ambient = DEFAULT_AMBIENT_HEX
                    self._art_aspect = "square"
                    self._art_thumb_size = None
                else:
                    if enriched_art_bytes:
                        b64, accent, ambient, aspect, thumb_sz = self._encode_artwork_bytes(
                            enriched_art_bytes, platform=platform
                        )
                    else:
                        b64, accent, ambient, aspect, thumb_sz = await self._extract_artwork_and_accent(
                            thumbnail_ref, platform=platform
                        )
                    self._art_track_key = key
                    self._art_b64 = b64
                    self._art_accent = accent
                    self._art_ambient = ambient
                    self._art_aspect = aspect
                    self._art_thumb_size = thumb_sz
                    # Re-classify now that we know exact thumbnail dimensions
                    platform, media_kind = _classify_media_source(
                        sid, title, artist, album, subtitle, thumb_sz, browser_titles
                    )
                    if not b64:
                        fb_a, fb_m = _platform_fallback_palette(platform)
                        self._art_accent = fb_a
                        self._art_ambient = fb_m
                        if media_kind == "video":
                            self._art_aspect = "wide"
            elif not self._art_b64 and enriched_art_bytes:
                b64, accent, ambient, aspect, thumb_sz = self._encode_artwork_bytes(
                    enriched_art_bytes, platform=platform
                )
                self._art_b64 = b64
                self._art_accent = accent
                self._art_ambient = ambient
                self._art_aspect = aspect
                self._art_thumb_size = thumb_sz
            elif not self._art_b64:
                fb_a, fb_m = _platform_fallback_palette(platform)
                self._art_accent = fb_a
                self._art_ambient = fb_m

            state = {
                "title": title,
                "artist": artist or subtitle,
                "album": album,
                "episode_title": episode_title,
                "app": platform,
                "platform": platform,
                "media_kind": media_kind,
                "status": status_str,
                "position_ms": pos_ms,
                "duration_ms": dur_ms,
                "updated_at_ms": updated_at_ms,
                "can_seek": can_seek,
                "can_next": can_next,
                "can_prev": can_prev,
                "session_index": session_idx,
                "session_count": session_count,
            }
            self._last_media_state = state
            return state
        except Exception:
            self._last_media_state = empty
            return empty

    async def _get_target_session(self) -> Any | None:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        )

        mgr = await SessionManager.request_async()
        sessions = list(mgr.get_sessions() or [])
        if self._selected_session_id:
            for s in sessions:
                if (s.source_app_user_model_id or "").strip() == self._selected_session_id:
                    return s
        session, _, _ = self._select_session(sessions, mgr.get_current_session())
        return session

    async def cycle_session(self) -> dict[str, Any]:
        """Manually cycle to the next open GSMTC media session."""
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            )

            mgr = await SessionManager.request_async()
            sessions = [s for s in (mgr.get_sessions() or []) if (s.source_app_user_model_id or "").strip()]
            if len(sessions) >= 2:
                ids = [(s.source_app_user_model_id or "").strip() for s in sessions]
                cur = ids.index(self._selected_session_id) if self._selected_session_id in ids else -1
                self._manual_session_id = ids[(cur + 1) % len(ids)]
                self._manual_override_ts = time.monotonic()
        except Exception:
            pass
        return await self.get_state()

    async def send_command(self, cmd: str) -> dict[str, Any]:
        try:
            session = await self._get_target_session()
            if session is not None:
                if cmd == "play_pause":
                    await session.try_toggle_play_pause_async()
                elif cmd == "next":
                    await session.try_skip_next_async()
                elif cmd == "prev":
                    await session.try_skip_previous_async()
            await asyncio.sleep(0.08)
        except Exception:
            pass
        return await self.get_state()

    async def seek_position(self, position_ms: int) -> dict[str, Any]:
        """Seek active GSMTC session using Windows 100-nanosecond Int64 ticks."""
        try:
            session = await self._get_target_session()
            if session is not None:
                ticks = max(0, int(position_ms)) * 10_000
                await session.try_change_playback_position_async(ticks)
            await asyncio.sleep(0.05)
        except Exception:
            pass
        return await self.get_state()

    async def seek_relative(self, delta_ms: int) -> dict[str, Any]:
        """Seek selected GSMTC session relatively (e.g. -10000 / +10000 ms)."""
        try:
            session = await self._get_target_session()
            if session is not None:
                st = self._last_media_state
                dur_ms = int(st.get("duration_ms") or 0)
                base_pos = int(st.get("position_ms") or 0)
                updated_ms = int(st.get("updated_at_ms") or 0)
                if st.get("status") == "playing" and updated_ms > 0:
                    elapsed = max(0, int(time.time() * 1000) - updated_ms)
                    base_pos += elapsed
                target_ms = max(0, base_pos + int(delta_ms))
                if dur_ms > 0:
                    target_ms = min(dur_ms, target_ms)
                can_seek = bool(st.get("can_seek", True))
                if can_seek and dur_ms > 0:
                    await session.try_change_playback_position_async(target_ms * 10_000)
                elif delta_ms < 0:
                    await session.try_rewind_async()
                else:
                    await session.try_fast_forward_async()
            await asyncio.sleep(0.05)
        except Exception:
            pass
        return await self.get_state()
