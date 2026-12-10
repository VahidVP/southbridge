package com.southbridge.phone.camera

import android.annotation.SuppressLint
import android.content.Context
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.util.Log
import android.util.Size
import android.view.Surface
import androidx.camera.core.CameraSelector
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * CameraX Preview → MediaCodec (surface input) H.264 Baseline encoder.
 * Emits Annex-B access units through [onAnnexBChunk] / [onFrame];
 * [packChunk] splits them into MTU-safe VIDEO_FRAME fragments for UDP.
 */
class CameraStreamModule(private val context: Context) {
    private companion object {
        const val TAG = "CameraStream"
        const val MIME = "video/avc"
        const val WIDTH = 1280
        const val HEIGHT = 720
        const val BITRATE = 2_000_000
        const val FRAME_RATE = 30
        const val IFRAME_INTERVAL = 1
        const val MAX_CHUNK = 1200
    }

    private var cameraProvider: ProcessCameraProvider? = null
    private var encoder: MediaCodec? = null
    private var encoderSurface: Surface? = null
    private var drainJob: Job? = null
    @Volatile
    private var codecConfigAnnexB: ByteArray? = null
    private val drainScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val running = AtomicBoolean(false)
    var lensFacing: Int = CameraSelector.LENS_FACING_FRONT
    var emitUnfragmented: Boolean = false
    var onAnnexBChunk: ((ByteArray) -> Unit)? = null
    var onFrame: ((Frame) -> Unit)? = null
    var onStats: ((encodedBytes: Long, frames: Long) -> Unit)? = null
    private var encodedBytes = 0L
    private var encodedFrames = 0L
    private var fragId = (System.nanoTime() and 0x7FFFFFFF).toInt()

    val isRunning: Boolean get() = running.get()

    @SuppressLint("UnsafeOptInUsageError")
    fun start(owner: LifecycleOwner) {
        if (!running.compareAndSet(false, true)) return
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (!running.get()) return@addListener
            runCatching {
                val provider = future.get()
                cameraProvider = provider
                startEncoder()

                val preview = Preview.Builder()
                    .setTargetResolution(Size(WIDTH, HEIGHT))
                    .build()
                preview.setSurfaceProvider { request ->
                    val surface = encoderSurface
                    if (surface != null && running.get()) {
                        request.provideSurface(surface, ContextCompat.getMainExecutor(context)) { }
                    } else {
                        request.willNotProvideSurface()
                    }
                }

                provider.unbindAll()
                provider.bindToLifecycle(
                    owner,
                    if (lensFacing == CameraSelector.LENS_FACING_BACK) {
                        CameraSelector.DEFAULT_BACK_CAMERA
                    } else {
                        CameraSelector.DEFAULT_FRONT_CAMERA
                    },
                    preview,
                )
                Log.i(TAG, "camera bound ${WIDTH}x$HEIGHT @${FRAME_RATE}fps ${BITRATE}bps")
            }.onFailure { Log.w(TAG, "camera bind failed: ${it.message}") }
        }, ContextCompat.getMainExecutor(context))
    }

    private fun startEncoder() {
        val format = MediaFormat.createVideoFormat(MIME, WIDTH, HEIGHT).apply {
            setInteger(
                MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface,
            )
            setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
            setInteger(MediaFormat.KEY_FRAME_RATE, FRAME_RATE)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, IFRAME_INTERVAL)
            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                setInteger(MediaFormat.KEY_LATENCY, 0)
            }
            setInteger(MediaFormat.KEY_PRIORITY, 0)
            setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR)
            setInteger(MediaFormat.KEY_PROFILE, MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline)
        }
        val codec = MediaCodec.createEncoderByType(MIME)
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        encoderSurface = codec.createInputSurface()
        codec.start()
        encoder = codec
        drainJob = drainScope.launch { drainLoop(codec) }
    }

    private suspend fun drainLoop(codec: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (running.get()) {
            val idx = runCatching { codec.dequeueOutputBuffer(info, 1_000) }.getOrDefault(-1)
            when {
                idx == MediaCodec.INFO_TRY_AGAIN_LATER -> delay(1)
                idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    val format = codec.outputFormat
                    Log.i(TAG, "output format: $format")
                    val codecParts = listOf("csd-0", "csd-1")
                        .mapNotNull { key -> codecSpecificData(format, key) }
                    if (codecParts.isNotEmpty()) {
                        Log.i(TAG, "codec config len/NAL=${codecParts.map { it.size to nalTypes(it) }}")
                        val codecConfig = codecParts.reduce { combined, part -> combined + part }
                        codecConfigAnnexB = codecConfig
                        emitAnnexB(codecConfig)
                    }
                }
                idx >= 0 -> {
                    val buffer: ByteBuffer? = runCatching { codec.getOutputBuffer(idx) }.getOrNull()
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    val isKeyframe = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                    if (buffer != null && info.size > 0) {
                        buffer.position(info.offset)
                        buffer.limit(info.offset + info.size)
                        val bytes = ByteArray(info.size)
                        buffer.get(bytes)
                        val accessUnit = toAnnexB(bytes)
                        if (isConfig) {
                            rememberCodecConfig(accessUnit)
                            emitAnnexB(accessUnit)
                        } else {
                            encodedBytes += accessUnit.size
                            encodedFrames++
                            if (isKeyframe) {
                                val cfg = codecConfigAnnexB
                                val types = nalTypes(accessUnit).toSet()
                                if (cfg != null && !types.contains(7) && !types.contains(8)) {
                                    emitAnnexB(cfg + accessUnit)
                                } else {
                                    emitAnnexB(accessUnit)
                                }
                            } else {
                                emitAnnexB(accessUnit)
                            }
                            onStats?.invoke(encodedBytes, encodedFrames)
                            if (encodedFrames % (FRAME_RATE * 5L) == 0L) {
                                Log.i(TAG, "encoder health: frames=$encodedFrames bytes=$encodedBytes")
                            }
                        }
                    }
                    runCatching { codec.releaseOutputBuffer(idx, false) }
                }
            }
        }
    }

    private fun emitAnnexB(data: ByteArray) {
        onAnnexBChunk?.invoke(data)
        val frameCb = onFrame ?: return
        if (emitUnfragmented) {
            frameCb(
                Frame(
                    msgType = MsgType.VIDEO_FRAME,
                    channel = Channel.VIDEO,
                    payload = data,
                )
            )
            return
        }
        var offset = 0
        var index = 0
        val total = ((data.size + MAX_CHUNK - 1) / MAX_CHUNK).coerceAtMost(255)
        while (offset < data.size) {
            val end = minOf(offset + MAX_CHUNK, data.size)
            frameCb(packChunk(data.copyOfRange(offset, end), fragId, index, total))
            offset = end
            index++
        }
        fragId = (fragId + 1) and 0x7FFFFFFF
    }

    /** Re-send the cached parameter sets after the UDP socket opens or reconnects. */
    fun sendCodecConfig() {
        codecConfigAnnexB?.let(::emitAnnexB)
    }

    private fun rememberCodecConfig(data: ByteArray) {
        val newTypes = nalTypes(data).toSet()
        if (newTypes.none { it == 7 || it == 8 }) return
        val old = codecConfigAnnexB
        if (old == null) {
            codecConfigAnnexB = data
            return
        }
        val oldTypes = nalTypes(old).toSet()
        if ((newTypes - oldTypes).any { it == 7 || it == 8 }) {
            codecConfigAnnexB = old + data
        }
    }

    private fun codecSpecificData(format: MediaFormat, key: String): ByteArray? {
        val source = runCatching { format.getByteBuffer(key)?.duplicate() }.getOrNull() ?: return null
        val bytes = ByteArray(source.remaining())
        source.get(bytes)
        return toAnnexB(bytes)
    }

    private fun toAnnexB(bytes: ByteArray): ByteArray {
        val startCode = byteArrayOf(0, 0, 0, 1)
        if (startsWithAnnexBCode(bytes)) return bytes

        // Some hardware encoders return length-prefixed NAL units instead of Annex-B.
        // Convert a complete sequence of 4-byte big-endian lengths; fall back to one NAL.
        val units = mutableListOf<ByteArray>()
        var offset = 0
        while (offset + 4 <= bytes.size) {
            val length = ((bytes[offset].toInt() and 0xFF) shl 24) or
                ((bytes[offset + 1].toInt() and 0xFF) shl 16) or
                ((bytes[offset + 2].toInt() and 0xFF) shl 8) or
                (bytes[offset + 3].toInt() and 0xFF)
            if (length <= 0 || length > bytes.size - offset - 4) {
                units.clear()
                break
            }
            units += startCode + bytes.copyOfRange(offset + 4, offset + 4 + length)
            offset += 4 + length
        }
        if (units.isNotEmpty() && offset == bytes.size) return units.reduce { all, unit -> all + unit }
        return startCode + bytes
    }

    private fun startsWithAnnexBCode(bytes: ByteArray): Boolean =
        bytes.size >= 3 && bytes[0] == 0.toByte() && bytes[1] == 0.toByte() &&
            (bytes[2] == 1.toByte() ||
                (bytes.size >= 4 && bytes[2] == 0.toByte() && bytes[3] == 1.toByte()))

    private fun nalTypes(bytes: ByteArray): List<Int> {
        val types = mutableListOf<Int>()
        var offset = 0
        while (offset < bytes.size) {
            val prefixSize = when {
                offset + 4 <= bytes.size && bytes[offset] == 0.toByte() &&
                    bytes[offset + 1] == 0.toByte() && bytes[offset + 2] == 0.toByte() &&
                    bytes[offset + 3] == 1.toByte() -> 4
                offset + 3 <= bytes.size && bytes[offset] == 0.toByte() &&
                    bytes[offset + 1] == 0.toByte() && bytes[offset + 2] == 1.toByte() -> 3
                else -> 0
            }
            if (prefixSize > 0) {
                val nal = offset + prefixSize
                if (nal < bytes.size) types += bytes[nal].toInt() and 0x1F
                offset = nal + 1
            } else {
                offset++
            }
        }
        return types
    }

    /** Flip front/back camera; caller must rebind by calling [start] again. */
    fun switchLens(): Int {
        lensFacing = if (lensFacing == CameraSelector.LENS_FACING_FRONT) {
            CameraSelector.LENS_FACING_BACK
        } else {
            CameraSelector.LENS_FACING_FRONT
        }
        return lensFacing
    }

    fun stop() {
        if (!running.compareAndSet(true, false)) return
        drainJob?.cancel()
        drainJob = null
        runCatching { encoder?.stop() }
        runCatching { encoder?.release() }
        encoder = null
        encoderSurface?.release()
        encoderSurface = null
        cameraProvider?.unbindAll()
        cameraProvider = null
        encodedBytes = 0
        encodedFrames = 0
        onAnnexBChunk = null
        onFrame = null
        onStats = null
        codecConfigAnnexB = null
    }

    fun packChunk(data: ByteArray, fragId: Int, fragIdx: Int, fragTotal: Int): Frame {
        val payload = ByteBuffer.allocate(8 + data.size).order(ByteOrder.LITTLE_ENDIAN)
        payload.put(1)
        payload.putInt(fragId)
        payload.putShort(fragIdx.toShort())
        payload.put(fragTotal.toByte())
        payload.put(data)
        return Frame(
            msgType = MsgType.VIDEO_FRAME,
            channel = Channel.VIDEO,
            payload = payload.array(),
        )
    }
}
