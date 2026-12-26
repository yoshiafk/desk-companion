from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import os
from pathlib import Path
import subprocess
from typing import Any

from PIL import Image

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SYSTEM_ACTION_TYPES = {"audio_cycle", "mic_mute", "master_mute", "lock_pc", "media", "screenshot"}

_icon_cache: dict[tuple[str, float], str | None] = {}
_wt_icon_path: str | None | bool = False  # False = unprobed, None = missing


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_BI_RGB = 0
_DIB_RGB_COLORS = 0

_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_shell32 = ctypes.windll.shell32

_user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(_ICONINFO)]
_user32.GetIconInfo.restype = wintypes.BOOL
_user32.DestroyIcon.argtypes = [wintypes.HICON]
_user32.DestroyIcon.restype = wintypes.BOOL
_user32.PrivateExtractIconsW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(wintypes.HICON),
    ctypes.POINTER(wintypes.UINT),
    wintypes.UINT,
    wintypes.UINT,
]
_user32.PrivateExtractIconsW.restype = wintypes.UINT

_shell32.ExtractIconExW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.HICON),
    ctypes.POINTER(wintypes.HICON),
    wintypes.UINT,
]
_shell32.ExtractIconExW.restype = wintypes.UINT

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID]
_gdi32.GetObjectW.restype = ctypes.c_int
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPVOID,
    ctypes.POINTER(_BITMAPINFO),
    wintypes.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL


def _resolve_windows_terminal_icon() -> str | None:
    global _wt_icon_path
    if _wt_icon_path is not False:
        return _wt_icon_path  # type: ignore[return-value]
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-AppxPackage Microsoft.WindowsTerminal).InstallLocation"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        loc = r.stdout.strip()
        if loc and os.path.isdir(loc):
            for candidate in (
                "Images\\Square44x44Logo.scale-200.png",
                "Images\\Square44x44Logo.targetsize-48.png",
                "Images\\StoreLogo.scale-200.png",
                "Images\\AppList.targetsize-48.png",
            ):
                p = os.path.join(loc, candidate)
                if os.path.isfile(p):
                    _wt_icon_path = p
                    return p
    except Exception:
        pass
    _wt_icon_path = None
    return None


def _resolve_discord_icon() -> str | None:
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return None
    ico = Path(local) / "Discord" / "app.ico"
    if ico.is_file():
        return str(ico)
    discord_root = Path(local) / "Discord"
    if discord_root.is_dir():
        exes = sorted(discord_root.glob("app-*/Discord.exe"), reverse=True)
        if exes:
            return str(exes[0])
    return None


def resolve_icon_source(action: dict[str, Any]) -> str | None:
    if (action.get("icon_mode") or "").lower() == "vector":
        return None

    explicit = (action.get("icon_path") or "").strip()
    if explicit:
        expanded = os.path.expandvars(explicit)
        return expanded if os.path.isfile(expanded) else None

    atype = (action.get("type") or "").lower()
    if atype in SYSTEM_ACTION_TYPES:
        return None
    if atype not in ("launch", "url", "steam_drawer"):
        return None

    target = (action.get("target") or "").strip()
    if atype == "steam_drawer":
        if target:
            expanded = os.path.expandvars(target)
            if os.path.isfile(expanded):
                return expanded
        try:
            from steam_scanner import find_steam_root
            root = find_steam_root()
            if root is not None:
                exe = root / "steam.exe"
                if exe.is_file():
                    return str(exe)
        except Exception:
            pass
        return None

    if not target:
        return None

    t_low = target.lower()
    if t_low == "taskmgr.exe" or t_low.endswith("\\taskmgr.exe"):
        return None
    if t_low.startswith("discord:"):
        return _resolve_discord_icon()
    if t_low in ("wt.exe", "windows terminal"):
        return _resolve_windows_terminal_icon()

    expanded = os.path.expandvars(target)
    if os.path.isfile(expanded):
        return expanded
    return None


def _read_bitmap_rgba(hdc: int, hbm: int, width: int, height: int) -> bytes:
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = _BI_RGB
    buf = (ctypes.c_ubyte * (width * height * 4))()
    _gdi32.GetDIBits(hdc, hbm, 0, height, buf, ctypes.byref(bmi), _DIB_RGB_COLORS)
    return bytes(buf)


def _hicon_to_pil(hicon: int) -> Image.Image | None:
    ii = _ICONINFO()
    if not _user32.GetIconInfo(hicon, ctypes.byref(ii)):
        return None
    hdc = _gdi32.CreateCompatibleDC(0)
    try:
        bm = _BITMAP()
        if ii.hbmColor:
            if not _gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
                return None
            w, h = int(bm.bmWidth), abs(int(bm.bmHeight))
            if w <= 0 or h <= 0:
                return None
            bgra = _read_bitmap_rgba(hdc, ii.hbmColor, w, h)
            img = Image.frombuffer("RGBA", (w, h), bgra, "raw", "BGRA", 0, 1).copy()
            # Legacy non-32bit icons have alpha=0 everywhere; derive alpha from hbmMask
            alpha_extrema = img.getchannel("A").getextrema()
            if alpha_extrema == (0, 0) and ii.hbmMask:
                mask_bgra = _read_bitmap_rgba(hdc, ii.hbmMask, w, h)
                mask_img = Image.frombuffer("RGBA", (w, h), mask_bgra, "raw", "BGRA", 0, 1)
                # In monochrome AND mask: white (255) = transparent, black (0) = opaque
                mask_l = mask_img.convert("L").point(lambda p: 0 if p > 127 else 255)
                img.putalpha(mask_l)
            return img
        if ii.hbmMask:
            if not _gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
                return None
            w, h = int(bm.bmWidth), abs(int(bm.bmHeight)) // 2
            if w <= 0 or h <= 0:
                return None
            bgra = _read_bitmap_rgba(hdc, ii.hbmMask, w, h)
            return Image.frombuffer("RGBA", (w, h), bgra, "raw", "BGRA", 0, 1).copy()
        return None
    finally:
        if hdc:
            _gdi32.DeleteDC(hdc)
        if ii.hbmColor:
            _gdi32.DeleteObject(ii.hbmColor)
        if ii.hbmMask:
            _gdi32.DeleteObject(ii.hbmMask)


def _extract_from_binary(path: str) -> Image.Image | None:
    for size in (64, 48, 32):
        hicon = wintypes.HICON()
        icon_id = wintypes.UINT()
        try:
            count = _user32.PrivateExtractIconsW(
                path,
                0,
                size,
                size,
                ctypes.byref(hicon),
                ctypes.byref(icon_id),
                1,
                0,
            )
            if count > 0 and hicon.value:
                try:
                    img = _hicon_to_pil(int(hicon.value))
                    if img is not None:
                        return img
                finally:
                    _user32.DestroyIcon(hicon)
        except Exception:
            if hicon.value:
                _user32.DestroyIcon(hicon)

    # Fallback: shell32.ExtractIconExW
    large = (wintypes.HICON * 1)()
    try:
        n = _shell32.ExtractIconExW(path, 0, large, None, 1)
        if n > 0 and large[0]:
            try:
                return _hicon_to_pil(int(large[0]))
            finally:
                _user32.DestroyIcon(large[0])
    except Exception:
        if large[0]:
            _user32.DestroyIcon(large[0])
    return None


def _extract_from_image(path: str) -> Image.Image | None:
    with Image.open(path) as im:
        if path.lower().endswith(".ico"):
            sizes = getattr(im, "info", {}).get("sizes")
            if sizes:
                best = max(sizes, key=lambda s: s[0] * s[1])
                try:
                    im.size = best
                except Exception:
                    pass
        return im.convert("RGBA")


def _normalize_icon(img: Image.Image) -> str:
    rgba = img.convert("RGBA")
    bbox = rgba.getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return ""
    scale = min(56.0 / w, 56.0 / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    canvas.paste(resized, ((64 - nw) // 2, (64 - nh) // 2), resized)
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def extract_action_icon_b64(action: dict[str, Any]) -> str | None:
    path = resolve_icon_source(action)
    if not path:
        return None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    cache_key = (path.lower(), mtime)
    if cache_key in _icon_cache:
        return _icon_cache[cache_key]

    img: Image.Image | None = None
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".ico"):
            img = _extract_from_image(path)
        elif ext in (".exe", ".dll"):
            img = _extract_from_binary(path)
    except Exception:
        img = None

    b64 = _normalize_icon(img) if img is not None else None
    result = b64 if b64 else None
    _icon_cache[cache_key] = result
    return result
