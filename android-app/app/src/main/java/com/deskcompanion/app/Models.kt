package com.deskcompanion.app

import org.json.JSONArray
import org.json.JSONObject

data class CpuTelemetry(
    val load: Double = 0.0,
    val freqGhz: Double? = null,
    val tempC: Double? = null,
    val tempSource: String = "",
    val cores: Int = 0
)

data class GpuTelemetry(
    val name: String = "GPU",
    val load: Int = 0,
    val tempC: Double? = null,
    val vramUsedMb: Int = 0,
    val vramTotalMb: Int = 0,
    val powerW: Double? = null,
    val fps: Int? = null,
    val fps1PctLow: Int? = null,
    val fpsApp: String = ""
)

data class RamTelemetry(
    val percent: Double = 0.0,
    val usedGb: Double = 0.0,
    val totalGb: Double = 0.0
)

data class NetTelemetry(
    val downMbS: Double = 0.0,
    val upMbS: Double = 0.0,
    val pingMs: Int? = null
)

data class TelemetryFastPacket(
    val cpu: CpuTelemetry = CpuTelemetry(),
    val gpu: GpuTelemetry = GpuTelemetry(),
    val ram: RamTelemetry = RamTelemetry(),
    val net: NetTelemetry = NetTelemetry()
)

data class AudioFastPacket(
    val masterVolume: Int = 0,
    val masterMuted: Boolean = false,
    val micMuted: Boolean? = null,
    val seq: Long = 0L
)

data class MixerChannel(
    val id: String,
    val label: String,
    val volume: Int,
    val muted: Boolean,
    val iconPng: String = ""
)

data class AppAudioFastPacket(
    val app: String,
    val volume: Int,
    val muted: Boolean,
    val seq: Long = 0L
)

data class ArtworkPacket(
    val trackKey: String = "",
    val imageB64: String = "",
    val accentHex: String = "#60A5FA",
    val ambientHex: String = "#17253B",
    val aspect: String = "square"
)

data class AudioState(
    val masterVolume: Int = 0,
    val masterMuted: Boolean = false,
    val micMuted: Boolean = false,
    val micPresent: Boolean = true,
    val outputName: String = ""
)

data class MediaState(
    val title: String = "",
    val artist: String = "",
    val album: String = "",
    val episodeTitle: String = "",
    val app: String = "",
    val platform: String = "",
    val mediaKind: String = "music",
    val status: String = "stopped",
    val positionMs: Long = 0L,
    val durationMs: Long = 0L,
    val updatedAtMs: Long = 0L,
    val canSeek: Boolean = true,
    val canNext: Boolean = true,
    val canPrev: Boolean = true,
    val sessionIndex: Int = 1,
    val sessionCount: Int = 0
)

data class LyricLine(
    val tMs: Long,
    val text: String
)

data class LyricsPacket(
    val trackKey: String = "",
    val title: String = "",
    val artist: String = "",
    val synced: Boolean = false,
    val loading: Boolean = false,
    val lines: List<LyricLine> = emptyList()
)

data class CompanionState(
    val serverBootId: String = "",
    val hostIp: String = "",
    val port: Int = 8765,
    val usbConnected: Boolean = false,
    val pcLocked: Boolean = false,
    val pcIdle: Boolean = false,
    val runningActions: Set<String> = emptySet(),
    val suggestedPage: String = "",
    val cpu: CpuTelemetry = CpuTelemetry(),
    val gpu: GpuTelemetry = GpuTelemetry(),
    val ram: RamTelemetry = RamTelemetry(),
    val net: NetTelemetry = NetTelemetry(),
    val audio: AudioState = AudioState(),
    val media: MediaState = MediaState()
)

data class QuickAction(
    val id: String,
    val label: String,
    val icon: String,
    val color: String,
    val type: String,
    val target: String,
    val iconPng: String = ""
)

data class ActionPage(
    val id: String,
    val label: String,
    val actions: List<QuickAction>
)

data class BatteryCapConfig(
    val enabled: Boolean = true,
    val stopPct: Int = 60,
    val resumePct: Int = 50,
    val usbCurrentBoost: Boolean = true
)

data class SteamGame(
    val appid: String,
    val name: String,
    val iconPng: String = ""
)

data class SteamGamesPacket(
    val steamIconPng: String = "",
    val games: List<SteamGame> = emptyList()
)

data class SensorConfig(
    val autoBrightness: Boolean = true,
    val minBrightness: Float = 0.10f,
    val maxBrightness: Float = 0.45f,
    val proximityWaveMute: Boolean = false
)

data class PowerSyncConfig(
    val shutdownMode: String = "deep_sleep",
    val offlineSleepSeconds: Int = 15,
    val bootAnimation: Boolean = true,
    val bootSound: Boolean = true,
    val soundOutput: String = "phone",
    val soundVolume: Float = 0.65f
)

data class CompanionConfig(
    val hostIp: String = "",
    val port: Int = 8765,
    val idleDimSeconds: Int = 300,
    val autoProfileSwitch: Boolean = true,
    val batteryCap: BatteryCapConfig = BatteryCapConfig(),
    val sensors: SensorConfig = SensorConfig(),
    val powerSync: PowerSyncConfig = PowerSyncConfig(),
    val pages: List<ActionPage> = emptyList()
)

object ProtocolParser {
    private fun JSONObject.optDoubleOrNull(key: String): Double? {
        if (!has(key) || isNull(key)) return null
        val v = optDouble(key, Double.NaN)
        return if (v.isNaN()) null else v
    }

    private fun JSONObject.optIntOrNull(key: String): Int? {
        if (!has(key) || isNull(key)) return null
        return optInt(key)
    }

    private fun mergeCpu(prev: CpuTelemetry, cpuO: JSONObject?): CpuTelemetry {
        if (cpuO == null) return prev
        return CpuTelemetry(
            load = if (cpuO.has("load")) cpuO.optDouble("load", prev.load) else prev.load,
            freqGhz = if (cpuO.has("freq_ghz")) cpuO.optDoubleOrNull("freq_ghz") else prev.freqGhz,
            tempC = if (cpuO.has("temp_c")) cpuO.optDoubleOrNull("temp_c") else prev.tempC,
            tempSource = if (cpuO.has("temp_source")) cpuO.optString("temp_source", prev.tempSource) else prev.tempSource,
            cores = if (cpuO.has("cores")) cpuO.optInt("cores", prev.cores) else prev.cores
        )
    }

    private fun mergeGpu(prev: GpuTelemetry, gpuO: JSONObject?): GpuTelemetry {
        if (gpuO == null) return prev
        val fps = if (gpuO.has("fps")) gpuO.optIntOrNull("fps")?.takeIf { it > 0 } else prev.fps
        val fpsLow = if (gpuO.has("fps_1pct_low")) gpuO.optIntOrNull("fps_1pct_low")?.takeIf { it > 0 } else prev.fps1PctLow
        return GpuTelemetry(
            name = if (gpuO.has("name")) gpuO.optString("name", prev.name) else prev.name,
            load = if (gpuO.has("load")) gpuO.optInt("load", prev.load) else prev.load,
            tempC = if (gpuO.has("temp_c")) gpuO.optDoubleOrNull("temp_c") else prev.tempC,
            vramUsedMb = if (gpuO.has("vram_used_mb")) gpuO.optInt("vram_used_mb", prev.vramUsedMb) else prev.vramUsedMb,
            vramTotalMb = if (gpuO.has("vram_total_mb")) gpuO.optInt("vram_total_mb", prev.vramTotalMb) else prev.vramTotalMb,
            powerW = if (gpuO.has("power_w")) gpuO.optDoubleOrNull("power_w") else prev.powerW,
            fps = fps,
            fps1PctLow = fpsLow,
            fpsApp = if (gpuO.has("fps_app")) gpuO.optString("fps_app", prev.fpsApp) else prev.fpsApp
        )
    }

    private fun mergeRam(prev: RamTelemetry, ramO: JSONObject?): RamTelemetry {
        if (ramO == null) return prev
        return RamTelemetry(
            percent = if (ramO.has("percent")) ramO.optDouble("percent", prev.percent) else prev.percent,
            usedGb = if (ramO.has("used_gb")) ramO.optDouble("used_gb", prev.usedGb) else prev.usedGb,
            totalGb = if (ramO.has("total_gb")) ramO.optDouble("total_gb", prev.totalGb) else prev.totalGb
        )
    }

    private fun mergeNet(prev: NetTelemetry, netO: JSONObject?): NetTelemetry {
        if (netO == null) return prev
        return NetTelemetry(
            downMbS = if (netO.has("down_mb_s")) netO.optDouble("down_mb_s", prev.downMbS) else prev.downMbS,
            upMbS = if (netO.has("up_mb_s")) netO.optDouble("up_mb_s", prev.upMbS) else prev.upMbS,
            pingMs = if (netO.has("ping_ms")) netO.optIntOrNull("ping_ms") else prev.pingMs
        )
    }

    fun mergeTelemetryFast(prev: TelemetryFastPacket, o: JSONObject): TelemetryFastPacket {
        val tele = o.optJSONObject("telemetry") ?: return prev
        return TelemetryFastPacket(
            cpu = mergeCpu(prev.cpu, tele.optJSONObject("cpu")),
            gpu = mergeGpu(prev.gpu, tele.optJSONObject("gpu")),
            ram = mergeRam(prev.ram, tele.optJSONObject("ram")),
            net = mergeNet(prev.net, tele.optJSONObject("net"))
        )
    }

    fun parseAudioFast(o: JSONObject): AudioFastPacket {
        val micMuted = if (o.has("mic_muted") && !o.isNull("mic_muted")) o.optBoolean("mic_muted") else null
        return AudioFastPacket(
            masterVolume = o.optInt("master_volume", 0),
            masterMuted = o.optBoolean("master_muted", false),
            micMuted = micMuted,
            seq = o.optLong("seq", 0L)
        )
    }

    fun parseAppAudioFast(o: JSONObject): AppAudioFastPacket {
        return AppAudioFastPacket(
            app = o.optString("app", ""),
            volume = o.optInt("volume", 100),
            muted = o.optBoolean("muted", false),
            seq = o.optLong("seq", 0L)
        )
    }

    fun parseMixer(o: JSONObject): List<MixerChannel> {
        val arr = o.optJSONArray("channels") ?: return emptyList()
        val list = ArrayList<MixerChannel>(arr.length())
        for (i in 0 until arr.length()) {
            val co = arr.optJSONObject(i) ?: continue
            list.add(
                MixerChannel(
                    id = co.optString("id", ""),
                    label = co.optString("label", "App"),
                    volume = co.optInt("volume", 100),
                    muted = co.optBoolean("muted", false),
                    iconPng = co.optString("icon_png", "")
                )
            )
        }
        return list
    }

    fun parseMedia(medO: JSONObject): MediaState {
        return MediaState(
            title = medO.optString("title", ""),
            artist = medO.optString("artist", ""),
            album = medO.optString("album", ""),
            episodeTitle = medO.optString("episode_title", ""),
            app = medO.optString("app", ""),
            platform = medO.optString("platform", medO.optString("app", "")),
            mediaKind = medO.optString("media_kind", "music").ifBlank { "music" },
            status = medO.optString("status", "stopped"),
            positionMs = medO.optLong("position_ms", 0L),
            durationMs = medO.optLong("duration_ms", 0L),
            updatedAtMs = medO.optLong("updated_at_ms", 0L),
            canSeek = medO.optBoolean("can_seek", true),
            canNext = medO.optBoolean("can_next", true),
            canPrev = medO.optBoolean("can_prev", true),
            sessionIndex = medO.optInt("session_index", 1),
            sessionCount = medO.optInt("session_count", 0)
        )
    }

    fun parseArtwork(o: JSONObject): ArtworkPacket {
        return ArtworkPacket(
            trackKey = o.optString("track_key", ""),
            imageB64 = o.optString("image_b64", ""),
            accentHex = o.optString("accent", "#8FB9A8").ifBlank { "#8FB9A8" },
            ambientHex = o.optString("ambient", "#1A2420").ifBlank { "#1A2420" },
            aspect = o.optString("aspect", "square").ifBlank { "square" }
        )
    }

    fun parseState(o: JSONObject): CompanionState {
        val teleO = o.optJSONObject("telemetry") ?: JSONObject()
        val audO = o.optJSONObject("audio") ?: JSONObject()
        val medO = o.optJSONObject("media") ?: JSONObject()
        val runArr = o.optJSONArray("running_actions")
        val runningSet = mutableSetOf<String>()
        if (runArr != null) {
            for (i in 0 until runArr.length()) {
                val id = runArr.optString(i, "")
                if (id.isNotBlank()) runningSet.add(id)
            }
        }
        return CompanionState(
            serverBootId = o.optString("server_boot_id", ""),
            hostIp = o.optString("host_ip", ""),
            port = o.optInt("port", 8765),
            usbConnected = o.optBoolean("usb_connected", false),
            pcLocked = o.optBoolean("pc_locked", false),
            pcIdle = o.optBoolean("pc_idle", false),
            runningActions = runningSet,
            suggestedPage = o.optString("suggested_page", ""),
            cpu = mergeCpu(CpuTelemetry(), teleO.optJSONObject("cpu")),
            gpu = mergeGpu(GpuTelemetry(), teleO.optJSONObject("gpu")),
            ram = mergeRam(RamTelemetry(), teleO.optJSONObject("ram")),
            net = mergeNet(NetTelemetry(), teleO.optJSONObject("net")),
            audio = AudioState(
                masterVolume = audO.optInt("master_volume", 0),
                masterMuted = audO.optBoolean("master_muted", false),
                micMuted = audO.optBoolean("mic_muted", false),
                micPresent = audO.optBoolean("mic_present", true),
                outputName = audO.optString("output_name", "")
            ),
            media = parseMedia(medO)
        )
    }

    fun parseLyrics(o: JSONObject): LyricsPacket {
        val arr = o.optJSONArray("lines") ?: JSONArray()
        val lines = ArrayList<LyricLine>(arr.length())
        for (i in 0 until arr.length()) {
            val lo = arr.optJSONObject(i) ?: continue
            val text = lo.optString("text", "")
            if (text.isNotEmpty()) {
                lines.add(LyricLine(lo.optLong("t", 0L), text))
            }
        }
        return LyricsPacket(
            trackKey = o.optString("track_key", ""),
            title = o.optString("title", ""),
            artist = o.optString("artist", ""),
            synced = o.optBoolean("synced", false),
            loading = o.optBoolean("loading", false),
            lines = lines
        )
    }

    fun parseConfig(o: JSONObject): CompanionConfig {
        val batO = o.optJSONObject("battery_cap") ?: JSONObject()
        val senO = o.optJSONObject("sensors") ?: JSONObject()
        val pwrO = o.optJSONObject("power_sync") ?: JSONObject()
        val pagesArr = o.optJSONArray("pages") ?: JSONArray()
        val pages = mutableListOf<ActionPage>()
        for (i in 0 until pagesArr.length()) {
            val po = pagesArr.optJSONObject(i) ?: continue
            val actsArr = po.optJSONArray("actions") ?: JSONArray()
            val acts = mutableListOf<QuickAction>()
            for (j in 0 until actsArr.length()) {
                val ao = actsArr.optJSONObject(j) ?: continue
                acts.add(
                    QuickAction(
                        id = ao.optString("id", "act_$j"),
                        label = ao.optString("label", "Action"),
                        icon = ao.optString("icon", "cpu"),
                        color = ao.optString("color", "#F1F5F9"),
                        type = ao.optString("type", ""),
                        target = ao.optString("target", ""),
                        iconPng = ao.optString("icon_png", "")
                    )
                )
            }
            pages.add(
                ActionPage(
                    id = po.optString("id", "page_$i"),
                    label = po.optString("label", "PAGE ${i + 1}"),
                    actions = acts
                )
            )
        }
        return CompanionConfig(
            hostIp = o.optString("host_ip", ""),
            port = o.optInt("port", 8765),
            idleDimSeconds = o.optInt("idle_dim_seconds", 300),
            autoProfileSwitch = o.optBoolean("auto_profile_switch", true),
            batteryCap = BatteryCapConfig(
                enabled = batO.optBoolean("enabled", true),
                stopPct = batO.optInt("stop_pct", 60),
                resumePct = batO.optInt("resume_pct", 50),
                usbCurrentBoost = batO.optBoolean("usb_current_boost", true)
            ),
            sensors = SensorConfig(
                autoBrightness = senO.optBoolean("auto_brightness", true),
                minBrightness = senO.optDouble("min_brightness", 0.10).toFloat(),
                maxBrightness = senO.optDouble("max_brightness", 0.45).toFloat(),
                proximityWaveMute = senO.optBoolean("proximity_wave_mute", false)
            ),
            powerSync = PowerSyncConfig(
                shutdownMode = pwrO.optString("shutdown_mode", "deep_sleep").ifBlank { "deep_sleep" },
                offlineSleepSeconds = pwrO.optInt("offline_sleep_seconds", 15).coerceAtLeast(5),
                bootAnimation = pwrO.optBoolean("boot_animation", true),
                bootSound = pwrO.optBoolean("boot_sound", true),
                soundOutput = pwrO.optString("sound_output", "phone").ifBlank { "phone" },
                soundVolume = pwrO.optDouble("sound_volume", 0.65).toFloat().coerceIn(0f, 1f)
            ),
            pages = pages
        )
    }

    fun parseSteamGames(o: JSONObject): SteamGamesPacket {
        val arr = o.optJSONArray("games") ?: JSONArray()
        val list = ArrayList<SteamGame>(arr.length())
        for (i in 0 until arr.length()) {
            val go = arr.optJSONObject(i) ?: continue
            val appid = go.optString("appid", "").trim()
            val name = go.optString("name", "").trim()
            if (appid.isNotEmpty() && name.isNotEmpty()) {
                list.add(
                    SteamGame(
                        appid = appid,
                        name = name,
                        iconPng = go.optString("icon_png", "")
                    )
                )
            }
        }
        return SteamGamesPacket(
            steamIconPng = o.optString("steam_icon_png", ""),
            games = list
        )
    }
}
