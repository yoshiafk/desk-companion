package com.deskcompanion.app

import android.animation.Animator
import android.animation.AnimatorListenerAdapter
import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PathMeasure
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import android.view.animation.DecelerateInterpolator
import android.view.animation.LinearInterpolator
import java.util.Locale
import kotlin.math.abs

/**
 * Full-screen hardware-accelerated console boot and shutdown choreography.
 * Extends DESIGN.md tokens: #000000 -> #0B0E14 ground, #131822 tonal capsules,
 * #60A5FA Glacier Blue horizon & emblem, #34D399 Emerald live handshake dots.
 * Supports tap-to-skip and reduced-motion (ANIMATOR_DURATION_SCALE == 0).
 */
class ConsoleBootOverlayView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0
) : View(context, attrs, defStyleAttr) {

    private enum class Mode { IDLE, BOOT, SHUTDOWN }

    private data class HandshakePill(
        val title: String,
        var value: String,
        var lit: Boolean = false,
        var useWifiSky: Boolean = false
    )

    private var mode: Mode = Mode.IDLE
    private var progress: Float = 0f
    private var animator: ValueAnimator? = null
    private var revealFired = false
    private var stepFired = BooleanArray(4)

    private var onStepLitCb: ((Int) -> Unit)? = null
    private var onRevealCb: (() -> Unit)? = null
    private var onDoneCb: (() -> Unit)? = null
    private var onSkipCb: (() -> Unit)? = null

    private val pills = arrayOf(
        HandshakePill("USB LINK", "LINKING"),
        HandshakePill("CPU", "SYNCING"),
        HandshakePill("GPU", "SYNCING"),
        HandshakePill("AUDIO", "READY")
    )

    private val density = resources.displayMetrics.density
    private val sp = resources.displayMetrics.scaledDensity

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val horizonPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }
    private val horizonGlowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }
    private val emblemStrokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
        color = COLOR_ACCENT
        strokeWidth = 2.8f * density
    }
    private val emblemFramePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = COLOR_SLATE_RIM
        strokeWidth = 2.2f * density
    }
    private val emblemPadPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }
    private val titlePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = COLOR_INK_PRIMARY
        textSize = 16f * sp
        typeface = Typeface.SERIF
        letterSpacing = 0.22f
        textAlign = Paint.Align.CENTER
    }
    private val subStatusPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = COLOR_INK_SECONDARY
        textSize = 11f * sp
        letterSpacing = 0.16f
        textAlign = Paint.Align.CENTER
    }
    private val pillBgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = COLOR_SURFACE
    }
    private val pillTitlePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = COLOR_INK_SECONDARY
        textSize = 9.5f * sp
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        letterSpacing = 0.08f
    }
    private val pillValuePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = COLOR_INK_PRIMARY
        textSize = 11.5f * sp
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        fontFeatureSettings = "tnum"
    }
    private val dotPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }

    private val emblemRect = RectF()
    private val emblemWavePath = Path()
    private val emblemWaveDraw = Path()
    private val pathMeasure = PathMeasure()
    private val pillRect = RectF()
    private val padRect = RectF()

    init {
        isClickable = true
        isFocusable = true
        contentDescription = "Boot sequence. Tap to skip."
        setLayerType(LAYER_TYPE_HARDWARE, null)
    }

    fun updateLiveHardware(
        connLabel: String,
        connWifi: Boolean,
        cpuTempC: Double?,
        gpuName: String,
        gpuTempC: Double?,
        audioOutput: String
    ) {
        pills[0].value = connLabel.ifBlank { "LINKING" }
        pills[0].useWifiSky = connWifi

        val cpuTempText = if (cpuTempC != null) " · ${cpuTempC.toInt()}°C" else ""
        pills[1].value = "RYZEN 7 5700X$cpuTempText"

        val gpuClean = gpuName.uppercase(Locale.US).ifBlank { "GPU" }.take(12)
        val gpuTempText = if (gpuTempC != null) " · ${gpuTempC.toInt()}°C" else ""
        pills[2].value = "$gpuClean$gpuTempText"

        pills[3].value = cleanAudioLabel(audioOutput)
        if (visibility == VISIBLE) invalidate()
    }

    private fun cleanAudioLabel(raw: String): String {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return "READY"
        val head = trimmed.substringBefore("(").trim()
        return if (head.length > 16) head.take(15) + "..." else head
    }

    fun startBoot(
        reducedMotion: Boolean,
        onStepLit: (Int) -> Unit,
        onReveal: () -> Unit,
        onDone: () -> Unit,
        onSkip: (() -> Unit)? = null
    ) {
        cancelAnimator()
        mode = Mode.BOOT
        progress = 0f
        revealFired = false
        stepFired = BooleanArray(4)
        for (p in pills) p.lit = false
        onStepLitCb = onStepLit
        onRevealCb = onReveal
        onDoneCb = onDone
        onSkipCb = onSkip
        visibility = VISIBLE
        alpha = 1f

        val durationMs = if (reducedMotion) 450L else 2400L
        if (reducedMotion) {
            for (i in 0 until 4) pills[i].lit = true
        }

        animator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = durationMs
            interpolator = LinearInterpolator()
            addUpdateListener { anim ->
                progress = anim.animatedValue as Float
                if (!reducedMotion) {
                    val thresholds = floatArrayOf(0.28f, 0.39f, 0.50f, 0.61f)
                    for (i in thresholds.indices) {
                        if (!stepFired[i] && progress >= thresholds[i]) {
                            stepFired[i] = true
                            pills[i].lit = true
                            onStepLitCb?.invoke(i)
                        }
                    }
                }
                if (!revealFired && progress >= 0.72f) {
                    revealFired = true
                    onRevealCb?.invoke()
                }
                invalidate()
            }
            addListener(object : AnimatorListenerAdapter() {
                override fun onAnimationEnd(animation: Animator) {
                    if (mode != Mode.BOOT) return
                    if (!revealFired) {
                        revealFired = true
                        onRevealCb?.invoke()
                    }
                    mode = Mode.IDLE
                    visibility = GONE
                    onDoneCb?.invoke()
                }
            })
            start()
        }
    }

    fun startShutdown(
        reducedMotion: Boolean,
        onComplete: () -> Unit
    ) {
        cancelAnimator()
        mode = Mode.SHUTDOWN
        progress = 0f
        revealFired = false
        onStepLitCb = null
        onRevealCb = null
        onSkipCb = null
        onDoneCb = onComplete
        visibility = VISIBLE
        alpha = 1f

        val durationMs = if (reducedMotion) 150L else 1100L
        animator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = durationMs
            interpolator = DecelerateInterpolator(1.4f)
            addUpdateListener { anim ->
                progress = anim.animatedValue as Float
                invalidate()
            }
            addListener(object : AnimatorListenerAdapter() {
                override fun onAnimationEnd(animation: Animator) {
                    if (mode != Mode.SHUTDOWN) return
                    mode = Mode.IDLE
                    invalidate()
                    onDoneCb?.invoke()
                }
            })
            start()
        }
    }

    fun resetHidden() {
        cancelAnimator()
        mode = Mode.IDLE
        visibility = GONE
        alpha = 1f
    }

    private fun cancelAnimator() {
        animator?.removeAllListeners()
        animator?.cancel()
        animator = null
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) {
            if (mode == Mode.BOOT) {
                cancelAnimator()
                mode = Mode.IDLE
                visibility = GONE
                onSkipCb?.invoke()
                if (!revealFired) {
                    revealFired = true
                    onRevealCb?.invoke()
                }
                onDoneCb?.invoke()
                return true
            }
            return true // Absorb touches during shutdown
        }
        return true
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        cancelAnimator()
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        when (mode) {
            Mode.BOOT -> drawBoot(canvas, w, h)
            Mode.SHUTDOWN -> drawShutdown(canvas, w, h)
            Mode.IDLE -> canvas.drawColor(COLOR_BLACK)
        }
    }

    private fun drawBoot(canvas: Canvas, w: Float, h: Float) {
        val p = progress
        val bgAlpha = if (p >= 0.72f) {
            val u = ((p - 0.72f) / 0.28f).coerceIn(0f, 1f)
            (1f - u * u)
        } else {
            1f
        }

        // Smooth #000000 -> #0B0E14 ground fade-in, then dissolve during reveal
        val bgBlend = (p / 0.22f).coerceIn(0f, 1f)
        val groundColor = blendColor(COLOR_BLACK, COLOR_GROUND, bgBlend)
        bgPaint.color = withAlpha(groundColor, bgAlpha)
        canvas.drawRect(0f, 0f, w, h, bgPaint)

        val cx = w * 0.5f
        val cy = h * 0.5f

        // 1. Glacier Blue horizontal ignition horizon sweep
        val lineGrow = easeOutCubic((p / 0.20f).coerceIn(0f, 1f))
        val lineAlpha = when {
            p < 0.72f -> (1f - 0.55f * ((p - 0.22f) / 0.30f).coerceIn(0f, 1f))
            else -> (0.45f * bgAlpha)
        }
        val halfSpan = (w * 0.38f) * lineGrow
        val horizonY = cy + 8f * density
        if (halfSpan > 1f) {
            horizonGlowPaint.strokeWidth = 6f * density
            horizonGlowPaint.color = withAlpha(COLOR_ACCENT, lineAlpha * 0.22f)
            canvas.drawLine(cx - halfSpan, horizonY, cx + halfSpan, horizonY, horizonGlowPaint)

            horizonPaint.strokeWidth = 2f * density
            horizonPaint.color = withAlpha(COLOR_ACCENT, lineAlpha)
            horizonPaint.shader = LinearGradient(
                cx - halfSpan, horizonY, cx + halfSpan, horizonY,
                intArrayOf(
                    withAlpha(COLOR_ACCENT, 0f),
                    withAlpha(COLOR_ACCENT, lineAlpha),
                    withAlpha(COLOR_ACCENT, 0f)
                ),
                floatArrayOf(0f, 0.5f, 1f),
                Shader.TileMode.CLAMP
            )
            canvas.drawLine(cx - halfSpan, horizonY, cx + halfSpan, horizonY, horizonPaint)
            horizonPaint.shader = null
        }

        // Content lift during final dissolve
        val contentLift = if (p >= 0.72f) ((p - 0.72f) / 0.28f) * (-14f * density) else 0f
        canvas.save()
        canvas.translate(0f, contentLift)

        // 2. Sculpted Console Instrument Emblem (matches tray icon motif)
        val emblemW = 72f * density
        val emblemH = 48f * density
        val emblemTop = cy - 92f * density
        emblemRect.set(cx - emblemW * 0.5f, emblemTop, cx + emblemW * 0.5f, emblemTop + emblemH)

        val frameFade = easeOutCubic(((p - 0.04f) / 0.16f).coerceIn(0f, 1f)) * bgAlpha
        emblemFramePaint.color = withAlpha(COLOR_SLATE_RIM, frameFade)
        canvas.drawRoundRect(emblemRect, 11f * density, 11f * density, emblemFramePaint)

        // Telemetry waveform path inside emblem drawn via PathMeasure
        val left = emblemRect.left + 9f * density
        val midY = emblemRect.centerY()
        emblemWavePath.reset()
        emblemWavePath.moveTo(left, midY + 9f * density)
        emblemWavePath.lineTo(left + 10f * density, midY + 0f * density)
        emblemWavePath.lineTo(left + 19f * density, midY + 5f * density)
        emblemWavePath.lineTo(left + 29f * density, midY - 10f * density)
        emblemWavePath.lineTo(left + 36f * density, midY - 2f * density)

        pathMeasure.setPath(emblemWavePath, false)
        val waveFrac = easeOutCubic(((p - 0.06f) / 0.18f).coerceIn(0f, 1f))
        emblemWaveDraw.reset()
        pathMeasure.getSegment(0f, pathMeasure.length * waveFrac, emblemWaveDraw, true)
        emblemStrokePaint.color = withAlpha(COLOR_ACCENT, frameFade)
        canvas.drawPath(emblemWaveDraw, emblemStrokePaint)

        // 3 mini console pads on right side of emblem
        val padSize = 7f * density
        val padGap = 4f * density
        val padX = emblemRect.right - 16f * density
        val padsTop = emblemRect.top + 9.5f * density
        for (i in 0 until 3) {
            val padColor = if (i == 2) COLOR_ACCENT else COLOR_INK_PRIMARY
            val padReveal = easeOutCubic(((p - (0.09f + i * 0.03f)) / 0.10f).coerceIn(0f, 1f)) * bgAlpha
            emblemPadPaint.color = withAlpha(padColor, padReveal)
            val py = padsTop + i * (padSize + padGap)
            padRect.set(padX, py, padX + padSize, py + padSize)
            canvas.drawRoundRect(padRect, 2f * density, 2f * density, emblemPadPaint)
        }

        // Brand title below emblem
        val titleAlpha = easeOutCubic(((p - 0.08f) / 0.16f).coerceIn(0f, 1f)) * bgAlpha
        titlePaint.color = withAlpha(COLOR_INK_PRIMARY, titleAlpha)
        canvas.drawText("DESK COMPANION", cx, emblemRect.bottom + 26f * density, titlePaint)

        // 3. Four Live Hardware Handshake Capsules
        val pillCount = pills.size
        val pillGap = 10f * density
        val sidePad = 26f * density
        val pillW = ((w - sidePad * 2f - pillGap * (pillCount - 1)) / pillCount).coerceAtMost(184f * density)
        val totalRowW = pillW * pillCount + pillGap * (pillCount - 1)
        val startX = cx - totalRowW * 0.5f
        val pillH = 48f * density
        val pillTop = horizonY + 26f * density

        for (i in 0 until pillCount) {
            val pill = pills[i]
            val enterStart = 0.20f + i * 0.07f
            val enter = easeOutCubic(((p - enterStart) / 0.12f).coerceIn(0f, 1f))
            if (enter <= 0.01f) continue
            val pillAlpha = enter * bgAlpha
            val slideY = (1f - enter) * 10f * density

            val px = startX + i * (pillW + pillGap)
            val py = pillTop + slideY
            pillRect.set(px, py, px + pillW, py + pillH)

            pillBgPaint.color = withAlpha(COLOR_SURFACE, pillAlpha)
            canvas.drawRoundRect(pillRect, 16f * density, 16f * density, pillBgPaint)

            // Status dot (dim slate -> Emerald #34D399, or Sky #38BDF8 for Wi-Fi)
            val dotColor = when {
                !pill.lit -> COLOR_INK_DIM
                pill.useWifiSky -> COLOR_WIFI
                else -> COLOR_LIVE
            }
            val dotX = px + 15f * density
            val dotY = py + 17f * density
            dotPaint.color = withAlpha(dotColor, pillAlpha)
            canvas.drawCircle(dotX, dotY, 4f * density, dotPaint)

            pillTitlePaint.color = withAlpha(COLOR_INK_SECONDARY, pillAlpha)
            canvas.drawText(pill.title, dotX + 10f * density, dotY + 3.5f * density, pillTitlePaint)

            pillValuePaint.color = withAlpha(
                if (pill.lit) COLOR_INK_PRIMARY else COLOR_INK_DIM,
                pillAlpha
            )
            val maxTextW = pillW - 24f * density
            val displayVal = ellipsizeToWidth(pill.value, pillValuePaint, maxTextW)
            canvas.drawText(displayVal, px + 12f * density, py + 36f * density, pillValuePaint)
        }

        // Subtle footer hint for skip affordance
        val hintAlpha = easeOutCubic(((p - 0.25f) / 0.20f).coerceIn(0f, 1f)) * 0.75f * bgAlpha
        subStatusPaint.color = withAlpha(COLOR_INK_SECONDARY, hintAlpha)
        canvas.drawText("TAP TO SKIP", cx, h - 22f * density, subStatusPaint)

        canvas.restore()
    }

    private fun drawShutdown(canvas: Canvas, w: Float, h: Float) {
        val p = progress.coerceIn(0f, 1f)
        val cx = w * 0.5f
        val cy = h * 0.5f

        // Smooth fade to pure #000000 matching the powered-off bezel
        val fadeToBlack = easeOutCubic((p / 0.55f).coerceIn(0f, 1f))
        bgPaint.color = blendColor(COLOR_GROUND, COLOR_BLACK, fadeToBlack)
        canvas.drawRect(0f, 0f, w, h, bgPaint)

        // Shrinking Glacier-to-Slate horizon collapse
        val collapse = (1f - easeOutCubic(((p - 0.10f) / 0.78f).coerceIn(0f, 1f))).coerceAtLeast(0f)
        val halfSpan = (w * 0.44f) * collapse
        val lineAlpha = (1f - ((p - 0.75f) / 0.25f).coerceIn(0f, 1f))
        if (halfSpan > 1f && lineAlpha > 0.01f) {
            val lineColor = blendColor(COLOR_ACCENT, COLOR_SLATE_RIM, p)
            horizonGlowPaint.strokeWidth = 5f * density
            horizonGlowPaint.color = withAlpha(lineColor, lineAlpha * 0.25f)
            canvas.drawLine(cx - halfSpan, cy, cx + halfSpan, cy, horizonGlowPaint)

            horizonPaint.strokeWidth = (2.2f * density) * (0.5f + 0.5f * collapse)
            horizonPaint.color = withAlpha(lineColor, lineAlpha)
            canvas.drawLine(cx - halfSpan, cy, cx + halfSpan, cy, horizonPaint)
        }

        val labelAlpha = (1f - ((p - 0.45f) / 0.40f).coerceIn(0f, 1f))
        if (labelAlpha > 0.01f) {
            subStatusPaint.color = withAlpha(COLOR_INK_SECONDARY, labelAlpha)
            canvas.drawText("PC POWERING DOWN", cx, cy - 18f * density, subStatusPaint)
        }
    }

    private fun ellipsizeToWidth(text: String, paint: Paint, maxWidth: Float): String {
        if (paint.measureText(text) <= maxWidth) return text
        var end = text.length
        while (end > 1 && paint.measureText(text.substring(0, end) + "...") > maxWidth) {
            end--
        }
        return text.substring(0, end) + "..."
    }

    private fun easeOutCubic(t: Float): Float {
        val inv = 1f - t.coerceIn(0f, 1f)
        return 1f - inv * inv * inv
    }

    private fun withAlpha(color: Int, factor: Float): Int {
        val a = (Color.alpha(color) * factor.coerceIn(0f, 1f)).toInt().coerceIn(0, 255)
        return Color.argb(a, Color.red(color), Color.green(color), Color.blue(color))
    }

    private fun blendColor(c1: Int, c2: Int, ratio: Float): Int {
        val r = ratio.coerceIn(0f, 1f)
        val inv = 1f - r
        return Color.argb(
            255,
            (Color.red(c1) * inv + Color.red(c2) * r).toInt(),
            (Color.green(c1) * inv + Color.green(c2) * r).toInt(),
            (Color.blue(c1) * inv + Color.blue(c2) * r).toInt()
        )
    }

    companion object {
        private const val COLOR_BLACK = 0xFF000000.toInt()
        private const val COLOR_GROUND = 0xFF111110.toInt()
        private const val COLOR_SURFACE = 0xFF181715.toInt()
        private const val COLOR_SLATE_RIM = 0xFF4A463F.toInt()
        private const val COLOR_INK_PRIMARY = 0xFFEDE8DF.toInt()
        private const val COLOR_INK_SECONDARY = 0xFF9E988D.toInt()
        private const val COLOR_INK_DIM = 0xFF6B665E.toInt()
        private const val COLOR_ACCENT = 0xFF8FB9A8.toInt()
        private const val COLOR_LIVE = 0xFF7CC4A6.toInt()
        private const val COLOR_WIFI = 0xFF84B3CC.toInt()
    }
}
