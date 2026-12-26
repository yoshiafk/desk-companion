package com.deskcompanion.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.os.SystemClock
import android.provider.Settings
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.text.TextUtils
import android.util.AttributeSet
import android.view.Choreographer
import android.view.HapticFeedbackConstants
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.abs

/**
 * Battery-friendly synced-lyric stage:
 * - Polls progress/lyric index at 4 Hz (250 ms) while playing instead of 60 fps nonstop.
 * - Spins up Choreographer ONLY during the 280 ms line-slide transition (zero idle GPU draw).
 */
class SyncedLyricsView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0
) : View(context, attrs, defStyleAttr), Choreographer.FrameCallback {

    private val density = resources.displayMetrics.density
    private val sp = resources.displayMetrics.scaledDensity
    private val timeFmt = SimpleDateFormat("HH:mm", Locale.getDefault())
    private val dateFmt = SimpleDateFormat("EEE, dd MMM", Locale.getDefault())

    private val activePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFFEDE8DF.toInt()
        textSize = 18f * sp
        typeface = Typeface.SERIF
    }
    private val dimPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF857F75.toInt()
        textSize = 12f * sp
        typeface = Typeface.DEFAULT
    }
    private val barPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF8FB9A8.toInt()
        style = Paint.Style.FILL
    }
    private val clockPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFFEDE8DF.toInt()
        textSize = 48f * sp
        textAlign = Paint.Align.CENTER
        typeface = Typeface.create("sans-serif-light", Typeface.NORMAL)
    }
    private val datePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF9E988D.toInt()
        textSize = 13.5f * sp
        textAlign = Paint.Align.CENTER
        typeface = Typeface.SERIF
    }
    private val hintPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF857F75.toInt()
        textSize = 12f * sp
        textAlign = Paint.Align.CENTER
    }

    private var lines: List<LyricLine> = emptyList()
    private var synced: Boolean = false
    private var loading: Boolean = false
    private var hasTrack: Boolean = false
    private var isPlaying: Boolean = false
    private var basePosMs: Long = 0L
    private var baseWallMs: Long = 0L
    private var durationMs: Long = 0L
    private var trackAlbum: String = ""

    private var currentIndex: Int = -1
    private var animFromIndex: Int = -1
    private var animStartMs: Long = 0L
    private val animDurationMs = 280L
    private var tickerRunning = false
    private var choreographerRunning = false

    var onProgressTick: ((posMs: Long, durMs: Long) -> Unit)? = null
    var onSeekRequested: ((tMs: Long) -> Unit)? = null

    private val touchSlop = ViewConfiguration.get(context).scaledTouchSlop
    private var downX = 0f
    private var downY = 0f
    private var downTime = 0L

    @Suppress("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!hasTrack || !synced || lines.isEmpty() || onSeekRequested == null) {
            return super.onTouchEvent(event)
        }
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downX = event.x
                downY = event.y
                downTime = SystemClock.uptimeMillis()
                return true
            }
            MotionEvent.ACTION_UP -> {
                val dx = abs(event.x - downX)
                val dy = abs(event.y - downY)
                val dt = SystemClock.uptimeMillis() - downTime
                if (dx <= touchSlop && dy <= touchSlop && dt < 500L) {
                    val baseIdx = currentIndex.coerceAtLeast(0)
                    val targetIdx = when {
                        event.y < height * 0.36f -> (baseIdx - 1).coerceAtLeast(0)
                        event.y > height * 0.64f -> (baseIdx + 1).coerceAtMost(lines.lastIndex)
                        else -> baseIdx.coerceIn(0, lines.lastIndex)
                    }
                    performHapticFeedback(
                        HapticFeedbackConstants.VIRTUAL_KEY,
                        HapticFeedbackConstants.FLAG_IGNORE_VIEW_SETTING
                    )
                    onSeekRequested?.invoke(lines[targetIdx].tMs)
                    return true
                }
            }
        }
        return super.onTouchEvent(event)
    }

    private val ticker = object : Runnable {
        override fun run() {
            if (!tickerRunning || !isAttachedToWindow || !hasTrack || !isPlaying) {
                tickerRunning = false
                return
            }
            val pos = currentPositionMs()
            onProgressTick?.invoke(pos, durationMs)

            if (synced && lines.isNotEmpty()) {
                var idx = -1
                for (i in lines.indices) {
                    if (lines[i].tMs <= pos + 150L) idx = i else break
                }
                if (idx != currentIndex) {
                    animFromIndex = currentIndex
                    currentIndex = idx
                    if (reducedMotion()) {
                        animStartMs = 0L
                        invalidate()
                    } else {
                        animStartMs = SystemClock.uptimeMillis()
                        startTransitionLoop()
                    }
                }
            }
            postDelayed(this, 250L)
        }
    }

    fun setAccentColor(color: Int) {
        if (barPaint.color == color) return
        barPaint.color = color
        invalidate()
    }

    fun setTrackMetadata(album: String) {
        val clean = album.trim()
        if (trackAlbum != clean) {
            trackAlbum = clean
            if (lines.isEmpty()) invalidate()
        }
    }

    fun setLyrics(packet: LyricsPacket) {
        lines = packet.lines
        synced = packet.synced
        loading = packet.loading
        currentIndex = -1
        animFromIndex = -1
        animStartMs = 0L
        stopTransitionLoop()
        syncTickLoop()
        invalidate()
    }

    fun setMediaTimeline(hasTrack: Boolean, isPlaying: Boolean, positionMs: Long, durationMs: Long, updatedAtMs: Long) {
        this.hasTrack = hasTrack
        this.isPlaying = isPlaying
        this.basePosMs = positionMs
        this.durationMs = durationMs
        this.baseWallMs = if (updatedAtMs > 0L) updatedAtMs else System.currentTimeMillis()
        syncTickLoop()
        onProgressTick?.invoke(currentPositionMs(), durationMs)
        invalidate()
    }

    private fun currentPositionMs(): Long {
        if (!isPlaying) return basePosMs.coerceAtLeast(0L)
        val elapsed = (System.currentTimeMillis() - baseWallMs).coerceAtLeast(0L)
        val pos = basePosMs + elapsed
        return if (durationMs > 0L) pos.coerceIn(0L, durationMs) else pos
    }

    private fun reducedMotion(): Boolean {
        return try {
            Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
        } catch (_: Exception) {
            false
        }
    }

    private fun startTransitionLoop() {
        if (!isAttachedToWindow || choreographerRunning) return
        choreographerRunning = true
        Choreographer.getInstance().postFrameCallback(this)
    }

    private fun stopTransitionLoop() {
        if (!choreographerRunning) return
        choreographerRunning = false
        Choreographer.getInstance().removeFrameCallback(this)
    }

    private fun syncTickLoop() {
        val wantRun = isAttachedToWindow && hasTrack && isPlaying
        if (wantRun && !tickerRunning) {
            tickerRunning = true
            removeCallbacks(ticker)
            post(ticker)
        } else if (!wantRun) {
            tickerRunning = false
            removeCallbacks(ticker)
            stopTransitionLoop()
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        syncTickLoop()
    }

    override fun onDetachedFromWindow() {
        tickerRunning = false
        removeCallbacks(ticker)
        stopTransitionLoop()
        super.onDetachedFromWindow()
    }

    override fun doFrame(frameTimeNanos: Long) {
        if (!choreographerRunning) return
        invalidate()
        val elapsed = SystemClock.uptimeMillis() - animStartMs
        if (animStartMs > 0L && elapsed < animDurationMs) {
            Choreographer.getInstance().postFrameCallback(this)
        } else {
            choreographerRunning = false
        }
    }

    private fun ellipsize(text: String, paint: TextPaint, maxW: Float): String {
        if (text.isEmpty()) return ""
        return TextUtils.ellipsize(text, paint, maxW.coerceAtLeast(20f), TextUtils.TruncateAt.END).toString()
    }

    private fun formatClock(ms: Long): String {
        val total = (ms.coerceAtLeast(0L) / 1000L)
        val h = total / 3600L
        val m = (total % 3600L) / 60L
        val s = total % 60L
        return if (h > 0L) {
            String.format(Locale.US, "%d:%02d:%02d", h, m, s)
        } else {
            String.format(Locale.US, "%d:%02d", m, s)
        }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 10f || h <= 10f) return

        // Empty / idle state: calm desk clock
        if (!hasTrack) {
            val now = Date()
            val cy = h * 0.5f
            canvas.drawText(timeFmt.format(now), w / 2f, cy + 6f * density, clockPaint)
            canvas.drawText(dateFmt.format(now), w / 2f, cy + 30f * density, datePaint)
            return
        }

        if (loading) {
            canvas.drawText("Loading lyrics...", w / 2f, h * 0.52f, hintPaint)
            return
        }

        if (lines.isEmpty()) {
            val cy = h * 0.5f
            val pos = currentPositionMs()
            val posStr = formatClock(pos)
            val durStr = if (durationMs > 0L) formatClock(durationMs) else "--:--"
            if (trackAlbum.isNotBlank()) {
                val alb = ellipsize(trackAlbum, datePaint, w - 24f * density)
                canvas.drawText(alb, w / 2f, cy - 12f * density, datePaint)
                canvas.drawText("$posStr / $durStr", w / 2f, cy + 16f * density, hintPaint)
            } else {
                canvas.drawText("$posStr / $durStr", w / 2f, cy + 4f * density, datePaint)
            }
            return
        }

        if (!synced) {
            val padX = 12f * density
            val lineGap = 24f * density
            val maxW = w - padX * 2f
            val count = minOf(4, lines.size)
            val startY = h * 0.5f - (count - 1) * lineGap * 0.5f
            for (i in 0 until count) {
                val p = if (i == 0) activePaint else dimPaint
                val t = ellipsize(lines[i].text, p, maxW)
                canvas.drawText(t, padX, startY + i * lineGap, p)
            }
            return
        }

        // Synced 3-line focus stage with smooth vertical slide + 2-line wrap on active lyric
        val progress = if (reducedMotion() || animStartMs == 0L || animFromIndex == currentIndex) {
            1f
        } else {
            val raw = ((SystemClock.uptimeMillis() - animStartMs).toFloat() / animDurationMs).coerceIn(0f, 1f)
            1f - (1f - raw) * (1f - raw) * (1f - raw)
        }

        val activeIdx = currentIndex.coerceAtLeast(0)
        val slideOffset = (1f - progress) * (20f * density)

        val leftBarW = 2.5f * density
        val textX = leftBarW + 14f * density
        val maxTextW = (w - textX - 4f * density).toInt().coerceAtLeast(40)

        activePaint.alpha = (140 + (115 * progress).toInt()).coerceIn(0, 255)
        val activeLayout = StaticLayout.Builder
            .obtain(lines[activeIdx].text, 0, lines[activeIdx].text.length, activePaint, maxTextW)
            .setAlignment(Layout.Alignment.ALIGN_NORMAL)
            .setMaxLines(2)
            .setEllipsize(TextUtils.TruncateAt.END)
            .setLineSpacing(2f * density, 1.0f)
            .build()

        val activeH = activeLayout.height.toFloat()
        val activeTop = (h - activeH) * 0.5f + slideOffset

        // True pill-rounded active line marker spanning wrapped lyric height
        barPaint.alpha = (180 + (75 * progress).toInt()).coerceIn(0, 255)
        canvas.drawRoundRect(0f, activeTop + 2f * density, leftBarW, activeTop + activeH - 2f * density, 999f, 999f, barPaint)

        // Previous line
        if (activeIdx > 0) {
            dimPaint.alpha = 200
            val prevText = ellipsize(lines[activeIdx - 1].text, dimPaint, maxTextW.toFloat())
            canvas.drawText(prevText, textX, activeTop - 12f * density, dimPaint)
        }

        // Active line (wrapped cleanly up to 2 lines)
        canvas.save()
        canvas.translate(textX, activeTop)
        activeLayout.draw(canvas)
        canvas.restore()

        // Next line
        if (activeIdx + 1 < lines.size) {
            dimPaint.alpha = 220
            val nextText = ellipsize(lines[activeIdx + 1].text, dimPaint, maxTextW.toFloat())
            canvas.drawText(nextText, textX, activeTop + activeH + 18f * density, dimPaint)
        }
    }
}
