from __future__ import annotations

import ctypes
from ctypes import wintypes
import platform
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_IS_WINDOWS = platform.system() == "Windows"
_WTS_SESSION_INFO_EX = 25
_WTS_SESSIONSTATE_LOCK = 0
_WTS_SESSIONSTATE_UNLOCK = 1

if _IS_WINDOWS:
    _wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    _wts.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
    _wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetCurrentProcessId.argtypes = []
    _k32.GetCurrentProcessId.restype = wintypes.DWORD
    _k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.ProcessIdToSessionId.restype = wintypes.BOOL

    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _u32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _u32.OpenInputDesktop.restype = wintypes.HANDLE
    _u32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _u32.GetUserObjectInformationW.restype = wintypes.BOOL
    _u32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _u32.CloseDesktop.restype = wintypes.BOOL


def is_workstation_locked() -> bool:
    """Detect whether the Windows desktop is locked using official WTSSessionInfoEx
    with a proper 64-bit OpenInputDesktop fallback."""
    if not _IS_WINDOWS:
        return False
    try:
        sid = wintypes.DWORD(0)
        if _k32.ProcessIdToSessionId(_k32.GetCurrentProcessId(), ctypes.byref(sid)):
            buf = ctypes.c_void_p()
            bytes_ret = wintypes.DWORD(0)
            if _wts.WTSQuerySessionInformationW(0, sid.value, _WTS_SESSION_INFO_EX, ctypes.byref(buf), ctypes.byref(bytes_ret)):
                try:
                    if buf.value and bytes_ret.value >= 20:
                        # WTSINFOEXW: Level(0), Reserved(4), SessionId(8), SessionState(12), SessionFlags(16)
                        level, _res, _sess_id, _state, flags = struct.unpack_from("<IIIIi", ctypes.string_at(buf.value, 20), 0)
                        if level == 1:
                            if flags == _WTS_SESSIONSTATE_LOCK:
                                return True
                            if flags == _WTS_SESSIONSTATE_UNLOCK:
                                return False
                finally:
                    _wts.WTSFreeMemory(buf)
    except Exception:
        pass

    # Fallback: proper 64-bit OpenInputDesktop
    try:
        hdesk = _u32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
        if not hdesk:
            return True
        try:
            name_buf = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD(0)
            ok = _u32.GetUserObjectInformationW(hdesk, 2, name_buf, ctypes.sizeof(name_buf), ctypes.byref(needed))
            if ok:
                return name_buf.value.lower() != "default"
        finally:
            _u32.CloseDesktop(hdesk)
    except Exception:
        return False
    return False


class AdbManager:
    """Maintains USB adb reverse tunneling and fast 150ms workstation lock monitoring.
    Screen stays ON while PC is awake/locked; only sleeps on explicit PC shutdown."""

    def __init__(self, adb_path: Path, port: int, on_lock_change: Callable[[bool], None] | None = None) -> None:
        self.adb_path = adb_path
        self.port = port
        self.on_lock_change = on_lock_change
        self.usb_connected = False
        self.pc_locked = False
        self._reverse_ok = False
        self._startup_wake_done = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._adb_loop, daemon=True, name="AdbSync")
        self._lock_thread = threading.Thread(target=self._lock_loop, daemon=True, name="LockWatch")

    def start(self) -> None:
        self.pc_locked = is_workstation_locked()
        self._thread.start()
        self._lock_thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run_adb(self, *args: str, timeout: int = 8) -> subprocess.CompletedProcess[str] | None:
        if not self.adb_path.exists():
            return None
        try:
            return subprocess.run(
                [str(self.adb_path), *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            return None

    def sync_reverse(self) -> bool:
        r = self._run_adb("devices")
        if r is None or r.returncode != 0:
            self.usb_connected = False
            self._reverse_ok = False
            return False
        lines = [ln.strip() for ln in r.stdout.splitlines()[1:] if ln.strip()]
        has_device = any("\tdevice" in ln or ln.endswith(" device") for ln in lines)
        self.usb_connected = has_device
        if not has_device:
            self._reverse_ok = False
            return False
        r2 = self._run_adb("reverse", f"tcp:{self.port}", f"tcp:{self.port}")
        self._reverse_ok = bool(r2 and r2.returncode == 0)
        return self._reverse_ok

    def wake_and_launch(self, boot_sequence: bool = False) -> None:
        if not self.usb_connected:
            self.sync_reverse()
        if not self.usb_connected:
            return
        self._run_adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", timeout=5)
        cmd = ["shell", "am", "start", "-n", "com.deskcompanion.app/.MainActivity"]
        if boot_sequence:
            cmd.extend(["--ez", "pc_boot_wake", "true"])
        self._run_adb(*cmd, timeout=6)

    def sleep_on_shutdown(self, mode: str = "deep_sleep", delay_s: float = 1.25) -> None:
        if delay_s > 0:
            time.sleep(delay_s)
        if not self.usb_connected:
            return
        if mode == "power_off":
            self._run_adb("shell", "su", "-c", "svc power shutdown", timeout=5)
        else:
            self._run_adb("shell", "input", "keyevent", "KEYCODE_SLEEP", timeout=4)

    def _adb_loop(self) -> None:
        prev_connected = False
        while not self._stop.is_set():
            ok = self.sync_reverse()
            if ok and (not self._startup_wake_done or not prev_connected):
                self._startup_wake_done = True
                self.wake_and_launch(boot_sequence=True)
            prev_connected = ok
            self._stop.wait(4.0)

    def _lock_loop(self) -> None:
        while not self._stop.is_set():
            locked = is_workstation_locked()
            if locked != self.pc_locked:
                self.pc_locked = locked
                if self.on_lock_change:
                    try:
                        self.on_lock_change(locked)
                    except Exception:
                        pass
            self._stop.wait(0.15)
