from __future__ import annotations

import os
from pathlib import Path
import re
import threading
from typing import Any

from actions import _focus_existing_window
from game_boost import run_game_boost
from icon_extractor import extract_action_icon_b64

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

_EXCLUDED_APPIDS = {"228980"}
_EXCLUDED_NAME_PREFIXES = (
    "steamworks common redistributables",
    "proton ",
    "steam linux runtime",
    "steamworks shared",
)
_IGNORED_EXE_TOKENS = (
    "crashhandler",
    "crashreport",
    "easyanticheat",
    "start_protected_game",
    "unins",
    "setup",
    "redist",
    "dxsetup",
    "vcredist",
    "bypass.exe",
    "crs-handler",
)
_KV_RE = re.compile(r'"([^"]+)"\s+"([^"]*)"')
_HEX40_RE = re.compile(r"^[0-9a-f]{40}\.jpg$", re.IGNORECASE)


def find_steam_root() -> Path | None:
    """Locate the Steam installation directory using Windows registry and common fallbacks."""
    candidates: list[str] = []
    if winreg is not None:
        reg_paths = (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        )
        for hive, subkey, value_name in reg_paths:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    if isinstance(val, str) and val.strip():
                        candidates.append(val.strip().replace("/", "\\"))
            except OSError:
                continue

    candidates.extend([
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
    ])

    seen: set[str] = set()
    for raw in candidates:
        norm = os.path.normpath(raw)
        low = norm.lower()
        if low in seen:
            continue
        seen.add(low)
        p = Path(norm)
        if (p / "steam.exe").is_file() or (p / "steamapps").is_dir():
            return p
    return None


def _parse_kv_pairs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in _KV_RE.findall(text):
        lk = key.lower()
        if lk not in out:
            out[lk] = val.replace("\\\\", "\\")
    return out


def _discover_libraries(steam_root: Path) -> list[Path]:
    libs: list[Path] = [steam_root]
    seen = {str(steam_root).lower()}
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
            for key, val in _KV_RE.findall(text):
                if key.lower() != "path":
                    continue
                cleaned = os.path.normpath(val.replace("\\\\", "\\").replace("/", "\\"))
                low = cleaned.lower()
                if low not in seen:
                    p = Path(cleaned)
                    if (p / "steamapps").is_dir():
                        libs.append(p)
                        seen.add(low)
        except OSError:
            pass
    return libs


def _tokenize(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) >= 2}


def _discover_game_exes(install_dir: Path, game_name: str) -> tuple[list[str], Path | None]:
    if not install_dir.is_dir():
        return [], None

    name_tokens = _tokenize(game_name) | _tokenize(install_dir.name)
    candidates: list[tuple[int, int, Path]] = []
    exe_names: list[str] = []
    seen_names: set[str] = set()

    for root, dirs, files in os.walk(install_dir):
        rel_depth = len(Path(root).relative_to(install_dir).parts)
        if rel_depth >= 2:
            dirs[:] = []
        for fname in files:
            low = fname.lower()
            if not low.endswith(".exe"):
                continue
            if any(tok in low for tok in _IGNORED_EXE_TOKENS):
                continue
            full = Path(root) / fname
            try:
                size = full.stat().st_size
            except OSError:
                size = 0
            stem_tokens = _tokenize(full.stem)
            overlap = len(name_tokens & stem_tokens)
            # Bonus if stem closely matches normalized title/dir
            compact_stem = re.sub(r"[^a-z0-9]", "", full.stem.lower())
            compact_name = re.sub(r"[^a-z0-9]", "", game_name.lower())
            if compact_stem and compact_name and (compact_stem in compact_name or compact_name in compact_stem):
                overlap += 3
            candidates.append((overlap, size, full))
            if low not in seen_names:
                seen_names.add(low)
                exe_names.append(low)

    if not candidates:
        return [], None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return exe_names, candidates[0][2]


def _resolve_game_icon_b64(steam_root: Path, appid: str, primary_exe: Path | None) -> str:
    lib_dir = steam_root / "appcache" / "librarycache" / appid
    games_ico_dir = steam_root / "steam" / "games"

    # 1) Official Steam SHA-1 game icon (.ico) matched from librarycache/<appid>/<sha1>.jpg
    jpg_fallback: Path | None = None
    capsule_fallback: Path | None = None
    if lib_dir.is_dir():
        try:
            for entry in lib_dir.iterdir():
                if entry.is_file() and _HEX40_RE.match(entry.name):
                    jpg_fallback = entry
                    ico = games_ico_dir / f"{entry.stem}.ico"
                    if ico.is_file():
                        b64 = extract_action_icon_b64({"type": "launch", "target": str(ico)})
                        if b64:
                            return b64
            for found in lib_dir.rglob("library_capsule.jpg"):
                if found.is_file():
                    capsule_fallback = found
                    break
        except OSError:
            pass

    # 2) Primary game executable icon
    if primary_exe is not None and primary_exe.is_file():
        b64 = extract_action_icon_b64({"type": "launch", "target": str(primary_exe)})
        if b64:
            return b64

    # 3) Cached JPG fallbacks
    for fb in (jpg_fallback, capsule_fallback):
        if fb is not None and fb.is_file():
            b64 = extract_action_icon_b64({"type": "launch", "target": str(fb)})
            if b64:
                return b64

    return ""


class SteamScanner:
    """Zero-dependency, mtime-cached Steam installed games scanner and launcher."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache_sig: tuple[tuple[str, float], ...] | None = None
        self._cached_full: dict[str, Any] = {
            "type": "steam_games",
            "steam_exe": "",
            "steam_icon_png": "",
            "games": [],
        }

    def get_installed_games(self) -> dict[str, Any]:
        with self._lock:
            steam_root = find_steam_root()
            if steam_root is None:
                return {
                    "type": "steam_games",
                    "steam_exe": "",
                    "steam_icon_png": "",
                    "games": [],
                }

            libs = _discover_libraries(steam_root)
            manifests: list[tuple[Path, Path]] = []
            sig_items: list[tuple[str, float]] = [(str(steam_root).lower(), 0.0)]
            for lib in libs:
                sapps = lib / "steamapps"
                try:
                    for acf in sorted(sapps.glob("appmanifest_*.acf")):
                        mtime = acf.stat().st_mtime
                        manifests.append((lib, acf))
                        sig_items.append((str(acf).lower(), mtime))
                except OSError:
                    continue

            sig = tuple(sig_items)
            if self._cache_sig == sig:
                return self._cached_full

            steam_exe = steam_root / "steam.exe"
            steam_icon_png = (
                extract_action_icon_b64({"type": "launch", "target": str(steam_exe)})
                if steam_exe.is_file()
                else None
            ) or ""

            games: list[dict[str, Any]] = []
            seen_appids: set[str] = set()
            for lib, acf in manifests:
                try:
                    kv = _parse_kv_pairs(acf.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
                appid = kv.get("appid", "").strip()
                name = kv.get("name", "").strip()
                installdir = kv.get("installdir", "").strip()
                try:
                    state_flags = int(kv.get("stateflags", "0") or 0)
                except ValueError:
                    state_flags = 0

                if not appid or not name or appid in seen_appids:
                    continue
                if (state_flags & 4) == 0:
                    continue
                if appid in _EXCLUDED_APPIDS:
                    continue
                name_low = name.lower()
                if any(name_low.startswith(pref) for pref in _EXCLUDED_NAME_PREFIXES):
                    continue

                seen_appids.add(appid)
                game_dir = lib / "steamapps" / "common" / installdir if installdir else Path()
                exe_names, primary_exe = _discover_game_exes(game_dir, name) if installdir else ([], None)
                icon_png = _resolve_game_icon_b64(steam_root, appid, primary_exe)
                games.append({
                    "appid": appid,
                    "name": name,
                    "icon_png": icon_png,
                    "exe_names": exe_names,
                })

            games.sort(key=lambda g: g["name"].lower())
            result = {
                "type": "steam_games",
                "steam_exe": str(steam_exe) if steam_exe.is_file() else "",
                "steam_icon_png": steam_icon_png,
                "games": games,
            }
            self._cache_sig = sig
            self._cached_full = result
            return result

    def client_payload(self) -> dict[str, Any]:
        full = self.get_installed_games()
        return {
            "type": "steam_games",
            "steam_icon_png": full.get("steam_icon_png", ""),
            "games": [
                {
                    "appid": g["appid"],
                    "name": g["name"],
                    "icon_png": g.get("icon_png", ""),
                }
                for g in full.get("games", [])
            ],
        }

    def launch_or_focus(self, appid: str, game_boost_cfg: dict[str, Any] | None = None) -> str:
        clean_id = str(appid or "").strip()
        if not clean_id:
            return "error:missing_appid"

        try:
            if clean_id == "__client__":
                if _focus_existing_window("steamwebhelper.exe") or _focus_existing_window("steam.exe"):
                    return "focused:steam.exe"
                if hasattr(os, "startfile"):
                    os.startfile("steam://open/main")
                return "steam:client"

            full = self.get_installed_games()
            game = next((g for g in full.get("games", []) if g.get("appid") == clean_id), None)
            if game:
                for exe in game.get("exe_names", []):
                    if _focus_existing_window(exe):
                        return f"focused:{exe}"

            if game_boost_cfg is None or bool(game_boost_cfg.get("enabled", True)):
                run_game_boost(game_boost_cfg)

            if hasattr(os, "startfile"):
                os.startfile(f"steam://rungameid/{clean_id}")
            return f"steam_run:{clean_id}"
        except Exception as e:
            return f"error:{e}"
