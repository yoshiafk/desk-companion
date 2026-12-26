from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import platform
import socket
import struct
import subprocess
import threading
import time
from typing import Any
import urllib.request

import psutil

from fps_monitor import FpsMonitor

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NVML_TEMPERATURE_GPU = 0


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class _NvmlReader:
    """Direct nvml.dll GPU reader (~0.4 ms per sample, zero child process spawn)."""

    def __init__(self) -> None:
        self._lib: Any = None
        self._handle = ctypes.c_void_p()
        self._name: str = "GPU"
        self.available: bool = False
        self._init()

    def _init(self) -> None:
        if platform.system() != "Windows":
            return
        try:
            lib = ctypes.CDLL("nvml.dll")
            if lib.nvmlInit_v2() != 0:
                return
            handle = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                return
            name_buf = ctypes.create_string_buffer(96)
            if lib.nvmlDeviceGetName(handle, name_buf, 96) == 0:
                raw_name = name_buf.value.decode("utf-8", errors="ignore")
                self._name = raw_name.replace("NVIDIA GeForce ", "").strip() or "GPU"
            self._lib = lib
            self._handle = handle
            self.available = True
        except Exception:
            self.available = False

    def read(self) -> dict[str, Any] | None:
        if not self.available or self._lib is None:
            return None
        try:
            util = _NvmlUtilization()
            mem = _NvmlMemory()
            temp = ctypes.c_uint()
            power_mw = ctypes.c_uint()

            u_rc = self._lib.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util))
            t_rc = self._lib.nvmlDeviceGetTemperature(self._handle, NVML_TEMPERATURE_GPU, ctypes.byref(temp))
            m_rc = self._lib.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem))
            p_rc = self._lib.nvmlDeviceGetPowerUsage(self._handle, ctypes.byref(power_mw))

            if u_rc != 0 and m_rc != 0 and t_rc != 0:
                return None

            return {
                "name": self._name,
                "load": int(util.gpu) if u_rc == 0 else 0,
                "temp_c": round(float(temp.value), 1) if t_rc == 0 else None,
                "vram_used_mb": int(round(mem.used / (1024 * 1024))) if m_rc == 0 else 0,
                "vram_total_mb": int(round(mem.total / (1024 * 1024))) if m_rc == 0 else 0,
                "power_w": round(power_mw.value / 1000.0, 1) if p_rc == 0 else None,
            }
        except Exception:
            return None


_FILE_MAP_READ = 0x0004
_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if platform.system() == "Windows" else None
if _k32 is not None:
    _k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenFileMappingW.restype = wintypes.HANDLE
    _k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    _k32.MapViewOfFile.restype = wintypes.LPVOID
    _k32.UnmapViewOfFile.argtypes = [wintypes.LPVOID]
    _k32.UnmapViewOfFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.GetTickCount.argtypes = []
    _k32.GetTickCount.restype = wintypes.DWORD

    _u32_idle = ctypes.WinDLL("user32", use_last_error=True)

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    _u32_idle.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    _u32_idle.GetLastInputInfo.restype = wintypes.BOOL


def get_pc_idle_seconds() -> float:
    """Return seconds since last mouse/keyboard input on Windows (< 0.02 ms)."""
    if _k32 is None or platform.system() != "Windows":
        return 0.0
    try:
        lii = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
        if not _u32_idle.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        tick = int(_k32.GetTickCount()) & 0xFFFFFFFF
        return ((tick - int(lii.dwTime)) & 0xFFFFFFFF) / 1000.0
    except Exception:
        return 0.0


def _read_existing_mmf(tagname: str, length: int, offset: int = 0) -> bytes | None:
    """Open an existing Windows file mapping read-only without ever creating a blank one."""
    if _k32 is None:
        return None
    h = _k32.OpenFileMappingW(_FILE_MAP_READ, False, tagname)
    if not h:
        return None
    ptr = None
    try:
        ptr = _k32.MapViewOfFile(h, _FILE_MAP_READ, 0, 0, 0)
        if not ptr:
            return None
        return ctypes.string_at(ptr + offset, length)
    except Exception:
        return None
    finally:
        if ptr:
            _k32.UnmapViewOfFile(ptr)
        _k32.CloseHandle(h)


def _read_coretemp_sm() -> tuple[float | None, float | None]:
    """Read Core Temp shared memory (CORE_TEMP_SHARED_DATA) if running.
    Returns (temp_c, freq_ghz). Verified offsets for Core Temp v1.21.0:
      0..1023    uiLoad[256]     (uint32)
      1024..1535 uiTjMax[128]    (uint32)
      1536..1539 uiCoreCnt       (uint32)
      1540..1543 uiCPUCnt        (uint32)
      1544..2567 fTemp[256]      (float32)
      2572..2575 fCPUSpeed       (float32, MHz)
      2684       ucFahrenheit    (uint8)
      2685       ucDeltaToTjMax  (uint8)
    """
    raw = None
    for tag in ("CoreTempMappingObject", "CoreTempMappingObjectEx", "Global\\CoreTempMappingObject"):
        raw = _read_existing_mmf(tag, 2700)
        if raw is not None:
            break
    if raw is None or len(raw) < 2686:
        return None, None
    try:
        ui_tj_max = struct.unpack_from("<128I", raw, 1024)
        core_cnt = struct.unpack_from("<I", raw, 1536)[0]
        if core_cnt == 0 or core_cnt > 256:
            return None, None
        temps = struct.unpack_from(f"<{core_cnt}f", raw, 1544)
        cpu_speed_mhz = struct.unpack_from("<f", raw, 2572)[0]
        uc_fahrenheit = raw[2684]
        uc_delta = raw[2685]
        valid: list[float] = []
        for i, val in enumerate(temps):
            c = float(val)
            if uc_delta:
                tj = ui_tj_max[min(i, 127)] or ui_tj_max[0]
                if tj > 0:
                    c = float(tj) - c
            elif uc_fahrenheit:
                c = (c - 32.0) * 5.0 / 9.0
            if 5.0 < c < 125.0:
                valid.append(c)
        temp_c = round(max(valid), 1) if valid else None
        freq_ghz = round(float(cpu_speed_mhz) / 1000.0, 2) if 500.0 < cpu_speed_mhz < 9000.0 else None
        return temp_c, freq_ghz
    except Exception:
        return None, None


def _read_hwinfo_sm() -> float | None:
    """Read HWiNFO64 shared memory (Global\\HWiNFO_SENS_SM2) if running."""
    hdr = _read_existing_mmf("Global\\HWiNFO_SENS_SM2", 44)
    if hdr is None or len(hdr) < 44:
        return None
    sig, _ver, _rev, _poll, _s_off, _s_size, _s_num, r_off, r_size, r_num = struct.unpack_from("<IIIdIIIIII", hdr, 0)
    if sig != 0x53695748 or r_size < 276 or r_num == 0 or r_num > 4096:
        return None
    blob = _read_existing_mmf("Global\\HWiNFO_SENS_SM2", r_size * r_num, offset=r_off)
    if blob is None:
        return None

    preferred: tuple[str, ...] = ("tctl/tdie", "cpu package", "cpu die", "tdie", "cpu (tctl")
    fallback_val: float | None = None
    for i in range(r_num):
        base = i * r_size
        if base + 276 > len(blob):
            break
        t_reading = struct.unpack_from("<I", blob, base)[0]
        if t_reading != 1:  # SENSOR_TYPE_TEMP
            continue
        label_orig = blob[base + 12 : base + 140].split(b"\x00", 1)[0].decode("latin-1", errors="ignore").lower()
        label_user = blob[base + 140 : base + 268].split(b"\x00", 1)[0].decode("latin-1", errors="ignore").lower()
        val = struct.unpack_from("<d", blob, base + 284 if base + 292 <= len(blob) else base + 268)[0]
        if not (5.0 < val < 125.0):
            continue
        label = label_user or label_orig
        if any(p in label for p in preferred):
            return round(float(val), 1)
        if fallback_val is None and "cpu" in label:
            fallback_val = round(float(val), 1)
    return fallback_val


def _find_lhm_temp_in_tree(node: dict[str, Any], in_temp: bool = False) -> float | None:
    text = str(node.get("Text", ""))
    low = text.lower()
    now_temp = in_temp or low == "temperatures"
    if now_temp:
        val_str = str(node.get("Value", "")).strip()
        if any(k in low for k in ("tctl/tdie", "cpu package", "tdie")) and val_str:
            num_part = val_str.split(" ")[0].replace(",", ".")
            try:
                v = float(num_part)
                if 5.0 < v < 125.0:
                    return round(v, 1)
            except ValueError:
                pass
    for child in node.get("Children", []) or []:
        found = _find_lhm_temp_in_tree(child, now_temp)
        if found is not None:
            return found
    return None


def _read_lhm_http() -> float | None:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=0.4) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return _find_lhm_temp_in_tree(data)
    except Exception:
        return None


def _read_lhm_wmi() -> float | None:
    for ns in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
        ps = (
            f"Get-CimInstance -Namespace {ns} -ClassName Sensor -ErrorAction Stop | "
            "Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'Tctl|Package|CPU' } | "
            "Select-Object -First 1 -ExpandProperty Value"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=CREATE_NO_WINDOW,
            )
            if r.returncode == 0 and r.stdout.strip():
                v = float(r.stdout.strip().splitlines()[0].replace(",", "."))
                if 5.0 < v < 125.0:
                    return round(v, 1)
        except Exception:
            continue
    return None


class TelemetryCollector:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._nvml = _NvmlReader()
        self._fps = FpsMonitor()
        self._gpu: dict[str, Any] = {
            "name": "GPU",
            "load": 0,
            "temp_c": None,
            "vram_used_mb": 0,
            "vram_total_mb": 0,
            "power_w": None,
        }
        self._cpu_temp_c: float | None = None
        self._cpu_temp_source: str = ""
        self._cpu_freq_ghz: float | None = None
        self._lhm_running: bool = False
        self._last_proc_scan_ts: float = 0.0
        self._last_wmi_ts: float = 0.0
        self._last_ping_ts: float = 0.0
        self._ping_ms: int | None = None
        try:
            self._last_net = psutil.net_io_counters()
        except Exception:
            self._last_net = None
        self._last_net_ts: float = time.monotonic()
        self._net_rate: dict[str, float] = {"down_mb_s": 0.0, "up_mb_s": 0.0}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._poll_slow_sensors, daemon=True)
        # Prime psutil cpu_percent so the first real call is accurate
        psutil.cpu_percent(interval=None)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._fps.stop()

    def _poll_nvidia_smi(self) -> dict[str, Any] | None:
        try:
            r = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=CREATE_NO_WINDOW,
            )
            if r.returncode != 0 or not r.stdout.strip():
                return None
            line = r.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                return None

            def _num(val: str) -> float | None:
                try:
                    return float(val)
                except ValueError:
                    return None

            name = parts[0].replace("NVIDIA GeForce ", "").strip()
            load = int(round(_num(parts[1]) or 0))
            temp = _num(parts[2])
            vram_used = int(round(_num(parts[3]) or 0))
            vram_total = int(round(_num(parts[4]) or 0))
            power = round(_num(parts[5]), 1) if len(parts) >= 6 and _num(parts[5]) is not None else None
            return {
                "name": name,
                "load": load,
                "temp_c": round(temp, 1) if temp is not None else None,
                "vram_used_mb": vram_used,
                "vram_total_mb": vram_total,
                "power_w": power,
            }
        except Exception:
            return None

    def _check_lhm_process(self) -> bool:
        now = time.monotonic()
        if (now - self._last_proc_scan_ts) < 5.0:
            return self._lhm_running
        self._last_proc_scan_ts = now
        found = False
        try:
            for p in psutil.process_iter(["name"]):
                name = (p.info.get("name") or "").lower()
                if "librehardwaremonitor" in name or "openhardwaremonitor" in name:
                    found = True
                    break
        except Exception:
            found = False
        self._lhm_running = found
        return found

    def _poll_cpu_temp(self) -> tuple[float | None, str, float | None]:
        if platform.system() != "Windows":
            return None, "", None
        ct, ct_freq = _read_coretemp_sm()
        if ct is not None:
            return ct, "coretemp", ct_freq
        hw = _read_hwinfo_sm()
        if hw is not None:
            return hw, "hwinfo", None
        if self._check_lhm_process():
            http_t = _read_lhm_http()
            if http_t is not None:
                return http_t, "lhm", None
            now = time.monotonic()
            if (now - self._last_wmi_ts) >= 2.0:
                self._last_wmi_ts = now
                wmi_t = _read_lhm_wmi()
                if wmi_t is not None:
                    return wmi_t, "lhm_wmi", None
        return None, "", None

    def _probe_ping_ms(self) -> int | None:
        try:
            t0 = time.perf_counter()
            with socket.create_connection(("1.1.1.1", 443), timeout=0.8):
                return int(round((time.perf_counter() - t0) * 1000.0))
        except OSError:
            return None

    def _poll_slow_sensors(self) -> None:
        while not self._stop.is_set():
            gpu_fallback = None if self._nvml.available else self._poll_nvidia_smi()
            cpu_temp, cpu_src, cpu_freq = self._poll_cpu_temp()
            now = time.monotonic()
            ping_ms: int | None = None
            update_ping = (now - self._last_ping_ts) >= 3.0
            if update_ping:
                self._last_ping_ts = now
                ping_ms = self._probe_ping_ms()
            with self._lock:
                if gpu_fallback is not None:
                    self._gpu = gpu_fallback
                self._cpu_temp_c = cpu_temp
                self._cpu_temp_source = cpu_src
                self._cpu_freq_ghz = cpu_freq
                if update_ping:
                    self._ping_ms = ping_ms
            self._stop.wait(0.5)

    def snapshot(self) -> dict[str, Any]:
        cpu_load = round(psutil.cpu_percent(interval=None), 1)
        freq = psutil.cpu_freq()
        mem = psutil.virtual_memory()

        now = time.monotonic()
        dt = now - self._last_net_ts
        if dt >= 0.15:
            try:
                cur_net = psutil.net_io_counters()
                if self._last_net is not None:
                    down_s = max(0.0, (cur_net.bytes_recv - self._last_net.bytes_recv) / dt)
                    up_s = max(0.0, (cur_net.bytes_sent - self._last_net.bytes_sent) / dt)
                    self._net_rate = {
                        "down_mb_s": round(down_s / (1024.0 * 1024.0), 1),
                        "up_mb_s": round(up_s / (1024.0 * 1024.0), 1),
                    }
                self._last_net = cur_net
                self._last_net_ts = now
            except Exception:
                pass

        nvml_gpu = self._nvml.read()
        with self._lock:
            if nvml_gpu is not None:
                self._gpu = nvml_gpu
                gpu = dict(nvml_gpu)
            else:
                gpu = dict(self._gpu)
            cpu_temp = self._cpu_temp_c
            cpu_src = self._cpu_temp_source
            ct_freq = self._cpu_freq_ghz
            ping_ms = self._ping_ms
            net_rate = dict(self._net_rate)

        fps, fps_low, fps_app, fg_exe = self._fps.read()
        gpu["fps"] = fps
        gpu["fps_1pct_low"] = fps_low
        gpu["fps_app"] = fps_app

        freq_ghz = ct_freq if ct_freq is not None else (round(freq.current / 1000.0, 2) if freq else None)

        return {
            "cpu": {
                "load": cpu_load,
                "freq_ghz": freq_ghz,
                "temp_c": cpu_temp,
                "temp_source": cpu_src,
                "cores": psutil.cpu_count(logical=False) or psutil.cpu_count() or 0,
            },
            "gpu": gpu,
            "ram": {
                "percent": round(mem.percent, 1),
                "used_gb": round(mem.used / (1024 ** 3), 1),
                "total_gb": round(mem.total / (1024 ** 3), 1),
            },
            "net": {
                "down_mb_s": net_rate["down_mb_s"],
                "up_mb_s": net_rate["up_mb_s"],
                "ping_ms": ping_ms,
            },
            "fg_exe": fg_exe,
            "ts": int(time.time()),
        }
