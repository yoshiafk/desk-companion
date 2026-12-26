package com.deskcompanion.app

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Handler
import android.os.Looper
import android.util.Log
import java.util.concurrent.Executors

data class BatteryCapStatus(
    val capacity: Int = -1,
    val status: String = "Unknown",
    val capPaused: Boolean = false
)

/**
 * Root MediaTek battery charge controller using the verified kernel nodes:
 *   /proc/mtk_battery_cmd/current_cmd  ("1 0" = usb_unlimited charge, "0 0" = default, "0 1" = pause)
 *   /sys/devices/platform/charger/{chg1_current,input_current} ("ffffffff" = clear stuck 0 clamp)
 *
 * Reads capacity/status via Android's non-root sticky ACTION_BATTERY_CHANGED broadcast
 * and invokes `su` ONLY once at startup and when toggling cap/boost state.
 */
class BatteryCapController(
    private val context: Context,
    private val onUpdate: (BatteryCapStatus) -> Unit
) {
    private val appContext = context.applicationContext
    private val executor = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())
    private var config = BatteryCapConfig()
    private var paused = false
    private var appliedPausedState: Boolean? = null
    private var appliedBoostState: Boolean? = null
    private var running = false

    private val pollTask = object : Runnable {
        override fun run() {
            if (!running) return
            executor.execute { checkAndApply() }
            mainHandler.postDelayed(this, 30_000L)
        }
    }

    fun updateConfig(cfg: BatteryCapConfig) {
        config = cfg
        if (running) {
            executor.execute { checkAndApply() }
        }
    }

    fun start() {
        if (running) return
        running = true
        mainHandler.post(pollTask)
    }

    fun stop() {
        running = false
        mainHandler.removeCallbacks(pollTask)
    }

    private fun readBatteryBroadcast(): Pair<Int, String> {
        return try {
            val intent = appContext.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
                ?: return Pair(-1, "Unknown")
            val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
            val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, 100)
            val cap = if (level >= 0 && scale > 0) (level * 100) / scale else -1
            val stCode = intent.getIntExtra(BatteryManager.EXTRA_STATUS, BatteryManager.BATTERY_STATUS_UNKNOWN)
            val st = when (stCode) {
                BatteryManager.BATTERY_STATUS_CHARGING -> "Charging"
                BatteryManager.BATTERY_STATUS_DISCHARGING -> "Discharging"
                BatteryManager.BATTERY_STATUS_NOT_CHARGING -> "Not charging"
                BatteryManager.BATTERY_STATUS_FULL -> "Full"
                else -> "Unknown"
            }
            Pair(cap, st)
        } catch (_: Exception) {
            Pair(-1, "Unknown")
        }
    }

    private fun applyKernelChargeState(pause: Boolean, boost: Boolean): Boolean {
        val cmd = if (pause) {
            "echo '0 1' > $CMD_NODE"
        } else {
            val mode = if (boost) "1 0" else "0 0"
            "echo ffffffff > $CHG1_NODE; echo ffffffff > $INPUT_NODE; echo '$mode' > $CMD_NODE"
        }
        return try {
            val p = Runtime.getRuntime().exec(arrayOf("su", "-c", cmd))
            p.waitFor() == 0
        } catch (e: Exception) {
            Log.w(TAG, "Failed to apply charge state ($cmd)", e)
            false
        }
    }

    private fun checkAndApply() {
        val (cap, st) = readBatteryBroadcast()
        var finalStatus = st

        val wantPaused = when {
            !config.enabled -> false
            cap >= 0 && cap >= config.stopPct -> true
            cap >= 0 && cap <= config.resumePct -> false
            else -> paused
        }
        val wantBoost = config.usbCurrentBoost

        if (appliedPausedState != wantPaused || appliedBoostState != wantBoost) {
            if (applyKernelChargeState(wantPaused, wantBoost)) {
                paused = wantPaused
                appliedPausedState = wantPaused
                appliedBoostState = wantBoost
                Log.i(TAG, "Battery charge state applied: paused=$wantPaused boost=$wantBoost cap=$cap%")
                finalStatus = readBatteryBroadcast().second
            }
        }

        val report = BatteryCapStatus(cap, finalStatus, paused)
        mainHandler.post { onUpdate(report) }
    }

    companion object {
        private const val TAG = "DeskCompanion"
        private const val CMD_NODE = "/proc/mtk_battery_cmd/current_cmd"
        private const val CHG1_NODE = "/sys/devices/platform/charger/chg1_current"
        private const val INPUT_NODE = "/sys/devices/platform/charger/input_current"
    }
}
