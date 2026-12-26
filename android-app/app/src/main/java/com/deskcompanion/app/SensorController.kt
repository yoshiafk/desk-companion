package com.deskcompanion.app

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.SystemClock
import kotlin.math.ln

class SensorController(
    context: Context,
    private val onBrightness: (Float) -> Unit,
    private val onWaveMute: () -> Unit
) : SensorEventListener {

    private val sm = context.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val lightSensor: Sensor? = sm.getDefaultSensor(Sensor.TYPE_LIGHT)
    private val proxSensor: Sensor? = sm.getDefaultSensor(Sensor.TYPE_PROXIMITY)

    private var config = SensorConfig()
    private var smoothedBrightness = 0.55f
    private var lastWaveMs = 0L
    private var registered = false

    fun updateConfig(cfg: SensorConfig) {
        config = cfg
        if (registered) {
            stop()
            start()
        }
    }

    fun start() {
        if (registered) return
        registered = true
        if (config.autoBrightness && lightSensor != null) {
            sm.registerListener(this, lightSensor, SensorManager.SENSOR_DELAY_NORMAL)
        }
        if (config.proximityWaveMute && proxSensor != null) {
            sm.registerListener(this, proxSensor, SensorManager.SENSOR_DELAY_UI)
        }
    }

    fun stop() {
        if (!registered) return
        registered = false
        sm.unregisterListener(this)
    }

    override fun onSensorChanged(event: SensorEvent) {
        when (event.sensor.type) {
            Sensor.TYPE_LIGHT -> {
                if (!config.autoBrightness) return
                val lux = event.values[0].coerceAtLeast(1f)
                // Logarithmic mapping from ~1 lux (dark room) to ~400 lux (bright desk)
                val norm = (ln(lux.toDouble()) / ln(400.0)).toFloat().coerceIn(0f, 1f)
                val target = config.minBrightness + norm * (config.maxBrightness - config.minBrightness)
                smoothedBrightness += (target - smoothedBrightness) * 0.25f
                onBrightness(smoothedBrightness.coerceIn(0.05f, 1.0f))
            }
            Sensor.TYPE_PROXIMITY -> {
                if (!config.proximityWaveMute) return
                val dist = event.values[0]
                val maxRange = event.sensor.maximumRange
                val isNear = dist < maxRange * 0.5f
                val now = SystemClock.elapsedRealtime()
                if (isNear && now - lastWaveMs > 1200L) {
                    lastWaveMs = now
                    onWaveMute()
                }
            }
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
}
