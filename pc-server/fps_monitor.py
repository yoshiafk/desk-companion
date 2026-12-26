from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import glob
import os
import platform
import shutil
import struct
import subprocess
import threading
import time
from typing import Any

import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_IS_WINDOWS = platform.system() == "Windows"

_IGNORED_PROCESSES = {
    "",
    "dwm.exe",
    "csrss.exe",
    "explorer.exe",
    "logonui.exe",
    "lockapp.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "textinputhost.exe",
    "applicationframehost.exe",
    "systemsettings.exe",
    "taskmgr.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "arc.exe",
    "antigravity.exe",
    "code.exe",
    "cursor.exe",
    "windowsterminal.exe",
    "wt.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "spotify.exe",
    "discord.exe",
    "steamwebhelper.exe",
    "epicwebhelper.exe",
    "armourycrate.exe",
    "armourycrate.usersessionhelper.exe",
    "core temp.exe",
    "nvidia overlay.exe",
    "nvidia share.exe",
    "nvcontainer.exe",
    "python.exe",
    "pythonw.exe",
    "presentmon.exe",
    "conhost.exe",
}

if _IS_WINDOWS:
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _u32.GetForegroundWindow.argtypes = []
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32.GetWindowTextW.restype = ctypes.c_int

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenFileMappingW.restype = wintypes.HANDLE
    _k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    _k32.MapViewOfFile.restype = wintypes.LPVOID
    _k32.UnmapViewOfFile.argtypes = [wintypes.LPVOID]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _find_presentmon() -> str | None:
    w = shutil.which("presentmon")
    if w and os.path.isfile(w):
        return w
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        link = os.path.join(local, "Microsoft", "WinGet", "Links", "presentmon.exe")
        if os.path.isfile(link):
            return link
        pkgs = glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Intel.PresentMon*", "**", "presentmon.exe"), recursive=True)
        if pkgs:
            return pkgs[0]
    return None


def _foreground_pid_and_title() -> tuple[int, str]:
    if not _IS_WINDOWS:
        return 0, ""
    hwnd = _u32.GetForegroundWindow()
    if not hwnd:
        return 0, ""
    pid = wintypes.DWORD(0)
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    buf = ctypes.create_unicode_buffer(128)
    _u32.GetWindowTextW(hwnd, buf, 128)
    return int(pid.value), buf.value.strip()


def _read_rtss_fps() -> tuple[int | None, str]:
    """Optional fallback: read RTSS (MSI Afterburner) shared memory if running."""
    if not _IS_WINDOWS:
        return None, ""
    h = _k32.OpenFileMappingW(0x0004, False, "RTSSSharedMemoryV2")
    if not h:
        return None, ""
    ptr = None
    try:
        ptr = _k32.MapViewOfFile(h, 0x0004, 0, 0, 0)
        if not ptr:
            return None, ""
        hdr = ctypes.string_at(ptr, 28)
        sig, _ver, arr_size, arr_off, arr_cnt = struct.unpack_from("<IIIII", hdr, 0)
        if sig != 0x52545353 or arr_cnt == 0 or arr_size < 276:  # 'RTSS'
            return None, ""
        now_ms = int(ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF)
        fg_pid, _ = _foreground_pid_and_title()
        best: tuple[int | None, str] = (None, "")
        for i in range(min(arr_cnt, 64)):
            entry = ctypes.string_at(ptr + arr_off + i * arr_size, min(arr_size, 320))
            pid = struct.unpack_from("<I", entry, 0)[0]
            if pid == 0:
                continue
            name_raw = entry[4:264].split(b"\x00", 1)[0].decode("latin-1", errors="ignore")
            app_name = os.path.basename(name_raw)
            time0, time1, frames = struct.unpack_from("<III", entry, 264)
            if frames == 0 or time1 <= time0:
                continue
            # Ignore stale entries older than 2 seconds
            if ((now_ms - time1) & 0xFFFFFFFF) > 2000:
                continue
            fps = int(round(1000.0 * frames / float(time1 - time0)))
            if 1 <= fps <= 999:
                if pid == fg_pid:
                    return fps, app_name
                if best[0] is None and app_name.lower() not in _IGNORED_PROCESSES:
                    best = (fps, app_name)
        return best
    except Exception:
        return None, ""
    finally:
        if ptr:
            _k32.UnmapViewOfFile(ptr)
        _k32.CloseHandle(h)


class FpsMonitor:
    """Anti-cheat-safe passive in-game FPS monitor powered by Intel PresentMon ETW
    (zero DLL injection) with optional RTSS shared-memory fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._samples_by_pid: dict[int, deque[tuple[float, float]]] = {}
        self._app_by_pid: dict[int, str] = {}
        self._pid_name_cache: dict[int, tuple[float, str]] = {}
        self._fg_pid: int = 0
        self._fg_title: str = ""
        self._last_fg_check: float = 0.0
        self._presentmon_path = _find_presentmon() if _IS_WINDOWS else None
        self._thread: threading.Thread | None = None
        if self._presentmon_path:
            self._thread = threading.Thread(target=self._run_presentmon, daemon=True, name="PresentMonFPS")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _resolve_pid_name(self, pid: int, reported_name: str) -> str:
        rep = reported_name.strip()
        if rep and rep.lower() != "<unknown>":
            return rep
        now = time.monotonic()
        cached = self._pid_name_cache.get(pid)
        if cached and (now - cached[0]) < 10.0:
            return cached[1]
        name = ""
        try:
            name = psutil.Process(pid).name() or ""
        except Exception:
            name = ""
        self._pid_name_cache[pid] = (now, name)
        return name

    def _run_presentmon(self) -> None:
        assert self._presentmon_path is not None
        cmd = [
            self._presentmon_path,
            "--output_stdout",
            "--no_console_stats",
            "--stop_existing_session",
            "--session_name", "DeskCompanionPM",
            "--v2_metrics",
            "--no_track_display",
            "--no_track_input",
            "--no_track_gpu",
        ]
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    creationflags=CREATE_NO_WINDOW,
                )
                self._proc = proc
                assert proc.stdout is not None
                idx_app = -1
                idx_pid = -1
                idx_ft = -1
                header_parsed = False

                for raw in proc.stdout:
                    if self._stop.is_set():
                        break
                    line = raw.strip()
                    if not line:
                        continue
                    parts = line.split(",")
                    if not header_parsed:
                        lower = [p.strip().lower() for p in parts]
                        if "processid" in lower and ("frametime" in lower or "msbetweenpresents" in lower):
                            idx_app = lower.index("application") if "application" in lower else 0
                            idx_pid = lower.index("processid")
                            idx_ft = lower.index("frametime") if "frametime" in lower else lower.index("msbetweenpresents")
                            header_parsed = True
                        continue

                    if len(parts) <= max(idx_app, idx_pid, idx_ft):
                        continue
                    try:
                        pid = int(parts[idx_pid])
                        ft_ms = float(parts[idx_ft])
                    except ValueError:
                        continue
                    if pid <= 4 or ft_ms <= 0.2 or ft_ms > 1000.0:
                        continue

                    raw_app = parts[idx_app].strip()
                    now = time.monotonic()
                    with self._lock:
                        if raw_app and raw_app.lower() != "<unknown>":
                            self._app_by_pid[pid] = raw_app
                        dq = self._samples_by_pid.get(pid)
                        if dq is None:
                            dq = deque(maxlen=180)
                            self._samples_by_pid[pid] = dq
                        dq.append((now, ft_ms))
                        # Trim old entries lazily
                        cutoff = now - 2.0
                        while dq and dq[0][0] < cutoff:
                            dq.popleft()
            except Exception:
                pass
            finally:
                if self._proc is not None and self._proc.poll() is None:
                    try:
                        self._proc.terminate()
                    except Exception:
                        pass
                self._proc = None
            if not self._stop.is_set():
                self._stop.wait(2.0)

    def read(self) -> tuple[int | None, int | None, str, str]:
        if not _IS_WINDOWS:
            return None, None, "", ""
        now = time.monotonic()
        if (now - self._last_fg_check) >= 0.4:
            self._last_fg_check = now
            self._fg_pid, self._fg_title = _foreground_pid_and_title()

        cutoff = now - 1.5
        fg_pid = self._fg_pid
        fg_exe = ""
        if fg_pid > 4:
            with self._lock:
                reported = self._app_by_pid.get(fg_pid, "")
            fg_exe = self._resolve_pid_name(fg_pid, reported).lower()

        with self._lock:
            # Check foreground window PID directly (works even for elevated/ACE games)
            if fg_pid > 4 and fg_pid in self._samples_by_pid:
                if fg_exe and fg_exe not in _IGNORED_PROCESSES:
                    dq = self._samples_by_pid[fg_pid]
                    recent = [ft for ts, ft in dq if ts >= cutoff]
                    if len(recent) >= 4:
                        avg_ms = sum(recent) / len(recent)
                        if avg_ms > 0.5:
                            fps = max(1, min(999, int(round(1000.0 / avg_ms))))
                            fps_1pct_low: int | None = None
                            if len(recent) >= 20:
                                sorted_ft = sorted(recent)
                                p99_ms = sorted_ft[min(len(sorted_ft) - 1, int(len(sorted_ft) * 0.99))]
                                if p99_ms > 0.5:
                                    fps_1pct_low = max(1, min(fps, int(round(1000.0 / p99_ms))))
                            label = fg_exe or self._fg_title or "Game"
                            return fps, fps_1pct_low, label, fg_exe

            # Prune stale PIDs periodically
            stale = [pid for pid, dq in self._samples_by_pid.items() if not dq or dq[-1][0] < now - 5.0]
            for pid in stale:
                self._samples_by_pid.pop(pid, None)
                self._app_by_pid.pop(pid, None)

        # Optional RTSS fallback
        rtss_fps, rtss_app = _read_rtss_fps()
        return rtss_fps, None, rtss_app, fg_exe
