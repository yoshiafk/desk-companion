package com.deskcompanion.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Shader
import android.util.AttributeSet
import android.view.View

/**
 * Lightweight 60-sample smooth cubic/quadratic waveform sparkline (15s at 4 Hz).
 * Zero allocations inside onDraw; rounded stroke caps for soft organic feel.
 */
class SparklineView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0
) : View(context, attrs, defStyleAttr) {

    private val density = resources.displayMetrics.density
    private val capacity = 60
    private val samples = FloatArray(capacity)
    private var count = 0
    private var strokeColor = 0xFF8FB9A8.toInt()

    private val linePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1.6f * density
        strokeJoin = Paint.Join.ROUND
        strokeCap = Paint.Cap.ROUND
        color = strokeColor
    }

    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }

    private val linePath = Path()
    private val fillPath = Path()

    fun setAccentColor(color: Int) {
        if (strokeColor == color) return
        strokeColor = color
        linePaint.color = color
        updateShader(height)
        invalidate()
    }

    fun pushSample(percent: Float) {
        val v = percent.coerceIn(0f, 100f)
        if (count < capacity) {
            samples[count++] = v
        } else {
            System.arraycopy(samples, 1, samples, 0, capacity - 1)
            samples[capacity - 1] = v
        }
        invalidate()
    }

    private fun updateShader(h: Int) {
        if (h <= 0) return
        val topAlpha = (strokeColor and 0x00FFFFFF) or 0x24000000
        val botAlpha = (strokeColor and 0x00FFFFFF) or 0x00000000
        fillPaint.shader = LinearGradient(0f, 0f, 0f, h.toFloat(), topAlpha, botAlpha, Shader.TileMode.CLAMP)
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        updateShader(h)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 4f || h <= 4f || count < 2) return

        val pad = 2.5f * density
        val usableH = (h - pad * 2f).coerceAtLeast(1f)
        val stepX = w / (capacity - 1).toFloat()
        val startIdx = capacity - count

        linePath.reset()
        fillPath.reset()

        var prevX = startIdx * stepX
        var prevY = h - pad - (samples[0] / 100f) * usableH
        linePath.moveTo(prevX, prevY)
        fillPath.moveTo(prevX, h)
        fillPath.lineTo(prevX, prevY)

        for (i in 1 until count) {
            val x = (startIdx + i) * stepX
            val y = h - pad - (samples[i] / 100f) * usableH
            val midX = (prevX + x) * 0.5f
            val midY = (prevY + y) * 0.5f
            linePath.quadTo(prevX, prevY, midX, midY)
            fillPath.quadTo(prevX, prevY, midX, midY)
            prevX = x
            prevY = y
        }
        linePath.lineTo(prevX, prevY)
        fillPath.lineTo(prevX, prevY)
        fillPath.lineTo(prevX, h)
        fillPath.close()

        canvas.drawPath(fillPath, fillPaint)
        canvas.drawPath(linePath, linePaint)
    }
}
