package com.deskcompanion.app

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import java.util.concurrent.Executors
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin

/**
 * Pure Kotlin 48 kHz 16-bit stereo PCM procedural synthesizer for boot/shutdown
 * chimes and hardware handshake ticks. Routes through USAGE_MEDIA so audio plays
 * reliably on the phone speaker (STREAM_MUSIC) with zero external audio assets.
 */
class ConsoleSoundEngine {

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "ConsoleSoundEngine").apply { isDaemon = true }
    }
    private val lock = Any()
    private val activeTracks = mutableListOf<AudioTrack>()

    @Volatile
    private var bootPcm: ShortArray? = null
    @Volatile
    private var shutdownPcm: ShortArray? = null
    private val tickPcms = arrayOfNulls<ShortArray>(4)
    @Volatile
    private var released = false

    init {
        executor.execute {
            try {
                bootPcm = synthBootChime()
                shutdownPcm = synthShutdownChime()
                for (i in 0 until 4) {
                    tickPcms[i] = synthTick(1450.0 + i * 140.0)
                }
            } catch (e: Exception) {
                Log.w(TAG, "Pre-synth failed", e)
            }
        }
    }

    fun playBootChime(volume: Float) {
        if (released) return
        val vol = volume.coerceIn(0f, 1f)
        if (vol <= 0.01f) return
        executor.execute {
            if (released) return@execute
            val pcm = bootPcm ?: synthBootChime().also { bootPcm = it }
            playStaticStereo(pcm, vol)
        }
    }

    fun playHandshakeTick(step: Int, volume: Float) {
        if (released) return
        val vol = (volume * 0.42f).coerceIn(0f, 1f)
        if (vol <= 0.01f) return
        val idx = step.coerceIn(0, 3)
        executor.execute {
            if (released) return@execute
            val pcm = tickPcms[idx] ?: synthTick(1450.0 + idx * 140.0).also { tickPcms[idx] = it }
            playStaticStereo(pcm, vol)
        }
    }

    fun playShutdownChime(volume: Float) {
        if (released) return
        val vol = volume.coerceIn(0f, 1f)
        if (vol <= 0.01f) return
        executor.execute {
            if (released) return@execute
            val pcm = shutdownPcm ?: synthShutdownChime().also { shutdownPcm = it }
            playStaticStereo(pcm, vol)
        }
    }

    fun stopAll() {
        val snapshot: List<AudioTrack>
        synchronized(lock) {
            snapshot = activeTracks.toList()
            activeTracks.clear()
        }
        snapshot.forEach { track ->
            try {
                if (track.playState == AudioTrack.PLAYSTATE_PLAYING) {
                    track.stop()
                }
            } catch (_: Exception) {
            }
            try {
                track.release()
            } catch (_: Exception) {
            }
        }
    }

    fun release() {
        released = true
        stopAll()
        executor.shutdownNow()
    }

    private fun playStaticStereo(pcm: ShortArray, volume: Float) {
        if (released || pcm.isEmpty()) return
        val byteLen = pcm.size * 2
        val track = try {
            val attrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build()
            val fmt = AudioFormat.Builder()
                .setSampleRate(SAMPLE_RATE)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                .build()
            AudioTrack.Builder()
                .setAudioAttributes(attrs)
                .setAudioFormat(fmt)
                .setBufferSizeInBytes(byteLen)
                .setTransferMode(AudioTrack.MODE_STATIC)
                .build()
        } catch (e: Exception) {
            Log.w(TAG, "AudioTrack build failed", e)
            return
        }

        if (track.state != AudioTrack.STATE_INITIALIZED) {
            track.release()
            return
        }

        try {
            track.write(pcm, 0, pcm.size)
            track.setVolume(volume)
            synchronized(lock) {
                if (released) {
                    track.release()
                    return
                }
                activeTracks.add(track)
            }
            val durationMs = ((pcm.size / 2) * 1000L) / SAMPLE_RATE
            track.play()
            Thread.sleep((durationMs + 120L).coerceAtLeast(80L))
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        } catch (e: Exception) {
            Log.w(TAG, "AudioTrack play failed", e)
        } finally {
            synchronized(lock) { activeTracks.remove(track) }
            try {
                track.stop()
            } catch (_: Exception) {
            }
            try {
                track.release()
            } catch (_: Exception) {
            }
        }
    }

    private fun synthBootChime(): ShortArray {
        val durSec = 1.85
        val frames = (SAMPLE_RATE * durSec).toInt()
        val out = ShortArray(frames * 2)

        // Warm glass fifth chord arpeggio: A4 -> E5 -> F#5 -> A5
        val notes = doubleArrayOf(440.0, 659.25, 739.99, 880.0)
        val noteStarts = doubleArrayOf(0.28, 0.42, 0.56, 0.72)
        val detuneRatio = 2.0.pow(3.0 / 1200.0) // +/- 3 cents subtle stereo width

        var phaseSub = 0.0
        var phaseL = DoubleArray(notes.size)
        var phaseR = DoubleArray(notes.size)

        for (i in 0 until frames) {
            val t = i.toDouble() / SAMPLE_RATE
            var l = 0.0
            var r = 0.0

            // Warm low-end swell tuned for phone micro-speakers (110 Hz fundamental + soft 2nd/3rd harmonics)
            if (t < 1.55) {
                val u = t / 1.55
                val env = raisedCosineEnv(u, 0.22, 0.45) * 0.28
                val freq = 110.0 + (22.0 * (1.0 - exp(-t * 4.0)))
                phaseSub += 2.0 * PI * freq / SAMPLE_RATE
                val sub = sin(phaseSub) + 0.32 * sin(phaseSub * 2.0) + 0.10 * sin(phaseSub * 3.0)
                val valSub = sub * env
                l += valSub
                r += valSub
            }

            // Soft shimmering fifth chord arpeggio
            for (n in notes.indices) {
                val nt = t - noteStarts[n]
                if (nt >= 0.0 && nt < 1.15) {
                    val attack = min(1.0, nt / 0.018)
                    val decay = exp(-nt * 3.4)
                    val env = attack * decay * 0.17
                    val fBase = notes[n]
                    phaseL[n] += 2.0 * PI * (fBase / detuneRatio) / SAMPLE_RATE
                    phaseR[n] += 2.0 * PI * (fBase * detuneRatio) / SAMPLE_RATE
                    val sigL = sin(phaseL[n]) + 0.22 * sin(phaseL[n] * 2.0) * exp(-nt * 6.0)
                    val sigR = sin(phaseR[n]) + 0.22 * sin(phaseR[n] * 2.0) * exp(-nt * 6.0)
                    val panL = if (n % 2 == 0) 0.92 else 0.72
                    val panR = if (n % 2 == 0) 0.72 else 0.92
                    l += sigL * env * panL
                    r += sigR * env * panR
                }
            }

            // Master smooth fade-out at tail to prevent click
            val tailFade = if (t > durSec - 0.12) ((durSec - t) / 0.12).coerceIn(0.0, 1.0) else 1.0
            out[i * 2] = floatToPcm16(l * tailFade)
            out[i * 2 + 1] = floatToPcm16(r * tailFade)
        }
        return out
    }

    private fun synthShutdownChime(): ShortArray {
        val durSec = 0.92
        val frames = (SAMPLE_RATE * durSec).toInt()
        val out = ShortArray(frames * 2)

        // Descending warm resolve: F#5 -> E5 -> A4 -> D3
        val notes = doubleArrayOf(739.99, 659.25, 440.0, 146.83)
        val noteStarts = doubleArrayOf(0.02, 0.13, 0.25, 0.36)
        val phases = DoubleArray(notes.size)

        for (i in 0 until frames) {
            val t = i.toDouble() / SAMPLE_RATE
            var mix = 0.0
            for (n in notes.indices) {
                val nt = t - noteStarts[n]
                if (nt >= 0.0) {
                    val isBass = n == 3
                    val attack = min(1.0, nt / (if (isBass) 0.03 else 0.012))
                    val decay = exp(-nt * (if (isBass) 4.2 else 6.0))
                    val amp = if (isBass) 0.30 else 0.16
                    phases[n] += 2.0 * PI * notes[n] / SAMPLE_RATE
                    val overtone = if (isBass) 0.30 * sin(phases[n] * 2.0) else 0.14 * sin(phases[n] * 2.0)
                    mix += (sin(phases[n]) + overtone) * attack * decay * amp
                }
            }
            val tailFade = if (t > durSec - 0.10) ((durSec - t) / 0.10).coerceIn(0.0, 1.0) else 1.0
            val s = floatToPcm16(mix * tailFade)
            out[i * 2] = s
            out[i * 2 + 1] = s
        }
        return out
    }

    private fun synthTick(freqHz: Double): ShortArray {
        val durSec = 0.024
        val frames = (SAMPLE_RATE * durSec).toInt()
        val out = ShortArray(frames * 2)
        var phase = 0.0
        for (i in 0 until frames) {
            val t = i.toDouble() / SAMPLE_RATE
            val attack = min(1.0, t / 0.0018)
            val decay = exp(-t * 170.0)
            phase += 2.0 * PI * freqHz / SAMPLE_RATE
            val sig = (sin(phase) + 0.25 * sin(phase * 2.2)) * attack * decay * 0.35
            val s = floatToPcm16(sig)
            out[i * 2] = s
            out[i * 2 + 1] = s
        }
        return out
    }

    private fun raisedCosineEnv(u: Double, attackEnd: Double, releaseStart: Double): Double {
        if (u <= 0.0 || u >= 1.0) return 0.0
        if (u < attackEnd) return 0.5 * (1.0 - cos(PI * u / attackEnd))
        if (u > releaseStart) {
            val r = (u - releaseStart) / (1.0 - releaseStart)
            return 0.5 * (1.0 + cos(PI * r))
        }
        return 1.0
    }

    private fun floatToPcm16(sample: Double): Short {
        val clamped = sample.coerceIn(-0.98, 0.98)
        return (clamped * 32767.0).toInt().toShort()
    }

    companion object {
        private const val TAG = "ConsoleSoundEngine"
        private const val SAMPLE_RATE = 48_000
    }
}
