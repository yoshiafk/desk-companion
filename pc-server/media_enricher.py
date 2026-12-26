from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import gzip
import http.client
import json
import os
import re
import threading
import time
from typing import Any
import urllib.request

_NETFLIX_WATCH_RE = re.compile(r"netflix\.com/watch/(\d+)", re.IGNORECASE)
_YOUTUBE_ID_RE = re.compile(r"(?:youtube\.com/watch\?[^#\s]*v=|youtu\.be/)([A-Za-z0-9_-]{11})", re.IGNORECASE)
_LD_JSON_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_OG_META_RE_CACHE: dict[str, re.Pattern[str]] = {}
_HEX_ESC_RE = re.compile(r"\\x([0-9a-fA-F]{2})")
_UNI_ESC_RE = re.compile(r"\\u([0-9a-fA-F]{4})")

_SEASON_MARKER = '"__typename":"Season","episodes":'
_EP_MARKER = '"__typename":"Episode",'
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def _unescape_netflix_str(raw: str) -> str:
    if not raw:
        return ""
    s = raw.replace(r"\/", "/").replace(r'\"', '"').replace(r"\\", "\\")
    s = _HEX_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), s)
    s = _UNI_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), s)
    return s.strip()


def _extract_meta_prop(html: str, prop: str) -> str:
    pat = _OG_META_RE_CACHE.get(prop)
    if pat is None:
        pat = re.compile(
            rf'(?:property|name)="{re.escape(prop)}"[^>]*content="([^"]+)"|content="([^"]+)"[^>]*(?:property|name)="{re.escape(prop)}"',
            re.IGNORECASE,
        )
        _OG_META_RE_CACHE[prop] = pat
    m = pat.search(html)
    if not m:
        return ""
    val = m.group(1) or m.group(2) or ""
    return val.replace("&amp;", "&").strip()


def _extract_balanced_object(text: str, open_brace_idx: int, max_len: int = 400_000) -> str:
    depth = 0
    in_str = False
    esc = False
    end = min(len(text), open_brace_idx + max_len)
    for i in range(open_brace_idx, end):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx : i + 1]
    return ""


def _http_get_bytes(url: str, accept_gzip: bool = False, timeout: float = 10.0) -> tuple[bytes, str]:
    headers = {"User-Agent": _USER_AGENT}
    if accept_gzip:
        headers["Accept-Encoding"] = "gzip"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        try:
            raw = r.read()
        except http.client.IncompleteRead as e:
            raw = e.partial
        enc = (r.headers.get("Content-Encoding") or "").lower()
    if accept_gzip and "gzip" in enc and raw:
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return raw, enc


def _parse_season_episodes(html: str) -> list[dict[str, Any]]:
    """Index all Season -> Episode nodes from Netflix public title page HTML."""
    results: list[dict[str, Any]] = []
    pos = 0
    while True:
        idx = html.find(_SEASON_MARKER, pos)
        if idx < 0:
            break
        open_idx = html.rfind("{", max(0, idx - 8), idx + 1)
        pos = idx + len(_SEASON_MARKER)
        if open_idx < 0:
            continue
        block = _extract_balanced_object(html, open_idx)
        if not block:
            continue

        # Season label / number usually sits after the episodes array inside the Season node
        tail_start = block.rfind("]")
        tail = block[tail_start:] if tail_start >= 0 else block[-600:]
        season_label = ""
        m_stitle = re.search(r'"(?:title|shortName|name)":"((?:[^"\\]|\\.)*)"', tail)
        if m_stitle:
            season_label = _unescape_netflix_str(m_stitle.group(1))
        m_snum = re.search(r'"number":(\d+)', tail)
        if not season_label and m_snum:
            season_label = f"S{int(m_snum.group(1))}"

        ep_pos = 0
        while True:
            eidx = block.find(_EP_MARKER, ep_pos)
            if eidx < 0:
                break
            e_open = block.rfind("{", max(0, eidx - 8), eidx + 1)
            ep_pos = eidx + len(_EP_MARKER)
            if e_open < 0:
                continue
            ep_block = _extract_balanced_object(block, e_open, max_len=16_000)
            if not ep_block:
                continue

            m_vid = re.search(r'"videoId":(\d+)', ep_block)
            if not m_vid:
                continue
            vid = m_vid.group(1)
            m_num = re.search(r'"number":(\d+)', ep_block)
            ep_num = int(m_num.group(1)) if m_num else 0
            m_title = re.search(r'"title":"((?:[^"\\]|\\.)*)"', ep_block)
            ep_title = _unescape_netflix_str(m_title.group(1)) if m_title else ""
            m_rt = re.search(r'"runtimeSec":(\d+)', ep_block)
            runtime_s = int(m_rt.group(1)) if m_rt else 0
            m_still = re.search(r'"merchStill300":\{[^}]*?"url":"((?:[^"\\]|\\.)*)"', ep_block)
            still_url = _unescape_netflix_str(m_still.group(1)) if m_still else ""

            results.append({
                "watch_id": vid,
                "season_label": season_label,
                "episode_number": ep_num,
                "episode_title": ep_title,
                "runtime_s": runtime_s,
                "episode_still_url": still_url,
            })
    return results


def parse_netflix_title_html(html: str, requested_watch_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse show-level ld+json/og metadata and all embedded episode nodes."""
    show_title = ""
    content_type = ""
    genre = ""
    rating = ""
    artwork_url = ""

    for m in _LD_JSON_RE.finditer(html):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("name"):
            show_title = str(data.get("name") or "").strip()
            content_type = str(data.get("@type") or "").strip()
            genre = str(data.get("genre") or "").strip()
            rating = str(data.get("contentRating") or "").strip()
            img = data.get("image")
            if isinstance(img, str):
                artwork_url = img.strip()
            elif isinstance(img, dict) and img.get("url"):
                artwork_url = str(img["url"]).strip()
            break

    if not show_title:
        og_t = _extract_meta_prop(html, "og:title")
        og_t = re.sub(r"^Watch\s+", "", og_t, flags=re.IGNORECASE)
        og_t = re.sub(r"\s*\|\s*Netflix.*$", "", og_t, flags=re.IGNORECASE).strip()
        show_title = og_t

    if not artwork_url:
        artwork_url = _extract_meta_prop(html, "og:image")

    episodes = _parse_season_episodes(html)
    indexed: list[dict[str, Any]] = []
    for ep in episodes:
        ep_label_parts = []
        if ep["season_label"]:
            ep_label_parts.append(ep["season_label"])
        if ep["episode_number"] > 0:
            ep_label_parts.append(f"E{ep['episode_number']}")
        ep_label = " · ".join(ep_label_parts)
        sub_parts = [p for p in (ep_label, ep["episode_title"]) if p]
        indexed.append({
            "watch_id": ep["watch_id"],
            "show_title": show_title or "Netflix",
            "episode_label": ep_label,
            "episode_title": ep["episode_title"],
            "subtitle": " · ".join(sub_parts),
            "content_type": content_type or "TVSeries",
            "genre": genre,
            "rating": rating,
            "artwork_url": artwork_url,
            "episode_still_url": ep["episode_still_url"],
        })

    # Ensure requested_watch_id always gets a record (e.g. for movies or single-page titles)
    if not any(item["watch_id"] == requested_watch_id for item in indexed):
        movie_parts = []
        if content_type.lower() == "movie":
            movie_parts.append("Movie")
        if genre:
            movie_parts.append(genre)
        if rating:
            movie_parts.append(rating)
        indexed.append({
            "watch_id": requested_watch_id,
            "show_title": show_title or "Netflix",
            "episode_label": "MOVIE" if content_type.lower() == "movie" else "",
            "episode_title": "",
            "subtitle": " · ".join(movie_parts),
            "content_type": content_type or "Movie",
            "genre": genre,
            "rating": rating,
            "artwork_url": artwork_url,
            "episode_still_url": "",
        })

    primary = next(item for item in indexed if item["watch_id"] == requested_watch_id)
    return primary, indexed


class MediaEnricher:
    """Zero-extension, zero-login browser URL reader (UIA) and public metadata/artwork enricher."""

    def __init__(self, max_episodes: int = 512, max_art_urls: int = 32) -> None:
        self._max_episodes = max_episodes
        self._max_art_urls = max_art_urls
        self._lock = threading.Lock()
        self._episode_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._art_cache: OrderedDict[str, bytes] = OrderedDict()
        self._fetching_ids: set[str] = set()
        self._failed_until: dict[str, float] = {}
        self._session_watch_id: dict[str, tuple[str, int]] = {}  # sid -> (watch_id, duration_ms)
        self._last_uia_poll_ts: dict[str, float] = {}
        self._last_uia_url: dict[str, str] = {}
        self._uia_executor: ThreadPoolExecutor | None = None
        self._uia: Any = None
        self._uia_mod: Any = None

    def _ensure_uia_executor(self) -> ThreadPoolExecutor:
        if self._uia_executor is None:
            self._uia_executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="UIA",
                initializer=self._init_uia,
            )
        return self._uia_executor

    def _init_uia(self) -> None:
        if os.name != "nt":
            return
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            self._uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            self._uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=self._uia_mod.IUIAutomation,
            )
        except Exception:
            self._uia = None
            self._uia_mod = None

    def _read_browser_url_impl(self, browser_exe: str, title_hint: str) -> str:
        if os.name != "nt" or self._uia is None or self._uia_mod is None:
            return ""
        try:
            import psutil

            target_exe = (browser_exe or "").strip().lower()
            hint_low = (title_hint or "").strip().lower()
            pids: set[int] = set()
            for p in psutil.process_iter(["pid", "name"]):
                if (p.info.get("name") or "").strip().lower() == target_exe:
                    pids.add(int(p.info["pid"]))
            if not pids:
                return ""

            u32 = ctypes.windll.user32
            enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            hwnds: list[int] = []

            def _cb(hwnd: int, _lp: int) -> bool:
                if not u32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) not in pids:
                    return True
                buf = ctypes.create_unicode_buffer(512)
                if u32.GetWindowTextW(hwnd, buf, 512) > 0:
                    if not hint_low or hint_low in buf.value.lower():
                        hwnds.append(int(hwnd))
                return True

            u32.EnumWindows(enum_proc(_cb), 0)
            if not hwnds:
                return ""

            uia = self._uia
            uia_mod = self._uia_mod
            cond_doc = uia.CreatePropertyCondition(30003, 50030)   # Document (works in F11 fullscreen)
            cond_edit = uia.CreatePropertyCondition(30003, 50004)  # Address bar Edit fallback

            for hwnd in hwnds[:3]:
                root = uia.ElementFromHandle(hwnd)
                if root is None:
                    continue
                for cond in (cond_doc, cond_edit):
                    el = root.FindFirst(4, cond)
                    if el is None:
                        continue
                    try:
                        vp = el.GetCurrentPattern(10002).QueryInterface(uia_mod.IUIAutomationValuePattern)
                        val = (vp.CurrentValue or "").strip()
                        if val and ("netflix.com/watch/" in val.lower() or "youtube.com/watch" in val.lower() or "youtu.be/" in val.lower()):
                            return val
                    except Exception:
                        continue
        except Exception:
            pass
        return ""

    def read_browser_url(self, browser_exe: str, title_hint: str, throttle_s: float = 2.0) -> str:
        if os.name != "nt" or not browser_exe:
            return ""
        cache_key = f"{browser_exe.lower()}::{title_hint.lower()}"
        now = time.monotonic()
        with self._lock:
            last_ts = self._last_uia_poll_ts.get(cache_key, 0.0)
            if (now - last_ts) < throttle_s:
                return self._last_uia_url.get(cache_key, "")
            self._last_uia_poll_ts[cache_key] = now

        try:
            url = self._ensure_uia_executor().submit(self._read_browser_url_impl, browser_exe, title_hint).result(timeout=1.5)
        except Exception:
            url = ""
        with self._lock:
            self._last_uia_url[cache_key] = url
        return url

    def _get_cached_episode(self, watch_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._episode_cache.get(watch_id)
            if item is None:
                return None
            self._episode_cache.move_to_end(watch_id)
            art_bytes = self._art_cache.get(item.get("artwork_url") or "") or self._art_cache.get(item.get("episode_still_url") or "") or b""
            return {**item, "artwork_bytes": art_bytes}

    def _cache_art(self, url: str, data: bytes) -> None:
        if not url or not data:
            return
        with self._lock:
            self._art_cache[url] = data
            self._art_cache.move_to_end(url)
            while len(self._art_cache) > self._max_art_urls:
                self._art_cache.popitem(last=False)

    def _fetch_netflix_bg(self, watch_id: str) -> None:
        try:
            raw, _ = _http_get_bytes(f"https://www.netflix.com/title/{watch_id}", accept_gzip=True, timeout=10.0)
            html = raw.decode("utf-8", errors="replace")
            primary, indexed = parse_netflix_title_html(html, watch_id)
            art_url = primary.get("artwork_url") or ""
            still_url = primary.get("episode_still_url") or ""

            art_bytes = b""
            if art_url:
                with self._lock:
                    art_bytes = self._art_cache.get(art_url, b"")
                if not art_bytes:
                    try:
                        art_bytes, _ = _http_get_bytes(art_url, accept_gzip=False, timeout=8.0)
                        self._cache_art(art_url, art_bytes)
                    except Exception:
                        art_bytes = b""
            if not art_bytes and still_url:
                try:
                    art_bytes, _ = _http_get_bytes(still_url, accept_gzip=False, timeout=8.0)
                    self._cache_art(still_url, art_bytes)
                except Exception:
                    art_bytes = b""

            with self._lock:
                for ep in indexed:
                    eid = ep["watch_id"]
                    self._episode_cache[eid] = ep
                    self._episode_cache.move_to_end(eid)
                while len(self._episode_cache) > self._max_episodes:
                    self._episode_cache.popitem(last=False)
                self._failed_until.pop(watch_id, None)
        except Exception:
            with self._lock:
                self._failed_until[watch_id] = time.monotonic() + 30.0
        finally:
            with self._lock:
                self._fetching_ids.discard(watch_id)

    def _fetch_youtube_thumb_bg(self, video_id: str, cache_key: str) -> None:
        try:
            url = f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"
            raw, _ = _http_get_bytes(url, accept_gzip=False, timeout=6.0)
            if raw:
                self._cache_art(url, raw)
                with self._lock:
                    self._episode_cache[cache_key] = {
                        "watch_id": f"yt:{video_id}",
                        "show_title": "",
                        "episode_label": "",
                        "episode_title": "",
                        "subtitle": "",
                        "artwork_url": url,
                        "episode_still_url": "",
                    }
                    self._episode_cache.move_to_end(cache_key)
                    self._failed_until.pop(cache_key, None)
        except Exception:
            with self._lock:
                self._failed_until[cache_key] = time.monotonic() + 30.0
        finally:
            with self._lock:
                self._fetching_ids.discard(cache_key)

    def _schedule_bg(self, key: str, fn: Any, *args: Any) -> None:
        with self._lock:
            if key in self._fetching_ids:
                return
            if time.monotonic() < self._failed_until.get(key, 0.0):
                return
            self._fetching_ids.add(key)
        threading.Thread(target=fn, args=args, daemon=True, name="MediaEnrich").start()

    def resolve_for_session(
        self,
        sid: str,
        browser_exe: str,
        platform: str,
        title: str,
        artist: str,
        duration_ms: int,
        has_thumb: bool,
    ) -> dict[str, Any] | None:
        plat_low = (platform or "").strip().lower()
        title_low = (title or "").strip().lower()

        if plat_low == "netflix" and (title_low in ("", "netflix") or not has_thumb):
            url = self.read_browser_url(browser_exe, "netflix")
            watch_id = ""
            m = _NETFLIX_WATCH_RE.search(url)
            if m:
                watch_id = m.group(1)
                with self._lock:
                    self._session_watch_id[sid] = (watch_id, duration_ms)
            else:
                # Background-tab persistence while session duration stays matched
                with self._lock:
                    saved = self._session_watch_id.get(sid)
                if saved and (saved[1] == 0 or duration_ms == 0 or abs(duration_ms - saved[1]) < 5000):
                    watch_id = saved[0]

            if not watch_id:
                return None
            cached = self._get_cached_episode(watch_id)
            if cached is not None:
                return cached
            self._schedule_bg(watch_id, self._fetch_netflix_bg, watch_id)
            return None

        if plat_low == "youtube" and not has_thumb:
            url = self.read_browser_url(browser_exe, "youtube")
            m = _YOUTUBE_ID_RE.search(url)
            if not m:
                return None
            vid = m.group(1)
            cache_key = f"yt:{vid}"
            cached = self._get_cached_episode(cache_key)
            if cached is not None:
                return cached
            self._schedule_bg(cache_key, self._fetch_youtube_thumb_bg, vid, cache_key)
            return None

        return None
