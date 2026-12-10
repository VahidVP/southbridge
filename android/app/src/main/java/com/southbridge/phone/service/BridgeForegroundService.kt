package com.southbridge.phone.service

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import android.util.Log
import android.widget.Toast
import androidx.core.app.NotificationCompat
import androidx.lifecycle.LifecycleService
import com.southbridge.phone.MainActivity
import com.southbridge.phone.R
import com.southbridge.phone.biometrics.AuthBridge
import com.southbridge.phone.config.AppConfig
import com.southbridge.phone.net.ControlSession
import com.southbridge.phone.net.LanNetworkHelper
import com.southbridge.phone.net.LinkMetrics
import com.southbridge.phone.net.NsdPeerManager
import com.southbridge.phone.net.PcAdapter
import com.southbridge.phone.net.PcMicInfo
import com.southbridge.phone.net.PeerInfo
import com.southbridge.phone.net.SessionState
import com.southbridge.phone.net.UdpStreamer
import com.southbridge.phone.protocol.BioStatus
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import com.southbridge.phone.protocol.Protocol
import com.southbridge.phone.telemetry.TelemetryStore
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

class BridgeForegroundService : LifecycleService() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var locks: PowerLocks
    private lateinit var config: AppConfig
    private var session: ControlSession? = null
    private var acceptServer: ServerSocket? = null
    private var nsd: NsdPeerManager? = null
    private var mic: com.southbridge.phone.audio.MicStreamModule? = null
    private var camera: com.southbridge.phone.camera.CameraStreamModule? = null
    private var clipboard: com.southbridge.phone.clipboard.ClipboardSyncModule? = null
    private var fileTransfer: com.southbridge.phone.files.FileTransferModule? = null
    private var macro: com.southbridge.phone.macro.MacroDeckModule? = null
    private val udp = UdpStreamer(scope) { sock, host ->
        LanNetworkHelper.bindDatagramSocketToLan(sock, host)
    }
    private var udpEndpoint: String = ""
    private var discoveredPeerKey = ""
    private var lastNsdSwitchAt = 0L
    @Volatile
    private var savedAttemptFailed = false
    @Volatile
    private var manuallyDisconnected = false
    private var watchersRegistered = false

    /**
     * True while the lock screen has the front camera (or is about to ask for
     * it). Face unlock cannot run if CameraX holds the sensor, so the stream
     * yields on wake and takes the camera back the moment the sensor is free.
     */
    private var cameraSuspendedForLock = false

    /** When we released the camera ourselves, so our own release is not read as "sensor free". */
    private var lastCameraStopAt = 0L

    /** Pending take-back for a camera we handed to face unlock. */
    private var cameraTakeBack: Job? = null

    private val cameraManager: CameraManager
        get() = getSystemService(Context.CAMERA_SERVICE) as CameraManager

    private val frontCameraId: String? by lazy {
        runCatching {
            cameraManager.cameraIdList.firstOrNull { id ->
                cameraManager.getCameraCharacteristics(id)
                    .get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_FRONT
            }
        }.getOrNull()
    }

    /**
     * The stream follows the sensor instead of waiting for an unlock that may
     * never come: whenever the front camera becomes free (face auth finished,
     * or someone borrowed it and gave it back) the stream either resumes while
     * still locked or rebuilds the session that was taken away.
     */
    private val cameraAvailability = object : CameraManager.AvailabilityCallback() {
        override fun onCameraAvailable(cameraId: String) {
            if (frontCameraId == null || cameraId != frontCameraId) return
            val sinceOwnStop = SystemClock.elapsedRealtime() - lastCameraStopAt
            if (sinceOwnStop in 0 until OWN_CAMERA_RELEASE_GUARD_MS) {
                Log.i(TAG_LOG, "front camera free — our own release, ignoring")
                return
            }
            when {
                cameraSuspendedForLock && config.modules["camera"] == true -> {
                    resumeCameraForced("face unlock released the sensor")
                }
                camera != null -> if (keyguardLocked()) {
                    // We were streaming while locked and the sensor came back:
                    // face unlock had borrowed it, so yield again.
                    Log.i(TAG_LOG, "front camera returned while locked — yielding")
                    yieldCameraForFaceAuth()
                } else {
                    Log.i(TAG_LOG, "front camera returned while streaming — rebuilding session")
                    stopCamera()
                    startCamera(force = true)
                }
            }
        }
    }

    private val lockReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            Log.i(
                TAG_LOG,
                "lock broadcast ${intent.action} keyguard=${keyguardLocked()} " +
                    "suspended=$cameraSuspendedForLock camera=${camera != null}",
            )
            when (intent.action) {
                // Screen off: the phone is a webcam now, so the stream stays up
                // and only yields later, if face unlock needs the sensor.
                Intent.ACTION_SCREEN_OFF -> Log.i(TAG_LOG, "screen off — camera keeps streaming")
                Intent.ACTION_USER_PRESENT -> resumeCameraAfterUnlock()
                Intent.ACTION_SCREEN_ON -> if (keyguardLocked()) {
                    yieldCameraForFaceAuth()
                } else {
                    resumeCameraAfterUnlock()
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        locks = PowerLocks(this)
        config = AppConfig(this)
        LanNetworkHelper.startMonitoring(this)
        startInForeground()
        if (!config.serviceEnabled) {
            resetLiveState()
            runCatching { stopForeground(STOP_FOREGROUND_REMOVE) }
            stopSelf()
            return
        }
        locks.acquire()
        androidx.core.content.ContextCompat.registerReceiver(
            this,
            lockReceiver,
            IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_USER_PRESENT)
            },
            androidx.core.content.ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        cameraManager.registerAvailabilityCallback(
            androidx.core.content.ContextCompat.getMainExecutor(this),
            cameraAvailability,
        )
        watchersRegistered = true
        Log.i(TAG_LOG, "watching front camera ${frontCameraId ?: "none"} for face unlock")
        startStack()
        startAcceptLoop()
    }

    /**
     * Listen for the PC dialling us (the desktop's "connect from the PC"
     * path). The PC speaks HELLO first over the wire just like we do when we
     * dial it — only the TCP dialer differs — so the accepted socket is fed
     * straight into the control session.
     */
    private fun startAcceptLoop() {
        scope.launch(Dispatchers.IO) {
            val server = ServerSocket()
            try {
                server.reuseAddress = true
                server.bind(InetSocketAddress(Protocol.DEFAULT_TCP_PORT))
                acceptServer = server
                Log.i(TAG_LOG, "listening for PC dials on :${Protocol.DEFAULT_TCP_PORT}")
                while (isActive) {
                    val sock = runCatching { server.accept() }.getOrElse {
                        Log.w(TAG_LOG, "accept failed: ${it.message}")
                        return@launch
                    }
                    runCatching { sock.tcpNoDelay = true }
                    val remoteIp = sock.inetAddress?.hostAddress ?: ""
                    if (!config.serviceEnabled || manuallyDisconnected) {
                        Log.i(TAG_LOG, "Rejecting dial from $remoteIp while disabled or manually disconnected")
                        runCatching { sock.close() }
                        continue
                    }
                    val onUsb = LanNetworkHelper.isHostOnUsb(remoteIp)
                    if (config.usbMode && !onUsb) {
                        Log.w(TAG_LOG, "Rejecting dial from $remoteIp (Wi-Fi) because USB mode is active")
                        runCatching { sock.close() }
                        continue
                    }
                    if (!config.usbMode && onUsb) {
                        Log.w(TAG_LOG, "Rejecting dial from $remoteIp (USB) because Wi-Fi mode is active")
                        runCatching { sock.close() }
                        continue
                    }
                    Log.i(TAG_LOG, "PC dialed in from $remoteIp (USB=$onUsb)")
                    val ctrl = session
                    if (ctrl == null) {
                        runCatching { sock.close() }
                    } else {
                        ctrl.attachAccepted(sock)
                    }
                }
            } catch (exc: Exception) {
                Log.w(TAG_LOG, "accept loop stopped: ${exc.message}")
            } finally {
                runCatching { server.close() }
            }
        }
    }

    private var usbAutoConnectJob: Job? = null

    private fun stopUsbAutoConnect() {
        usbAutoConnectJob?.cancel()
        usbAutoConnectJob = null
    }

    private fun startUsbAutoConnect() {
        stopUsbAutoConnect()
        usbAutoConnectJob = scope.launch(Dispatchers.IO) {
            Log.i(TAG_LOG, "USB auto-connector loop started")
            while (isActive && config.usbMode && config.serviceEnabled && !manuallyDisconnected) {
                if (_sessionState.value == "connected") {
                    if (LanNetworkHelper.isHostOnUsb(_peerHost.value)) {
                        delay(2000)
                        continue
                    } else {
                        Log.i(TAG_LOG, "Disconnecting non-USB session (${_peerHost.value}) because USB mode is active")
                        session?.disconnect()
                        _peerHost.value = ""
                        udp.close()
                        udpEndpoint = ""
                    }
                }

                // 1. Check for USB Tethering (RNDIS/NCM/USB Ethernet) — works without USB debugging!
                val tetherIface = findUsbTetherInterface()
                if (tetherIface != null) {
                    val ownIp = tetherIface.second
                    Log.d(TAG_LOG, "USB Tether active on ${tetherIface.first} ($ownIp), searching PC...")
                    val pcIp = findPcOnSubnet(ownIp, Protocol.DEFAULT_TCP_PORT)
                    if (pcIp != null) {
                        Log.i(TAG_LOG, "Found PC on USB tether at $pcIp! Connecting...")
                        connectTo(
                            PeerInfo(
                                host = pcIp,
                                tcpPort = Protocol.DEFAULT_TCP_PORT,
                                manual = true,
                                name = "PC via USB Tether",
                            ),
                            force = true,
                        )
                        delay(3000)
                        if (_sessionState.value == "connected") continue
                    }
                }

                // 2. Check for ADB Reverse tunnel (127.0.0.1:8715) — if USB debugging is on
                if (testTcpPort("127.0.0.1", USB_PORT, timeoutMs = 150)) {
                    Log.i(TAG_LOG, "ADB Reverse port $USB_PORT active! Connecting...")
                    connectTo(
                        PeerInfo(
                            host = "127.0.0.1",
                            tcpPort = USB_PORT,
                            manual = true,
                            name = "PC via ADB USB",
                        ),
                        force = true,
                    )
                    delay(3000)
                    if (_sessionState.value == "connected") continue
                }

                delay(1200)
            }
        }
    }

    private fun findUsbTetherInterface(): Pair<String, String>? {
        return runCatching {
            val ifaces = java.net.NetworkInterface.getNetworkInterfaces()?.toList() ?: return null
            for (iface in ifaces) {
                val name = iface.name.lowercase()
                if (name.contains("rndis") || name.contains("usb") || name.contains("ncm")) {
                    for (addr in iface.inetAddresses.toList()) {
                        if (addr is java.net.Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                            val ip = addr.hostAddress ?: continue
                            return iface.name to ip
                        }
                    }
                }
            }
            null
        }.getOrNull()
    }

    private fun testTcpPort(host: String, port: Int, timeoutMs: Int = 150): Boolean {
        return try {
            Socket().use { s ->
                s.connect(InetSocketAddress(host, port), timeoutMs)
                true
            }
        } catch (_: Exception) {
            false
        }
    }

    private suspend fun findPcOnSubnet(ownIp: String, port: Int): String? = withContext(Dispatchers.IO) {
        val prefix = ownIp.substringBeforeLast(".")
        val ownLast = ownIp.substringAfterLast(".").toIntOrNull() ?: 1
        val priorityHosts = listOf(220, 1, 2, 3, 4, 100, 254).filter { it != ownLast }
        for (h in priorityHosts) {
            val candidate = "$prefix.$h"
            if (testTcpPort(candidate, port, 100)) {
                return@withContext candidate
            }
        }
        val otherHosts = (1..254).filter { it != ownLast && it !in priorityHosts }
        val found = kotlinx.coroutines.channels.Channel<String>(1)
        val jobs = otherHosts.map { h ->
            launch {
                val candidate = "$prefix.$h"
                if (testTcpPort(candidate, port, 80)) {
                    found.trySend(candidate)
                }
            }
        }
        val result = withTimeoutOrNull(400) { found.receive() }
        jobs.forEach { it.cancel() }
        result
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        if (intent?.action == ACTION_STOP || !config.serviceEnabled) {
            if (intent?.action == ACTION_STOP) {
                config.serviceEnabled = false
            }
            stopUsbAutoConnect()
            udp.close()
            udpEndpoint = ""
            session?.disconnect()
            resetLiveState()
            runCatching { stopForeground(STOP_FOREGROUND_REMOVE) }
            stopSelf()
            return START_NOT_STICKY
        }
        when (intent?.action) {
            null -> {
                if (!manuallyDisconnected &&
                    !config.usbMode &&
                    _sessionState.value != "connected" &&
                    session?.lastServer?.value == null
                ) {
                    autoConnectSavedOrNsd()
                }
            }
            ACTION_DISCONNECT -> {
                manuallyDisconnected = true
                stopUsbAutoConnect()
                discoveredPeerKey = ""
                savedAttemptFailed = false
                udp.close()
                udpEndpoint = ""
                session?.disconnect()
                resetLiveState()
                refreshNotification()
            }
            ACTION_CONNECT -> {
                manuallyDisconnected = false
                _linkNotice.value = ""
                discoveredPeerKey = ""
                savedAttemptFailed = false
                if (config.usbMode) {
                    startUsbAutoConnect()
                } else {
                    autoConnectSavedOrNsd()
                }
            }
            ACTION_SET_MODE -> {
                val usb = intent.getBooleanExtra(EXTRA_USB_MODE, false)
                config.usbMode = usb
                manuallyDisconnected = false
                camera?.emitUnfragmented = usb
                discoveredPeerKey = ""
                savedAttemptFailed = false
                _linkNotice.value = ""
                // Strictly one mode at a time: disconnect previous session when switching
                val ctrl = session
                ctrl?.disconnect()
                _peerHost.value = ""
                _sessionState.value = "disconnected"
                VolumeBus.clear()
                TelemetryStore.reset()
                udp.close()
                udpEndpoint = ""
                if (usb) {
                    startUsbAutoConnect()
                } else {
                    stopUsbAutoConnect()
                    autoConnectSavedOrNsd()
                }
            }
            ACTION_CONNECT_USB -> {
                config.usbMode = true
                manuallyDisconnected = false
                camera?.emitUnfragmented = true
                discoveredPeerKey = ""
                _linkNotice.value = ""
                val ctrl = session
                ctrl?.disconnect()
                _peerHost.value = ""
                _sessionState.value = "disconnected"
                VolumeBus.clear()
                TelemetryStore.reset()
                udp.close()
                udpEndpoint = ""
                startUsbAutoConnect()
            }
            ACTION_CONNECT_MANUAL -> {
                val host = intent.getStringExtra(EXTRA_HOST)?.trim().orEmpty()
                val port = intent.getIntExtra(EXTRA_PORT, 0)
                if (host.isNotBlank()) {
                    val isUsbTarget = LanNetworkHelper.isLoopbackOrLocalhost(host) || LanNetworkHelper.isHostOnUsb(host)
                    config.usbMode = LanNetworkHelper.isLoopbackOrLocalhost(host)
                    manuallyDisconnected = false
                    camera?.emitUnfragmented = targetIsUsb()
                    savedAttemptFailed = false
                    _linkNotice.value = ""
                    if (!isUsbTarget && LanNetworkHelper.isUsableLanIpv4(host)) {
                        config.manualHost = host
                        config.manualPort = port.ifGreaterThanZero()
                    }
                    // User intent: switch even if a session is live (the
                    // connected-guard only exists to keep NSD from stomping one).
                    connectTo(PeerInfo(host = host, tcpPort = port.ifGreaterThanZero(), manual = true), force = true)
                }
            }
            ACTION_SET_MODULE -> {
                val name = intent.getStringExtra(EXTRA_MODULE_NAME)
                val enabled = intent.getBooleanExtra(EXTRA_MODULE_ENABLED, false)
                if (name != null) applyModule(name, enabled)
            }
            ACTION_CLIP_PROBE -> clipboard?.probe()
            ACTION_SET_MIC_GAIN -> {
                val gain = intent.getFloatExtra(EXTRA_MIC_GAIN, config.micGain)
                applyMicGain(gain)
            }
            ACTION_SET_MIC_NOISE -> {
                val suppression = intent.getBooleanExtra(EXTRA_MIC_NOISE, config.micNoiseSuppression)
                val gateDb = intent.getFloatExtra(EXTRA_MIC_GATE_DB, config.micNoiseGateDb)
                applyMicNoise(suppression, gateDb)
            }
            ACTION_OPEN_MONITOR -> openSecondMonitor(intent?.getStringExtra(EXTRA_MONITOR_DEVICE).orEmpty())
            ACTION_CLOSE_MONITOR -> closeSecondMonitor()
        }
        return START_STICKY
    }

    private fun Int.ifGreaterThanZero() = if (this > 0) this else com.southbridge.phone.protocol.Protocol.DEFAULT_TCP_PORT

    private fun autoConnectSavedOrNsd() {
        if (config.usbMode) return
        val savedHost = config.savedLanHost
        if (savedHost.isNotEmpty()) {
            val savedPort = config.savedLanPort
            val savedName = config.savedLanAdapter.ifEmpty { "Saved PC" }
            Log.i(TAG_LOG, "Auto-connecting to saved PC $savedHost:$savedPort ($savedName)")
            connectTo(
                PeerInfo(
                    host = savedHost,
                    tcpPort = savedPort,
                    manual = true,
                    addresses = listOf(savedHost),
                    name = savedName,
                ),
                force = true,
            )
            return
        }
        val firstPeer = nsd?.discoveredPeersList?.firstOrNull()
        if (firstPeer != null) {
            connectTo(firstPeer)
        }
    }

    private fun mergeAdapters(primary: List<PcAdapter>, fallback: List<PcAdapter>): List<PcAdapter> {
        val byIp = LinkedHashMap<String, PcAdapter>()
        for (item in primary + fallback) {
            if (LanNetworkHelper.isUsableLanIpv4(item.ip)) {
                byIp.putIfAbsent(item.ip, item)
            }
        }
        return byIp.values.toList()
    }

    private fun startStack() {
        val capabilities = config.enabledCapabilities()
        val ctrl = ControlSession(
            deviceId = config.deviceId,
            deviceName = config.deviceName,
            capabilities = capabilities,
            pskHex = config.pskHex,
            pairCodeProvider = { config.pairCode },
            socketBinder = { sock, host -> LanNetworkHelper.bindSocketToLan(sock, host) },
            scope = scope,
        )
        ctrl.onPaired = { psk ->
            config.pskHex = psk
            config.pairCode = ""
            _paired.value = true
        }
        ctrl.onWelcome = { connectedHost, tcpPort, adapters ->
            _linkNotice.value = ""
            savedAttemptFailed = false
            val cached = if (adapters.isNotEmpty()) adapters else config.getSavedPcAdapters()
            if (adapters.isNotEmpty()) {
                config.setSavedPcAdapters(adapters)
                _pcAdapters.value = adapters
            }
            if (
                LanNetworkHelper.isUsableLanIpv4(connectedHost) &&
                !LanNetworkHelper.isLoopbackOrLocalhost(connectedHost) &&
                !LanNetworkHelper.isHostOnUsb(connectedHost)
            ) {
                val adapterName = cached.firstOrNull { it.ip == connectedHost }?.name
                    ?: if (config.savedLanHost == connectedHost) config.savedLanAdapter else ""
                config.savedLanHost = connectedHost
                config.savedLanPort = tcpPort
                config.savedLanAdapter = adapterName
                config.manualHost = connectedHost
                config.manualPort = tcpPort
                _savedTarget.value = PcAdapter(adapterName, connectedHost)
                Log.i(TAG_LOG, "Saved last connected PC: $connectedHost:$tcpPort ($adapterName)")
            }
        }
        ctrl.onConnectAttemptFailed = { failedHost, _, bindBlockedByVpn ->
            if (failedHost == config.savedLanHost) {
                savedAttemptFailed = true
            }
            if (!config.usbMode && (bindBlockedByVpn || LanNetworkHelper.isVpnActive(this))) {
                _linkNotice.value = "Local connection blocked or timed out while VPN is active. " +
                    "Enable 'Allow local network' or split-tunnel Southbridge in your VPN app."
            }
            if (!config.usbMode && _sessionState.value != "connected" && failedHost == config.savedLanHost) {
                val discovered = nsd?.discoveredPeersList?.firstOrNull()
                if (discovered != null && discovered.addresses.any { it != failedHost }) {
                    val candidates = (listOf(failedHost) + discovered.addresses).distinct()
                    connectTo(discovered.copy(addresses = candidates), force = true)
                }
            }
        }
        ctrl.onBiometricChallenge = { nonce ->
            // Needs a live activity for the fingerprint prompt: park the
            // challenge in AuthBridge when the app is in the background.
            val handled = AuthBridge.submit(nonce) { status, signature ->
                sendBiometricResponse(status, signature)
            }
            if (!handled) {
                Log.i(TAG_LOG, "biometric challenge parked — waiting for the activity")
            }
        }
        ctrl.onTelemetry = { json ->
            if (config.serviceEnabled) {
                TelemetryBus.publish(json)
                TelemetryStore.ingest(json)
            }
        }
        ctrl.onConfig = { settings ->
            scope.launch(Dispatchers.Main.immediate) { applyRemoteModules(settings) }
        }
        ctrl.onBiometricResult = { status -> _lastBioStatus.value = status }
        ctrl.onMonitorFrame = { width, height, jpeg ->
            MonitorBus.publish(MonitorFrame(width, height, jpeg))
        }
        ctrl.onMonitorCursor = { x, y -> MonitorBus.cursor(x, y) }
        ctrl.onMonitorCtrl = { text -> MonitorBus.onControlMessage(text) }
        ctrl.onPowerResult = { text ->
            scope.launch(Dispatchers.Main) {
                val json = runCatching { org.json.JSONObject(text) }.getOrNull()
                val action = json?.optString("action").orEmpty().replaceFirstChar { it.uppercaseChar() }
                val ok = json?.optBoolean("ok") ?: false
                val error = json?.optString("error").orEmpty()
                val message = if (ok) "$action requested on the PC" else "$action failed: $error"
                Toast.makeText(this@BridgeForegroundService, message, Toast.LENGTH_SHORT).show()
            }
        }
        ctrl.onClipboard = { msgType, payload -> clipboard?.onIncoming(msgType, payload) }
        ctrl.onFile = { msgType, payload -> fileTransfer?.onIncoming(msgType, payload) }
        ctrl.onVolume = { payload -> VolumeBus.publish(payload) }
        session = ctrl
        sessionRef = ctrl
        MonitorBus.attachControl { payload -> ctrl.send(MsgType.MONITOR_CTRL, Channel.MONITOR, payload) }
        VolumeBus.attach { payload -> ctrl.send(MsgType.VOLUME_SET, Channel.CONTROL, payload) }
        var lastMonitorTouchButtons = 0
        MonitorBus.attachTouch { x, y, buttons, scroll ->
            val mirrorOrControl =
                config.modules["monitor"] == true || config.modules["monitor_control"] == true
            if (ctrl.state.value == SessionState.CONNECTED && mirrorOrControl) {
                if (scroll == 0f && buttons == lastMonitorTouchButtons) {
                    ctrl.sendMonitorTouch(MsgType.MONITOR_TOUCH, Channel.MONITOR, x, y, buttons)
                } else {
                    lastMonitorTouchButtons = buttons
                    val payload = ByteBuffer.allocate(13).order(ByteOrder.LITTLE_ENDIAN)
                        .putFloat(x)
                        .putFloat(y)
                        .put(buttons.toByte())
                        .putFloat(scroll)
                        .array()
                    ctrl.send(MsgType.MONITOR_TOUCH, Channel.MONITOR, payload)
                }
            }
        }
        AirMouseBus.attach { dx, dy, buttons, scroll ->
            if (ctrl.state.value == SessionState.CONNECTED && config.modules["imu"] == true) {
                if (scroll == 0f && (dx != 0f || dy != 0f)) {
                    // Pure relative motion is coalesced by ControlSession so Wi-Fi
                    // jitter cannot build a cursor backlog while clicks/scrolls below
                    // flush any pending delta first.
                    ctrl.sendPointerMove(MsgType.POINTER_DELTA, Channel.MOTION, dx, dy, buttons)
                } else {
                    val payload = ByteBuffer.allocate(13).order(ByteOrder.LITTLE_ENDIAN)
                        .putFloat(dx)
                        .putFloat(dy)
                        .put(buttons.toByte())
                        .putFloat(scroll)
                        .array()
                    // Keep touchpad clicks and scrolls together on the ordered control
                    // stream. Camera frames still use UDP; those bursts must not starve
                    // interactive touchpad packets.
                    ctrl.send(MsgType.POINTER_DELTA, Channel.MOTION, payload)
                }
            }
        }

        _pcAdapters.value = config.getSavedPcAdapters()
        _savedTarget.value = config.savedLanHost.takeIf { it.isNotEmpty() }?.let {
            PcAdapter(config.savedLanAdapter, it)
        }

        nsd = NsdPeerManager(
            context = this,
            myDeviceId = config.deviceId,
            myDeviceName = config.deviceName,
        ) { peer ->
            _discoveredPeers.value = nsd?.discoveredPeersList ?: emptyList()
            if (peer.adapters.isNotEmpty()) {
                _pcAdapters.value = mergeAdapters(peer.adapters, config.getSavedPcAdapters())
            }
            if (!config.usbMode && config.serviceEnabled && !manuallyDisconnected) {
                if (_sessionState.value == "connected") return@NsdPeerManager
                val savedHost = config.savedLanHost
                val currentHost = ctrl.lastServer.value?.host.orEmpty()
                val hasOnSubnetCandidate = peer.addresses.any { LanNetworkHelper.isOnLocalLanSubnet(it) }
                val currentOffSubnet = currentHost.isNotEmpty() && !LanNetworkHelper.isOnLocalLanSubnet(currentHost)
                if (savedHost.isNotEmpty() &&
                    !savedAttemptFailed &&
                    LanNetworkHelper.isOnLocalLanSubnet(savedHost) &&
                    !currentOffSubnet
                ) {
                    // Let the initial auto-connect to the on-subnet saved PC IP finish first.
                    return@NsdPeerManager
                }
                val peerKey = "${peer.tcpPort}:${peer.udpPort}:${peer.addresses.sorted().joinToString(",")}"
                val shouldSwitchImmediately = currentOffSubnet && hasOnSubnetCandidate
                val now = SystemClock.elapsedRealtime()
                if ((discoveredPeerKey != peerKey || shouldSwitchImmediately) &&
                    now - lastNsdSwitchAt >= 400L
                ) {
                    lastNsdSwitchAt = now
                    discoveredPeerKey = peerKey
                    val rawCandidates = (
                        listOfNotNull(savedHost.takeIf { it.isNotEmpty() && LanNetworkHelper.isOnLocalLanSubnet(it) }) +
                            peer.addresses
                        ).distinct()
                    val sortedCandidates = rawCandidates.sortedByDescending {
                        LanNetworkHelper.isOnLocalLanSubnet(it)
                    }
                    val targetHost = sortedCandidates.firstOrNull() ?: peer.host
                    _peerHost.value = "$targetHost:${peer.tcpPort}"
                    connectTo(peer.copy(host = targetHost, addresses = sortedCandidates))
                }
            }
        }
        nsd?.startDiscovery()

        if (config.modules["macro"] == true) startMacro(ctrl)
        if (config.modules["mic"] == true) {
            startMic(ctrl)
        }
        if (config.modules["camera"] == true) {
            startCamera()
        }
        if (config.modules["clipboard"] == true) {
            startClipboard(ctrl)
        }
        startFileTransfer(ctrl)
        _paired.value = config.isPaired
        _modules.value = config.modules
        updateForegroundTypes()
        if (config.usbMode) {
            startUsbAutoConnect()
        } else {
            autoConnectSavedOrNsd()
        }

        scope.launch {
            var prevRecv = MonitorBus.receivedFrames
            var prevDec = MonitorBus.decodedFrames
            var prevBytes = MonitorBus.receivedBytes
            var ticks = 0
            while (isActive) {
                if (!config.serviceEnabled) break
                val state = ctrl.state.value
                _sessionState.value = state.name.lowercase()
                if (state != SessionState.CONNECTED) {
                    VolumeBus.clear()
                    _linkMetrics.value = LinkMetrics()
                    if (state == SessionState.DISCONNECTED) {
                        TelemetryStore.reset()
                        _pcMicInfo.value = PcMicInfo()
                    }
                }
                if (state == SessionState.CONNECTED) {
                    val target = ctrl.lastServer.value
                    _pcMicInfo.value = ctrl.pcMicInfo.value
                    val isLoopback = target != null && LanNetworkHelper.isLoopbackOrLocalhost(target.host)
                    if (target != null && udpEndpoint != "${target.host}:${target.udpPort}") {
                        udp.open(target.host, target.udpPort, enablePingProbe = !isLoopback)
                        udpEndpoint = "${target.host}:${target.udpPort}"
                        _peerHost.value = "${target.host}:${target.tcpPort}"
                        camera?.sendCodecConfig()
                    }
                    if (target != null) {
                        val pingTick = (ticks % 2 == 0)
                        val live = if (isLoopback) {
                            if (pingTick) ctrl.sendTcpPing()
                            ctrl.tcpMetrics.value.copy(transport = "tcp", lossPct = 0)
                        } else {
                            val udpStats = udp.linkMetrics.value
                            if (udpStats.transport == "udp_blocked") {
                                if (pingTick) ctrl.sendTcpPing()
                                val tcpStats = ctrl.tcpMetrics.value
                                udpStats.copy(rttMs = tcpStats.rttMs, peakMs = tcpStats.peakMs)
                            } else {
                                udpStats
                            }
                        }
                        _linkMetrics.value = live
                        if (pingTick) {
                            ctrl.sendLinkStats(live)
                        }
                    }
                } else if (udpEndpoint.isNotEmpty()) {
                    udp.close()
                    udpEndpoint = ""
                }
                refreshNotification()
                ticks++
                if (ticks >= 10) {
                    ticks = 0
                    if (MonitorBus.running.value) {
                        val recv = MonitorBus.receivedFrames - prevRecv
                        val dec = MonitorBus.decodedFrames - prevDec
                        val bytes = MonitorBus.receivedBytes - prevBytes
                        Log.i(
                            TAG_LOG,
                            "monitor health: recv %.1f/s, decoded %.1f/s, %.2f MB/s"
                                .format(recv / 5.0, dec / 5.0, bytes / 5.0 / 1_000_000.0),
                        )
                    }
                    prevRecv = MonitorBus.receivedFrames
                    prevDec = MonitorBus.decodedFrames
                    prevBytes = MonitorBus.receivedBytes
                }
                delay(500)
            }
        }
    }

    private fun targetIsUsb(): Boolean {
        val host = _peerHost.value.substringBefore(":")
        return host == "127.0.0.1" || host == "localhost" || config.usbMode
    }

    private fun connectTo(peer: PeerInfo, force: Boolean = false) {
        val ctrl = session ?: return
        if (!force && _sessionState.value == "connected") return
        ctrl.disconnect()
        udp.close()
        udpEndpoint = ""
        val isUsb = LanNetworkHelper.isHostOnUsb(peer.host) || config.usbMode
        camera?.emitUnfragmented = isUsb
        ctrl.connect(peer)
        _peerHost.value = "${peer.host}:${peer.tcpPort}"
    }

    fun sendBiometricResponse(status: Int, signature: ByteArray?) {
        val ctrl = session ?: return
        // No signature: answer with the status byte so the PC can report why
        // (an empty payload would look like a failed signature check).
        val payload = signature ?: byteArrayOf(status.toByte())
        ctrl.send(MsgType.BIOMETRIC_RESPONSE, Channel.BIOMETRIC, payload)
        if (signature == null && status != BioStatus.OK) {
            Log.w("BridgeService", "biometric failed with status $status")
        }
    }

    /** Module settings only change while the PC control session is live. */
    fun applyModule(name: String, enabled: Boolean) {
        if (name !in AppConfig.ALL_MODULES || session?.state?.value != SessionState.CONNECTED) return
        setLocalModule(name, enabled)
        config.setModule(name, enabled)
        _modules.value = config.modules
        session?.send(
            MsgType.CONFIG,
            Channel.CONTROL,
            """{"$name":$enabled}""".toByteArray(),
        )
    }

    private fun applyRemoteModules(settings: Map<String, Boolean>) {
        if (session?.state?.value != SessionState.CONNECTED) return
        settings.forEach { (name, enabled) ->
            if (name in AppConfig.ALL_MODULES && config.modules[name] != enabled) {
                setLocalModule(name, enabled)
                config.setModule(name, enabled)
            }
        }
        _modules.value = config.modules
    }

    /** The viewer streams over monitor_stream, which stays on while either monitor module is on. */
    private fun openSecondMonitor(device: String) {
        val ctrl = session
        if (ctrl == null || ctrl.state.value != SessionState.CONNECTED) {
            MonitorBus.reportError("Connect to the PC to mirror a display.")
            return
        }
        MonitorBus.setRunning(true)
        // Empty device = auto-pick on the PC (configured display, virtual head,
        // or secondary); otherwise the display the phone chose in the picker.
        MonitorBus.control(if (device.isEmpty()) "start" else "start $device")
    }

    private fun closeSecondMonitor() {
        if (!MonitorBus.running.value) return
        MonitorBus.control("stop")
        MonitorBus.setRunning(false)
    }

    private fun setLocalModule(name: String, enabled: Boolean) {
        when (name) {
            "mic" -> if (enabled) startMic(session) else stopMic()
            "camera" -> {
                if (enabled) {
                    startCamera()
                } else {
                    // Off on purpose: no pending resume when the screen unlocks.
                    cameraTakeBack?.cancel()
                    cameraTakeBack = null
                    cameraSuspendedForLock = false
                    stopCamera()
                }
            }
            "macro" -> if (enabled) startMacro(session) else stopMacro()
            "clipboard" -> if (enabled) startClipboard(session) else stopClipboard()
            "volume" -> if (!enabled) VolumeBus.clear()
        }
        updateForegroundTypes()
    }

    /** Re-declare the foreground-service type so camera/mic types are only held when used. */
    private fun updateForegroundTypes() {
        var types = FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
        if (
            config.modules["mic"] == true &&
            checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            types = types or android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        }
        if (
            config.modules["camera"] == true &&
            checkSelfPermission(android.Manifest.permission.CAMERA) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            types = types or android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
        }
        try {
            startForeground(NOTIFICATION_ID, lastNotification, types)
        } catch (sec: SecurityException) {
            Log.w(TAG_LOG, "elevated FGS types rejected (${sec.message}); falling back to connectedDevice")
            runCatching {
                startForeground(NOTIFICATION_ID, lastNotification, FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
            }.onFailure { Log.w(TAG_LOG, "foreground fallback failed: ${it.message}") }
        } catch (exc: Exception) {
            Log.w(TAG_LOG, "foreground type update failed: ${exc.message}")
        }
    }

    private fun startMic(ctrl: ControlSession?) {
        if (mic != null || ctrl == null) return
        if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            Log.w(TAG_LOG, "record-audio permission missing — mic module not started")
            return
        }
        mic = com.southbridge.phone.audio.MicStreamModule(
            initialGain = config.micGain,
            initialNoiseSuppression = config.micNoiseSuppression,
            initialNoiseGateDb = config.micNoiseGateDb,
        ).also { module ->
            module.onFrame = { frame ->
                if (targetIsUsb() && ctrl.state.value == SessionState.CONNECTED) {
                    ctrl.send(frame.msgType, frame.channel, frame.payload)
                } else {
                    udp.send(frame)
                }
            }
            module.start()
        }
    }

    private fun applyMicGain(gain: Float) {
        val clamped = gain.coerceIn(
            AppConfig.MIN_MIC_GAIN,
            AppConfig.MAX_MIC_GAIN,
        )
        config.micGain = clamped
        mic?.gain = clamped
    }

    private fun applyMicNoise(suppression: Boolean, gateDb: Float) {
        val clamped = gateDb.coerceIn(AppConfig.MIN_NOISE_GATE_DB, AppConfig.MAX_NOISE_GATE_DB)
        config.micNoiseSuppression = suppression
        config.micNoiseGateDb = clamped
        mic?.apply {
            noiseSuppression = suppression
            noiseGateDb = clamped
        }
    }

    private fun startClipboard(ctrl: ControlSession?) {
        if (clipboard != null || ctrl == null) return
        clipboard = com.southbridge.phone.clipboard.ClipboardSyncModule(this) { msgType, payload ->
            ctrl.send(msgType, Channel.CLIPBOARD, payload)
        }.also { it.start() }
    }

    private fun stopClipboard() {
        clipboard?.destroy()
        clipboard = null
    }

    private fun startFileTransfer(ctrl: ControlSession?) {
        if (fileTransfer != null || ctrl == null) return
        fileTransfer = com.southbridge.phone.files.FileTransferModule(this) { msgType, payload ->
            // Chunks take the suspending path: dropping one would corrupt the file.
            ctrl.sendReliable(msgType, com.southbridge.phone.protocol.Channel.FILES, payload)
        }.also { module ->
            module.connectedProbe = { ctrl.state.value == SessionState.CONNECTED }
            module.start()
        }
    }

    private fun stopFileTransfer() {
        fileTransfer?.destroy()
        fileTransfer = null
    }

    private fun stopMic() {
        mic?.stop()
        mic = null
    }

    private fun startCamera(force: Boolean = false) {
        if (camera != null) return
        if (!force && keyguardLocked()) {
            // The lock screen needs the sensor for face unlock: take it back
            // either when the sensor frees up or after the yield timeout.
            cameraSuspendedForLock = true
            armCameraTakeBack()
            Log.i(TAG_LOG, "camera start deferred: keyguard locked")
            return
        }
        if (checkSelfPermission(android.Manifest.permission.CAMERA) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            Log.w(TAG_LOG, "camera permission missing — module not started")
            return
        }
        camera = com.southbridge.phone.camera.CameraStreamModule(this).also { module ->
            module.emitUnfragmented = targetIsUsb()
            module.onFrame = { frame ->
                val ctrl = session
                if (targetIsUsb() && ctrl != null && ctrl.state.value == SessionState.CONNECTED) {
                    ctrl.send(frame.msgType, frame.channel, frame.payload)
                } else {
                    udp.send(frame)
                }
            }
            // LifecycleService is a LifecycleOwner — bind CameraX to it.
            module.start(this)
        }
        Log.i(TAG_LOG, "camera started${if (force) " (forced)" else ""}")
    }

    private fun stopCamera() {
        camera?.stop()
        camera = null
        lastCameraStopAt = SystemClock.elapsedRealtime()
    }

    private fun keyguardLocked(): Boolean =
        (getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager).isKeyguardLocked

    /**
     * Lock screen up: hand the sensor to face unlock and plan the take-back,
     * so streaming continues whether face auth claims the camera or never does.
     */
    private fun yieldCameraForFaceAuth() {
        if (config.modules["camera"] != true) return
        if (camera != null) {
            cameraSuspendedForLock = true
            stopCamera()
            Log.i(TAG_LOG, "camera yielded to the lock screen")
        } else if (!cameraSuspendedForLock) {
            return
        }
        armCameraTakeBack()
    }

    private fun armCameraTakeBack() {
        cameraTakeBack?.cancel()
        cameraTakeBack = scope.launch {
            delay(CAMERA_TAKE_BACK_MS)
            if (cameraSuspendedForLock && camera == null && config.modules["camera"] == true) {
                startCamera(force = true)
                Log.i(TAG_LOG, "camera resumed after yield timeout")
            }
        }
    }

    private fun resumeCameraForced(reason: String) {
        cameraTakeBack?.cancel()
        cameraTakeBack = null
        cameraSuspendedForLock = false
        if (config.modules["camera"] == true) {
            startCamera(force = true)
            Log.i(TAG_LOG, "camera resumed — $reason")
        }
    }

    private fun resumeCameraAfterUnlock() {
        if (!cameraSuspendedForLock) {
            Log.i(TAG_LOG, "resume skipped: nothing suspended")
            return
        }
        if (config.modules["camera"] != true) {
            cameraSuspendedForLock = false
            Log.i(TAG_LOG, "resume skipped: camera module disabled")
            return
        }
        resumeCameraForced("unlocked")
    }

    private fun startMacro(ctrl: ControlSession?) {
        if (macro != null || ctrl == null) return
        macro = com.southbridge.phone.macro.MacroDeckModule(this).also { module ->
            module.onFrame = { frame -> ctrl.send(frame.msgType, frame.channel, frame.payload) }
        }
        com.southbridge.phone.macro.MacroBus.attach { id -> macro?.press(id) }
    }

    private fun stopMacro() {
        com.southbridge.phone.macro.MacroBus.detach()
        macro = null
    }

    private fun startInForeground() {
        val channelId = CHANNEL_ID
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                channelId,
                getString(R.string.notification_channel_name),
                NotificationManager.IMPORTANCE_MIN,
            ).apply {
                setShowBadge(false)
                enableLights(false)
                enableVibration(false)
            }
            manager.createNotificationChannel(channel)
        }
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, BridgeForegroundService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        notificationOpenIntent = openIntent
        notificationStopIntent = stopIntent
        lastNotification = buildNotification(openIntent, stopIntent, statusText())
        notificationText = statusText()
        startForeground(NOTIFICATION_ID, lastNotification, FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
    }

    private fun buildNotification(
        openIntent: PendingIntent,
        stopIntent: PendingIntent,
        text: String,
    ): Notification = NotificationCompat.Builder(this, CHANNEL_ID)
        .setSmallIcon(R.drawable.ic_stat_southbridge)
        .setContentTitle(getString(R.string.notification_title))
        .setContentText(text)
        .setContentIntent(openIntent)
        .setOngoing(true)
        .setPriority(NotificationCompat.PRIORITY_MIN)
        .setCategory(NotificationCompat.CATEGORY_SERVICE)
        .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
        .addAction(0, getString(R.string.notification_stop), stopIntent)
        .build()

    /** "Connected to host:port" while the PC session is live, otherwise "Waiting for PC". */
    private fun statusText(): String {
        val target = session?.lastServer?.value
        return if (session?.state?.value == SessionState.CONNECTED && target != null) {
            getString(R.string.notification_connected, "${target.host}:${target.tcpPort}")
        } else {
            getString(R.string.notification_text)
        }
    }

    /** Re-post the foreground notification when the link state changes. */
    private fun refreshNotification() {
        if (!::lastNotification.isInitialized) return
        val text = statusText()
        if (text == notificationText) return
        notificationText = text
        lastNotification = buildNotification(notificationOpenIntent, notificationStopIntent, text)
        runCatching {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .notify(NOTIFICATION_ID, lastNotification)
        }.onFailure { Log.w(TAG_LOG, "notification update failed: ${it.message}") }
    }

    private lateinit var notificationOpenIntent: PendingIntent
    private lateinit var notificationStopIntent: PendingIntent
    private var notificationText: String = ""
    private lateinit var lastNotification: Notification
    private val TAG_LOG = "BridgeService"

    override fun onDestroy() {
        runCatching { acceptServer?.close() }
        if (watchersRegistered) {
            runCatching { unregisterReceiver(lockReceiver) }
            runCatching { cameraManager.unregisterAvailabilityCallback(cameraAvailability) }
            watchersRegistered = false
        }
        cameraTakeBack?.cancel()
        mic?.stop()
        camera?.stop()
        stopClipboard()
        stopFileTransfer()
        stopMacro()
        AirMouseBus.detach()
        MonitorBus.detach()
        stopUsbAutoConnect()
        udp.close()
        sessionRef = null
        session?.disconnect()
        nsd?.stop()
        LanNetworkHelper.stopMonitoring()
        locks.release()
        scope.cancel()
        runCatching { stopForeground(STOP_FOREGROUND_REMOVE) }
        resetLiveState()
        super.onDestroy()
    }

    companion object {
        const val CHANNEL_ID = "southbridge_link"
        const val NOTIFICATION_ID = 42
        const val ACTION_STOP = "com.southbridge.phone.STOP"
        const val ACTION_CONNECT = "com.southbridge.phone.CONNECT"
        const val ACTION_DISCONNECT = "com.southbridge.phone.DISCONNECT"
        const val ACTION_CONNECT_USB = "com.southbridge.phone.USB"
        const val USB_PORT = 8715
        const val ACTION_CONNECT_MANUAL = "com.southbridge.phone.MANUAL"
        const val EXTRA_HOST = "host"
        const val EXTRA_PORT = "port"
        const val ACTION_SET_MODULE = "com.southbridge.phone.SET_MODULE"
        const val ACTION_CLIP_PROBE = "com.southbridge.phone.CLIP_PROBE"
        const val EXTRA_MODULE_NAME = "module_name"
        const val EXTRA_MODULE_ENABLED = "module_enabled"
        const val ACTION_SET_MIC_GAIN = "com.southbridge.phone.SET_MIC_GAIN"
        const val EXTRA_MIC_GAIN = "mic_gain"
        const val ACTION_SET_MIC_NOISE = "com.southbridge.phone.SET_MIC_NOISE"
        const val EXTRA_MIC_NOISE = "mic_noise_suppression"
        const val EXTRA_MIC_GATE_DB = "mic_noise_gate_db"
        const val ACTION_OPEN_MONITOR = "com.southbridge.phone.OPEN_MONITOR"
        const val ACTION_CLOSE_MONITOR = "com.southbridge.phone.CLOSE_MONITOR"
        const val EXTRA_MONITOR_DEVICE = "monitor_device"

        /** Live session for static entry points (power send happens outside the service). */
        @Volatile
        private var sessionRef: ControlSession? = null

        /** How long face unlock keeps the sensor before we take it back anyway. */
        private const val CAMERA_TAKE_BACK_MS = 4_000L

        /** Window where a "sensor free" callback is our own release, not face auth finishing. */
        private const val OWN_CAMERA_RELEASE_GUARD_MS = 800L

        private const val FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE =
            android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE

        private const val ACTION_SET_MODE = "com.southbridge.phone.ACTION_SET_MODE"
        private const val EXTRA_USB_MODE = "usb_mode"

        val _lastBioStatus = MutableStateFlow<Int?>(null)

        private val _sessionState = MutableStateFlow("idle")
        val sessionState: StateFlow<String> = _sessionState

        private val _peerHost = MutableStateFlow("")
        val peerHost: StateFlow<String> = _peerHost

        private val _discoveredPeers = MutableStateFlow<List<PeerInfo>>(emptyList())
        val discoveredPeers: StateFlow<List<PeerInfo>> = _discoveredPeers

        private val _pcAdapters = MutableStateFlow<List<PcAdapter>>(emptyList())
        val pcAdapters: StateFlow<List<PcAdapter>> = _pcAdapters

        private val _savedTarget = MutableStateFlow<PcAdapter?>(null)
        val savedTarget: StateFlow<PcAdapter?> = _savedTarget

        private val _linkNotice = MutableStateFlow("")
        val linkNotice: StateFlow<String> = _linkNotice

        private val _paired = MutableStateFlow(false)
        val paired: StateFlow<Boolean> = _paired

        private val _linkMetrics = MutableStateFlow(LinkMetrics())
        val linkMetrics: StateFlow<LinkMetrics> = _linkMetrics

        private val _pcMicInfo = MutableStateFlow(PcMicInfo())
        val pcMicInfo: StateFlow<PcMicInfo> = _pcMicInfo

        private val _modules = MutableStateFlow(
            mapOf(
                "imu" to true,
                "camera" to false,
                "mic" to false,
                "macro" to true,
                "biometric" to true,
                "monitor" to false,
                "clipboard" to true,
            ),
        )
        val modules: StateFlow<Map<String, Boolean>> = _modules

        fun resetLiveState() {
            _sessionState.value = "disconnected"
            _peerHost.value = ""
            _linkNotice.value = ""
            _linkMetrics.value = LinkMetrics()
            _pcMicInfo.value = PcMicInfo()
            VolumeBus.clear()
            TelemetryStore.reset()
            MonitorBus.setRunning(false)
        }

        fun start(context: Context) {
            if (!AppConfig(context).serviceEnabled) {
                resetLiveState()
                return
            }
            val intent = Intent(context, BridgeForegroundService::class.java)
            runCatching {
                androidx.core.content.ContextCompat.startForegroundService(context, intent)
            }.onFailure { exc ->
                Log.w("BridgeService", "startForegroundService failed: ${exc.message}")
            }
        }

        fun stop(context: Context) {
            resetLiveState()
            runCatching {
                context.stopService(Intent(context, BridgeForegroundService::class.java))
            }
        }

        fun connect(context: Context) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java).setAction(ACTION_CONNECT)
            runCatching {
                androidx.core.content.ContextCompat.startForegroundService(context, intent)
            }.onFailure { exc ->
                Log.w("BridgeService", "connect failed: ${exc.message}")
            }
        }

        fun disconnectLink(context: Context) {
            if (!AppConfig(context).serviceEnabled) {
                stop(context)
                return
            }
            val intent = Intent(context, BridgeForegroundService::class.java).setAction(ACTION_DISCONNECT)
            runCatching { context.startService(intent) }
        }

        fun connectUsb(context: Context) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_CONNECT_USB)
            context.startService(intent)
        }

        fun setConnectionMode(context: Context, usbMode: Boolean) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_SET_MODE)
                .putExtra(EXTRA_USB_MODE, usbMode)
            context.startService(intent)
        }

        fun connectManual(context: Context, host: String, port: Int) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_CONNECT_MANUAL)
                .putExtra(EXTRA_HOST, host)
                .putExtra(EXTRA_PORT, port)
            context.startService(intent)
        }

        fun setModule(context: Context, name: String, enabled: Boolean) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_SET_MODULE)
                .putExtra(EXTRA_MODULE_NAME, name)
                .putExtra(EXTRA_MODULE_ENABLED, enabled)
            context.startService(intent)
        }

        fun setMicGain(context: Context, gain: Float) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_SET_MIC_GAIN)
                .putExtra(EXTRA_MIC_GAIN, gain)
            context.startService(intent)
        }

        fun setMicNoise(context: Context, suppression: Boolean, gateDb: Float) {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_SET_MIC_NOISE)
                .putExtra(EXTRA_MIC_NOISE, suppression)
                .putExtra(EXTRA_MIC_GATE_DB, gateDb)
            context.startService(intent)
        }

        fun openSecondMonitor(context: Context, device: String = "") {
            if (!AppConfig(context).serviceEnabled) return
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_OPEN_MONITOR)
                .putExtra(EXTRA_MONITOR_DEVICE, device)
            context.startService(intent)
        }

        /**
         * One signed power action for the PC. The fingerprint prompt ran in the
         * activity; here the JSON just rides the control channel.
         */
        fun sendPower(action: String, ts: Long, sigHex: String) {
            val ctrl = sessionRef
            if (ctrl == null || ctrl.state.value != SessionState.CONNECTED) {
                Log.w("BridgeService", "power $action dropped: no session")
                return
            }
            val payload = org.json.JSONObject()
                .put("action", action)
                .put("ts", ts)
                .put("sig", sigHex)
                .toString()
                .toByteArray()
            ctrl.send(MsgType.POWER, Channel.POWER, payload)
        }

        fun closeSecondMonitor(context: Context) {
            val intent = Intent(context, BridgeForegroundService::class.java)
                .setAction(ACTION_CLOSE_MONITOR)
            context.startService(intent)
        }

        /**
         * Mirror the text box onto the PC. The payload is the field's full
         * text (any language the phone keyboard produces); the daemon types
         * only the difference into the focused control.
         */
        fun sendKeystrokes(text: String) {
            val ctrl = sessionRef
            if (ctrl == null || ctrl.state.value != SessionState.CONNECTED) return
            ctrl.send(MsgType.KEYSTROKES, Channel.CONTROL, text.toByteArray(Charsets.UTF_8))
        }
    }
}

object AirMouseBus {
    @Volatile
    private var listener: ((Float, Float, Int, Float) -> Unit)? = null

    // Buttons the UI is holding down: every delta, click and scroll frame
    // carries them, because the PC reads the byte as held *state* - press and
    // release happen on the edges, so a held button drags across moves and
    // never re-clicks.
    @Volatile
    private var held = 0

    fun attach(onPointer: (Float, Float, Int, Float) -> Unit) {
        listener = onPointer
    }

    fun detach() {
        listener = null
        held = 0
    }

    fun move(dx: Float, dy: Float) = listener?.invoke(dx, dy, held, 0f)

    fun click(button: Int) {
        android.util.Log.d("AirMouseBus", "click b=$button")
        listener?.invoke(0f, 0f, held or button, 0f)
        listener?.invoke(0f, 0f, held, 0f)
    }

    fun scroll(amount: Float) {
        android.util.Log.d("AirMouseBus", "scroll s=$amount")
        listener?.invoke(0f, 0f, held, amount)
    }

    /** Press or release a button from a press-and-hold button in the UI. */
    fun hold(button: Int, on: Boolean) {
        held = if (on) held or button else held and button.inv()
        android.util.Log.d("AirMouseBus", "hold b=$held on=$on")
        listener?.invoke(0f, 0f, held, 0f)
    }
}

object TelemetryBus {
    private val _latest = MutableStateFlow<String?>(null)
    val latest: StateFlow<String?> = _latest

    fun publish(json: String) {
        _latest.value = json
    }
}
