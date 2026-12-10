package com.southbridge.phone.net

import android.util.Log
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Crypto
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import com.southbridge.phone.protocol.Protocol
import com.southbridge.phone.protocol.StreamDecoder
import java.io.BufferedOutputStream
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CancellationException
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
import kotlinx.coroutines.withContext
import org.json.JSONObject

data class PeerInfo(
    val host: String,
    val tcpPort: Int = Protocol.DEFAULT_TCP_PORT,
    val udpPort: Int = Protocol.DEFAULT_UDP_PORT,
    val manual: Boolean = false,
    val addresses: List<String> = listOf(host),
    val name: String = "",
    val adapters: List<PcAdapter> = emptyList(),
)

data class PcMicInfo(
    val backend: String = "none",
    val captureDevice: String = "",
)

internal fun normalizeWelcomeMicInfo(backend: String?, captureDevice: String?): PcMicInfo {
    val cleanBackend = backend?.trim().orEmpty().ifEmpty { "none" }
    val cleanCapture = captureDevice?.trim().orEmpty()
    val lowerBackend = cleanBackend.lowercase()
    val lowerCapture = cleanCapture.lowercase()
    if ("vb" in lowerBackend || "vb-audio" in lowerCapture || lowerCapture.startsWith("cable ")) {
        return PcMicInfo(backend = "none", captureDevice = "")
    }
    return PcMicInfo(backend = cleanBackend, captureDevice = cleanCapture)
}

internal fun parseWelcomeMicInfo(json: JSONObject): PcMicInfo =
    normalizeWelcomeMicInfo(
        backend = json.optString("mic_backend", ""),
        captureDevice = json.optString("mic_capture_device", ""),
    )

enum class SessionState { DISCONNECTED, CONNECTING, HANDSHAKING, CONNECTED }

private data class PendingSend(
    val target: Socket,
    val sessionKey: ByteArray?,
    val frame: Frame,
)

class ControlSession(
    private val deviceId: String,
    private val deviceName: String,
    private val capabilities: List<String>,
    private val pskHex: String = "",
    private val pairCodeProvider: () -> String = { "" },
    var onPaired: ((String) -> Unit)? = null,
    private val socketBinder: (Socket, String) -> BindResult = { _, _ -> BindResult.SKIPPED },
    val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
) {
    private companion object {
        const val TAG = "ControlSession"
        const val CONNECT_TIMEOUT_MS = 3_000
        const val READ_TIMEOUT_MS = 15_000
        const val HEARTBEAT_MS = 2_000L
        const val RECONNECT_BASE_MS = 500L
        const val RECONNECT_MAX_MS = 10_000L
        const val ENCRYPTED_FLAG = 1 shl 2
    }

    @Volatile
    private var socket: Socket = Socket()
    private val seq = AtomicInteger(0)
    private val clientRandom = Crypto.randomBytes(32)
    private val sendLock = Any()
    private val outgoingQueue = ArrayDeque<PendingSend>(64)
    private val writeWake = CoroutineChannel<Unit>(CoroutineChannel.CONFLATED)
    private var hasPendingMove = false
    private var pendingMoveMsgType = 0
    private var pendingMoveChannel = 0
    private var pendingMoveDx = 0f
    private var pendingMoveDy = 0f
    private var pendingMoveButtons = 0
    private var hasPendingTouch = false
    private var pendingTouchMsgType = 0
    private var pendingTouchChannel = 0
    private var pendingTouchX = 0f
    private var pendingTouchY = 0f
    private var pendingTouchButtons = 0
    private val droppedSends = AtomicInteger(0)
    private val notConnectedSends = AtomicInteger(0)

    init {
        scope.launch(Dispatchers.IO) {
            var counterSocket: Socket? = null
            var bufferedOut: BufferedOutputStream? = null
            var sendCounter = 0L
            var writerCipher: Crypto.SessionAesGcm? = null
            var writerSalt: ByteArray? = null
            for (@Suppress("UNUSED_VARIABLE") signal in writeWake) {
                var flushedOut: BufferedOutputStream? = null
                while (true) {
                    val pending = synchronized(sendLock) {
                        outgoingQueue.removeFirstOrNull()
                            ?: popPendingMoveLocked()
                            ?: popPendingTouchLocked()
                    } ?: break
                    val target = pending.target
                    if (target !== socket || target.isClosed) continue
                    try {
                        if (counterSocket !== target) {
                            counterSocket = target
                            bufferedOut = runCatching {
                                BufferedOutputStream(target.getOutputStream(), 16 * 1024)
                            }.getOrNull()
                            sendCounter = 0L
                            writerCipher = null
                            writerSalt = null
                        }
                        val out = bufferedOut ?: continue
                        val key = pending.sessionKey
                        val frame = if (key == null) {
                            pending.frame
                        } else {
                            var cipher = writerCipher
                            if (cipher == null || !cipher.keyBytes.contentEquals(key)) {
                                cipher = Crypto.SessionAesGcm(key)
                                writerCipher = cipher
                                writerSalt = key.copyOfRange(0, Crypto.SALT_SIZE)
                            }
                            val salt = writerSalt!!
                            pending.frame.copy(
                                flags = pending.frame.flags or ENCRYPTED_FLAG,
                                payload = cipher.encrypt(salt, sendCounter++, pending.frame.payload),
                            )
                        }
                        out.write(frame.encode())
                        flushedOut = out
                    } catch (exc: Exception) {
                        Log.w(TAG, "send failed: ${exc.message}")
                        bufferedOut = null
                    }
                }
                if (flushedOut != null) {
                    runCatching { flushedOut.flush() }
                        .onFailure { bufferedOut = null }
                }
            }
        }
    }

    @Volatile
    private var activePsk: String = pskHex

    @Volatile
    private var sessionKey: ByteArray? = null
    private var job: Job? = null
    private var heartbeatJob: Job? = null

    private val _state = MutableStateFlow(SessionState.DISCONNECTED)
    val state: StateFlow<SessionState> = _state

    private val _lastServer = MutableStateFlow<PeerInfo?>(null)
    val lastServer: StateFlow<PeerInfo?> = _lastServer

    private val tcpTracker = LinkProbeTracker(blockedAfterTimeouts = 999)
    private val tcpPingSeq = AtomicInteger(0)
    private val _tcpMetrics = MutableStateFlow(LinkMetrics())
    val tcpMetrics: StateFlow<LinkMetrics> = _tcpMetrics

    private val _pcMicInfo = MutableStateFlow(PcMicInfo())
    val pcMicInfo: StateFlow<PcMicInfo> = _pcMicInfo

    var onBiometricChallenge: ((ByteArray) -> Unit)? = null
    var onTelemetry: ((String) -> Unit)? = null
    var onBiometricResult: ((Int) -> Unit)? = null
    var onConfig: ((Map<String, Boolean>) -> Unit)? = null
    var onMonitorFrame: ((Int, Int, ByteArray) -> Unit)? = null
    var onMonitorCursor: ((Float, Float) -> Unit)? = null
    var onClipboard: ((Int, ByteArray) -> Unit)? = null
    var onFile: ((Int, ByteArray) -> Unit)? = null
    var onPowerResult: ((String) -> Unit)? = null
    var onMonitorCtrl: ((String) -> Unit)? = null
    var onVolume: ((ByteArray) -> Unit)? = null
    var onWelcome: ((connectedHost: String, tcpPort: Int, adapters: List<PcAdapter>) -> Unit)? = null
    var onConnectAttemptFailed: ((host: String, port: Int, bindBlockedByVpn: Boolean) -> Unit)? = null

    fun connect(info: PeerInfo) {
        // Drop the current session immediately (unblocks a read, tells the PC
        // we are gone) so the new dial owns the only live socket.
        synchronized(sendLock) {
            outgoingQueue.clear()
            resetPendingMoveLocked()
            resetPendingTouchLocked()
        }
        runCatching { socket.close() }
        job?.cancel()
        heartbeatJob?.cancel()
        _lastServer.value = info
        launchOutbound(info)
    }

    private fun launchOutbound(info: PeerInfo): Job {
        val newJob = scope.launch {
            var backoff = RECONNECT_BASE_MS
            while (isActive) {
                var established = false
                val candidates = info.addresses.distinct().ifEmpty { listOf(info.host) }
                for (host in candidates) {
                    if (!isActive) break
                    val attempt = info.copy(host = host, addresses = listOf(host))
                    _lastServer.value = attempt
                    _state.value = SessionState.CONNECTING
                    val ok = runCatching { session(attempt) }.getOrElse {
                        Log.w(TAG, "session to $host failed: ${it.message}")
                        false
                    }
                    _state.value = SessionState.DISCONNECTED
                    if (ok) {
                        established = true
                        break
                    }
                }
                delay(backoff)
                backoff = if (established) RECONNECT_BASE_MS else (backoff * 2).coerceAtMost(RECONNECT_MAX_MS)
            }
        }
        job = newJob
        return newJob
    }

    /**
     * Take over a socket the PC dialed to us (the desktop's "connect from the
     * PC" path). Protocol roles do not change — we still send HELLO first —
     * only who opened the TCP connection. The outbound dialer is stopped first
     * so there is never more than one live session.
     */
    suspend fun attachAccepted(accepted: Socket) {
        val from = accepted.inetAddress
        if (from != null &&
            runCatching { NetworkInterface.getByInetAddress(from) != null }.getOrDefault(false)
        ) {
            // Our own address dialed us (a stale mDNS record, a loopback
            // probe) — never let the phone become its own peer.
            Log.w(TAG, "inbound dial from our own address ${from.hostAddress} ignored")
            runCatching { accepted.close() }
            return
        }
        if (_state.value == SessionState.CONNECTED) {
            Log.i(TAG, "inbound dial from ${accepted.inetAddress?.hostAddress} ignored — already connected")
            runCatching { accepted.close() }
            return
        }
        // Closing the current socket unblocks a read (or a hung connect) so
        // the old job can actually observe the cancellation below.
        synchronized(sendLock) {
            outgoingQueue.clear()
            resetPendingMoveLocked()
            resetPendingTouchLocked()
        }
        runCatching { socket.close() }
        job?.cancel()
        job?.join()
        heartbeatJob?.cancel()
        val remote = accepted.inetAddress?.hostAddress
        val previous = _lastServer.value
        if (remote != null && (previous == null || previous.host != remote)) {
            _lastServer.value = PeerInfo(host = remote)
        }
        _state.value = SessionState.CONNECTING
        Log.i(TAG, "accepted an inbound dial from ${remote ?: "unknown"}")
        job = scope.launch {
            val ok = try {
                sessionOn(accepted)
            } catch (exc: CancellationException) {
                throw exc
            } catch (exc: Exception) {
                Log.w(TAG, "inbound session failed: ${exc.message}")
                false
            }
            _state.value = SessionState.DISCONNECTED
            val last = _lastServer.value
            if (isActive && last != null) {
                // Resume normal dial-out once the inbound session ends.
                launchOutbound(last)
            }
        }
    }

    fun disconnect() {
        job?.cancel()
        heartbeatJob?.cancel()
        synchronized(sendLock) {
            outgoingQueue.clear()
            resetPendingMoveLocked()
            resetPendingTouchLocked()
        }
        runCatching { socket.close() }
        tcpTracker.reset()
        tcpPingSeq.set(0)
        _tcpMetrics.value = LinkMetrics()
        sessionKey = null
        _state.value = SessionState.DISCONNECTED
    }

    fun sendTcpPing() {
        if (_state.value != SessionState.CONNECTED) return
        val s = tcpPingSeq.incrementAndGet()
        val now = System.nanoTime()
        tcpTracker.recordSent(s, now)
        send(MsgType.TEXT, Channel.CONTROL, "cping:$s:$now".toByteArray())
        _tcpMetrics.value = tcpTracker.expireOld(now)
    }

    fun sendLinkStats(stats: LinkMetrics) {
        if (_state.value != SessionState.CONNECTED) return
        val obj = JSONObject()
        if (stats.rttMs != null) obj.put("rtt_ms", stats.rttMs)
        if (stats.peakMs != null) obj.put("peak_ms", stats.peakMs)
        if (stats.lossPct != null) obj.put("loss_pct", stats.lossPct)
        if (stats.transport.isNotEmpty()) obj.put("proto", stats.transport)
        send(MsgType.TEXT, Channel.CONTROL, "link_stats:$obj".toByteArray())
    }

    /**
     * Coalesces high-frequency relative pointer moves until the TCP writer is
     * ready, keeping cursor motion instantaneous while strictly preserving
     * move-before-click ordering when [send] or [sendReliable] flushes a button
     * or scroll event.
     */
    fun sendPointerMove(msgType: Int, channel: Int, dx: Float, dy: Float, buttons: Int) {
        if (!dx.isFinite() || !dy.isFinite()) return
        if (dx == 0f && dy == 0f) return
        if (_state.value != SessionState.CONNECTED) {
            val missed = notConnectedSends.incrementAndGet()
            if (missed == 1 || missed % 50 == 0) {
                Log.w(TAG, "sendPointerMove while disconnected (x$missed)")
            }
            return
        }
        synchronized(sendLock) {
            if (hasPendingMove &&
                (pendingMoveButtons != buttons || pendingMoveMsgType != msgType || pendingMoveChannel != channel)
            ) {
                flushPendingMoveLocked()
            }
            if (!hasPendingMove) {
                hasPendingMove = true
                pendingMoveMsgType = msgType
                pendingMoveChannel = channel
                pendingMoveButtons = buttons
                pendingMoveDx = 0f
                pendingMoveDy = 0f
            }
            pendingMoveDx = (pendingMoveDx + dx).coerceIn(-16_000f, 16_000f)
            pendingMoveDy = (pendingMoveDy + dy).coerceIn(-16_000f, 16_000f)
        }
        writeWake.trySend(Unit)
    }

    /**
     * Coalesces continuous touchpad absolute-coordinate slides on Second Screen /
     * Control Monitor while flushing prior position immediately before any button
     * edge, scroll, or ordered frame.
     */
    fun sendMonitorTouch(msgType: Int, channel: Int, x: Float, y: Float, buttons: Int) {
        if (!x.isFinite() || !y.isFinite()) return
        if (_state.value != SessionState.CONNECTED) return
        synchronized(sendLock) {
            if (hasPendingTouch &&
                (pendingTouchButtons != buttons || pendingTouchMsgType != msgType || pendingTouchChannel != channel)
            ) {
                flushPendingTouchLocked()
            }
            hasPendingTouch = true
            pendingTouchMsgType = msgType
            pendingTouchChannel = channel
            pendingTouchX = x
            pendingTouchY = y
            pendingTouchButtons = buttons
        }
        writeWake.trySend(Unit)
    }

    fun send(msgType: Int, channel: Int, payload: ByteArray, flags: Int = 0) {
        val pending = buildSend(msgType, channel, payload, flags, copyPayload = true) ?: return
        val enqueued = synchronized(sendLock) {
            flushPendingMoveLocked()
            flushPendingTouchLocked()
            if (outgoingQueue.size >= 512) {
                false
            } else {
                outgoingQueue.addLast(pending)
                true
            }
        }
        if (enqueued) {
            writeWake.trySend(Unit)
        } else {
            val dropped = droppedSends.incrementAndGet()
            if (dropped == 1 || dropped % 50 == 0) {
                Log.w(TAG, "outgoing queue full; dropped $dropped frame(s)")
            }
        }
    }

    /**
     * Like [send] but suspends when the outgoing queue is full instead of
     * dropping the frame: file chunks would silently corrupt a transfer if
     * they took the lossy path.
     */
    suspend fun sendReliable(msgType: Int, channel: Int, payload: ByteArray, flags: Int = 0) {
        val pending = buildSend(msgType, channel, payload, flags, copyPayload = true) ?: return
        try {
            while (true) {
                val enqueued = synchronized(sendLock) {
                    flushPendingMoveLocked()
                    flushPendingTouchLocked()
                    if (outgoingQueue.size < 1024) {
                        outgoingQueue.addLast(pending)
                        true
                    } else {
                        false
                    }
                }
                if (enqueued) {
                    writeWake.trySend(Unit)
                    break
                }
                delay(5)
            }
        } catch (exc: Exception) {
            Log.w(TAG, "sendReliable failed: ${exc.message}")
        }
    }

    private fun resetPendingMoveLocked() {
        hasPendingMove = false
        pendingMoveDx = 0f
        pendingMoveDy = 0f
        pendingMoveButtons = 0
    }

    private fun resetPendingTouchLocked() {
        hasPendingTouch = false
        pendingTouchX = 0f
        pendingTouchY = 0f
        pendingTouchButtons = 0
    }

    private fun popPendingMoveLocked(): PendingSend? {
        if (!hasPendingMove) return null
        val dx = pendingMoveDx
        val dy = pendingMoveDy
        val buttons = pendingMoveButtons
        val msgType = pendingMoveMsgType
        val channel = pendingMoveChannel
        resetPendingMoveLocked()
        if (dx == 0f && dy == 0f) return null
        val payload = ByteBuffer.allocate(13)
            .order(ByteOrder.LITTLE_ENDIAN)
            .putFloat(dx)
            .putFloat(dy)
            .put(buttons.toByte())
            .putFloat(0f)
            .array()
        return buildSend(msgType, channel, payload, 0, copyPayload = false)
    }

    private fun popPendingTouchLocked(): PendingSend? {
        if (!hasPendingTouch) return null
        val x = pendingTouchX
        val y = pendingTouchY
        val buttons = pendingTouchButtons
        val msgType = pendingTouchMsgType
        val channel = pendingTouchChannel
        resetPendingTouchLocked()
        val payload = ByteBuffer.allocate(13)
            .order(ByteOrder.LITTLE_ENDIAN)
            .putFloat(x)
            .putFloat(y)
            .put(buttons.toByte())
            .putFloat(0f)
            .array()
        return buildSend(msgType, channel, payload, 0, copyPayload = false)
    }

    private fun flushPendingMoveLocked() {
        val movePending = popPendingMoveLocked() ?: return
        if (outgoingQueue.size < 512) {
            outgoingQueue.addLast(movePending)
        }
    }

    private fun flushPendingTouchLocked() {
        val touchPending = popPendingTouchLocked() ?: return
        if (outgoingQueue.size < 512) {
            outgoingQueue.addLast(touchPending)
        }
    }

    private fun buildSend(
        msgType: Int,
        channel: Int,
        payload: ByteArray,
        flags: Int,
        copyPayload: Boolean = true,
    ): PendingSend? {
        val target = socket
        if (_state.value != SessionState.CONNECTED || !target.isConnected || target.isClosed) {
            val missed = notConnectedSends.incrementAndGet()
            if (missed == 1 || missed % 50 == 0) {
                Log.w(TAG, "send while disconnected: msgType=0x${msgType.toString(16)} (x$missed)")
            }
            return null
        }
        val frame = Frame(
            msgType = msgType,
            channel = channel,
            flags = flags,
            seq = seq.incrementAndGet() and 0x7FFFFFFF,
            tsNs = System.currentTimeMillis() * 1_000_000L,
            payload = if (copyPayload) payload.copyOf() else payload,
        )
        return PendingSend(target, sessionKey, frame)
    }

    /** MONITOR_FRAME payload: <HH> width, height, then a JPEG of the PC screen. */
    private fun handleMonitorFrame(payload: ByteArray) {
        if (payload.size < 4) return
        val header = ByteBuffer.wrap(payload, 0, 4).order(ByteOrder.LITTLE_ENDIAN)
        val width = header.short.toInt() and 0xFFFF
        val height = header.short.toInt() and 0xFFFF
        if (width == 0 || height == 0 || payload.size == 4) return
        onMonitorFrame?.invoke(width, height, payload.copyOfRange(4, payload.size))
    }

    /**
     * MONITOR_CURSOR payload: <ff> normalized pointer x, y; negative when hidden.
     * The pointer rides outside the JPEG so a cursor move never forces the PC to
     * re-encode (and potentially shrink) the screen - the viewer draws it.
     */
    private fun handleMonitorCursor(payload: ByteArray) {
        if (payload.size < 8) return
        val cursor = ByteBuffer.wrap(payload, 0, 8).order(ByteOrder.LITTLE_ENDIAN)
        onMonitorCursor?.invoke(cursor.float, cursor.float)
    }

    private fun maybeDecrypt(frame: Frame, readerCipher: Crypto.SessionAesGcm?): ByteArray {
        if (frame.flags and ENCRYPTED_FLAG == 0) return frame.payload
        val activeCipher = readerCipher ?: sessionKey?.let { Crypto.SessionAesGcm(it) } ?: return frame.payload
        return runCatching { activeCipher.decrypt(frame.payload) }
            .getOrElse {
                Log.w(TAG, "decrypt failed: ${it.message}")
                ByteArray(0)
            }
    }

    private suspend fun session(info: PeerInfo): Boolean {
        var bindRes = BindResult.SKIPPED
        val connectedSock = withContext(Dispatchers.IO) {
            val sock = Socket()
            // Publish before connect so a takeover can close us out of a hung connect.
            socket = sock
            sessionKey = null
            sock.tcpNoDelay = true
            runCatching { sock.trafficClass = 0x10 }
            bindRes = socketBinder(sock, info.host)
            val boundOk = try {
                sock.connect(InetSocketAddress(info.host, info.tcpPort), CONNECT_TIMEOUT_MS)
                true
            } catch (exc: Exception) {
                Log.w(TAG, "connect to ${info.host}:${info.tcpPort} failed (bind=$bindRes): ${exc.message}")
                runCatching { sock.close() }
                false
            }
            if (boundOk) return@withContext sock
            if (!isActive) return@withContext null
            if (bindRes == BindResult.BOUND || bindRes == BindResult.EPERM_BLOCKED) {
                val fallback = Socket()
                socket = fallback
                sessionKey = null
                fallback.tcpNoDelay = true
                runCatching { fallback.trafficClass = 0x10 }
                return@withContext try {
                    fallback.connect(InetSocketAddress(info.host, info.tcpPort), CONNECT_TIMEOUT_MS)
                    fallback
                } catch (exc: Exception) {
                    Log.w(TAG, "unbound fallback connect to ${info.host}:${info.tcpPort} failed: ${exc.message}")
                    runCatching { fallback.close() }
                    null
                }
            }
            null
        }
        if (connectedSock == null) {
            onConnectAttemptFailed?.invoke(info.host, info.tcpPort, bindRes == BindResult.EPERM_BLOCKED)
            return false
        }
        return sessionOn(connectedSock)
    }

    /** HELLO handshake + read loop over an already-connected socket. */
    private suspend fun sessionOn(sock: Socket): Boolean = withContext(Dispatchers.IO) {
        socket = sock
        sessionKey = null
        sock.tcpNoDelay = true
        runCatching { sock.trafficClass = 0x10 }
        sock.soTimeout = READ_TIMEOUT_MS
        val decoder = StreamDecoder()
        var readerCipher: Crypto.SessionAesGcm? = null

        val hello = JSONObject()
            .put("device_id", deviceId)
            .put("name", deviceName)
            .put("caps", org.json.JSONArray(capabilities))
            .put("proto", Protocol.VERSION)
            .put("client_random", Crypto.bytesToHex(clientRandom))
            .put("pair_code", pairCodeProvider())
            .put("pubkey_hex", runCatching { com.southbridge.phone.biometrics.KeystoreIdentity().ensureKey() }.getOrDefault(""))
        writeFrame(
            Frame(
                msgType = MsgType.HELLO,
                channel = Channel.CONTROL,
                seq = seq.incrementAndGet() and 0x7FFFFFFF,
                tsNs = System.currentTimeMillis() * 1_000_000L,
                payload = hello.toString().toByteArray(),
            ),
            sock,
        )

        var established = false
        val input = sock.getInputStream()
        val buffer = ByteArray(64 * 1024)
        while (isActive) {
            val n = input.read(buffer)
            if (n < 0) break
            for (raw in decoder.feed(buffer, n)) {
                val frame = if (raw.flags and ENCRYPTED_FLAG != 0) {
                    raw.copy(payload = maybeDecrypt(raw, readerCipher))
                } else {
                    raw
                }
                when (frame.msgType) {
                    MsgType.WELCOME -> {
                        val json = JSONObject(String(frame.payload, Charsets.UTF_8))
                        handlePairing(json)
                        val derivedKey = Crypto.sessionKeyOr(
                            activePsk,
                            clientRandom,
                            json.optString("server_random", ""),
                        )
                        sessionKey = derivedKey
                        readerCipher = derivedKey?.let { Crypto.SessionAesGcm(it) }
                        val remoteHost = sock.inetAddress?.hostAddress ?: _lastServer.value?.host.orEmpty()
                        val remoteTcpPort = json.optInt("tcp_port", _lastServer.value?.tcpPort ?: Protocol.DEFAULT_TCP_PORT)
                        val remoteUdpPort = json.optInt("udp_port", _lastServer.value?.udpPort ?: Protocol.DEFAULT_UDP_PORT)
                        val adapters = parseWelcomeAdapters(json)
                        _pcMicInfo.value = parseWelcomeMicInfo(json)
                        if (remoteHost.isNotEmpty()) {
                            val current = _lastServer.value
                            _lastServer.value = (current ?: PeerInfo(host = remoteHost)).copy(
                                host = remoteHost,
                                tcpPort = remoteTcpPort,
                                udpPort = remoteUdpPort,
                                adapters = adapters.ifEmpty { current?.adapters ?: emptyList() },
                            )
                        }
                        _state.value = SessionState.CONNECTED
                        established = true
                        tcpTracker.reset()
                        tcpPingSeq.set(0)
                        _tcpMetrics.value = LinkMetrics()
                        startHeartbeat()
                        onWelcome?.invoke(remoteHost, remoteTcpPort, adapters)
                        Log.i(TAG, "connected to $remoteHost encrypted=${sessionKey != null} adapters=${adapters.size}")
                    }
                    MsgType.HEARTBEAT -> Unit
                    MsgType.BIOMETRIC_CHALLENGE -> onBiometricChallenge?.invoke(frame.payload)
                    MsgType.BIOMETRIC_RESULT -> {
                        val status = frame.payload.firstOrNull()?.toInt() ?: -1
                        onBiometricResult?.invoke(status)
                    }
                    MsgType.TELEMETRY -> onTelemetry?.invoke(String(frame.payload, Charsets.UTF_8))
                    MsgType.MONITOR_FRAME -> handleMonitorFrame(frame.payload)
                    MsgType.MONITOR_CURSOR -> handleMonitorCursor(frame.payload)
                    MsgType.CLIPBOARD_TEXT, MsgType.CLIPBOARD_IMAGE ->
                        onClipboard?.invoke(frame.msgType, frame.payload)
                    MsgType.FILE_OFFER, MsgType.FILE_CHUNK, MsgType.FILE_END, MsgType.FILE_RESULT ->
                        onFile?.invoke(frame.msgType, frame.payload)
                    MsgType.POWER_RESULT -> onPowerResult?.invoke(String(frame.payload, Charsets.UTF_8))
                    MsgType.MONITOR_CTRL -> onMonitorCtrl?.invoke(String(frame.payload, Charsets.UTF_8))
                    MsgType.VOLUME_STATE -> onVolume?.invoke(frame.payload)
                    MsgType.TEXT -> {
                        val text = String(frame.payload, Charsets.UTF_8)
                        if (text.startsWith("ping:")) {
                            // Latency probe: echo back as pong.
                            send(MsgType.TEXT, Channel.CONTROL, text.replaceFirst("ping", "pong").toByteArray())
                        } else if (text.startsWith("cpong:")) {
                            val parts = text.removePrefix("cpong:").split(":")
                            val pingSeq = parts.firstOrNull()?.toIntOrNull()
                            if (pingSeq != null) {
                                _tcpMetrics.value = tcpTracker.recordAck(pingSeq, System.nanoTime())
                            }
                        }
                    }
                    MsgType.CONFIG -> {
                        runCatching {
                            val json = JSONObject(String(frame.payload, Charsets.UTF_8))
                            val settings = mutableMapOf<String, Boolean>()
                            json.keys().forEach { key ->
                                if (json.opt(key) is Boolean) settings[key] = json.getBoolean(key)
                            }
                            onConfig?.invoke(settings)
                        }.onFailure { Log.w(TAG, "invalid CONFIG: ${it.message}") }
                    }
                    MsgType.BYE -> return@withContext established
                    else -> Log.d(TAG, "unhandled msg 0x${frame.msgType.toString(16)}")
                }
            }
            if (!established && sock.isClosed) break
        }
        runCatching { sock.close() }
        established
    }

    private fun parseWelcomeAdapters(json: JSONObject): List<PcAdapter> {
        val arr = json.optJSONArray("adapters") ?: return emptyList()
        val seen = LinkedHashSet<String>()
        val out = mutableListOf<PcAdapter>()
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val ip = obj.optString("ip", "").trim()
            val name = obj.optString("name", "").trim().ifEmpty { "LAN" }
            if (LanNetworkHelper.isUsableLanIpv4(ip) && seen.add(ip)) {
                out.add(PcAdapter(name = name, ip = ip))
            }
        }
        return out
    }

    private fun handlePairing(json: JSONObject) {
        val wrappedHex = json.optString("psk_wrapped", "")
        val code = pairCodeProvider()
        if (wrappedHex.isEmpty() || code.isEmpty()) {
            if (json.optString("pair", "") == "fail") {
                Log.w(TAG, "pairing code rejected")
            }
            return
        }
        runCatching {
            val serverRandom = Crypto.hexToBytes(json.optString("server_random", ""))
            val pairKey = Crypto.derivePairKey(code, clientRandom, serverRandom)
            val psk = Crypto.decrypt(pairKey, Crypto.hexToBytes(wrappedHex))
            val pskHexNew = Crypto.bytesToHex(psk)
            activePsk = pskHexNew
            onPaired?.invoke(pskHexNew)
            Log.i(TAG, "pairing ok — psk stored")
        }.onFailure { Log.w(TAG, "pair unwrap failed: ${it.message}") }
    }

    private fun startHeartbeat() {
        heartbeatJob?.cancel()
        heartbeatJob = scope.launch {
            while (isActive) {
                delay(HEARTBEAT_MS)
                val ts = System.currentTimeMillis()
                send(MsgType.HEARTBEAT, Channel.CONTROL, ts.toString(16).toByteArray())
            }
        }
    }

    private fun writeFrame(frame: Frame, target: Socket = socket) {
        if (target.isClosed) return
        val out = target.getOutputStream()
        out.write(frame.encode())
        out.flush()
    }
}
