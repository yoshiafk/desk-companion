package com.deskcompanion.app

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit

enum class ConnectionMode { OFFLINE, USB, WIFI }

class CompanionSocketClient(
    context: Context,
    private val listener: Listener
) {
    interface Listener {
        fun onConnectionChanged(mode: ConnectionMode, endpoint: String)
        fun onState(state: CompanionState)
        fun onTelemetryFast(packet: TelemetryFastPacket)
        fun onAudioFast(packet: AudioFastPacket)
        fun onAppAudioFast(packet: AppAudioFastPacket)
        fun onMixer(channels: List<MixerChannel>)
        fun onMediaFast(media: MediaState)
        fun onArtwork(packet: ArtworkPacket)
        fun onConfig(config: CompanionConfig)
        fun onLyrics(lyrics: LyricsPacket)
        fun onSteamGames(packet: SteamGamesPacket)
        fun onPowerCommand(screenCmd: String, pcLocked: Boolean?, mode: String? = null)
        fun onActionResult(id: String, result: String)
    }

    private val prefs = context.getSharedPreferences("desk_companion", Context.MODE_PRIVATE)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private var running = false
    private var tryLanNext = false
    private var retryDelayMs = 1000L
    @Volatile
    private var lastTelemetry: TelemetryFastPacket = TelemetryFastPacket()

    var savedHostIp: String
        get() = prefs.getString("host_ip", "") ?: ""
        set(value) { prefs.edit().putString("host_ip", value.trim()).apply() }

    var savedPort: Int
        get() = prefs.getInt("port", 8765)
        set(value) { prefs.edit().putInt("port", value).apply() }

    fun start() {
        if (running) return
        running = true
        tryLanNext = false
        retryDelayMs = 500L
        connectNext()
    }

    fun stop() {
        running = false
        mainHandler.removeCallbacksAndMessages(null)
        webSocket?.close(1000, "Stopped")
        webSocket = null
        updateMode(ConnectionMode.OFFLINE, "")
    }

    fun reconnectNow() {
        mainHandler.removeCallbacksAndMessages(null)
        webSocket?.cancel()
        webSocket = null
        tryLanNext = false
        retryDelayMs = 500L
        if (running) connectNext()
    }

    fun sendCommand(payload: JSONObject) {
        try {
            webSocket?.send(payload.toString())
        } catch (e: Exception) {
            Log.w(TAG, "sendCommand failed", e)
        }
    }

    private fun updateMode(mode: ConnectionMode, endpoint: String) {
        mainHandler.post { listener.onConnectionChanged(mode, endpoint) }
    }

    private fun connectNext() {
        if (!running) return
        val port = savedPort
        val lanIp = savedHostIp
        val useUsb = !tryLanNext || lanIp.isBlank()
        val mode = if (useUsb) ConnectionMode.USB else ConnectionMode.WIFI
        val host = if (useUsb) "127.0.0.1" else lanIp
        val url = "ws://$host:$port"
        tryLanNext = useUsb && lanIp.isNotBlank()

        val req = Request.Builder().url(url).build()
        Log.i(TAG, "Connecting $mode -> $url")
        webSocket = httpClient.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                retryDelayMs = 1000L
                tryLanNext = false
                updateMode(mode, "$host:$port")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    val o = JSONObject(text)
                    when (o.optString("type")) {
                        "telemetry_fast" -> {
                            val merged = ProtocolParser.mergeTelemetryFast(lastTelemetry, o)
                            lastTelemetry = merged
                            mainHandler.post { listener.onTelemetryFast(merged) }
                        }
                        "audio_fast" -> {
                            val af = ProtocolParser.parseAudioFast(o)
                            mainHandler.post { listener.onAudioFast(af) }
                        }
                        "app_audio_fast" -> {
                            val aaf = ProtocolParser.parseAppAudioFast(o)
                            mainHandler.post { listener.onAppAudioFast(aaf) }
                        }
                        "mixer" -> {
                            val ch = ProtocolParser.parseMixer(o)
                            mainHandler.post { listener.onMixer(ch) }
                        }
                        "media_fast" -> {
                            val mo = o.optJSONObject("media") ?: return
                            val med = ProtocolParser.parseMedia(mo)
                            mainHandler.post { listener.onMediaFast(med) }
                        }
                        "artwork" -> {
                            val art = ProtocolParser.parseArtwork(o)
                            mainHandler.post { listener.onArtwork(art) }
                        }
                        "state" -> {
                            val st = ProtocolParser.parseState(o)
                            lastTelemetry = TelemetryFastPacket(st.cpu, st.gpu, st.ram, st.net)
                            if (st.hostIp.isNotBlank() && st.hostIp != "127.0.0.1") {
                                savedHostIp = st.hostIp
                                savedPort = st.port
                            }
                            mainHandler.post { listener.onState(st) }
                        }
                        "config" -> {
                            val cfg = ProtocolParser.parseConfig(o)
                            if (cfg.hostIp.isNotBlank() && cfg.hostIp != "127.0.0.1") {
                                savedHostIp = cfg.hostIp
                                savedPort = cfg.port
                            }
                            mainHandler.post { listener.onConfig(cfg) }
                        }
                        "lyrics" -> {
                            val lp = ProtocolParser.parseLyrics(o)
                            mainHandler.post { listener.onLyrics(lp) }
                        }
                        "steam_games" -> {
                            val sp = ProtocolParser.parseSteamGames(o)
                            mainHandler.post { listener.onSteamGames(sp) }
                        }
                        "power" -> {
                            val cmd = o.optString("screen", "wake")
                            val locked = if (o.has("pc_locked") && !o.isNull("pc_locked")) o.optBoolean("pc_locked") else null
                            val mode = o.optString("mode", "").ifBlank { null }
                            mainHandler.post { listener.onPowerCommand(cmd, locked, mode) }
                        }
                        "action_result" -> {
                            mainHandler.post {
                                listener.onActionResult(o.optString("id"), o.optString("result"))
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "Bad JSON message", e)
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "Socket failed ($url): ${t.message}")
                scheduleReconnect()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "Socket closed ($url): $reason")
                scheduleReconnect()
            }
        })
    }

    private fun scheduleReconnect() {
        if (!running) return
        updateMode(ConnectionMode.OFFLINE, "")
        val delay = if (tryLanNext) 400L else retryDelayMs
        if (!tryLanNext) {
            retryDelayMs = (retryDelayMs * 1.5).toLong().coerceAtMost(8000L)
        }
        mainHandler.postDelayed({ connectNext() }, delay)
    }

    companion object {
        private const val TAG = "DeskCompanion"
    }
}
