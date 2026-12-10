package com.southbridge.phone.net

import android.util.Log
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Flags
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.SecureRandom
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel as CoroutineChannel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class UdpStreamer(
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val datagramBinder: (DatagramSocket, String) -> BindResult = { _, _ -> BindResult.SKIPPED },
) {
    private companion object {
        const val TAG = "UdpStreamer"
        const val QUEUE_CAPACITY = 512
        const val PROBE_INTERVAL_MS = 500L
        const val RECV_TIMEOUT_MS = 1000
    }

    private data class PendingDatagram(
        val socket: DatagramSocket,
        val target: InetSocketAddress,
        val bytes: ByteArray,
    )

    private val queue = CoroutineChannel<PendingDatagram>(QUEUE_CAPACITY)
    private val rng = SecureRandom()
    private val tracker = LinkProbeTracker()
    private val probeSeq = AtomicInteger(0)

    private val _linkMetrics = MutableStateFlow(LinkMetrics())
    val linkMetrics: StateFlow<LinkMetrics> = _linkMetrics

    @Volatile
    private var socket: DatagramSocket? = null

    @Volatile
    private var target: InetSocketAddress? = null

    @Volatile
    private var probeToken: Long = 0L

    @Volatile
    private var openGeneration: Long = 0L

    private var probeJob: Job? = null
    private var recvJob: Job? = null

    init {
        scope.launch(Dispatchers.IO) {
            for (pending in queue) {
                if (pending.socket !== socket || pending.socket.isClosed) continue
                runCatching {
                    pending.socket.send(DatagramPacket(pending.bytes, pending.bytes.size, pending.target))
                    packetsSent++
                }.onFailure { Log.w(TAG, "udp send failed: ${it.message}") }
            }
        }
    }

    @Volatile
    var packetsSent = 0
        private set

    fun open(host: String, port: Int, enablePingProbe: Boolean = false) {
        close()
        val sock = DatagramSocket()
        runCatching { sock.trafficClass = 0x10 }
        runCatching { sock.soTimeout = RECV_TIMEOUT_MS }
        val bindRes = datagramBinder(sock, host)
        val gen = ++openGeneration
        val token = rng.nextLong().let { if (it == 0L) 1L else it }
        probeToken = token
        socket = sock
        target = InetSocketAddress(host, port)
        tracker.reset()
        probeSeq.set(0)
        _linkMetrics.value = LinkMetrics()
        if (enablePingProbe) {
            startProbeWorkers(sock, InetSocketAddress(host, port), token, gen)
        }
        Log.i(TAG, "udp -> $host:$port (bind=$bindRes probe=$enablePingProbe)")
    }

    fun close() {
        openGeneration++
        probeJob?.cancel()
        probeJob = null
        recvJob?.cancel()
        recvJob = null
        probeToken = 0L
        tracker.reset()
        _linkMetrics.value = LinkMetrics()
        socket?.close()
        socket = null
        target = null
    }

    private fun startProbeWorkers(
        sock: DatagramSocket,
        addr: InetSocketAddress,
        token: Long,
        gen: Long,
    ) {
        recvJob = scope.launch(Dispatchers.IO) {
            val buf = ByteArray(512)
            val pkt = DatagramPacket(buf, buf.size)
            while (isActive && openGeneration == gen && !sock.isClosed) {
                try {
                    sock.receive(pkt)
                } catch (_: SocketTimeoutException) {
                    continue
                } catch (_: Exception) {
                    break
                }
                val frame = runCatching { Frame.decode(buf, 0, pkt.length) }.getOrNull() ?: continue
                if (frame.msgType == MsgType.HEARTBEAT &&
                    (frame.flags and Flags.REPLY) != 0 &&
                    frame.payload.size >= 20
                ) {
                    val bb = ByteBuffer.wrap(frame.payload).order(ByteOrder.LITTLE_ENDIAN)
                    val echoToken = bb.long
                    val seq = bb.int
                    if (echoToken == token) {
                        _linkMetrics.value = tracker.recordAck(seq, System.nanoTime())
                    }
                }
            }
        }
        probeJob = scope.launch(Dispatchers.IO) {
            while (isActive && openGeneration == gen && !sock.isClosed) {
                val now = System.nanoTime()
                val seq = probeSeq.incrementAndGet()
                val payload = ByteBuffer.allocate(20).order(ByteOrder.LITTLE_ENDIAN)
                    .putLong(token)
                    .putInt(seq)
                    .putLong(now)
                    .array()
                tracker.recordSent(seq, now)
                val frameBytes = Frame(
                    msgType = MsgType.HEARTBEAT,
                    channel = Channel.CONTROL,
                    flags = Flags.NONE,
                    seq = seq,
                    tsNs = now,
                    payload = payload,
                ).encode()
                queue.trySend(PendingDatagram(sock, addr, frameBytes))
                _linkMetrics.value = tracker.expireOld(now)
                delay(PROBE_INTERVAL_MS)
            }
        }
    }

    fun send(frame: Frame) {
        val sock = socket ?: return
        val addr = target ?: return
        val bytes = frame.encode()
        if (bytes.size > Frame.UDP_SAFE_PAYLOAD + Frame.HEADER_SIZE) {
            Log.w(TAG, "frame exceeds safe MTU (${bytes.size})")
        }
        if (queue.trySend(PendingDatagram(sock, addr, bytes)).isFailure) {
            Log.w(TAG, "udp send queue full; dropping frame type=${frame.msgType}")
        }
    }
}
