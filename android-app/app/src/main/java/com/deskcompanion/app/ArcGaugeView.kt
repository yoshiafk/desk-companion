package com.deskcompanion.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.util.AttributeSet
import android.view.View
import kotlin.math.min

/**
 * Lightweight zero-allocation Canvas arc gauge tuned for 60 fps on Cortex-A53 / PowerVR GE8320.
 */
class ArcGaugeView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0
) : View(context, attrs, defStyleAttr) {

    private val density = resources.displayMetrics.density
    private val sp = resources.displayMetrics.scaledDensity

    private val trackPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeWidth = 10f * density
        color = 0xFF1B2639.toInt()
    }

    private val arcPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeWidth = 10f * density
        color = 0xFF2DD4BF.toInt()
    }

    private val labelPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        color = 0xFF94A3B8.toInt()
        textSize = 10.5f * sp
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
    }

    private val valuePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        color = 0xFFF1F5F9.toInt()
        textSize = 23f * sp
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
    }

    private val subPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        color = 0xFF94A3B8.toInt()
        textSize = 10.5f * sp
        typeface = Typeface.DEFAULT
    }

    private val arcRect = RectF()
    private var titleText: String = "CPU"
    private var subText: String = "--"
    private var valueText: String = "0%"
    private var targetPercent: Float = 0f
    private var accentColor: Int = 0xFF2DD4BF.toInt()

    fun setData(title: String, percent: Float, valueLabel: String, subLabel: String, color: Int) {
        val clamped = percent.coerceIn(0f, 100f)
        if (titleText == title && targetPercent == clamped && valueText == valueLabel && subText == subLabel && accentColor == color) {
            return
        }
        titleText = title
        targetPercent = clamped
        valueText = valueLabel
        subText = subLabel
        accentColor = color
        arcPaint.color = color
        invalidate()
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        val stroke = 10f * density
        val size = min(w, h).toFloat() - stroke - 6f * density
        val left = (w - size) / 2f
        val top = (h - size) / 2f - 4f * density
        arcRect.set(left, top, left + size, top + size)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val startAngle = 150f
        val totalSweep = 240f
        val valueSweep = totalSweep * (targetPercent / 100f)

        canvas.drawArc(arcRect, startAngle, totalSweep, false, trackPaint)
        if (valueSweep > 0.5f) {
            canvas.drawArc(arcRect, startAngle, valueSweep, false, arcPaint)
        }

        val cx = arcRect.centerX()
        val cy = arcRect.centerY()
        canvas.drawText(titleText, cx, cy - 18f * density, labelPaint)
        canvas.drawText(valueText, cx, cy + 9f * density, valuePaint)
        canvas.drawText(subText, cx, arcRect.bottom - 2f * density, subPaint)
    }
}
