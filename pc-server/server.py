from __future__ import annotations

import asyncio
import hmac
import json
import os
import threading
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import psutil
from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from actions import _resolve_exe_name, execute_action
from adb_manager import AdbManager
from audio_media import AudioController, MediaController
from config_loader import ConfigManager, get_lan_ip
from game_boost import run_game_boost
from lyrics import LyricsFetcher
from steam_scanner import SteamScanner
from telemetry import TelemetryCollector, get_pc_idle_seconds


class DeskCompanionServer:
    def __init__(self, config_mgr: ConfigManager) -> None:
        self.config = config_mgr
        self.bind_host = config_mgr.resolve_bind_host()
        self.auth_token = str(
            config_mgr.data.get("auth_token")
            or os.environ.get("DESK_COMPANION_TOKEN")
            or ""
        ).strip()
        self.port = int(config_mgr.data.get("port", 8765))
        self.server_boot_id = uuid.uuid4().hex[:12]
        self._shutdown_lock = threading.Lock()
        self._shutdown_triggered = False
        self.telemetry = TelemetryCollector()
        self.audio = AudioController()
        self.media = MediaController()
        self.lyrics = LyricsFetcher()
        self.steam = SteamScanner()
        self.clients: set[ServerConnection] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._last_state: dict[str, Any] = {}
        self._last_track_key: str = ""
        self._last_lyrics_payload: dict[str, Any] | None = None
        self._fetching_track_key: str = ""
        self._last_artwork_key: str = ""
        self._last_artwork_payload: dict[str, Any] | None = None
        self._last_vol_seq: int = 0
        self._last_app_vol_seq: dict[str, int] = {}
        self._prev_fast_tele: dict[str, dict[str, Any]] = {}
        self.adb = AdbManager(
            adb_path=config_mgr.resolve_adb_path(),
            port=self.port,
            on_lock_change=self._on_lock_change,
        )

    def _on_lock_change(self, locked: bool) -> None:
        if self._loop and not self._loop.is_closed():
            msg = json.dumps({"type": "power", "screen": "wake", "pc_locked": locked})
            asyncio.run_coroutine_threadsafe(self._broadcast_raw(msg), self._loop)

    def notify_shutdown(self) -> None:
        """Called ONLY on actual Windows shutdown/restart (WM_QUERYENDSESSION / WM_ENDSESSION / CTRL_SHUTDOWN_EVENT)."""
        with self._shutdown_lock:
            if self._shutdown_triggered:
                return
            self._shutdown_triggered = True
        ps = self.config.data.get("power_sync") or {}
        mode = str(ps.get("shutdown_mode", "deep_sleep")).strip().lower() or "deep_sleep"
        if self._loop and not self._loop.is_closed():
            msg = json.dumps({"type": "power", "screen": "shutdown", "mode": mode})
            try:
                fut = asyncio.run_coroutine_threadsafe(self._broadcast_raw(msg), self._loop)
                fut.result(timeout=0.8)
            except Exception:
                pass
        self.adb.sleep_on_shutdown(mode=mode, delay_s=1.25)

    def trigger_boot_preview(self) -> None:
        """Preview the console boot animation and chime on connected clients."""
        sent = False
        if self._loop and not self._loop.is_closed() and self.clients:
            msg = json.dumps({"type": "power", "screen": "boot_preview"})
            try:
                asyncio.run_coroutine_threadsafe(self._broadcast_raw(msg), self._loop)
                sent = True
            except Exception:
                pass
        if not sent:
            threading.Thread(target=self.adb.wake_and_launch, kwargs={"boot_sequence": True}, daemon=True).start()

    def run_game_boost_now(self) -> None:
        """Run pre-launch Game Boost in a background thread."""
        cfg = self.config.data.get("game_boost")
        threading.Thread(target=run_game_boost, args=(cfg,), daemon=True, name="GameBoostManual").start()

    async def _broadcast_raw(self, payload: str) -> None:
        if not self.clients:
            return
        stale: list[ServerConnection] = []
        for ws in list(self.clients):
            try:
                await ws.send(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.clients.discard(ws)

    def _compute_running_and_profile(self, tele: dict[str, Any]) -> tuple[list[str], str]:
        running_names: set[str] = set()
        try:
            for p in psutil.process_iter(["name"]):
                n = (p.info.get("name") or "").strip().lower()
                if n:
                    running_names.add(n)
        except Exception:
            pass

        running_actions: list[str] = []
        seen_ids: set[str] = set()
        pages = self.config.data.get("pages", [])
        steam_games = self.steam.get_installed_games().get("games", [])
        steam_game_exes: set[str] = set()
        any_steam_game_running = False
        for g in steam_games:
            exes = [str(x).strip().lower() for x in g.get("exe_names", []) if x]
            steam_game_exes.update(exes)
            if any(exe in running_names for exe in exes):
                running_actions.append(f"steam:{g['appid']}")
                any_steam_game_running = True

        fg_exe = (tele.get("fg_exe") or "").strip().lower()
        for page in pages:
            for act in page.get("actions", []):
                aid = str(act.get("id", ""))
                if not aid or aid in seen_ids:
                    continue
                atype = (act.get("type") or "").lower()
                if atype == "steam_drawer":
                    if any_steam_game_running or fg_exe in ("steamwebhelper.exe", "steam.exe"):
                        running_actions.append(aid)
                        seen_ids.add(aid)
                    continue
                target = str(act.get("target") or "")
                exe_name = _resolve_exe_name(atype, target)
                if exe_name and exe_name.lower() in running_names:
                    running_actions.append(aid)
                    seen_ids.add(aid)

        suggested_page = ""
        if self.config.data.get("auto_profile_switch", True):
            has_game_fps = tele.get("gpu", {}).get("fps") is not None
            if fg_exe:
                for page in pages:
                    procs = [str(x).strip().lower() for x in page.get("match_processes", [])]
                    if fg_exe in procs:
                        suggested_page = str(page.get("id", ""))
                        break
            if not suggested_page and fg_exe and fg_exe in steam_game_exes:
                if any(p.get("id") == "gaming" for p in pages):
                    suggested_page = "gaming"
            if not suggested_page and has_game_fps:
                if any(p.get("id") == "gaming" for p in pages):
                    suggested_page = "gaming"

        return running_actions, suggested_page

    def _build_delta_telemetry(self, tele: dict[str, Any]) -> dict[str, Any]:
        """Compute delta-only telemetry_fast payload omitting static and unchanged fields."""
        dynamic_keys = {
            "cpu": ("load", "freq_ghz", "temp_c"),
            "gpu": ("load", "temp_c", "vram_used_mb", "power_w", "fps", "fps_1pct_low"),
            "ram": ("percent", "used_gb"),
            "net": ("down_mb_s", "up_mb_s", "ping_ms"),
        }
        delta: dict[str, dict[str, Any]] = {}
        for section, keys in dynamic_keys.items():
            cur = tele.get(section) or {}
            prev = self._prev_fast_tele.get(section) or {}
            changed: dict[str, Any] = {}
            for k in keys:
                val = cur.get(k)
                if k not in prev or prev.get(k) != val:
                    changed[k] = val
            if changed:
                delta[section] = changed
            self._prev_fast_tele[section] = {k: cur.get(k) for k in keys}
        return delta

    async def _maybe_fetch_lyrics(self, media_state: dict[str, Any]) -> None:
        title = (media_state.get("title") or "").strip()
        artist = (media_state.get("artist") or "").strip()
        media_kind = (media_state.get("media_kind") or "music").strip().lower()
        dur_s = int((media_state.get("duration_ms") or 0) // 1000)

        # Skip LRCLIB lookups completely for video / live stream sessions
        if not title or media_kind != "music":
            if self._last_track_key != "" or self._last_lyrics_payload is None or self._last_lyrics_payload.get("lines"):
                self._last_track_key = ""
                self._fetching_track_key = ""
                self._last_lyrics_payload = {
                    "type": "lyrics",
                    "track_key": "",
                    "title": "",
                    "artist": "",
                    "synced": False,
                    "lines": [],
                }
                await self._broadcast_raw(json.dumps(self._last_lyrics_payload))
            return

        key = self.lyrics.track_key(artist, title)
        if key == self._last_track_key:
            return
        if key == self._fetching_track_key:
            return

        self._fetching_track_key = key
        placeholder = {
            "type": "lyrics",
            "track_key": key,
            "title": title,
            "artist": artist,
            "synced": False,
            "loading": True,
            "lines": [],
        }
        await self._broadcast_raw(json.dumps(placeholder))

        async def _worker() -> None:
            try:
                payload = await asyncio.to_thread(self.lyrics.fetch, artist, title, dur_s)
                if self._fetching_track_key == key:
                    self._last_track_key = key
                    self._last_lyrics_payload = payload
                    await self._broadcast_raw(json.dumps(payload))
            finally:
                if self._fetching_track_key == key:
                    self._fetching_track_key = ""

        asyncio.create_task(_worker())

    async def _maybe_broadcast_artwork(self) -> None:
        art = self.media.get_latest_artwork_payload()
        key = str(art.get("track_key", ""))
        if key != self._last_artwork_key or self._last_artwork_payload is None:
            self._last_artwork_key = key
            self._last_artwork_payload = art
            await self._broadcast_raw(json.dumps(art))

    async def _build_state(self, refresh_devices: bool = False) -> dict[str, Any]:
        tele = self.telemetry.snapshot()
        audio_state = await asyncio.to_thread(self.audio.get_fast_state, refresh_devices)
        media_state = await self.media.get_state(fg_exe=tele.get("fg_exe", ""))
        running_actions, suggested_page = await asyncio.to_thread(self._compute_running_and_profile, tele)
        idle_limit = int(self.config.data.get("idle_dim_seconds", 300) or 0)
        pc_idle = bool(idle_limit > 0 and get_pc_idle_seconds() >= idle_limit)
        await self._maybe_fetch_lyrics(media_state)
        await self._maybe_broadcast_artwork()
        state = {
            "type": "state",
            "server_boot_id": self.server_boot_id,
            "host_ip": self.config.advertised_host_ip(),
            "port": self.port,
            "usb_connected": self.adb.usb_connected,
            "pc_locked": self.adb.pc_locked,
            "pc_idle": pc_idle,
            "running_actions": running_actions,
            "suggested_page": suggested_page,
            "telemetry": tele,
            "audio": audio_state,
            "media": media_state,
            "ts": int(time.time() * 1000),
        }
        self._last_state = state
        return state

    def _find_action(self, action_id: str) -> dict[str, Any] | None:
        for page in self.config.data.get("pages", []):
            for act in page.get("actions", []):
                if act.get("id") == action_id:
                    return act
        return None

    async def _handle_command(self, ws: ServerConnection, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        cmd = (msg.get("cmd") or "").lower()
        result: str | None = None

        if cmd == "ping":
            await ws.send(json.dumps({"type": "pong", "ts": msg.get("ts")}))
            return
        if cmd == "preview_boot":
            self.trigger_boot_preview()
            return
        if cmd == "game_boost":
            res = await asyncio.to_thread(run_game_boost, self.config.data.get("game_boost"))
            await ws.send(json.dumps({
                "type": "action_result",
                "id": "game_boost",
                "result": f"boosted:{res['count']}_procs:{res['freed_mb']}MB",
            }))
            return
        if cmd == "set_volume":
            seq = int(msg.get("seq", 0) or 0)
            if seq > 0 and seq < self._last_vol_seq:
                return
            if seq > 0:
                self._last_vol_seq = seq
            fast = await asyncio.to_thread(self.audio.set_master_volume_fast, int(msg.get("value", 50)))
            await self._broadcast_raw(json.dumps({"type": "audio_fast", "seq": seq, **fast}))
            return
        if cmd == "set_app_volume":
            app_key = str(msg.get("app", "__master__")).strip().lower()
            seq = int(msg.get("seq", 0) or 0)
            if seq > 0 and seq < self._last_app_vol_seq.get(app_key, 0):
                return
            if seq > 0:
                self._last_app_vol_seq[app_key] = seq
            res = await asyncio.to_thread(self.audio.set_app_volume_fast, app_key, int(msg.get("value", 50)))
            await self._broadcast_raw(json.dumps({"type": "app_audio_fast", "seq": seq, **res}))
            if app_key == "__master__":
                await self._broadcast_raw(json.dumps({
                    "type": "audio_fast",
                    "seq": seq,
                    "master_volume": res["volume"],
                    "master_muted": res["muted"],
                }))
            return
        if cmd == "toggle_app_mute":
            app_key = str(msg.get("app", "__master__")).strip().lower()
            res = await asyncio.to_thread(self.audio.toggle_app_mute, app_key)
            await self._broadcast_raw(json.dumps({"type": "app_audio_fast", "seq": 0, **res}))
            if app_key == "__master__":
                await self._broadcast_raw(json.dumps({
                    "type": "audio_fast",
                    "seq": 0,
                    "master_volume": res["volume"],
                    "master_muted": res["muted"],
                }))
            return
        if cmd == "get_mixer":
            fg_exe = self.telemetry.snapshot().get("fg_exe", "")
            channels = await asyncio.to_thread(self.audio.get_mixer, True, fg_exe)
            await ws.send(json.dumps({"type": "mixer", "channels": channels}))
            return
        if cmd == "get_steam_games":
            payload = await asyncio.to_thread(self.steam.client_payload)
            await ws.send(json.dumps(payload))
            return
        if cmd == "launch_steam_game":
            appid = str(msg.get("appid", "")).strip()
            res = await asyncio.to_thread(self.steam.launch_or_focus, appid, self.config.data.get("game_boost"))
            await ws.send(json.dumps({"type": "action_result", "id": f"steam:{appid}", "result": res}))
            state = await self._build_state()
            await self._broadcast_raw(json.dumps(state))
            return
        if cmd == "media_seek":
            media_state = await self.media.seek_position(int(msg.get("position_ms", 0)))
            await self._broadcast_raw(json.dumps({"type": "media_fast", "media": media_state}))
            return
        if cmd == "media_seek_rel":
            media_state = await self.media.seek_relative(int(msg.get("delta_ms", 0)))
            await self._broadcast_raw(json.dumps({"type": "media_fast", "media": media_state}))
            return
        if cmd == "cycle_media_session":
            await self.media.cycle_session()
            state = await self._build_state()
            await self._broadcast_raw(json.dumps(state))
            return
        if cmd == "lock_pc":
            self.adb.pc_locked = True
            await self._broadcast_raw(json.dumps({"type": "power", "screen": "wake", "pc_locked": True}))
            await ws.send(json.dumps({"type": "action_result", "id": "lock_pc", "result": "locked"}))
            await asyncio.to_thread(execute_action, {"type": "lock_pc"})
            return
        if cmd == "toggle_mic_mute":
            fast = await asyncio.to_thread(self.audio.toggle_mic_mute)
            await self._broadcast_raw(json.dumps({"type": "audio_fast", "seq": 0, **fast}))
            return
        if cmd == "toggle_master_mute":
            fast = await asyncio.to_thread(self.audio.toggle_master_mute)
            await self._broadcast_raw(json.dumps({"type": "audio_fast", "seq": 0, **fast}))
            return
        if cmd == "cycle_audio":
            await asyncio.to_thread(self.audio.cycle_output_device)
        elif cmd == "media_cmd":
            await self.media.send_command(str(msg.get("action", "play_pause")))
        elif cmd == "run_action":
            act_id = str(msg.get("id", ""))
            action = self._find_action(act_id)
            if action is None:
                result = f"unknown_action:{act_id}"
            else:
                atype = (action.get("type") or "").lower()
                if atype == "audio_cycle":
                    await asyncio.to_thread(self.audio.cycle_output_device)
                    result = "ok"
                elif atype == "mic_mute":
                    fast = await asyncio.to_thread(self.audio.toggle_mic_mute)
                    await self._broadcast_raw(json.dumps({"type": "audio_fast", "seq": 0, **fast}))
                    await ws.send(json.dumps({"type": "action_result", "id": msg.get("id"), "result": "ok"}))
                    return
                elif atype == "master_mute":
                    fast = await asyncio.to_thread(self.audio.toggle_master_mute)
                    await self._broadcast_raw(json.dumps({"type": "audio_fast", "seq": 0, **fast}))
                    await ws.send(json.dumps({"type": "action_result", "id": msg.get("id"), "result": "ok"}))
                    return
                elif atype == "media":
                    await self.media.send_command(str(action.get("target", "play_pause")))
                    result = "ok"
                elif atype == "lock_pc":
                    self.adb.pc_locked = True
                    await self._broadcast_raw(json.dumps({"type": "power", "screen": "wake", "pc_locked": True}))
                    await ws.send(json.dumps({"type": "action_result", "id": msg.get("id"), "result": "locked"}))
                    await asyncio.to_thread(execute_action, action)
                    return
                else:
                    exec_action = dict(action)
                    if msg.get("mode"):
                        exec_action["mode"] = str(msg["mode"])
                    result = await asyncio.to_thread(execute_action, exec_action, self.config.data.get("game_boost"))
        elif cmd == "get_config":
            await ws.send(json.dumps(self.config.client_payload()))
            return
        elif cmd == "get_lyrics":
            if self._last_lyrics_payload:
                await ws.send(json.dumps(self._last_lyrics_payload))
            return
        elif cmd == "get_artwork":
            if self._last_artwork_payload:
                await ws.send(json.dumps(self._last_artwork_payload))
            return
        else:
            return

        if result is not None:
            await ws.send(json.dumps({"type": "action_result", "id": msg.get("id"), "result": result}))
        state = await self._build_state(refresh_devices=(cmd == "cycle_audio"))
        await self._broadcast_raw(json.dumps(state))

    def _is_authorized(self, request: Request) -> bool:
        if not self.auth_token:
            return True
        headers = request.headers
        candidate = (headers.get("X-Desk-Token") or "").strip()
        if not candidate:
            auth_header = (headers.get("Authorization") or "").strip()
            if auth_header.lower().startswith("bearer "):
                candidate = auth_header[7:].strip()
        if not candidate:
            qs = parse_qs(urlparse(request.path).query)
            candidate = (qs.get("token", [""])[0] or "").strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate, self.auth_token)

    async def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        req_path = urlparse(request.path).path
        if req_path == "/health":
            body = json.dumps({
                "status": "ok",
                "clients": len(self.clients),
                "host_ip": self.config.advertised_host_ip(),
                "port": self.port,
                "usb_connected": self.adb.usb_connected,
                "pc_locked": self.adb.pc_locked,
            }).encode("utf-8")
            return Response(200, "OK", Headers([("Content-Type", "application/json")]), body)
        if not self._is_authorized(request):
            return Response(
                401,
                "Unauthorized",
                Headers([("Content-Type", "application/json")]),
                b'{"error":"unauthorized"}',
            )
        if req_path == "/config":
            body = json.dumps(self.config.client_payload()).encode("utf-8")
            return Response(200, "OK", Headers([("Content-Type", "application/json")]), body)
        return None

    async def _handler(self, ws: ServerConnection) -> None:
        self.clients.add(ws)
        self._prev_fast_tele = {}
        try:
            await ws.send(json.dumps(self.config.client_payload()))
            state = await self._build_state()
            await ws.send(json.dumps(state))
            steam_payload = await asyncio.to_thread(self.steam.client_payload)
            await ws.send(json.dumps(steam_payload))
            if self._last_lyrics_payload:
                await ws.send(json.dumps(self._last_lyrics_payload))
            if self._last_artwork_payload:
                await ws.send(json.dumps(self._last_artwork_payload))
            async for message in ws:
                if isinstance(message, str):
                    await self._handle_command(ws, message)
        except Exception:
            pass
        finally:
            self.clients.discard(ws)

    async def _telemetry_broadcaster(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            if self.clients:
                tele = self.telemetry.snapshot()
                delta = self._build_delta_telemetry(tele)
                if delta:
                    msg = json.dumps({
                        "type": "telemetry_fast",
                        "delta": True,
                        "telemetry": delta,
                        "ts": int(time.time() * 1000),
                    })
                    await self._broadcast_raw(msg)
            interval = max(0.15, int(self.config.data.get("telemetry_interval_ms", 250)) / 1000.0)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _state_broadcaster(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            if self.config.reload():
                await self._broadcast_raw(json.dumps(self.config.client_payload()))
            if self.clients:
                state = await self._build_state()
                await self._broadcast_raw(json.dumps(state))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def run_async(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self.adb.start()
        async with serve(
            self._handler,
            self.bind_host,
            self.port,
            process_request=self._process_request,
            ping_interval=15,
            ping_timeout=10,
        ):
            lan_note = f" (LAN: {get_lan_ip()}:{self.port})" if self.bind_host == "0.0.0.0" else ""
            print(f"[desk-companion] Listening on ws://{self.bind_host}:{self.port}{lan_note}", flush=True)
            await asyncio.gather(
                self._telemetry_broadcaster(),
                self._state_broadcaster(),
            )

    def stop(self) -> None:
        self.telemetry.stop()
        self.audio.shutdown()
        self.adb.stop()
        if self._loop and self._stop_event and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop_event.set)
