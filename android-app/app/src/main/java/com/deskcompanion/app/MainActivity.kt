package com.deskcompanion.app

import android.app.AlertDialog
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Outline
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.util.Base64
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.LayoutInflater
import android.view.MotionEvent
import android.view.View
import android.view.ViewOutlineProvider
import android.view.WindowManager
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.SeekBar
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.deskcompanion.app.databinding.ActivityMainBinding
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : AppCompatActivity(), CompanionSocketClient.Listener {

    private lateinit var binding: ActivityMainBinding
    private lateinit var socketClient: CompanionSocketClient
    private lateinit var batteryCap: BatteryCapController
    private lateinit var sensors: SensorController
    private lateinit var soundEngine: ConsoleSoundEngine

    private var lastServerBootId = ""
    private var lastBootStartMs = 0L
    private var awaitingBootAfterStandby = false
    private var isShuttingDown = false
    private var lastConnectionMode = ConnectionMode.OFFLINE
    private var lastCpuTempC: Double? = null
    private var lastGpuName = "RTX 4070"
    private var lastGpuTempC: Double? = null
    private var powerReceiverRegistered = false

    private val powerReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action == Intent.ACTION_POWER_CONNECTED) {
                if (awaitingBootAfterStandby) {
                    keepScreenAwake()
                    socketClient.reconnectNow()
                }
            }
        }
    }

    private val uiHandler = Handler(Looper.getMainLooper())
    private val clockFmt = SimpleDateFormat("HH:mm", Locale.getDefault())
    private val dateFmt = SimpleDateFormat("EEE, dd MMM", Locale.getDefault())
    private var currentConfig: CompanionConfig = CompanionConfig()
    private var currentPageIndex = 0
    private var isUserDraggingVolume = false
    private var lastVolumeSendMs = 0L
    private var volumeSeq = 0L
    private var pendingVolumeSeq = 0L
    private var lastVolumeTouchUpMs = 0L
    private var isUserScrubbingMedia = false
    private var currentMediaDurationMs = 0L
    private var lastMediaSeekUpMs = 0L
    private var manualDim = false
    private var pcIdleDimActive = false
    private var lastTrackKey = ""
    private var currentMediaKind = "music"
    private var currentMediaHasTrack = false
    private var currentMediaSessionCount = 0
    private var currentMediaPosMs = 0L
    private var currentMasterMuted = false
    private var currentMicMuted = false
    private enum class SubDrawer { NONE, CAPTURE, STEAM }

    private var currentOutputName = ""
    private var activeSubDrawer: SubDrawer = SubDrawer.NONE
    private var captureActionId: String = "screenshot"
    private var mainGridSubPage = 0
    private var steamGridSubPage = 0
    private var currentGridPageCount = 1
    private var steamGames: List<SteamGame> = emptyList()
    private var steamClientIconPng: String = ""
    private var gridSwipeDownX = 0f
    private var gridSwipeDownY = 0f
    private var gridSwipeTracking = false
    private val gridRect = android.graphics.Rect()
    private var isPcLocked = false
    private var offlineShutdownScheduled = false
    private var runningActions: Set<String> = emptySet()
    private var manualProfileUntilMs = 0L
    private var pinnedProfilePageId: String? = null
    private var lastAutoSuggestedPage = ""
    private var isMixerOpen = false
    private var currentMixerChannels: List<MixerChannel> = emptyList()
    private val appVolSeq = HashMap<String, Long>()
    private val appVolPendingSeq = HashMap<String, Long>()
    private val appVolLastSendMs = HashMap<String, Long>()
    private val appVolLastUpMs = HashMap<String, Long>()
    private val appVolDragging = HashSet<String>()
    private val mixerRowViews = HashMap<String, View>()
    private val decodedIcons = HashMap<String, Bitmap>()

    private val clockTick = object : Runnable {
        override fun run() {
            val nowDate = Date()
            val now = clockFmt.format(nowDate)
            binding.txtClock.text = now
            binding.txtSleepClock.text = now
            binding.txtLockedClock.text = now
            binding.txtLockedDate.text = dateFmt.format(nowDate)
            uiHandler.postDelayed(this, 10_000L)
        }
    }

    private val mixerRefreshTick = object : Runnable {
        override fun run() {
            if (!isMixerOpen) return
            socketClient.sendCommand(JSONObject().put("cmd", "get_mixer"))
            uiHandler.postDelayed(this, 3_000L)
        }
    }

    private val offlineSleepTask = Runnable {
        awaitingBootAfterStandby = true
        sleepScreenNow()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        applyImmersiveFullscreen()

        binding.sparkCpu.setAccentColor(COLOR_ACCENT)
        binding.sparkGpu.setAccentColor(COLOR_INK_PRIMARY)
        binding.lyricsView.onProgressTick = { posMs, durMs ->
            currentMediaDurationMs = durMs
            currentMediaPosMs = posMs
            if (!isUserScrubbingMedia && (SystemClock.uptimeMillis() - lastMediaSeekUpMs) >= 600L) {
                if (durMs > 0L) {
                    binding.seekMediaProgress.progress = ((posMs * 1000L) / durMs).toInt().coerceIn(0, 1000)
                    binding.txtMediaTime.text = formatDurationMs(posMs)
                } else {
                    binding.seekMediaProgress.progress = 0
                    binding.txtMediaTime.text = if (currentMediaKind == "video" && currentMediaHasTrack) "LIVE" else "--:--"
                }
            }
            if (currentMediaKind == "video" && currentMediaHasTrack) {
                updateVideoTimingReadout(posMs, durMs)
            }
        }
        binding.lyricsView.onSeekRequested = { tMs ->
            lastMediaSeekUpMs = SystemClock.uptimeMillis()
            if (currentMediaDurationMs > 0L) {
                binding.seekMediaProgress.progress = ((tMs * 1000L) / currentMediaDurationMs).toInt().coerceIn(0, 1000)
                binding.txtMediaTime.text = formatDurationMs(tMs)
            }
            socketClient.sendCommand(JSONObject().put("cmd", "media_seek").put("position_ms", tMs))
        }

        // Round album art corners concentrically (13dp main, 8dp locked bar)
        val artRadius = 13f * resources.displayMetrics.density
        binding.imgAlbumArt.outlineProvider = object : ViewOutlineProvider() {
            override fun getOutline(view: View, outline: Outline) {
                outline.setRoundRect(0, 0, view.width, view.height, artRadius)
            }
        }
        binding.imgAlbumArt.clipToOutline = true

        val lockArtRadius = 8f * resources.displayMetrics.density
        binding.imgLockedArt.outlineProvider = object : ViewOutlineProvider() {
            override fun getOutline(view: View, outline: Outline) {
                outline.setRoundRect(0, 0, view.width, view.height, lockArtRadius)
            }
        }
        binding.imgLockedArt.clipToOutline = true

        val videoThumbRadius = 14f * resources.displayMetrics.density
        binding.imgVideoThumb.outlineProvider = object : ViewOutlineProvider() {
            override fun getOutline(view: View, outline: Outline) {
                outline.setRoundRect(0, 0, view.width, view.height, videoThumbRadius)
            }
        }
        binding.imgVideoThumb.clipToOutline = true

        socketClient = CompanionSocketClient(this, this)
        soundEngine = ConsoleSoundEngine()
        batteryCap = BatteryCapController(this) { status -> renderBattery(status) }
        sensors = SensorController(
            context = this,
            onBrightness = { level -> applyWindowBrightness(level) },
            onWaveMute = {
                renderMicMuteButton(!currentMicMuted)
                socketClient.sendCommand(JSONObject().put("cmd", "toggle_mic_mute"))
            }
        )

        val pwrFilter = IntentFilter().apply {
            addAction(Intent.ACTION_POWER_CONNECTED)
            addAction(Intent.ACTION_POWER_DISCONNECTED)
        }
        registerReceiver(powerReceiver, pwrFilter)
        powerReceiverRegistered = true

        setupControls()

        if (intent?.getBooleanExtra("pc_boot_wake", false) == true) {
            socketClient.reconnectNow()
            startBootSequence(force = true)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra("pc_boot_wake", false)) {
            keepScreenAwake()
            if (!manualDim && !pcIdleDimActive) setDimOverlay(false, "")
            socketClient.reconnectNow()
            startBootSequence(force = true)
        }
    }

    override fun onResume() {
        super.onResume()
        applyImmersiveFullscreen()
        uiHandler.post(clockTick)
        socketClient.start()
        batteryCap.start()
        sensors.start()
    }

    override fun onPause() {
        super.onPause()
        uiHandler.removeCallbacks(clockTick)
        uiHandler.removeCallbacks(mixerRefreshTick)
        sensors.stop()
        batteryCap.stop()
    }

    override fun onDestroy() {
        super.onDestroy()
        uiHandler.removeCallbacks(offlineSleepTask)
        uiHandler.removeCallbacks(mixerRefreshTick)
        if (powerReceiverRegistered) {
            try {
                unregisterReceiver(powerReceiver)
            } catch (_: Exception) {
            }
            powerReceiverRegistered = false
        }
        soundEngine.release()
        socketClient.stop()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) applyImmersiveFullscreen()
    }

    private fun applyImmersiveFullscreen() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val controller = WindowInsetsControllerCompat(window, binding.root)
        controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller.hide(WindowInsetsCompat.Type.systemBars())
    }

    private fun applyWindowBrightness(level: Float) {
        if (binding.sleepOverlay.visibility == View.VISIBLE) return
        val lp = window.attributes
        lp.screenBrightness = level.coerceIn(0.05f, 1.0f)
        window.attributes = lp
    }

    private fun performHaptic(view: View) {
        view.performHapticFeedback(
            HapticFeedbackConstants.VIRTUAL_KEY,
            HapticFeedbackConstants.FLAG_IGNORE_VIEW_SETTING
        )
    }

    private fun isReducedMotion(): Boolean {
        return try {
            Settings.Global.getFloat(contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
        } catch (_: Exception) {
            false
        }
    }

    @Suppress("ClickableViewAccessibility")
    private fun attachInstantPressFeedback(view: View, pressedScale: Float = 0.94f) {
        view.setOnTouchListener { v, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    v.isPressed = true
                    performHaptic(v)
                    v.animate().cancel()
                    if (isReducedMotion()) {
                        v.scaleX = pressedScale
                        v.scaleY = pressedScale
                    } else {
                        v.animate().scaleX(pressedScale).scaleY(pressedScale).setDuration(20L).start()
                    }
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    v.animate().cancel()
                    if (isReducedMotion()) {
                        v.scaleX = 1f
                        v.scaleY = 1f
                    } else {
                        v.animate().scaleX(1f).scaleY(1f).setDuration(65L).start()
                    }
                }
            }
            false
        }
    }

    private fun formatDurationMs(ms: Long): String {
        val totalSec = (ms.coerceAtLeast(0L) / 1000L)
        val h = totalSec / 3600L
        val m = (totalSec % 3600L) / 60L
        val s = totalSec % 60L
        return if (h > 0L) {
            String.format(Locale.US, "%d:%02d:%02d", h, m, s)
        } else {
            String.format(Locale.US, "%d:%02d", m, s)
        }
    }

    private fun updateVideoTimingReadout(posMs: Long, durMs: Long) {
        if (durMs <= 0L) {
            binding.txtVideoRemaining.text = "Live broadcast"
            binding.pillVideoEndsAt.text = "LIVE STREAM"
            binding.pillVideoEndsAt.setTextColor(ContextCompat.getColor(this, R.color.state_alert))
            binding.pillVideoEndsAt.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_alert_bg))
            return
        }
        val remMs = (durMs - posMs).coerceAtLeast(0L)
        binding.txtVideoRemaining.text = "-${formatDurationMs(remMs)} left"
        val endsStr = clockFmt.format(Date(System.currentTimeMillis() + remMs))
        binding.pillVideoEndsAt.text = "Ends $endsStr"
        binding.pillVideoEndsAt.setTextColor(ContextCompat.getColor(this, R.color.ink_primary))
        binding.pillVideoEndsAt.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.bg_elevated))
    }

    private fun syncZone2Center() {
        if (isMixerOpen) {
            binding.lyricsView.visibility = View.GONE
            binding.videoStageContainer.visibility = View.GONE
            binding.transportRow.visibility = View.GONE
            binding.mixerContainer.visibility = View.VISIBLE
            return
        }
        binding.mixerContainer.visibility = View.GONE
        binding.transportRow.visibility = View.VISIBLE
        val showVideo = currentMediaHasTrack && currentMediaKind == "video"
        binding.lyricsView.visibility = if (showVideo) View.GONE else View.VISIBLE
        binding.videoStageContainer.visibility = if (showVideo) View.VISIBLE else View.GONE
        binding.btnSeekBack10.visibility = if (showVideo) View.VISIBLE else View.GONE
        binding.btnSeekFwd10.visibility = if (showVideo) View.VISIBLE else View.GONE
    }

    private fun sleepScreenNow() {
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        try {
            Runtime.getRuntime().exec(arrayOf("su", "-c", "input keyevent KEYCODE_SLEEP"))
        } catch (_: Exception) {
        }
    }

    private fun powerOffDeviceNow() {
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        try {
            Runtime.getRuntime().exec(arrayOf("su", "-c", "svc power shutdown"))
        } catch (_: Exception) {
        }
    }

    private fun shouldPlayPhoneSound(): Boolean {
        val ps = currentConfig.powerSync
        return ps.bootSound && ps.soundOutput.equals("phone", ignoreCase = true)
    }

    private fun startBootSequence(force: Boolean) {
        val nowMs = SystemClock.uptimeMillis()
        if (!force && (nowMs - lastBootStartMs) < 3500L) {
            return
        }
        if (!force && !currentConfig.powerSync.bootAnimation) {
            awaitingBootAfterStandby = false
            isShuttingDown = false
            binding.bootOverlay.resetHidden()
            return
        }
        lastBootStartMs = nowMs
        awaitingBootAfterStandby = false
        isShuttingDown = false
        keepScreenAwake()
        if (!manualDim && !pcIdleDimActive) setDimOverlay(false, "")
        syncBootOverlayLiveData()

        val vol = currentConfig.powerSync.soundVolume
        val playAudio = shouldPlayPhoneSound()
        if (playAudio) {
            soundEngine.playBootChime(vol)
        }
        binding.bootOverlay.startBoot(
            reducedMotion = isReducedMotion(),
            onStepLit = { step ->
                if (playAudio) soundEngine.playHandshakeTick(step, vol)
            },
            onReveal = {
                animateDashboardReveal()
            },
            onDone = {
                // Ensure dashboard settles completely visible
                listOf(binding.telemetryPane, binding.centerMediaPane, binding.deckPod).forEach { v ->
                    v.translationY = 0f
                    v.alpha = 1f
                }
            },
            onSkip = {
                soundEngine.stopAll()
            }
        )
    }

    private fun startShutdownSequence(mode: String) {
        if (isShuttingDown) return
        isShuttingDown = true
        awaitingBootAfterStandby = true
        uiHandler.removeCallbacks(offlineSleepTask)
        offlineShutdownScheduled = false

        val vol = currentConfig.powerSync.soundVolume
        if (shouldPlayPhoneSound()) {
            soundEngine.playShutdownChime(vol)
        }
        binding.bootOverlay.startShutdown(
            reducedMotion = isReducedMotion(),
            onComplete = {
                isShuttingDown = false
                setDimOverlay(true, "PC shutting down")
                binding.bootOverlay.resetHidden()
                if (mode.equals("power_off", ignoreCase = true)) {
                    powerOffDeviceNow()
                } else {
                    sleepScreenNow()
                }
            }
        )
    }

    private fun animateDashboardReveal() {
        val zones = listOf(binding.telemetryPane, binding.centerMediaPane, binding.deckPod)
        if (isReducedMotion()) {
            zones.forEach { v ->
                v.translationY = 0f
                v.alpha = 1f
            }
            return
        }
        val liftPx = 16f * resources.displayMetrics.density
        zones.forEachIndexed { idx, v ->
            v.animate().cancel()
            v.translationY = liftPx
            v.alpha = 0f
            v.animate()
                .translationY(0f)
                .alpha(1f)
                .setStartDelay(idx * 70L)
                .setDuration(320L)
                .start()
        }
    }

    private fun syncBootOverlayLiveData() {
        val connLabel = when (lastConnectionMode) {
            ConnectionMode.USB -> "USB · ${socketClient.savedPort}"
            ConnectionMode.WIFI -> "WIFI"
            ConnectionMode.OFFLINE -> "LINKING"
        }
        binding.bootOverlay.updateLiveHardware(
            connLabel = connLabel,
            connWifi = lastConnectionMode == ConnectionMode.WIFI,
            cpuTempC = lastCpuTempC,
            gpuName = lastGpuName,
            gpuTempC = lastGpuTempC,
            audioOutput = currentOutputName
        )
    }

    private fun keepScreenAwake() {
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun sendVolumeCommand(level: Int, markPending: Boolean) {
        val seq = ++volumeSeq
        if (markPending) {
            pendingVolumeSeq = seq
        }
        socketClient.sendCommand(
            JSONObject()
                .put("cmd", "set_volume")
                .put("value", level.coerceIn(0, 100))
                .put("seq", seq)
        )
    }

    private fun setMixerOpen(open: Boolean) {
        isMixerOpen = open
        syncZone2Center()
        if (open) {
            binding.btnMixer.setBackgroundResource(R.drawable.bg_circle_hero)
            binding.btnMixer.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.accent_primary))
            uiHandler.removeCallbacks(mixerRefreshTick)
            uiHandler.post(mixerRefreshTick)
        } else {
            uiHandler.removeCallbacks(mixerRefreshTick)
            binding.btnMixer.setBackgroundResource(R.drawable.bg_circle_btn)
            binding.btnMixer.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.ink_primary))
        }
    }

    private fun setPcLockedState(locked: Boolean) {
        if (locked == isPcLocked && (binding.lockedOverlay.visibility == View.VISIBLE) == locked) return
        isPcLocked = locked
        if (locked) {
            val nowDate = Date()
            binding.txtLockedClock.text = clockFmt.format(nowDate)
            binding.txtLockedDate.text = dateFmt.format(nowDate)
            binding.lockedOverlay.visibility = View.VISIBLE
        } else {
            binding.lockedOverlay.visibility = View.GONE
        }
    }

    private fun setupControls() {
        attachInstantPressFeedback(binding.pillConnection, 0.93f)
        binding.pillConnection.setOnClickListener {
            socketClient.reconnectNow()
        }
        binding.pillConnection.setOnLongClickListener {
            showLanIpDialog()
            true
        }

        attachInstantPressFeedback(binding.btnSleep, 0.92f)
        binding.btnSleep.setOnClickListener {
            manualDim = true
            setDimOverlay(true, "Screen dimmed. Tap to wake.")
        }
        attachInstantPressFeedback(binding.btnLockPc, 0.92f)
        binding.btnLockPc.setOnClickListener {
            setPcLockedState(true)
            socketClient.sendCommand(JSONObject().put("cmd", "lock_pc"))
        }
        attachInstantPressFeedback(binding.txtMediaApp, 0.93f)
        binding.txtMediaApp.setOnClickListener {
            if (currentMediaSessionCount >= 2) {
                socketClient.sendCommand(JSONObject().put("cmd", "cycle_media_session"))
            }
        }
        binding.sleepOverlay.setOnClickListener {
            performHaptic(it)
            manualDim = false
            pcIdleDimActive = false
            setDimOverlay(false, "")
        }

        attachInstantPressFeedback(binding.btnPrev, 0.93f)
        binding.btnPrev.setOnClickListener {
            socketClient.sendCommand(JSONObject().put("cmd", "media_cmd").put("action", "prev"))
        }
        attachInstantPressFeedback(binding.btnSeekBack10, 0.92f)
        binding.btnSeekBack10.setOnClickListener {
            lastMediaSeekUpMs = SystemClock.uptimeMillis()
            val target = (currentMediaPosMs - 10_000L).coerceAtLeast(0L)
            currentMediaPosMs = target
            if (currentMediaDurationMs > 0L) {
                binding.seekMediaProgress.progress = ((target * 1000L) / currentMediaDurationMs).toInt().coerceIn(0, 1000)
                binding.txtMediaTime.text = formatDurationMs(target)
                updateVideoTimingReadout(target, currentMediaDurationMs)
            }
            socketClient.sendCommand(JSONObject().put("cmd", "media_seek_rel").put("delta_ms", -10_000))
        }
        attachInstantPressFeedback(binding.btnPlayPause, 0.93f)
        binding.btnPlayPause.setOnClickListener {
            socketClient.sendCommand(JSONObject().put("cmd", "media_cmd").put("action", "play_pause"))
        }
        attachInstantPressFeedback(binding.btnSeekFwd10, 0.92f)
        binding.btnSeekFwd10.setOnClickListener {
            lastMediaSeekUpMs = SystemClock.uptimeMillis()
            val target = if (currentMediaDurationMs > 0L) {
                (currentMediaPosMs + 10_000L).coerceAtMost(currentMediaDurationMs)
            } else {
                currentMediaPosMs + 10_000L
            }
            currentMediaPosMs = target
            if (currentMediaDurationMs > 0L) {
                binding.seekMediaProgress.progress = ((target * 1000L) / currentMediaDurationMs).toInt().coerceIn(0, 1000)
                binding.txtMediaTime.text = formatDurationMs(target)
                updateVideoTimingReadout(target, currentMediaDurationMs)
            }
            socketClient.sendCommand(JSONObject().put("cmd", "media_seek_rel").put("delta_ms", 10_000))
        }
        attachInstantPressFeedback(binding.btnNext, 0.93f)
        binding.btnNext.setOnClickListener {
            socketClient.sendCommand(JSONObject().put("cmd", "media_cmd").put("action", "next"))
        }
        attachInstantPressFeedback(binding.btnLockedPlayPause, 0.92f)
        binding.btnLockedPlayPause.setOnClickListener {
            socketClient.sendCommand(JSONObject().put("cmd", "media_cmd").put("action", "play_pause"))
        }

        // Scrubbable media timeline
        binding.seekMediaProgress.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                if (!fromUser || currentMediaDurationMs <= 0L) return
                val targetMs = (currentMediaDurationMs * progress.toLong()) / 1000L
                binding.txtMediaTime.text = "${formatDurationMs(targetMs)} / ${formatDurationMs(currentMediaDurationMs)}"
            }

            override fun onStartTrackingTouch(seekBar: SeekBar?) {
                if (currentMediaDurationMs > 0L) {
                    isUserScrubbingMedia = true
                }
            }

            override fun onStopTrackingTouch(seekBar: SeekBar?) {
                if (!isUserScrubbingMedia) return
                isUserScrubbingMedia = false
                lastMediaSeekUpMs = SystemClock.uptimeMillis()
                val p = seekBar?.progress ?: return
                if (currentMediaDurationMs > 0L) {
                    val targetMs = (currentMediaDurationMs * p.toLong()) / 1000L
                    binding.txtMediaTime.text = formatDurationMs(targetMs)
                    socketClient.sendCommand(JSONObject().put("cmd", "media_seek").put("position_ms", targetMs))
                }
            }
        })

        // Master volume slider (16ms throttle + seq echo guard)
        binding.seekVolume.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                if (!fromUser) return
                binding.txtVolume.text = "$progress%"
                val now = SystemClock.uptimeMillis()
                if (now - lastVolumeSendMs >= 16L) {
                    lastVolumeSendMs = now
                    sendVolumeCommand(progress, markPending = false)
                }
            }

            override fun onStartTrackingTouch(seekBar: SeekBar?) {
                isUserDraggingVolume = true
            }

            override fun onStopTrackingTouch(seekBar: SeekBar?) {
                isUserDraggingVolume = false
                lastVolumeTouchUpMs = SystemClock.uptimeMillis()
                val v = seekBar?.progress ?: return
                binding.txtVolume.text = "$v%"
                sendVolumeCommand(v, markPending = true)
            }
        })

        attachInstantPressFeedback(binding.btnMasterMute, 0.90f)
        binding.btnMasterMute.setOnClickListener {
            renderMasterMuteButton(!currentMasterMuted)
            socketClient.sendCommand(JSONObject().put("cmd", "toggle_master_mute"))
        }

        attachInstantPressFeedback(binding.btnMixer, 0.90f)
        binding.btnMixer.setOnClickListener {
            setMixerOpen(!isMixerOpen)
        }
        attachInstantPressFeedback(binding.btnMixerDone, 0.93f)
        binding.btnMixerDone.setOnClickListener {
            setMixerOpen(false)
        }

        attachInstantPressFeedback(binding.btnGridPrev, 0.92f)
        binding.btnGridPrev.setOnClickListener {
            stepGridSubPage(-1)
        }
        attachInstantPressFeedback(binding.btnGridNext, 0.92f)
        binding.btnGridNext.setOnClickListener {
            stepGridSubPage(1)
        }
    }

    private fun stepGridSubPage(delta: Int) {
        if (currentGridPageCount <= 1) return
        when (activeSubDrawer) {
            SubDrawer.STEAM -> {
                val next = (steamGridSubPage + delta).coerceIn(0, currentGridPageCount - 1)
                if (next != steamGridSubPage) {
                    steamGridSubPage = next
                    renderActivePage()
                }
            }
            SubDrawer.NONE -> {
                val next = (mainGridSubPage + delta).coerceIn(0, currentGridPageCount - 1)
                if (next != mainGridSubPage) {
                    mainGridSubPage = next
                    renderActivePage()
                }
            }
            SubDrawer.CAPTURE -> Unit
        }
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (currentGridPageCount > 1 && binding.lockedOverlay.visibility != View.VISIBLE && binding.sleepOverlay.visibility != View.VISIBLE) {
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    binding.actionsGrid.getGlobalVisibleRect(gridRect)
                    if (gridRect.contains(ev.rawX.toInt(), ev.rawY.toInt())) {
                        gridSwipeTracking = true
                        gridSwipeDownX = ev.rawX
                        gridSwipeDownY = ev.rawY
                    } else {
                        gridSwipeTracking = false
                    }
                }
                MotionEvent.ACTION_UP -> {
                    if (gridSwipeTracking) {
                        gridSwipeTracking = false
                        val dx = ev.rawX - gridSwipeDownX
                        val dy = ev.rawY - gridSwipeDownY
                        val thresholdPx = 48f * resources.displayMetrics.density
                        if (kotlin.math.abs(dx) > thresholdPx && kotlin.math.abs(dx) > kotlin.math.abs(dy) * 1.3f) {
                            val cancel = MotionEvent.obtain(ev)
                            cancel.action = MotionEvent.ACTION_CANCEL
                            super.dispatchTouchEvent(cancel)
                            cancel.recycle()
                            stepGridSubPage(if (dx < 0f) 1 else -1)
                            return true
                        }
                    }
                }
                MotionEvent.ACTION_CANCEL -> {
                    gridSwipeTracking = false
                }
            }
        }
        return super.dispatchTouchEvent(ev)
    }

    private fun setDimOverlay(show: Boolean, hint: String) {
        if (show) {
            binding.txtSleepHint.text = hint
            binding.sleepOverlay.visibility = View.VISIBLE
            val lp = window.attributes
            lp.screenBrightness = 0.04f
            window.attributes = lp
        } else {
            binding.sleepOverlay.visibility = View.GONE
            val lp = window.attributes
            lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
            window.attributes = lp
        }
    }

    private fun showLanIpDialog() {
        val input = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_TEXT
            hint = "e.g. 192.168.1.50"
            setText(socketClient.savedHostIp)
            setPadding(48, 32, 48, 24)
        }
        AlertDialog.Builder(this)
            .setTitle("PC Wi-Fi Fallback IP")
            .setMessage("USB (127.0.0.1:${socketClient.savedPort}) is always tried first.")
            .setView(input)
            .setPositiveButton("Save & Connect") { _, _ ->
                socketClient.savedHostIp = input.text.toString().trim()
                socketClient.reconnectNow()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    override fun onConnectionChanged(mode: ConnectionMode, endpoint: String) {
        lastConnectionMode = mode
        syncBootOverlayLiveData()
        when (mode) {
            ConnectionMode.USB -> {
                keepScreenAwake()
                if (offlineShutdownScheduled) {
                    uiHandler.removeCallbacks(offlineSleepTask)
                    offlineShutdownScheduled = false
                }
                binding.telemetryPane.alpha = 1.0f
                val liveColor = ContextCompat.getColor(this, R.color.state_live)
                val liveBg = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_live_bg))
                binding.pillConnection.text = "● USB"
                binding.pillConnection.setTextColor(liveColor)
                binding.pillConnection.backgroundTintList = ColorStateList.valueOf(Color.TRANSPARENT)
                binding.txtLockedConn.text = "USB"
                binding.txtLockedConn.setTextColor(liveColor)
                binding.txtLockedConn.backgroundTintList = liveBg
            }
            ConnectionMode.WIFI -> {
                keepScreenAwake()
                if (offlineShutdownScheduled) {
                    uiHandler.removeCallbacks(offlineSleepTask)
                    offlineShutdownScheduled = false
                }
                binding.telemetryPane.alpha = 1.0f
                val wifiColor = ContextCompat.getColor(this, R.color.state_wifi)
                val wifiBg = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_wifi_bg))
                binding.pillConnection.text = "● WIFI"
                binding.pillConnection.setTextColor(wifiColor)
                binding.pillConnection.backgroundTintList = ColorStateList.valueOf(Color.TRANSPARENT)
                binding.txtLockedConn.text = "WIFI"
                binding.txtLockedConn.setTextColor(wifiColor)
                binding.txtLockedConn.backgroundTintList = wifiBg
            }
            ConnectionMode.OFFLINE -> {
                binding.telemetryPane.alpha = 0.42f
                binding.pillNet.visibility = View.GONE
                val alertColor = ContextCompat.getColor(this, R.color.state_alert)
                val alertBg = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_alert_bg))
                binding.pillConnection.text = "● OFFLINE"
                binding.pillConnection.setTextColor(alertColor)
                binding.pillConnection.backgroundTintList = ColorStateList.valueOf(Color.TRANSPARENT)
                binding.txtLockedConn.text = "OFFLINE"
                binding.txtLockedConn.setTextColor(alertColor)
                binding.txtLockedConn.backgroundTintList = alertBg
                binding.txtOutputDevice.text = "PC unreachable. Retrying USB / Wi-Fi..."
                if (!offlineShutdownScheduled) {
                    offlineShutdownScheduled = true
                    val delayMs = (currentConfig.powerSync.offlineSleepSeconds.coerceAtLeast(5) * 1000L)
                    uiHandler.postDelayed(offlineSleepTask, delayMs)
                }
            }
        }
    }

    override fun onPowerCommand(screenCmd: String, pcLocked: Boolean?, mode: String?) {
        if (pcLocked != null) {
            setPcLockedState(pcLocked)
        }
        when (screenCmd) {
            "shutdown" -> {
                startShutdownSequence(mode ?: currentConfig.powerSync.shutdownMode)
            }
            "boot_preview" -> {
                keepScreenAwake()
                if (!manualDim && !pcIdleDimActive) setDimOverlay(false, "")
                startBootSequence(force = true)
            }
            "wake" -> {
                keepScreenAwake()
                if (!manualDim && !pcIdleDimActive) setDimOverlay(false, "")
            }
        }
    }

    override fun onConfig(config: CompanionConfig) {
        currentConfig = config
        decodedIcons.clear()
        batteryCap.updateConfig(config.batteryCap)
        sensors.updateConfig(config.sensors)
        if (currentPageIndex >= config.pages.size) currentPageIndex = 0
        renderPageTabs()
        renderActivePage()
    }

    override fun onLyrics(lyrics: LyricsPacket) {
        binding.lyricsView.setLyrics(lyrics)
    }

    override fun onSteamGames(packet: SteamGamesPacket) {
        val prevMap = steamGames.associate { it.appid to it.iconPng }
        packet.games.forEach { g ->
            if (prevMap[g.appid] != g.iconPng) {
                decodedIcons.remove("steam:${g.appid}")
            }
        }
        if (steamClientIconPng != packet.steamIconPng) {
            decodedIcons.remove("steam:__client__")
        }
        steamGames = packet.games
        steamClientIconPng = packet.steamIconPng
        if (activeSubDrawer == SubDrawer.STEAM) {
            renderActivePage()
        }
    }

    override fun onMediaFast(media: MediaState) {
        applyMediaState(media)
    }

    override fun onArtwork(packet: ArtworkPacket) {
        // Artwork and dynamic color are scoped STRICTLY to Zone 2 (Media Stage).
        val accent = try { Color.parseColor(packet.accentHex) } catch (_: Exception) { COLOR_ACCENT }
        val ambient = try { Color.parseColor(packet.ambientHex) } catch (_: Exception) { COLOR_SURFACE }

        binding.seekMediaProgress.progressTintList = ColorStateList.valueOf(accent)
        binding.seekMediaProgress.thumbTintList = ColorStateList.valueOf(COLOR_INK_PRIMARY)
        binding.lyricsView.setAccentColor(accent)
        binding.txtMediaApp.setTextColor(accent)
        binding.txtVideoSource.setTextColor(accent)
        binding.imgVideoDrmIcon.imageTintList = ColorStateList.valueOf(accent)
        binding.ambientWash.setTintColor(accent)
        binding.videoStageContainer.backgroundTintList = ColorStateList.valueOf(ambient)
        binding.btnPlayPause.imageTintList = ColorStateList.valueOf(accent)

        if (packet.imageB64.isBlank()) {
            binding.imgAlbumArt.setImageDrawable(null)
            binding.imgAlbumArt.visibility = View.GONE
            binding.imgLockedArt.setImageDrawable(null)
            binding.imgLockedArt.visibility = View.GONE
            binding.imgVideoThumb.setImageDrawable(null)
            binding.imgVideoThumb.visibility = View.GONE
            binding.videoDrmPlaceholder.visibility = View.VISIBLE
            return
        }
        try {
            val bytes = Base64.decode(packet.imageB64, Base64.DEFAULT)
            val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
            if (bmp != null) {
                binding.imgLockedArt.setImageBitmap(bmp)
                binding.imgLockedArt.visibility = View.VISIBLE
                if (packet.aspect == "wide" || currentMediaKind == "video") {
                    binding.imgAlbumArt.setImageDrawable(null)
                    binding.imgAlbumArt.visibility = View.GONE
                    binding.imgVideoThumb.setImageBitmap(bmp)
                    binding.imgVideoThumb.visibility = View.VISIBLE
                    binding.videoDrmPlaceholder.visibility = View.GONE
                } else {
                    binding.imgVideoThumb.setImageDrawable(null)
                    binding.imgVideoThumb.visibility = View.GONE
                    binding.videoDrmPlaceholder.visibility = View.VISIBLE
                    binding.imgAlbumArt.setImageBitmap(bmp)
                    binding.imgAlbumArt.visibility = View.VISIBLE
                }
            } else {
                binding.imgAlbumArt.visibility = View.GONE
                binding.imgLockedArt.visibility = View.GONE
                binding.imgVideoThumb.visibility = View.GONE
                binding.videoDrmPlaceholder.visibility = View.VISIBLE
            }
        } catch (_: Exception) {
            binding.imgAlbumArt.visibility = View.GONE
            binding.imgLockedArt.visibility = View.GONE
            binding.imgVideoThumb.visibility = View.GONE
            binding.videoDrmPlaceholder.visibility = View.VISIBLE
        }
    }

    override fun onTelemetryFast(packet: TelemetryFastPacket) {
        renderTelemetry(packet.cpu, packet.gpu, packet.ram, packet.net)
    }

    override fun onAudioFast(packet: AudioFastPacket) {
        if (packet.seq > 0L) {
            if (packet.seq < volumeSeq) return
            if (packet.seq >= pendingVolumeSeq) {
                pendingVolumeSeq = 0L
            }
        }
        if (!isUserDraggingVolume) {
            if (packet.seq == 0L && (pendingVolumeSeq > 0L || (SystemClock.uptimeMillis() - lastVolumeTouchUpMs) < 500L)) {
                // Keep user's released position until ack catches up
            } else {
                binding.seekVolume.progress = packet.masterVolume.coerceIn(0, 100)
                binding.txtVolume.text = if (packet.masterMuted) "MUTE" else "${packet.masterVolume}%"
            }
        }
        renderMasterMuteButton(packet.masterMuted)
        packet.micMuted?.let { renderMicMuteButton(it) }
    }

    override fun onAppAudioFast(packet: AppAudioFastPacket) {
        val key = packet.app
        val curSeq = appVolSeq[key] ?: 0L
        if (packet.seq > 0L) {
            if (packet.seq < curSeq) return
            if (packet.seq >= (appVolPendingSeq[key] ?: 0L)) {
                appVolPendingSeq[key] = 0L
            }
        }
        if (key in appVolDragging) return
        val lastUp = appVolLastUpMs[key] ?: 0L
        if (packet.seq == 0L && ((appVolPendingSeq[key] ?: 0L) > 0L || (SystemClock.uptimeMillis() - lastUp) < 500L)) {
            return
        }
        val row = mixerRowViews[key] ?: return
        val seek = row.findViewById<SeekBar>(R.id.mixerSeek)
        val valTv = row.findViewById<TextView>(R.id.mixerVal)
        val icon = row.findViewById<ImageView>(R.id.mixerIcon)
        seek.progress = packet.volume.coerceIn(0, 100)
        valTv.text = if (packet.muted) "MUTE" else "${packet.volume}%"
        valTv.setTextColor(ContextCompat.getColor(this, if (packet.muted) R.color.state_alert else R.color.ink_primary))
        if (key == "__master__") {
            icon.setBackgroundResource(if (packet.muted) R.drawable.bg_circle_alert else R.drawable.bg_circle_live)
            icon.setImageResource(if (packet.muted) R.drawable.ic_speaker_off else R.drawable.ic_speaker)
            icon.imageTintList = ColorStateList.valueOf(
                ContextCompat.getColor(this, if (packet.muted) R.color.state_alert else R.color.state_live)
            )
        } else {
            icon.setBackgroundResource(if (packet.muted) R.drawable.bg_circle_alert else R.drawable.bg_circle_btn)
            icon.alpha = if (packet.muted) 0.55f else 1.0f
        }
    }

    override fun onMixer(channels: List<MixerChannel>) {
        // Master slider already stays visible below; show up to 3 active app channels here cleanly
        val appChannels = channels.filter { it.id != "__master__" }.take(3)
        val oldIds = currentMixerChannels.map { it.id }
        val newIds = appChannels.map { it.id }
        currentMixerChannels = appChannels
        if (oldIds != newIds || mixerRowViews.isEmpty()) {
            rebuildMixerRows(appChannels)
        } else {
            appChannels.forEach { ch ->
                onAppAudioFast(AppAudioFastPacket(ch.id, ch.volume, ch.muted, 0L))
            }
        }
    }

    private fun rebuildMixerRows(channels: List<MixerChannel>) {
        val container = binding.mixerRowsContainer
        container.removeAllViews()
        mixerRowViews.clear()
        val inflater = LayoutInflater.from(this)
        val radius = 8f * resources.displayMetrics.density

        channels.take(3).forEach { ch ->
            val row = inflater.inflate(R.layout.item_mixer_row, container, false)
            val icon = row.findViewById<ImageView>(R.id.mixerIcon)
            val label = row.findViewById<TextView>(R.id.mixerLabel)
            val seek = row.findViewById<SeekBar>(R.id.mixerSeek)
            val valTv = row.findViewById<TextView>(R.id.mixerVal)

            label.text = ch.label
            seek.progress = ch.volume.coerceIn(0, 100)
            valTv.text = if (ch.muted) "MUTE" else "${ch.volume}%"
            valTv.setTextColor(ContextCompat.getColor(this, if (ch.muted) R.color.state_alert else R.color.ink_primary))

            if (ch.id == "__master__") {
                icon.setBackgroundResource(if (ch.muted) R.drawable.bg_circle_alert else R.drawable.bg_circle_live)
                icon.setImageResource(if (ch.muted) R.drawable.ic_speaker_off else R.drawable.ic_speaker)
                icon.imageTintList = ColorStateList.valueOf(
                    ContextCompat.getColor(this, if (ch.muted) R.color.state_alert else R.color.state_live)
                )
            } else {
                val bmp = decodeActionIcon("mixer:${ch.id}", ch.iconPng)
                if (bmp != null) {
                    icon.setBackgroundResource(if (ch.muted) R.drawable.bg_circle_alert else R.drawable.bg_circle_btn)
                    icon.setPadding((4 * resources.displayMetrics.density).toInt(), (4 * resources.displayMetrics.density).toInt(), (4 * resources.displayMetrics.density).toInt(), (4 * resources.displayMetrics.density).toInt())
                    icon.imageTintList = null
                    icon.setImageBitmap(bmp)
                    icon.outlineProvider = object : ViewOutlineProvider() {
                        override fun getOutline(view: View, outline: Outline) {
                            outline.setRoundRect(0, 0, view.width, view.height, radius)
                        }
                    }
                    icon.clipToOutline = true
                    icon.alpha = if (ch.muted) 0.55f else 1.0f
                } else {
                    icon.setBackgroundResource(if (ch.muted) R.drawable.bg_circle_alert else R.drawable.bg_circle_btn)
                    icon.setImageResource(if (ch.muted) R.drawable.ic_speaker_off else R.drawable.ic_speaker)
                    icon.imageTintList = ColorStateList.valueOf(
                        ContextCompat.getColor(this, if (ch.muted) R.color.state_alert else R.color.ink_primary)
                    )
                }
            }

            attachInstantPressFeedback(icon, 0.90f)
            icon.setOnClickListener {
                socketClient.sendCommand(JSONObject().put("cmd", "toggle_app_mute").put("app", ch.id))
            }

            seek.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                    if (!fromUser) return
                    valTv.text = "$progress%"
                    valTv.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.ink_primary))
                    val now = SystemClock.uptimeMillis()
                    val last = appVolLastSendMs[ch.id] ?: 0L
                    if (now - last >= 16L) {
                        appVolLastSendMs[ch.id] = now
                        val seq = (appVolSeq[ch.id] ?: 0L) + 1L
                        appVolSeq[ch.id] = seq
                        socketClient.sendCommand(
                            JSONObject().put("cmd", "set_app_volume").put("app", ch.id).put("value", progress).put("seq", seq)
                        )
                    }
                }

                override fun onStartTrackingTouch(seekBar: SeekBar?) {
                    appVolDragging.add(ch.id)
                }

                override fun onStopTrackingTouch(seekBar: SeekBar?) {
                    appVolDragging.remove(ch.id)
                    appVolLastUpMs[ch.id] = SystemClock.uptimeMillis()
                    val v = seekBar?.progress ?: return
                    val seq = (appVolSeq[ch.id] ?: 0L) + 1L
                    appVolSeq[ch.id] = seq
                    appVolPendingSeq[ch.id] = seq
                    valTv.text = "$v%"
                    socketClient.sendCommand(
                        JSONObject().put("cmd", "set_app_volume").put("app", ch.id).put("value", v).put("seq", seq)
                    )
                }
            })

            mixerRowViews[ch.id] = row
            container.addView(row)
        }
    }

    override fun onActionResult(id: String, result: String) {
        // Frame-0 press feedback already confirmed tap; server state updates toggled controls
    }

    private fun thermalColor(tempC: Double?): Int = when {
        tempC == null -> ContextCompat.getColor(this, R.color.ink_dim)
        tempC >= 82.0 -> ContextCompat.getColor(this, R.color.state_alert)
        tempC >= 72.0 -> ContextCompat.getColor(this, R.color.state_warn)
        else -> ContextCompat.getColor(this, R.color.ink_primary)
    }

    private fun renderTelemetry(cpu: CpuTelemetry, gpu: GpuTelemetry, ram: RamTelemetry, net: NetTelemetry) {
        // CPU Pod
        val cpuPct = cpu.load.toFloat()
        val cpuTempStr = if (cpu.tempC != null) "${cpu.tempC.toInt()}°C" else "--°C"
        binding.txtCpuVal.text = "${cpuPct.toInt()}%"
        binding.txtCpuTemp.text = cpuTempStr
        binding.txtCpuTemp.setTextColor(thermalColor(cpu.tempC))
        binding.txtCpuMeta.text = when {
            cpu.freqGhz != null -> String.format(Locale.US, "%.2f GHz", cpu.freqGhz)
            else -> "${cpu.cores} cores"
        }
        val cpuHot = cpuPct >= 85f || (cpu.tempC ?: 0.0) >= 82.0
        binding.sparkCpu.setAccentColor(if (cpuHot) COLOR_ALERT else COLOR_ACCENT)
        binding.sparkCpu.pushSample(cpuPct)

        // GPU Pod (+ Avg FPS & 1% Low FPS when gaming)
        val gpuPct = gpu.load.toFloat()
        val gpuTemp = gpu.tempC
        val gpuTempStr = if (gpuTemp != null) "${gpuTemp.toInt()}°C" else "--°C"
        val gpuNameShort = gpu.name.uppercase(Locale.US).ifBlank { "GPU" }
        binding.txtGpuLabel.text = gpuNameShort
        binding.txtGpuVal.text = "${gpu.load}%"
        binding.txtGpuTemp.text = gpuTempStr
        binding.txtGpuTemp.setTextColor(thermalColor(gpuTemp))

        if (gpu.fps != null && gpu.fps > 0) {
            binding.txtGpuMeta.text = if (gpu.fps1PctLow != null && gpu.fps1PctLow > 0) {
                "${gpu.fps} FPS · ${gpu.fps1PctLow} 1%"
            } else {
                "${gpu.fps} FPS"
            }
            binding.txtGpuMeta.typeface = android.graphics.Typeface.DEFAULT_BOLD
            val fpsColorRes = when {
                gpu.fps >= 60 -> R.color.state_live
                gpu.fps >= 35 -> R.color.state_warn
                else -> R.color.state_alert
            }
            binding.txtGpuMeta.setTextColor(ContextCompat.getColor(this, fpsColorRes))
        } else {
            binding.txtGpuMeta.text = if (gpu.powerW != null) {
                String.format(Locale.US, "%.0fW", gpu.powerW)
            } else {
                "Idle"
            }
            binding.txtGpuMeta.typeface = android.graphics.Typeface.DEFAULT
            binding.txtGpuMeta.setTextColor(ContextCompat.getColor(this, R.color.ink_dim))
        }
        val gpuHot = gpuPct >= 90f || (gpuTemp ?: 0.0) >= 80.0
        binding.sparkGpu.setAccentColor(if (gpuHot) COLOR_ALERT else COLOR_INK_PRIMARY)
        binding.sparkGpu.pushSample(gpuPct)

        // Compact network throughput + ping pill in top bar
        val netText = buildString {
            append(String.format(Locale.US, "↓%.1fM", net.downMbS))
            if (net.pingMs != null) {
                append(" · ${net.pingMs}ms")
            }
        }
        binding.pillNet.text = netText
        binding.pillNet.visibility = View.VISIBLE

        // Compact live readout on Locked Mode bottom bar
        val fpsSuffix = if (gpu.fps != null && gpu.fps > 0) " · ${gpu.fps} FPS" else ""
        binding.txtLockedTelemetry.text = "CPU ${cpuPct.toInt()}% · $cpuTempStr   |   $gpuNameShort ${gpu.load}% · $gpuTempStr$fpsSuffix"

        // RAM & VRAM bars
        binding.barRam.progress = ram.percent.toInt().coerceIn(0, 100)
        binding.txtRam.text = String.format(Locale.US, "%.1f / %.1fG", ram.usedGb, ram.totalGb)

        val vTotal = gpu.vramTotalMb
        val vUsed = gpu.vramUsedMb
        binding.barVram.progress = if (vTotal > 0) (vUsed * 100 / vTotal).coerceIn(0, 100) else 0
        binding.txtVram.text = if (vTotal > 0) {
            String.format(Locale.US, "%.1f / %.1fG", vUsed / 1024.0, vTotal / 1024.0)
        } else {
            "-- / --G"
        }
    }

    private fun renderMasterMuteButton(muted: Boolean) {
        currentMasterMuted = muted
        if (muted) {
            binding.btnMasterMute.setBackgroundResource(R.drawable.bg_circle_alert)
            binding.btnMasterMute.setImageResource(R.drawable.ic_speaker_off)
            binding.btnMasterMute.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_alert))
            binding.txtVolume.setTextColor(ContextCompat.getColor(this, R.color.state_alert))
        } else {
            binding.btnMasterMute.setBackgroundResource(R.drawable.bg_circle_live)
            binding.btnMasterMute.setImageResource(R.drawable.ic_speaker)
            binding.btnMasterMute.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_live))
            binding.txtVolume.setTextColor(ContextCompat.getColor(this, R.color.ink_primary))
        }
    }

    private fun renderMicMuteButton(muted: Boolean) {
        if (muted != currentMicMuted) {
            currentMicMuted = muted
            renderActivePage()
        }
    }

    private fun isHeadphonesOutput(name: String): Boolean {
        val low = name.lowercase(Locale.US)
        return listOf("headset", "headphone", "earphone", "buds", "bluetooth", "arctis", "hyperx", "razer")
            .any { low.contains(it) }
    }

    private fun applyMediaState(media: MediaState) {
        val hasTrack = media.title.isNotBlank()
        val isPlaying = media.status == "playing"
        currentMediaHasTrack = hasTrack
        currentMediaKind = media.mediaKind.lowercase(Locale.US).ifBlank { "music" }
        currentMediaSessionCount = media.sessionCount
        currentMediaDurationMs = media.durationMs
        currentMediaPosMs = media.positionMs
        syncZone2Center()

        binding.btnPrev.alpha = if (!hasTrack || media.canPrev) 1.0f else 0.35f
        binding.btnPrev.isEnabled = !hasTrack || media.canPrev
        binding.btnNext.alpha = if (!hasTrack || media.canNext) 1.0f else 0.35f
        binding.btnNext.isEnabled = !hasTrack || media.canNext

        if (!hasTrack) {
            binding.txtMediaTitle.text = "No media active"
            binding.txtMediaArtist.text = "Play Spotify, YouTube, or Netflix on PC"
            binding.txtMediaApp.text = "IDLE"
            binding.txtMediaApp.backgroundTintList = ColorStateList.valueOf(Color.TRANSPARENT)
            binding.seekMediaProgress.progress = 0
            binding.txtMediaTime.text = "--:--"
            binding.lockedMediaRow.visibility = View.GONE
        } else {
            val platformRaw = media.platform.ifBlank { media.app }.ifBlank { "MEDIA" }
            val appShort = platformRaw.uppercase(Locale.US)
            val switcherBadge = if (media.sessionCount >= 2) {
                "$appShort · ${media.sessionIndex}/${media.sessionCount}"
            } else {
                "$appShort · ${media.status.uppercase(Locale.US)}"
            }
            binding.txtMediaTitle.text = media.title
            binding.txtMediaArtist.text = media.artist.ifBlank { if (currentMediaKind == "video") platformRaw else "Unknown artist" }
            binding.txtMediaApp.text = switcherBadge
            binding.txtMediaApp.backgroundTintList = ColorStateList.valueOf(
                if (media.sessionCount >= 2) ContextCompat.getColor(this, R.color.bg_elevated) else Color.TRANSPARENT
            )
            binding.txtLockedTrack.text = media.title
            binding.lockedMediaRow.visibility = View.VISIBLE

            // Populate Cinema / Stream Companion Card when in video mode (zero duplicate show title)
            binding.txtVideoSource.text = if (media.album.isNotBlank()) {
                "$appShort · ${media.album.uppercase(Locale.US)}"
            } else {
                "$appShort · ${media.status.uppercase(Locale.US)}"
            }
            binding.txtVideoDrmLabel.text = appShort
            binding.txtVideoSubtitle.text = media.episodeTitle.ifBlank { media.title }
            updateVideoTimingReadout(media.positionMs, media.durationMs)
        }
        binding.lyricsView.setTrackMetadata(media.album)
        binding.lyricsView.setMediaTimeline(
            hasTrack = hasTrack,
            isPlaying = isPlaying,
            positionMs = media.positionMs,
            durationMs = media.durationMs,
            updatedAtMs = media.updatedAtMs
        )
        val tKey = "${media.platform.trim().lowercase(Locale.US)}::${media.album.trim().lowercase(Locale.US)}::${media.episodeTitle.trim().lowercase(Locale.US)}::${media.artist.trim().lowercase(Locale.US)}::${media.title.trim().lowercase(Locale.US)}"
        if (tKey != lastTrackKey) {
            lastTrackKey = tKey
            if (hasTrack) {
                if (currentMediaKind == "music") {
                    socketClient.sendCommand(JSONObject().put("cmd", "get_lyrics"))
                }
                socketClient.sendCommand(JSONObject().put("cmd", "get_artwork"))
            } else {
                onArtwork(ArtworkPacket())
            }
        }
        val playIcon = if (isPlaying) R.drawable.ic_pause else R.drawable.ic_play
        binding.btnPlayPause.setImageResource(playIcon)
        binding.btnLockedPlayPause.setImageResource(playIcon)
    }

    override fun onState(state: CompanionState) {
        setPcLockedState(state.pcLocked)
        lastCpuTempC = state.cpu.tempC
        lastGpuName = state.gpu.name.ifBlank { "GPU" }
        lastGpuTempC = state.gpu.tempC
        syncBootOverlayLiveData()

        if (state.serverBootId.isNotBlank()) {
            val changedServer = lastServerBootId.isNotEmpty() && state.serverBootId != lastServerBootId
            val wokeToNewServer = awaitingBootAfterStandby && state.serverBootId != lastServerBootId
            lastServerBootId = state.serverBootId
            if (changedServer || wokeToNewServer) {
                startBootSequence(force = false)
            }
        }

        // Smart PC-idle auto-dim (separate from manual DIM)
        if (state.pcIdle && !pcIdleDimActive && !manualDim) {
            pcIdleDimActive = true
            setDimOverlay(true, "PC idle. Move mouse or tap to wake.")
        } else if (!state.pcIdle && pcIdleDimActive) {
            pcIdleDimActive = false
            if (!manualDim) {
                setDimOverlay(false, "")
            }
        }

        // Running-app dot updates
        if (state.runningActions != runningActions) {
            runningActions = state.runningActions
            renderActivePage()
        }

        // Smart Auto-Profile Switching (respects 60s manual override & tab pin)
        if (currentConfig.autoProfileSwitch && pinnedProfilePageId == null && state.suggestedPage.isNotBlank()) {
            val targetIdx = currentConfig.pages.indexOfFirst { it.id == state.suggestedPage }
            if (targetIdx >= 0 && targetIdx != currentPageIndex) {
                val categoryChanged = state.suggestedPage != lastAutoSuggestedPage
                if (categoryChanged || SystemClock.uptimeMillis() >= manualProfileUntilMs) {
                    lastAutoSuggestedPage = state.suggestedPage
                    currentPageIndex = targetIdx
                    activeSubDrawer = SubDrawer.NONE
                    mainGridSubPage = 0
                    renderPageTabs()
                    renderActivePage()
                }
            } else if (targetIdx >= 0) {
                lastAutoSuggestedPage = state.suggestedPage
            }
        }

        val wasHeadphones = isHeadphonesOutput(currentOutputName)
        val nowHeadphones = isHeadphonesOutput(state.audio.outputName)
        currentOutputName = state.audio.outputName
        binding.txtOutputDevice.text = currentOutputName.ifBlank { "No audio output" }
        if (wasHeadphones != nowHeadphones) {
            renderActivePage()
        }

        renderTelemetry(state.cpu, state.gpu, state.ram, state.net)
        applyMediaState(state.media)

        // Zero-snapback guard for master volume
        val sinceRelease = SystemClock.uptimeMillis() - lastVolumeTouchUpMs
        if (!isUserDraggingVolume && pendingVolumeSeq == 0L && sinceRelease >= 500L) {
            binding.seekVolume.progress = state.audio.masterVolume
            binding.txtVolume.text = if (state.audio.masterMuted) "MUTE" else "${state.audio.masterVolume}%"
        }
        renderMasterMuteButton(state.audio.masterMuted)
        renderMicMuteButton(state.audio.micMuted)
    }

    private fun renderBattery(status: BatteryCapStatus) {
        if (status.capacity < 0) {
            binding.pillBattery.text = "--%"
            binding.txtLockedBat.text = "--%"
            return
        }
        val label = when {
            status.capPaused -> "${status.capacity}% · CAP"
            status.status == "Charging" || status.status == "Full" -> "${status.capacity}% +"
            else -> "${status.capacity}%"
        }
        val colorRes = when {
            status.capPaused -> R.color.state_warn
            status.status == "Charging" || status.status == "Full" -> R.color.state_live
            status.capacity <= 25 -> R.color.state_alert
            else -> R.color.ink_secondary
        }
        val color = ContextCompat.getColor(this, colorRes)
        binding.pillBattery.text = label
        binding.pillBattery.setTextColor(color)
        binding.txtLockedBat.text = label
        binding.txtLockedBat.setTextColor(color)
    }

    private fun renderPageTabs() {
        val container = binding.pageTabsContainer
        container.removeAllViews()
        val pages = currentConfig.pages
        if (pages.isEmpty()) return

        val density = resources.displayMetrics.density
        pages.forEachIndexed { idx, page ->
            val active = idx == currentPageIndex
            val pinned = pinnedProfilePageId == page.id
            val tabWrap = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                isClickable = true
                isFocusable = true
                attachInstantPressFeedback(this, 0.94f)
                setOnClickListener {
                    activeSubDrawer = SubDrawer.NONE
                    mainGridSubPage = 0
                    currentPageIndex = idx
                    manualProfileUntilMs = SystemClock.uptimeMillis() + 60_000L
                    if (pinnedProfilePageId != null && pinnedProfilePageId != page.id) {
                        pinnedProfilePageId = page.id
                    }
                    renderPageTabs()
                    renderActivePage()
                }
                setOnLongClickListener {
                    performHaptic(it)
                    pinnedProfilePageId = if (pinnedProfilePageId == page.id) null else page.id
                    currentPageIndex = idx
                    activeSubDrawer = SubDrawer.NONE
                    mainGridSubPage = 0
                    renderPageTabs()
                    renderActivePage()
                    true
                }
            }
            val tv = TextView(this).apply {
                text = if (pinned) "${page.label} · PIN" else page.label
                textSize = 9.5f
                typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
                letterSpacing = 0.14f
                gravity = Gravity.CENTER
                setTextColor(
                    if (active) COLOR_INK_PRIMARY
                    else ContextCompat.getColor(this@MainActivity, R.color.ink_dim)
                )
            }
            val underline = View(this).apply {
                setBackgroundColor(if (active) COLOR_ACCENT else Color.TRANSPARENT)
            }
            tabWrap.addView(tv, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
            tabWrap.addView(
                underline,
                LinearLayout.LayoutParams((28 * density).toInt(), (2 * density).toInt()).apply {
                    bottomMargin = (1 * density).toInt()
                }
            )
            val lp = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f)
            container.addView(tabWrap, lp)
        }
    }

    private fun decodeActionIcon(key: String, b64: String): Bitmap? {
        if (b64.isBlank()) return null
        decodedIcons[key]?.let { return it }
        return try {
            val bytes = Base64.decode(b64, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.also { decodedIcons[key] = it }
        } catch (_: Exception) {
            null
        }
    }

    private fun updateGridPager(pageIndex: Int, totalPages: Int) {
        currentGridPageCount = totalPages.coerceAtLeast(1)
        if (currentGridPageCount <= 1) {
            binding.gridPagerRow.visibility = View.GONE
            return
        }
        binding.gridPagerRow.visibility = View.VISIBLE
        binding.txtGridPage.text = "${pageIndex + 1} / $currentGridPageCount"
        binding.btnGridPrev.alpha = if (pageIndex > 0) 1.0f else 0.35f
        binding.btnGridPrev.isEnabled = pageIndex > 0
        binding.btnGridNext.alpha = if (pageIndex < currentGridPageCount - 1) 1.0f else 0.35f
        binding.btnGridNext.isEnabled = pageIndex < currentGridPageCount - 1
    }

    private fun renderActivePage() {
        val grid = binding.actionsGrid
        grid.removeAllViews()
        val pages = currentConfig.pages
        if (pages.isEmpty()) {
            updateGridPager(0, 1)
            return
        }
        val page = pages[currentPageIndex.coerceIn(0, pages.lastIndex)]

        val density = resources.displayMetrics.density
        val badgeSizePx = (44 * density).toInt()
        val vectorSizePx = (26 * density).toInt()
        val badgeRadius = 11f * density

        val inflater = LayoutInflater.from(this)
        when (activeSubDrawer) {
            SubDrawer.CAPTURE -> {
                updateGridPager(0, 1)
                renderCaptureSubGrid(inflater, grid, captureActionId, vectorSizePx)
                return
            }
            SubDrawer.STEAM -> {
                renderSteamSubGrid(inflater, grid, badgeSizePx, vectorSizePx, badgeRadius)
                return
            }
            SubDrawer.NONE -> Unit
        }

        val totalPages = ((page.actions.size + 5) / 6).coerceAtLeast(1)
        mainGridSubPage = mainGridSubPage.coerceIn(0, totalPages - 1)
        updateGridPager(mainGridSubPage, totalPages)
        val slice = page.actions.drop(mainGridSubPage * 6).take(6)

        slice.forEach { act ->
            val tile = inflater.inflate(R.layout.item_action_tile, grid, false)
            val icon = tile.findViewById<ImageView>(R.id.tileIcon)
            val runningDot = tile.findViewById<View>(R.id.tileRunningDot)
            val atype = act.type.lowercase(Locale.US)
            val isMicTile = atype == "mic_mute"
            val isAudioCycle = atype == "audio_cycle"

            tile.contentDescription = act.label.replace("\n", " ")
            runningDot.visibility = if (!isMicTile && !isAudioCycle && act.id in runningActions) View.VISIBLE else View.GONE

            val appBmp = if (!isMicTile && !isAudioCycle && act.iconPng.isNotBlank()) {
                decodeActionIcon("${page.id}:${act.id}", act.iconPng)
            } else {
                null
            }

            if (appBmp != null) {
                tile.setBackgroundResource(R.drawable.bg_keycap)
                val lp = icon.layoutParams
                lp.width = badgeSizePx
                lp.height = badgeSizePx
                icon.layoutParams = lp
                icon.setPadding(0, 0, 0, 0)
                icon.background = null
                icon.outlineProvider = object : ViewOutlineProvider() {
                    override fun getOutline(view: View, outline: Outline) {
                        outline.setRoundRect(0, 0, view.width, view.height, badgeRadius)
                    }
                }
                icon.clipToOutline = true
                icon.imageTintList = null
                icon.setImageBitmap(appBmp)
            } else {
                val lp = icon.layoutParams
                lp.width = vectorSizePx
                lp.height = vectorSizePx
                icon.layoutParams = lp
                icon.setPadding(0, 0, 0, 0)
                icon.background = null
                icon.clipToOutline = false

                when {
                    isMicTile && currentMicMuted -> {
                        tile.setBackgroundResource(R.drawable.bg_keycap_alert)
                        icon.setImageResource(R.drawable.ic_mic_off)
                        icon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_alert))
                    }
                    isMicTile -> {
                        tile.setBackgroundResource(R.drawable.bg_keycap_live)
                        icon.setImageResource(R.drawable.ic_mic)
                        icon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.state_live))
                    }
                    isAudioCycle -> {
                        tile.setBackgroundResource(R.drawable.bg_keycap_accent)
                        icon.setImageResource(
                            if (isHeadphonesOutput(currentOutputName)) R.drawable.ic_headphones else R.drawable.ic_speaker
                        )
                        icon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.accent_primary))
                    }
                    else -> {
                        tile.setBackgroundResource(R.drawable.bg_keycap)
                        icon.setImageResource(resolveIcon(act.icon))
                        val tint = try { Color.parseColor(act.color) } catch (_: Exception) { COLOR_INK_PRIMARY }
                        icon.imageTintList = ColorStateList.valueOf(tint)
                    }
                }
            }

            attachInstantPressFeedback(tile, 0.93f)
            tile.setOnClickListener {
                if (atype == "screenshot") {
                    captureActionId = act.id
                    activeSubDrawer = SubDrawer.CAPTURE
                    renderActivePage()
                    return@setOnClickListener
                }
                if (atype == "steam_drawer") {
                    activeSubDrawer = SubDrawer.STEAM
                    steamGridSubPage = 0
                    renderActivePage()
                    socketClient.sendCommand(JSONObject().put("cmd", "get_steam_games"))
                    return@setOnClickListener
                }
                if (isMicTile) {
                    renderMicMuteButton(!currentMicMuted)
                }
                socketClient.sendCommand(JSONObject().put("cmd", "run_action").put("id", act.id))
            }
            grid.addView(tile)
        }

        val remaining = (6 - slice.size).coerceAtLeast(0)
        repeat(remaining) {
            val spacer = inflater.inflate(R.layout.item_action_tile, grid, false)
            spacer.visibility = View.INVISIBLE
            spacer.isClickable = false
            spacer.isFocusable = false
            grid.addView(spacer)
        }
    }

    private fun renderSteamSubGrid(
        inflater: LayoutInflater,
        grid: android.widget.GridLayout,
        badgeSizePx: Int,
        vectorSizePx: Int,
        badgeRadius: Float
    ) {
        val entries = ArrayList<SteamGame>(steamGames.size + 1)
        entries.addAll(steamGames)
        entries.add(SteamGame(appid = "__client__", name = "Open Steam", iconPng = steamClientIconPng))

        val totalPages = ((entries.size + 4) / 5).coerceAtLeast(1)
        steamGridSubPage = steamGridSubPage.coerceIn(0, totalPages - 1)
        updateGridPager(steamGridSubPage, totalPages)
        val slice = entries.drop(steamGridSubPage * 5).take(5)

        // Slot 0 (top-left) is always Back
        val backTile = inflater.inflate(R.layout.item_action_tile, grid, false)
        val backIcon = backTile.findViewById<ImageView>(R.id.tileIcon)
        backTile.findViewById<View>(R.id.tileRunningDot).visibility = View.GONE
        backTile.setBackgroundResource(R.drawable.bg_keycap)
        backTile.contentDescription = "Back"
        val backLp = backIcon.layoutParams
        backLp.width = vectorSizePx
        backLp.height = vectorSizePx
        backIcon.layoutParams = backLp
        backIcon.setPadding(0, 0, 0, 0)
        backIcon.background = null
        backIcon.clipToOutline = false
        backIcon.setImageResource(R.drawable.ic_back)
        backIcon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.ink_primary))
        attachInstantPressFeedback(backTile, 0.93f)
        backTile.setOnClickListener {
            activeSubDrawer = SubDrawer.NONE
            renderActivePage()
        }
        grid.addView(backTile)

        slice.forEach { game ->
            val tile = inflater.inflate(R.layout.item_action_tile, grid, false)
            val icon = tile.findViewById<ImageView>(R.id.tileIcon)
            val runningDot = tile.findViewById<View>(R.id.tileRunningDot)
            val isRunning = game.appid != "__client__" && "steam:${game.appid}" in runningActions
            tile.contentDescription = game.name
            runningDot.visibility = if (isRunning) View.VISIBLE else View.GONE
            tile.setBackgroundResource(if (game.appid == "__client__") R.drawable.bg_keycap_accent else R.drawable.bg_keycap)

            val bmp = decodeActionIcon("steam:${game.appid}", game.iconPng)
            if (bmp != null) {
                val lp = icon.layoutParams
                lp.width = badgeSizePx
                lp.height = badgeSizePx
                icon.layoutParams = lp
                icon.setPadding(0, 0, 0, 0)
                icon.background = null
                icon.outlineProvider = object : ViewOutlineProvider() {
                    override fun getOutline(view: View, outline: Outline) {
                        outline.setRoundRect(0, 0, view.width, view.height, badgeRadius)
                    }
                }
                icon.clipToOutline = true
                icon.imageTintList = null
                icon.setImageBitmap(bmp)
            } else {
                val lp = icon.layoutParams
                lp.width = vectorSizePx
                lp.height = vectorSizePx
                icon.layoutParams = lp
                icon.setPadding(0, 0, 0, 0)
                icon.background = null
                icon.clipToOutline = false
                icon.setImageResource(R.drawable.ic_game)
                icon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.accent_primary))
            }

            attachInstantPressFeedback(tile, 0.93f)
            tile.setOnClickListener {
                socketClient.sendCommand(JSONObject().put("cmd", "launch_steam_game").put("appid", game.appid))
                activeSubDrawer = SubDrawer.NONE
                renderActivePage()
            }
            grid.addView(tile)
        }

        val remaining = (5 - slice.size).coerceAtLeast(0)
        repeat(remaining) {
            val spacer = inflater.inflate(R.layout.item_action_tile, grid, false)
            spacer.visibility = View.INVISIBLE
            spacer.isClickable = false
            spacer.isFocusable = false
            grid.addView(spacer)
        }
    }

    private fun renderCaptureSubGrid(
        inflater: LayoutInflater,
        grid: android.widget.GridLayout,
        actionId: String,
        iconSizePx: Int
    ) {
        data class SubTile(val bgRes: Int, val iconRes: Int, val tintRes: Int, val desc: String, val onTap: () -> Unit)
        val items = listOf(
            SubTile(R.drawable.bg_keycap, R.drawable.ic_back, R.color.ink_primary, "Back") {
                activeSubDrawer = SubDrawer.NONE
                renderActivePage()
            },
            SubTile(R.drawable.bg_keycap_accent, R.drawable.ic_fullscreen, R.color.accent_primary, "Capture full screen") {
                socketClient.sendCommand(
                    JSONObject().put("cmd", "run_action").put("id", actionId).put("mode", "fullscreen")
                )
                activeSubDrawer = SubDrawer.NONE
                renderActivePage()
            },
            SubTile(R.drawable.bg_keycap_live, R.drawable.ic_crop, R.color.state_live, "Snip region") {
                socketClient.sendCommand(
                    JSONObject().put("cmd", "run_action").put("id", actionId).put("mode", "snip")
                )
                activeSubDrawer = SubDrawer.NONE
                renderActivePage()
            }
        )

        items.forEach { item ->
            val tile = inflater.inflate(R.layout.item_action_tile, grid, false)
            val icon = tile.findViewById<ImageView>(R.id.tileIcon)
            tile.findViewById<View>(R.id.tileRunningDot).visibility = View.GONE
            tile.setBackgroundResource(item.bgRes)
            tile.contentDescription = item.desc
            val lp = icon.layoutParams
            lp.width = iconSizePx
            lp.height = iconSizePx
            icon.layoutParams = lp
            icon.setPadding(0, 0, 0, 0)
            icon.background = null
            icon.clipToOutline = false
            icon.setImageResource(item.iconRes)
            icon.imageTintList = ColorStateList.valueOf(ContextCompat.getColor(this, item.tintRes))
            attachInstantPressFeedback(tile, 0.93f)
            tile.setOnClickListener { item.onTap() }
            grid.addView(tile)
        }

        repeat(3) {
            val spacer = inflater.inflate(R.layout.item_action_tile, grid, false)
            spacer.visibility = View.INVISIBLE
            spacer.isClickable = false
            spacer.isFocusable = false
            grid.addView(spacer)
        }
    }

    private fun resolveIcon(name: String): Int = when (name.lowercase(Locale.US)) {
        "speaker" -> R.drawable.ic_speaker
        "speaker_off" -> R.drawable.ic_speaker_off
        "headphones" -> R.drawable.ic_headphones
        "mic" -> R.drawable.ic_mic
        "mic_off" -> R.drawable.ic_mic_off
        "code" -> R.drawable.ic_code
        "terminal" -> R.drawable.ic_terminal
        "game" -> R.drawable.ic_game
        "chat" -> R.drawable.ic_chat
        "camera" -> R.drawable.ic_camera
        "lock" -> R.drawable.ic_lock
        "cpu" -> R.drawable.ic_cpu
        else -> R.drawable.ic_cpu
    }

    companion object {
        private const val COLOR_GROUND = 0xFF111110.toInt()
        private const val COLOR_SURFACE = 0xFF181715.toInt()
        private const val COLOR_INK_PRIMARY = 0xFFEDE8DF.toInt()
        private const val COLOR_ACCENT = 0xFF8FB9A8.toInt()
        private const val COLOR_ALERT = 0xFFE07A7A.toInt()
    }
}
