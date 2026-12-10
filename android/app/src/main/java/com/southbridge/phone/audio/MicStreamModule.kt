package com.southbridge.phone.audio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.NoiseSuppressor
import android.util.Log
import com.southbridge.phone.config.AppConfig
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.sqrt

/** Captures phone audio as ordered, unprocessed PCM frames for the desktop sink. */
class MicStreamModule(
    initialGain: Float = AppConfig.DEFAULT_MIC_GAIN,
    initialNoiseSuppression: Boolean = true,
    initialNoiseGateDb: Float = AppConfig.DEFAULT_NOISE_GATE_DB,
) {
    private companion object {
        const val TAG = "MicStream"
        const val RATE_HZ = 48_000
        const val FRAME_MS = 10 // 10 ms = 480 samples = 960 bytes, safely fits in single UDP MTU (1400 B)
        const val FRAME_SAMPLES = RATE_HZ * FRAME_MS / 1_000
        const val FRAME_BYTES = FRAME_SAMPLES * 2 // mono, signed 16-bit little endian
        const val LEVEL_LOG_INTERVAL_NS = 5_000_000_000L

        /** How long the gate stays open after the last frame above threshold. */
        const val GATE_HOLD_NS = 300_000_000L
    }

    /** Live capture gain — 1.0 is the raw phone input, higher values amplify. */
    @Volatile
    var gain: Float = initialGain.coerceIn(AppConfig.MIN_MIC_GAIN, AppConfig.MAX_MIC_GAIN)

    private var suppressor: NoiseSuppressor? = null

    @Volatile
    private var suppressionEnabled: Boolean = initialNoiseSuppression

    /** Platform NoiseSuppressor; toggled live without restarting capture. */
    var noiseSuppression: Boolean
        get() = suppressionEnabled
        set(value) {
            suppressionEnabled = value
            runCatching { suppressor?.enabled = value }
                .onFailure { Log.w(TAG, "noise suppressor toggle failed: ${it.message}") }
        }

    /** Gate threshold in dBFS; at or below [AppConfig.NOISE_GATE_OFF_DB] it never closes. */
    @Volatile
    var noiseGateDb: Float = initialNoiseGateDb.coerceIn(
        AppConfig.MIN_NOISE_GATE_DB,
        AppConfig.MAX_NOISE_GATE_DB,
    )

    @Volatile
    private var record: AudioRecord? = null

    @Volatile
    private var thread: Thread? = null

    @Volatile
    private var running = false

    var onFrame: ((Frame) -> Unit)? = null

    @Synchronized
    @SuppressLint("MissingPermission")
    fun start() {
        if (running) return

        val capture = createAndStartRecorder() ?: return
        val audio = capture.first
        val sourceName = capture.second
        record = audio
        running = true

        val route = runCatching {
            audio.routedDevice?.let { "${it.productName} (type=${it.type})" } ?: "default"
        }.getOrDefault("default")
        Log.i(
            TAG,
            "capture ready: source=$sourceName rate=${audio.sampleRate}Hz mono PCM16 " +
                "frame=${FRAME_MS}ms (${FRAME_BYTES}B) route=$route gain=${gain}x (stream)",
        )

        thread = Thread({ captureLoop(audio) }, "southbridge-mic-pcm").apply {
            isDaemon = true
            start()
        }
    }

    @SuppressLint("MissingPermission")
    private fun createAndStartRecorder(): Pair<AudioRecord, String>? {
        // VOICE_RECOGNITION provides clean, full-bandwidth voice capture without aggressive
        // VoIP telephony gating or artificial AEC muting. Fall back to MIC and DEFAULT.
        val sources = listOf(
            MediaRecorder.AudioSource.VOICE_RECOGNITION to "VOICE_RECOGNITION",
            MediaRecorder.AudioSource.MIC to "MIC",
            MediaRecorder.AudioSource.DEFAULT to "DEFAULT",
        )
        for ((source, label) in sources) {
            val minBuffer = AudioRecord.getMinBufferSize(
                RATE_HZ,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            )
            if (minBuffer <= 0) {
                Log.w(TAG, "Android does not support mono PCM16 at ${RATE_HZ}Hz")
                return null
            }

            val bufferBytes = maxOf(minBuffer, FRAME_BYTES * 8)
            val audio = runCatching {
                AudioRecord.Builder()
                    .setAudioSource(source)
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setSampleRate(RATE_HZ)
                            .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .build(),
                    )
                    .setBufferSizeInBytes(bufferBytes)
                    .build()
            }.getOrNull()

            if (audio == null || audio.state != AudioRecord.STATE_INITIALIZED) {
                audio?.release()
                Log.w(TAG, "$label recorder could not initialize; trying next source")
                continue
            }

            val started = runCatching {
                audio.startRecording()
                audio.recordingState == AudioRecord.RECORDSTATE_RECORDING
            }.getOrDefault(false)
            if (started) {
                attachNoiseSuppressor(audio, label)
                return audio to label
            }

            runCatching { audio.release() }
            Log.w(TAG, "$label recorder could not start; trying next source")
        }

        Log.e(TAG, "no supported phone microphone capture source")
        return null
    }

    /** Platform noise suppression runs in the audio HAL, ahead of anything we send. */
    private fun attachNoiseSuppressor(audio: AudioRecord, label: String) {
        if (!NoiseSuppressor.isAvailable()) {
            Log.i(TAG, "platform noise suppression unavailable; gate still applies")
            return
        }
        val effect = runCatching { NoiseSuppressor.create(audio.audioSessionId) }.getOrNull()
        if (effect == null) {
            Log.w(TAG, "noise suppressor could not be created")
            return
        }
        runCatching { effect.enabled = suppressionEnabled }
            .onFailure { Log.w(TAG, "noise suppressor enable failed: ${it.message}") }
        suppressor = effect
        Log.i(TAG, "noise suppressor attached to $label (enabled=$suppressionEnabled)")
    }

    private fun captureLoop(audio: AudioRecord) {
        val samples = ShortArray(FRAME_SAMPLES)
        val pcm = ByteArray(FRAME_BYTES)
        var frameSamples = 0
        var seq = 0
        var levelStartedNs = System.nanoTime()
        var levelSampleCount = 0L
        var levelSumSquares = 0.0
        var levelPeak = 0
        // Closed until something loud is heard: the hold is already expired.
        var gateOpenUntilNs = System.nanoTime()

        while (running) {
            val n = audio.read(
                samples,
                0,
                FRAME_SAMPLES - frameSamples,
                AudioRecord.READ_BLOCKING,
            )
            if (n < 0) {
                if (running) Log.e(TAG, "AudioRecord.read failed: $n")
                break
            }
            if (n == 0) continue

            val currentGain = gain
            var sumSquares = 0.0
            for (i in 0 until n) {
                val raw = samples[i].toFloat() * currentGain
                val gained = raw.coerceIn(Short.MIN_VALUE.toFloat(), Short.MAX_VALUE.toFloat())
                samples[i] = gained.toInt().toShort()
                val value = samples[i].toInt()
                sumSquares += value.toDouble() * value
            }

            val threshold = noiseGateDb
            val gateEnabled = threshold > AppConfig.NOISE_GATE_OFF_DB
            if (gateEnabled && n > 0) {
                val rms = sqrt(sumSquares / n)
                val dbfs = if (rms > 0.0) 20.0 * log10(rms / Short.MAX_VALUE) else -96.0
                if (dbfs >= threshold) gateOpenUntilNs = System.nanoTime() + GATE_HOLD_NS
            }
            val open = !gateEnabled || System.nanoTime() < gateOpenUntilNs

            for (i in 0 until n) {
                val sample = if (open) samples[i].toInt() else 0
                val offset = (frameSamples + i) * 2
                pcm[offset] = sample.toByte()
                pcm[offset + 1] = (sample shr 8).toByte()

                val magnitude = abs(sample)
                if (magnitude > levelPeak) levelPeak = magnitude
                levelSumSquares += sample.toDouble() * sample
                levelSampleCount++
            }
            frameSamples += n

            if (frameSamples == FRAME_SAMPLES) {
                val frame = Frame(
                    msgType = MsgType.AUDIO_PCM,
                    channel = Channel.AUDIO,
                    seq = seq++,
                    tsNs = System.nanoTime(),
                    payload = pcm.copyOf(),
                )
                runCatching { onFrame?.invoke(frame) }
                    .onFailure { Log.w(TAG, "audio frame enqueue failed: ${it.message}") }
                frameSamples = 0
            }


            val now = System.nanoTime()
            if (now - levelStartedNs >= LEVEL_LOG_INTERVAL_NS && levelSampleCount > 0) {
                val rms = kotlin.math.sqrt(levelSumSquares / levelSampleCount)
                val rmsDbfs = if (rms > 0.0) 20.0 * log10(rms / Short.MAX_VALUE) else -96.0
                val peakDbfs = if (levelPeak > 0) 20.0 * log10(levelPeak.toDouble() / Short.MAX_VALUE) else -96.0
                Log.d(TAG, "mic level: rms=${"%.1f".format(rmsDbfs)}dBFS peak=${"%.1f".format(peakDbfs)}dBFS")
                levelStartedNs = now
                levelSampleCount = 0
                levelSumSquares = 0.0
                levelPeak = 0
            }
        }
    }

    @Synchronized
    fun stop() {
        running = false
        val audio = record
        runCatching { audio?.stop() }

        val worker = thread
        if (worker != null && worker !== Thread.currentThread()) {
            worker.join(1_500)
            if (worker.isAlive) {
                Log.w(TAG, "microphone read thread did not stop promptly")
            }
        }
        thread = null
        runCatching { audio?.release() }
        record = null
        runCatching { suppressor?.release() }
        suppressor = null
        onFrame = null
    }
}
