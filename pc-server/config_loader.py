from __future__ import annotations

import copy
import json
import os
import socket
from pathlib import Path
from typing import Any

from icon_extractor import extract_action_icon_b64

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
EXAMPLE_CONFIG_PATH = ROOT_DIR / "config.example.json"


def get_lan_ip() -> str:
    """Return the PC's primary non-loopback IPv4 address for Wi-Fi LAN fallback."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("1.1.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


class ConfigManager:
    def __init__(self) -> None:
        self.path: Path = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH
        self._mtime: float = 0.0
        self.data: dict[str, Any] = {}
        self.reload(force=True)

    def reload(self, force: bool = False) -> bool:
        target = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH
        try:
            mtime = os.path.getmtime(target)
        except OSError:
            return False
        if not force and target == self.path and mtime == self._mtime:
            return False
        with open(target, "r", encoding="utf-8") as f:
            self.data = json.load(f)
        self.path = target
        self._mtime = mtime
        return True

    def resolve_bind_host(self) -> str:
        raw = str(self.data.get("bind_host", "127.0.0.1")).strip()
        return raw or "127.0.0.1"

    def advertised_host_ip(self) -> str:
        return get_lan_ip() if self.resolve_bind_host() == "0.0.0.0" else "127.0.0.1"

    def resolve_adb_path(self) -> Path:
        raw = self.data.get("adb_path", "../../platform-tools/adb.exe")
        p = Path(raw)
        if not p.is_absolute():
            p = (Path(__file__).resolve().parent / p).resolve()
        return p

    def client_payload(self) -> dict[str, Any]:
        pages = copy.deepcopy(self.data.get("pages", []))
        for page in pages:
            for act in page.get("actions", []):
                b64 = extract_action_icon_b64(act)
                if b64:
                    act["icon_png"] = b64
        return {
            "type": "config",
            "host_ip": self.advertised_host_ip(),
            "port": int(self.data.get("port", 8765)),
            "telemetry_interval_ms": int(self.data.get("telemetry_interval_ms", 250)),
            "idle_dim_seconds": int(self.data.get("idle_dim_seconds", 300)),
            "auto_profile_switch": bool(self.data.get("auto_profile_switch", True)),
            "battery_cap": self.data.get("battery_cap", {"enabled": True, "stop_pct": 60, "resume_pct": 50}),
            "sensors": self.data.get("sensors", {"auto_brightness": True, "min_brightness": 0.10, "max_brightness": 0.45, "proximity_wave_mute": False}),
            "power_sync": self.data.get(
                "power_sync",
                {
                    "shutdown_mode": "deep_sleep",
                    "offline_sleep_seconds": 15,
                    "boot_animation": True,
                    "boot_sound": True,
                    "sound_output": "phone",
                    "sound_volume": 0.65,
                },
            ),
            "pages": pages,
        }
