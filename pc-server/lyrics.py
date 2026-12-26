from __future__ import annotations

import json
import re
import threading
import urllib.parse
import urllib.request
from collections import OrderedDict
from typing import Any

LRC_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")


def parse_lrc(raw_lrc: str) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for raw_line in raw_lrc.splitlines():
        matches = list(LRC_RE.finditer(raw_line))
        if not matches:
            continue
        text = LRC_RE.sub("", raw_line).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_str = m.group(3) or "0"
            frac_ms = int(frac_str.ljust(3, "0")[:3])
            ts_ms = (mins * 60 + secs) * 1000 + frac_ms
            lines.append({"t": ts_ms, "text": text})
    lines.sort(key=lambda x: x["t"])
    return lines


class LyricsFetcher:
    """Async-friendly LRU-cached synced lyrics fetcher backed by lrclib.net."""

    def __init__(self, max_cache: int = 64) -> None:
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_cache = max_cache

    @staticmethod
    def track_key(artist: str, title: str) -> str:
        return f"{artist.strip().lower()}::{title.strip().lower()}"

    def get_cached(self, artist: str, title: str) -> dict[str, Any] | None:
        key = self.track_key(artist, title)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        return None

    def fetch(self, artist: str, title: str, duration_s: int = 0) -> dict[str, Any]:
        key = self.track_key(artist, title)
        cached = self.get_cached(artist, title)
        if cached is not None:
            return cached

        result: dict[str, Any] = {
            "type": "lyrics",
            "track_key": key,
            "title": title,
            "artist": artist,
            "synced": False,
            "lines": [],
        }
        if not title.strip():
            return result

        headers = {"User-Agent": "DeskCompanion/1.1"}
        try:
            params: dict[str, str] = {"track_name": title.strip()}
            if artist.strip():
                params["artist_name"] = artist.strip()
            if duration_s > 0:
                params["duration"] = str(int(duration_s))
            url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
                result = self._build_result(key, title, artist, data)
        except Exception:
            # Fallback to search endpoint for slight title/artist mismatch
            try:
                q = f"{artist.strip()} {title.strip()}".strip()
                url = f"https://lrclib.net/api/search?{urllib.parse.urlencode({'q': q})}"
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as r:
                    items = json.loads(r.read().decode("utf-8"))
                    if isinstance(items, list) and items:
                        # Prefer first hit with synced lyrics
                        best = next((it for it in items if it.get("syncedLyrics")), items[0])
                        result = self._build_result(key, title, artist, best)
            except Exception:
                pass

        with self._lock:
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)
        return result

    @staticmethod
    def _build_result(key: str, title: str, artist: str, data: dict[str, Any]) -> dict[str, Any]:
        synced_raw = data.get("syncedLyrics") or ""
        plain_raw = data.get("plainLyrics") or ""
        if synced_raw:
            parsed = parse_lrc(synced_raw)
            if parsed:
                return {
                    "type": "lyrics",
                    "track_key": key,
                    "title": title,
                    "artist": artist,
                    "synced": True,
                    "lines": parsed,
                }
        if plain_raw:
            lines = [{"t": i * 4000, "text": ln.strip()} for i, ln in enumerate(plain_raw.splitlines()) if ln.strip()]
            return {
                "type": "lyrics",
                "track_key": key,
                "title": title,
                "artist": artist,
                "synced": False,
                "lines": lines,
            }
        return {
            "type": "lyrics",
            "track_key": key,
            "title": title,
            "artist": artist,
            "synced": False,
            "lines": [],
        }
