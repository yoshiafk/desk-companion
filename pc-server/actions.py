from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import shlex
import subprocess
import webbrowser
from typing import Any

import psutil

from game_boost import run_game_boost

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SW_SHOW = 5
_SW_RESTORE = 9
_SW_SHOWNORMAL = 1
_ERROR_ACCESS_DENIED = 5
_ERROR_ELEVATION_REQUIRED = 740
_VK_LWIN = 0x5B
_VK_SNAPSHOT = 0x2C
_KEYEVENTF_KEYUP = 0x0002

_IGNORED_WINDOW_CLASSES = {
    "ime",
    "msctfime ui",
    "oleddewndclass",
    "tooltips_class32",
    "discorddesktopoverlayinputtrap",
    "cicloaderwndclass",
    "crashreportdlg",
    "shell_traywnd",
}

_URL_EXE_MAP = {
    "discord:": "discord.exe",
    "spotify:": "spotify.exe",
    "steam:": "steam.exe",
}

_LAUNCH_EXE_MAP = {
    "wt.exe": "windowsterminal.exe",
    "windows terminal": "windowsterminal.exe",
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
    _u32.IsIconic.argtypes = [wintypes.HWND]
    _u32.IsIconic.restype = wintypes.BOOL
    _u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32.GetWindowTextW.restype = ctypes.c_int
    _u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32.GetClassNameW.restype = ctypes.c_int
    _u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.ShowWindow.restype = wintypes.BOOL
    _u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _u32.SetForegroundWindow.restype = wintypes.BOOL
    _u32.BringWindowToTop.argtypes = [wintypes.HWND]
    _u32.BringWindowToTop.restype = wintypes.BOOL
    _u32.GetForegroundWindow.argtypes = []
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _u32.AttachThreadInput.restype = wintypes.BOOL
    _u32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    _u32.keybd_event.restype = None

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetCurrentThreadId.argtypes = []
    _k32.GetCurrentThreadId.restype = wintypes.DWORD

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.ShellExecuteW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    _shell32.ShellExecuteW.restype = ctypes.c_ssize_t


def _resolve_exe_name(atype: str, target: str) -> str | None:
    low = target.strip().lower()
    if atype == "url":
        for prefix, exe in _URL_EXE_MAP.items():
            if low.startswith(prefix):
                return exe
        return None
    if atype == "launch":
        if low in _LAUNCH_EXE_MAP:
            return _LAUNCH_EXE_MAP[low]
        base = os.path.basename(low)
        if base.endswith(".exe"):
            return _LAUNCH_EXE_MAP.get(base, base)
    return None


def _focus_existing_window(exe_name: str) -> bool:
    """Restore and focus an existing window belonging to exe_name.
    Returns False if no matching process/window exists or UIPI blocks restoring it."""
    if os.name != "nt" or not exe_name:
        return False

    target_lower = exe_name.lower()
    target_pids: set[int] = set()
    try:
        for p in psutil.process_iter(["pid", "name"]):
            if (p.info.get("name") or "").lower() == target_lower:
                target_pids.add(int(p.info["pid"]))
    except Exception:
        return False

    if not target_pids:
        return False

    candidates: list[tuple[int, int]] = []  # (score, hwnd)

    def _cb(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD(0)
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) not in target_pids:
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        _u32.GetClassNameW(hwnd, cls_buf, 128)
        cls_low = cls_buf.value.strip().lower()
        if cls_low in _IGNORED_WINDOW_CLASSES:
            return True
        title_buf = ctypes.create_unicode_buffer(256)
        _u32.GetWindowTextW(hwnd, title_buf, 256)
        title = title_buf.value.strip()
        vis = bool(_u32.IsWindowVisible(hwnd))
        ico = bool(_u32.IsIconic(hwnd))
        if not title and not vis:
            return True
        # Highest score: visible/minimized with title > visible > hidden with title
        if (vis or ico) and title:
            score = 3
        elif vis or ico:
            score = 2
        elif title:
            score = 1
        else:
            return True
        candidates.append((score, int(hwnd)))
        return True

    _u32.EnumWindows(_EnumWindowsProc(_cb), 0)
    if not candidates:
        return False

    candidates.sort(key=lambda item: item[0], reverse=True)
    hwnd = candidates[0][1]

    was_visible = bool(_u32.IsWindowVisible(hwnd))
    was_iconic = bool(_u32.IsIconic(hwnd))

    ctypes.set_last_error(0)
    if not was_visible:
        _u32.ShowWindow(hwnd, _SW_SHOW)
        _u32.ShowWindow(hwnd, _SW_RESTORE)
    elif was_iconic:
        _u32.ShowWindow(hwnd, _SW_RESTORE)
    show_err = ctypes.get_last_error()
    if show_err == _ERROR_ACCESS_DENIED:
        return False

    # Brief thread input attach lets Windows honor SetForegroundWindow cleanly
    fg_hwnd = _u32.GetForegroundWindow()
    cur_tid = _k32.GetCurrentThreadId()
    fg_tid = wintypes.DWORD(0)
    attached = False
    if fg_hwnd:
        _u32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_tid))
        if fg_tid.value and fg_tid.value != cur_tid:
            attached = bool(_u32.AttachThreadInput(cur_tid, fg_tid.value, True))
    try:
        ctypes.set_last_error(0)
        _u32.BringWindowToTop(hwnd)
        ok = bool(_u32.SetForegroundWindow(hwnd))
        err = ctypes.get_last_error()
        if err == _ERROR_ACCESS_DENIED:
            return False
    finally:
        if attached:
            _u32.AttachThreadInput(cur_tid, fg_tid.value, False)

    return bool(_u32.IsWindowVisible(hwnd)) and (ok or was_visible or was_iconic)


def _shell_execute_open(target: str, args: str, cwd: str | None) -> str:
    rc = _shell32.ShellExecuteW(None, "open", target, args or None, cwd, _SW_SHOWNORMAL)
    if rc and rc > 32:
        return f"launched_elevated:{target}"
    return f"error:ShellExecuteW={rc}"


def execute_action(action: dict[str, Any], game_boost_cfg: dict[str, Any] | None = None) -> str:
    atype = (action.get("type") or "").lower()
    target = str(action.get("target") or "").strip()
    args = str(action.get("args") or "").strip()
    cwd = str(action.get("cwd") or "").strip() or None

    try:
        if atype == "game_boost":
            res = run_game_boost(game_boost_cfg)
            return f"boosted:{res['count']}_procs:{res['freed_mb']}MB"

        if atype in ("launch", "url") and target:
            focus_exes: list[str] = []
            raw_focus = action.get("focus_exes")
            if isinstance(raw_focus, list):
                focus_exes.extend(str(x).strip() for x in raw_focus if str(x).strip())
            resolved = _resolve_exe_name(atype, target)
            if resolved and resolved.lower() not in {x.lower() for x in focus_exes}:
                focus_exes.append(resolved)
            for exe_name in focus_exes:
                if _focus_existing_window(exe_name):
                    return f"focused:{exe_name}"

            if bool(action.get("game_boost")):
                run_game_boost(game_boost_cfg)

        if atype == "launch" and target:
            cmd = [target] + shlex.split(args, posix=False) if args else target
            try:
                subprocess.Popen(cmd, shell=False, cwd=cwd, creationflags=CREATE_NO_WINDOW)
                return f"launched:{target}"
            except OSError as e:
                if os.name == "nt" and getattr(e, "winerror", None) == _ERROR_ELEVATION_REQUIRED:
                    return _shell_execute_open(target, args, cwd)
                raise
        if atype == "shell" and target:
            subprocess.Popen(target, shell=True, cwd=cwd, creationflags=CREATE_NO_WINDOW)
            return f"shell:{target}"
        if atype == "url" and target:
            os.startfile(target) if hasattr(os, "startfile") else webbrowser.open(target)
            return f"url:{target}"
        if atype == "screenshot":
            mode = str(action.get("mode") or "fullscreen").strip().lower()
            if mode == "snip":
                os.startfile("ms-screenclip:") if hasattr(os, "startfile") else webbrowser.open("ms-screenclip:")
                return "screenshot:snip"
            _u32.keybd_event(_VK_LWIN, 0, 0, 0)
            _u32.keybd_event(_VK_SNAPSHOT, 0, 0, 0)
            _u32.keybd_event(_VK_SNAPSHOT, 0, _KEYEVENTF_KEYUP, 0)
            _u32.keybd_event(_VK_LWIN, 0, _KEYEVENTF_KEYUP, 0)
            return "screenshot:ok"
        if atype == "lock_pc":
            ctypes.windll.user32.LockWorkStation()
            return "locked"
    except Exception as e:
        return f"error:{e}"
    return "ignored"
