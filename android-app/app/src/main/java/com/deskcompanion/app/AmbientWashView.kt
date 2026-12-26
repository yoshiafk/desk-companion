package com.deskcompanion.app

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.Shader
import android.provider.Settings
import android.util.AttributeSet
import android.view.View
import android.view.animation.DecelerateInterpolator

/**
 * Subtle clamped radial atmospheric wash tinted by active album/show artwork.
 * Sits behind the open editorial center stage; zero GPU churn when idle and
 * zero blur/glassmorphism overhead. Peak alpha is clamped to 14% so ivory
 * and stone typography always remains well above WCAG AA contrast.
 */
class AmbientWashView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0
) : View(context, attrs, defStyleAttr) {

    private var currentTint: Int = DEFAULT_TINT
    private var animator: ValueAnimator? = null
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private var lastW = 0
    private var lastH = 0

    fun setTintColor(targetColor: Int) {
        if (targetColor == currentTint) return
        val from = currentTint
        animator?.cancel()
        if (isReducedMotion()) {
            currentTint = targetColor
            rebuildShader(width, height)
            invalidate()
            return
        }
        animator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 650L
            interpolator = DecelerateInterpolator()
            addUpdateListener { anim ->
                val f = anim.animatedValue as Float
                currentTint = blendRgb(from, targetColor, f)
                rebuildShader(width, height)
                invalidate()
            }
            start()
        }
    }

    private fun isReducedMotion(): Boolean {
        return try {
            Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
        } catch (_: Exception) {
            false
        }
    }

    private fun rebuildShader(w: Int, h: Int) {
        if (w <= 0 || h <= 0) return
        lastW = w
        lastH = h
        val cx = w * 0.47f
        val cy = h * 0.40f
        val radius = maxOf(w, h) * 0.46f
        val peak = Color.argb(36, Color.red(currentTint), Color.green(currentTint), Color.blue(currentTint)) // ~14%
        val mid = Color.argb(14, Color.red(currentTint), Color.green(currentTint), Color.blue(currentTint))  // ~5.5%
        val clear = Color.argb(0, Color.red(currentTint), Color.green(currentTint), Color.blue(currentTint))
        paint.shader = RadialGradient(
            cx,
            cy,
            radius,
            intArrayOf(peak, mid, clear),
            floatArrayOf(0f, 0.48f, 1f),
            Shader.TileMode.CLAMP
        )
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        rebuildShader(w, h)
    }

    override fun onDraw(canvas: Canvas) {
        if (width != lastW || height != lastH) {
            rebuildShader(width, height)
        }
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
    }

    override fun onDetachedFromWindow() {
        animator?.cancel()
        animator = null
        super.onDetachedFromWindow()
    }

    private fun blendRgb(c1: Int, c2: Int, ratio: Float): Int {
        val inv = 1f - ratio
        return Color.rgb(
            (Color.red(c1) * inv + Color.red(c2) * ratio).toInt(),
            (Color.green(c1) * inv + Color.green(c2) * ratio).toInt(),
            (Color.blue(c1) * inv + Color.blue(c2) * ratio).toInt()
        )
    }

    companion object {
        private const val DEFAULT_TINT = 0xFF8FB9A8.toInt() // Celadon Sage
    }
}
