from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading
import time
from typing import Any

import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_WM_CLOSE = 0x0010

DEFAULT_GAME_BOOST: dict[str, Any] = {
    "enabled": True,
    "graceful_close": [
        "Antigravity.exe",
        "chrome.exe",
        "msedge.exe",
        "LINE.exe",
        "fdm.exe",
    ],
    "close_processes": [
        "Antigravity.exe",
        "language_server.exe",
        "chrome.exe",
        "msedge.exe",
        "LINE.exe",
        "fdm.exe",
        "iCloudHome.exe",
        "iCloudPhotos.exe",
        "iCloudCKKS.exe",
        "WeMod.Overlay.exe",
        "EdgeGameAssist.exe",
        "SpotifyXboxGamebarWebView.exe",
    ],
    "stop_wsl_build_daemons": True,
    "grace_wait_seconds": 1.6,
}

# Lowercase allowlist of critical / wanted processes Game Boost must never terminate
_PROTECTED_EXES = {
    "python.exe",
    "pythonw.exe",
    "presentmon.exe",
    "discord.exe",
    "spotify.exe",
    "steam.exe",
    "steamwebhelper.exe",
    "explorer.exe",
    "dwm.exe",
    "system",
    "system idle process",
    "core temp.exe",
    "deltaforceclient-win64-shipping.exe",
    "df_garena_launcher.exe",
    "deltaforce.exe",
}

if os.name == "nt":
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _u32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
    _u32.EnumWindows.restype = wintypes.BOOL
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _u32.IsWindowVisible.argtypes = [wintypes.HWND]
    _u32.IsWindowVisible.restype = wintypes.BOOL
    _u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    _u32.PostMessageW.restype = wintypes.BOOL


def _merge_cfg(boost_cfg: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_GAME_BOOST)
    if boost_cfg:
        for k, v in boost_cfg.items():
            if v is not None:
                merged[k] = v
    return merged


def _post_wm_close(target_pids: set[int]) -> int:
    """Post WM_CLOSE to visible top-level windows so browsers and IDEs save state cleanly."""
    if os.name != "nt" or not target_pids:
        return 0
    sent = 0

    def _cb(hwnd: int, _lp: int) -> bool:
        nonlocal sent
        pid = wintypes.DWORD(0)
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) in target_pids and _u32.IsWindowVisible(hwnd):
            if _u32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
                sent += 1
        return True

    try:
        _u32.EnumWindows(_EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return sent


def _stop_wsl_build_daemons_async() -> None:
    """Stop idle Gradle and Kotlin build daemons inside WSL without shutting down WSL itself."""
    if os.name != "nt":
        return

    def _worker() -> None:
        cmds = (
            ["wsl.exe", "-d", "Ubuntu", "-e", "bash", "-lc", "command -v gradle >/dev/null && gradle --stop || true"],
            ["wsl.exe", "-d", "Ubuntu", "-e", "pkill", "-f", "KotlinCompileDaemon"],
            ["wsl.exe", "-d", "Ubuntu", "-e", "pkill", "-f", "GradleDaemon"],
        )
        for cmd in cmds:
            try:
                subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True, name="GameBoostWSL").start()


def run_game_boost(boost_cfg: dict[str, Any] | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Close heavy background apps and conflicting overlays to free RAM before launching a game."""
    cfg = _merge_cfg(boost_cfg)
    if not bool(cfg.get("enabled", True)):
        return {"enabled": False, "closed": [], "count": 0, "freed_mb": 0}

    my_pid = os.getpid()
    graceful_targets = {
        str(n).strip().lower()
        for n in (cfg.get("graceful_close") or [])
        if str(n).strip()
    } - _PROTECTED_EXES
    close_targets = {
        str(n).strip().lower()
        for n in (cfg.get("close_processes") or [])
        if str(n).strip()
    } - _PROTECTED_EXES
    all_targets = graceful_targets | close_targets

    if dry_run:
        found: dict[str, int] = {}
        est_rss = 0
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                if int(p.info["pid"]) == my_pid:
                    continue
                name = (p.info.get("name") or "").strip()
                low = name.lower()
                if low in _PROTECTED_EXES or low not in all_targets:
                    continue
                mi = p.info.get("memory_info")
                rss = mi.rss if mi else 0
                found[name] = found.get(name, 0) + rss
                est_rss += rss
            except Exception:
                continue
        return {
            "enabled": True,
            "dry_run": True,
            "closed": sorted(found.keys()),
            "count": len(found),
            "freed_mb": int(est_rss / 1048576),
        }

    before_avail = psutil.virtual_memory().available
    closed_names: set[str] = set()
    closed_count = 0

    # Phase 1: Graceful WM_CLOSE so Chrome/Edge/Antigravity save tabs cleanly
    graceful_pids: set[int] = set()
    graceful_procs: list[psutil.Process] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(p.info["pid"])
            if pid == my_pid:
                continue
            name = (p.info.get("name") or "").strip()
            low = name.lower()
            if low in _PROTECTED_EXES or low not in graceful_targets:
                continue
            graceful_pids.add(pid)
            graceful_procs.append(p)
        except Exception:
            continue

    if graceful_pids:
        sent = _post_wm_close(graceful_pids)
        if sent > 0:
            wait_s = max(0.3, min(4.0, float(cfg.get("grace_wait_seconds", 1.6))))
            deadline = time.monotonic() + wait_s
            alive = graceful_procs
            while alive and time.monotonic() < deadline:
                _, alive = psutil.wait_procs(alive, timeout=0.1)
            for p in graceful_procs:
                if not p.is_running():
                    try:
                        closed_names.add(p.info.get("name") or "")
                        closed_count += 1
                    except Exception:
                        pass

    # Phase 2: Terminate remaining targeted helpers, trays, and conflicting overlays
    remaining: list[psutil.Process] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(p.info["pid"])
            if pid == my_pid:
                continue
            name = (p.info.get("name") or "").strip()
            low = name.lower()
            if low in _PROTECTED_EXES or low not in close_targets:
                continue
            remaining.append(p)
            closed_names.add(name)
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue

    if remaining:
        gone, alive = psutil.wait_procs(remaining, timeout=0.6)
        closed_count += len(gone)
        for p in alive:
            try:
                p.kill()
                closed_count += 1
            except Exception:
                continue

    # Phase 3: Stop idle WSL Gradle/Kotlin build daemons in background (never shuts down WSL)
    if bool(cfg.get("stop_wsl_build_daemons", True)):
        _stop_wsl_build_daemons_async()

    after_avail = psutil.virtual_memory().available
    freed_mb = max(0, int((after_avail - before_avail) / 1048576))
    return {
        "enabled": True,
        "closed": sorted(n for n in closed_names if n),
        "count": closed_count,
        "freed_mb": freed_mb,
    }
