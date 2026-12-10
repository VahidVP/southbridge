package com.southbridge.phone.net

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.util.Log
import androidx.annotation.RequiresApi
import com.southbridge.phone.protocol.Protocol
import java.net.NetworkInterface
import java.util.ArrayDeque
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

class NsdPeerManager(
    context: Context,
    private val myDeviceId: String = "",
    private val myDeviceName: String = "",
    private val onPeerResolved: (PeerInfo) -> Unit,
) {
    private companion object {
        const val TAG = "NsdPeerManager"
        const val SERVICE_TYPE = "_southbridge._tcp."
        const val RESOLVE_TIMEOUT_MS = 4_000L
    }

    private val appContext = context.applicationContext
    private val nsdManager = appContext.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val wifiManager = appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
    private val discovered = ConcurrentHashMap<String, NsdServiceInfo>()
    private val resolvedPeers = ConcurrentHashMap<String, PeerInfo>()
    private val _peers = MutableStateFlow<List<String>>(emptyList())
    val peers: StateFlow<List<String>> = _peers
    val discoveredPeersList: List<PeerInfo> get() = resolvedPeers.values.toList()

    private var registrationListener: NsdManager.RegistrationListener? = null
    private var discoveryListener: NsdManager.DiscoveryListener? = null
    private var multicastLock: WifiManager.MulticastLock? = null

    private val resolveLock = Any()
    private val resolveQueue = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private var resolveGeneration = 0L
    private var resolveTimeoutTask: ScheduledFuture<*>? = null
    private val resolveScheduler: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor()

    private val serviceCallbacks = ConcurrentHashMap<String, NsdManager.ServiceInfoCallback>()

    fun registerService(deviceId: String, deviceName: String, tcpPort: Int, udpPort: Int, caps: String) {
        val info = NsdServiceInfo().apply {
            serviceName = deviceName
            serviceType = SERVICE_TYPE
            setAttribute("ver", "1")
            setAttribute("udp", udpPort.toString())
            setAttribute("dev", deviceId)
            setAttribute("caps", caps)
            port = tcpPort
        }
        val listener = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(s: NsdServiceInfo) {
                Log.i(TAG, "registered ${s.serviceName}")
            }

            override fun onRegistrationFailed(s: NsdServiceInfo, errorCode: Int) {
                Log.w(TAG, "register failed: $errorCode")
            }

            override fun onServiceUnregistered(s: NsdServiceInfo) = Unit

            override fun onUnregistrationFailed(s: NsdServiceInfo, errorCode: Int) = Unit
        }
        registrationListener = listener
        nsdManager.registerService(info, NsdManager.PROTOCOL_DNS_SD, listener)
    }

    fun startDiscovery() {
        if (discoveryListener != null) return
        runCatching {
            if (multicastLock == null) {
                multicastLock = wifiManager?.createMulticastLock("southbridge:nsd")?.apply {
                    setReferenceCounted(false)
                }
            }
            if (multicastLock?.isHeld == false) {
                multicastLock?.acquire()
            }
        }.onFailure { Log.w(TAG, "multicast lock skipped: ${it.message}") }

        val listener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(serviceType: String) {
                Log.i(TAG, "discovery started")
            }

            override fun onServiceFound(found: NsdServiceInfo) {
                if (found.serviceType != SERVICE_TYPE && !found.serviceType.startsWith(SERVICE_TYPE)) return
                if (myDeviceName.isNotEmpty() && found.serviceName.equals(myDeviceName, ignoreCase = true)) {
                    Log.d(TAG, "ignoring own service advertisement ${found.serviceName}")
                    return
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    registerInfoCallbackApi34(found)
                } else {
                    enqueueResolveLegacy(found)
                }
            }

            override fun onServiceLost(found: NsdServiceInfo) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    serviceCallbacks.remove(found.serviceName)?.let { cb ->
                        runCatching { nsdManager.unregisterServiceInfoCallback(cb) }
                    }
                }
                discovered.remove(found.serviceName)
                resolvedPeers.remove(found.serviceName)
                _peers.value = discovered.keys.sorted()
            }

            override fun onDiscoveryStopped(serviceType: String) = Unit

            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w(TAG, "discovery start failed: $errorCode")
            }

            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) = Unit
        }
        discoveryListener = listener
        nsdManager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, listener)
    }

    @RequiresApi(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    private fun registerInfoCallbackApi34(found: NsdServiceInfo) {
        val key = found.serviceName
        serviceCallbacks.remove(key)?.let { old ->
            runCatching { nsdManager.unregisterServiceInfoCallback(old) }
        }
        val callback = object : NsdManager.ServiceInfoCallback {
            override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {
                Log.w(TAG, "serviceInfoCallback registration failed for $key: $errorCode")
            }

            override fun onServiceUpdated(serviceInfo: NsdServiceInfo) {
                handleResolvedService(serviceInfo)
            }

            override fun onServiceLost() {
                serviceCallbacks.remove(key)
                discovered.remove(key)
                resolvedPeers.remove(key)
                _peers.value = discovered.keys.sorted()
            }

            override fun onServiceInfoCallbackUnregistered() = Unit
        }
        serviceCallbacks[key] = callback
        runCatching {
            nsdManager.registerServiceInfoCallback(found, resolveScheduler, callback)
        }.onFailure {
            serviceCallbacks.remove(key)
            Log.w(TAG, "registerServiceInfoCallback failed: ${it.message}")
        }
    }

    private fun enqueueResolveLegacy(found: NsdServiceInfo) {
        synchronized(resolveLock) {
            if (resolveQueue.none { it.serviceName == found.serviceName }) {
                resolveQueue.addLast(found)
            }
            if (!resolving) {
                startNextResolveLocked()
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun startNextResolveLocked() {
        val next = resolveQueue.pollFirst() ?: run {
            resolving = false
            return
        }
        resolving = true
        val gen = ++resolveGeneration
        resolveTimeoutTask?.cancel(false)
        resolveTimeoutTask = resolveScheduler.schedule(
            {
                synchronized(resolveLock) {
                    if (resolving && resolveGeneration == gen) {
                        Log.w(TAG, "resolve timed out for ${next.serviceName}; advancing queue")
                        resolving = false
                        startNextResolveLocked()
                    }
                }
            },
            RESOLVE_TIMEOUT_MS,
            TimeUnit.MILLISECONDS,
        )

        runCatching {
            nsdManager.resolveService(next, object : NsdManager.ResolveListener {
                override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                    Log.w(TAG, "resolve failed for ${serviceInfo.serviceName}: $errorCode")
                    synchronized(resolveLock) {
                        if (resolveGeneration != gen) return
                        resolveTimeoutTask?.cancel(false)
                        resolving = false
                    }
                    if (errorCode == NsdManager.FAILURE_ALREADY_ACTIVE) {
                        resolveScheduler.schedule(
                            {
                                synchronized(resolveLock) {
                                    if (!resolving) startNextResolveLocked()
                                }
                            },
                            250L,
                            TimeUnit.MILLISECONDS,
                        )
                    } else {
                        synchronized(resolveLock) {
                            if (!resolving) startNextResolveLocked()
                        }
                    }
                }

                override fun onServiceResolved(resolved: NsdServiceInfo) {
                    synchronized(resolveLock) {
                        if (resolveGeneration == gen) {
                            resolveTimeoutTask?.cancel(false)
                            resolving = false
                            startNextResolveLocked()
                        }
                    }
                    handleResolvedService(resolved)
                }
            })
        }.onFailure { exc ->
            Log.w(TAG, "resolveService threw: ${exc.message}")
            synchronized(resolveLock) {
                if (resolveGeneration == gen) {
                    resolveTimeoutTask?.cancel(false)
                    resolving = false
                    startNextResolveLocked()
                }
            }
        }
    }

    private fun handleResolvedService(resolved: NsdServiceInfo) {
        val attrs = resolved.attributes
        val remoteDev = attrString(attrs, "dev")
        if (myDeviceId.isNotEmpty() && remoteDev == myDeviceId) {
            Log.d(TAG, "ignoring own deviceId $remoteDev")
            return
        }

        val nicsRaw = attrString(attrs, "nics")
        val txtAdapters = LanNetworkHelper.parseNicsTxt(nicsRaw)
        val adapterByIp = LinkedHashMap<String, PcAdapter>()
        for (adapter in txtAdapters) {
            if (!isOwnIp(adapter.ip)) {
                adapterByIp[adapter.ip] = adapter
            }
        }

        val resolvedIps = mutableListOf<String>()
        @Suppress("DEPRECATION")
        resolved.host?.hostAddress?.let { resolvedIps.add(it) }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            runCatching {
                resolved.hostAddresses.forEach { addr ->
                    addr.hostAddress?.let { resolvedIps.add(it) }
                }
            }
        }
        for (rawIp in resolvedIps) {
            val cleanIp = rawIp.substringBefore('%').trim()
            if (LanNetworkHelper.isUsableLanIpv4(cleanIp) && !isOwnIp(cleanIp)) {
                adapterByIp.putIfAbsent(cleanIp, PcAdapter(name = "LAN", ip = cleanIp))
            }
        }

        val sortedAdapters = adapterByIp.values
            .sortedByDescending { addressScore(it.ip) }
        val candidates = sortedAdapters.map { it.ip }
        val host = candidates.firstOrNull() ?: return
        if (resolved.port <= 0) return

        val udpPort = attrString(attrs, "udp").toIntOrNull() ?: Protocol.DEFAULT_UDP_PORT
        discovered[resolved.serviceName] = resolved
        val peerInfo = PeerInfo(
            host = host,
            tcpPort = resolved.port,
            udpPort = udpPort,
            addresses = candidates,
            name = resolved.serviceName,
            adapters = sortedAdapters,
        )
        resolvedPeers[resolved.serviceName] = peerInfo
        _peers.value = discovered.keys.sorted()
        onPeerResolved(peerInfo)
        Log.i(TAG, "peer ${resolved.serviceName} -> $host:${resolved.port} adapters=${sortedAdapters.size}")
    }

    private fun attrString(attrs: Map<String, ByteArray>?, key: String): String {
        val raw = attrs?.get(key) ?: return ""
        return String(raw, Charsets.UTF_8)
    }

    fun stop() {
        synchronized(resolveLock) {
            resolveQueue.clear()
            resolveTimeoutTask?.cancel(false)
            resolving = false
            resolveGeneration++
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            serviceCallbacks.values.forEach { cb ->
                runCatching { nsdManager.unregisterServiceInfoCallback(cb) }
            }
            serviceCallbacks.clear()
        }
        discoveryListener?.let { runCatching { nsdManager.stopServiceDiscovery(it) } }
        registrationListener?.let { runCatching { nsdManager.unregisterService(it) } }
        discoveryListener = null
        registrationListener = null
        runCatching {
            if (multicastLock?.isHeld == true) multicastLock?.release()
        }
        runCatching { resolveScheduler.shutdownNow() }
    }

    private fun isOwnIp(host: String): Boolean {
        return runCatching {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return false
            while (interfaces.hasMoreElements()) {
                val iface = interfaces.nextElement()
                val addrs = iface.inetAddresses
                while (addrs.hasMoreElements()) {
                    if (addrs.nextElement().hostAddress == host) return true
                }
            }
            false
        }.getOrDefault(false)
    }

    private fun addressScore(host: String): Int {
        if (!LanNetworkHelper.isUsableLanIpv4(host)) return -100
        return when {
            LanNetworkHelper.isOnLocalLanSubnet(host) -> 100
            host.startsWith("192.168.") -> 70
            host.startsWith("10.") -> 60
            isPrivate172(host) -> 50
            else -> 10
        }
    }

    private fun isPrivate172(ip: String): Boolean {
        val o = LanNetworkHelper.ipv4Octets(ip) ?: return false
        return o[0] == 172 && o[1] in 16..31
    }
}
