package com.southbridge.phone.net

import android.util.Log
import com.southbridge.phone.protocol.Frame
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.DatagramPacket
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch

class UdpStreamer(
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val datagramBinder: (DatagramSocket, String) -> BindResult = { _, _ -> BindResult.SKIPPED },
) {
    private companion object {
        const val TAG = "UdpStreamer"
        const val QUEUE_CAPACITY = 512
    }

    private data class PendingDatagram(
        val socket: DatagramSocket,
        val target: InetSocketAddress,
        val bytes: ByteArray,
    )

    private val queue = Channel<PendingDatagram>(QUEUE_CAPACITY)

    @Volatile
    private var socket: DatagramSocket? = null

    @Volatile
    private var target: InetSocketAddress? = null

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

    fun open(host: String, port: Int) {
        close()
        val sock = DatagramSocket()
        runCatching { sock.trafficClass = 0x10 }
        val bindRes = datagramBinder(sock, host)
        socket = sock
        target = InetSocketAddress(host, port)
        Log.i(TAG, "udp -> $host:$port (bind=$bindRes)")
    }

    fun close() {
        socket?.close()
        socket = null
        target = null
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
