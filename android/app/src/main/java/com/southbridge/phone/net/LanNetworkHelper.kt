package com.southbridge.phone.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Log
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONArray
import org.json.JSONObject

data class PcAdapter(
    val name: String,
    val ip: String,
)

enum class BindResult {
    SKIPPED,
    BOUND,
    NO_LAN_NETWORK,
    EPERM_BLOCKED,
    FAILED,
}

object LanNetworkHelper {
    private const val TAG = "LanNetworkHelper"

    private val wifiNetworks = ConcurrentHashMap<Network, LinkProperties>()
    private val ethernetNetworks = ConcurrentHashMap<Network, LinkProperties>()

    private val _localWifiIp = MutableStateFlow("")
    val localWifiIp: StateFlow<String> = _localWifiIp

    @Volatile
    private var started = false
    private var appContext: Context? = null
    private var wifiCallback: ConnectivityManager.NetworkCallback? = null
    private var ethCallback: ConnectivityManager.NetworkCallback? = null

    fun startMonitoring(context: Context) {
        if (started) return
        val app = context.applicationContext
        val cm = app.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
        appContext = app
        started = true

        val wifiReq = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
            .build()
        val ethReq = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET)
            .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
            .build()

        val wCb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                cm.getLinkProperties(network)?.let { wifiNetworks[network] = it }
                refreshLocalWifiIp()
            }

            override fun onLinkPropertiesChanged(network: Network, linkProperties: LinkProperties) {
                wifiNetworks[network] = linkProperties
                refreshLocalWifiIp()
            }

            override fun onLost(network: Network) {
                wifiNetworks.remove(network)
                refreshLocalWifiIp()
            }
        }

        val eCb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                cm.getLinkProperties(network)?.let { ethernetNetworks[network] = it }
            }

            override fun onLinkPropertiesChanged(network: Network, linkProperties: LinkProperties) {
                ethernetNetworks[network] = linkProperties
            }

            override fun onLost(network: Network) {
                ethernetNetworks.remove(network)
            }
        }

        wifiCallback = wCb
        ethCallback = eCb
        runCatching { cm.registerNetworkCallback(wifiReq, wCb) }
            .onFailure { Log.w(TAG, "wifi network callback failed: ${it.message}") }
        runCatching { cm.registerNetworkCallback(ethReq, eCb) }
            .onFailure { Log.w(TAG, "eth network callback failed: ${it.message}") }
        refreshLocalWifiIp()
    }

    fun stopMonitoring() {
        val app = appContext
        val cm = app?.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        if (cm != null) {
            wifiCallback?.let { runCatching { cm.unregisterNetworkCallback(it) } }
            ethCallback?.let { runCatching { cm.unregisterNetworkCallback(it) } }
        }
        wifiCallback = null
        ethCallback = null
        wifiNetworks.clear()
        ethernetNetworks.clear()
        started = false
        appContext = null
    }

    private fun refreshLocalWifiIp() {
        _localWifiIp.value = getPhoneWifiIpv4()
    }

    fun getPhoneWifiIpv4(): String {
        for (lp in wifiNetworks.values) {
            for (la in lp.linkAddresses) {
                val addr = la.address
                if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                    val host = addr.hostAddress
                    if (host != null && isUsableLanIpv4(host)) return host
                }
            }
        }
        for (lp in ethernetNetworks.values) {
            for (la in lp.linkAddresses) {
                val addr = la.address
                if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                    val host = addr.hostAddress
                    if (host != null && isUsableLanIpv4(host)) return host
                }
            }
        }
        return runCatching {
            val ifaces = NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
            val lanIfaces = ifaces.filter { iface ->
                val n = iface.name.lowercase()
                n.startsWith("wlan") || n.startsWith("eth") || n.startsWith("ap") || n.startsWith("swlan")
            }
            for (iface in lanIfaces) {
                for (addr in iface.inetAddresses.toList().filterIsInstance<Inet4Address>()) {
                    val host = addr.hostAddress ?: continue
                    if (isUsableLanIpv4(host)) return@runCatching host
                }
            }
            ""
        }.getOrDefault("")
    }

    fun getLocalWifiSubnets(): List<Pair<String, Int>> {
        val out = mutableListOf<Pair<String, Int>>()
        for (lp in wifiNetworks.values + ethernetNetworks.values) {
            for (la in lp.linkAddresses) {
                val addr = la.address
                if (addr is Inet4Address) {
                    val host = addr.hostAddress
                    if (host != null && isUsableLanIpv4(host)) {
                        out.add(host to la.prefixLength)
                    }
                }
            }
        }
        return out
    }

    fun isOnLocalLanSubnet(targetIp: String): Boolean {
        if (!isUsableLanIpv4(targetIp)) return false
        val subnets = getLocalWifiSubnets()
        if (subnets.isNotEmpty()) {
            return subnets.any { (localIp, prefix) -> isInSubnet(targetIp, localIp, prefix) }
        }
        val wifiIp = getPhoneWifiIpv4()
        if (wifiIp.isEmpty()) return false
        return isInSubnet(targetIp, wifiIp, 24)
    }

    fun findBestLanNetwork(targetIp: String): Network? {
        val candidates = wifiNetworks.entries.toList() + ethernetNetworks.entries.toList()
        for ((net, lp) in candidates) {
            for (la in lp.linkAddresses) {
                val addr = la.address
                if (addr is Inet4Address) {
                    val localIp = addr.hostAddress ?: continue
                    if (isInSubnet(targetIp, localIp, la.prefixLength)) {
                        return net
                    }
                }
            }
        }
        return wifiNetworks.keys.firstOrNull() ?: ethernetNetworks.keys.firstOrNull()
    }

    fun bindSocketToLan(socket: Socket, targetHost: String): BindResult {
        if (isLoopbackOrLocalhost(targetHost) || isHostOnUsb(targetHost) || !isUsableLanIpv4(targetHost)) {
            return BindResult.SKIPPED
        }
        val net = findBestLanNetwork(targetHost) ?: return BindResult.NO_LAN_NETWORK
        return try {
            net.bindSocket(socket)
            BindResult.BOUND
        } catch (exc: Exception) {
            val msg = exc.message.orEmpty()
            Log.w(TAG, "TCP bindSocket($targetHost) failed: $msg")
            if (exc is SecurityException || msg.contains("EPERM", ignoreCase = true) ||
                msg.contains("Operation not permitted", ignoreCase = true)
            ) {
                BindResult.EPERM_BLOCKED
            } else {
                BindResult.FAILED
            }
        }
    }

    fun bindDatagramSocketToLan(socket: DatagramSocket, targetHost: String): BindResult {
        if (isLoopbackOrLocalhost(targetHost) || isHostOnUsb(targetHost) || !isUsableLanIpv4(targetHost)) {
            return BindResult.SKIPPED
        }
        val net = findBestLanNetwork(targetHost) ?: return BindResult.NO_LAN_NETWORK
        return try {
            net.bindSocket(socket)
            BindResult.BOUND
        } catch (exc: Exception) {
            val msg = exc.message.orEmpty()
            Log.w(TAG, "UDP bindSocket($targetHost) failed: $msg")
            if (exc is SecurityException || msg.contains("EPERM", ignoreCase = true) ||
                msg.contains("Operation not permitted", ignoreCase = true)
            ) {
                BindResult.EPERM_BLOCKED
            } else {
                BindResult.FAILED
            }
        }
    }

    fun isVpnActive(context: Context): Boolean {
        val cm = context.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        if (cm != null) {
            val active = cm.activeNetwork
            val caps = if (active != null) cm.getNetworkCapabilities(active) else null
            if (caps?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true) return true
        }
        return runCatching {
            val ifaces = NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
            ifaces.any { iface ->
                iface.isUp && (iface.name.startsWith("tun") || iface.name.startsWith("ppp") || iface.name.startsWith("wg")) &&
                    iface.inetAddresses.toList().any { it is Inet4Address && !it.isLoopbackAddress }
            }
        }.getOrDefault(false)
    }

    fun isHostOnUsb(peerHost: String): Boolean {
        if (peerHost.isBlank()) return false
        val ip = peerHost.substringBefore(":")
        if (isLoopbackOrLocalhost(ip)) return true
        return runCatching {
            val ifaces = NetworkInterface.getNetworkInterfaces()?.toList() ?: return false
            for (iface in ifaces) {
                val name = iface.name.lowercase()
                if (name.contains("rndis") || name.contains("usb") || name.contains("ncm")) {
                    for (addr in iface.inetAddresses.toList()) {
                        if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                            val ifaceIp = addr.hostAddress ?: continue
                            val prefix = ifaceIp.substringBeforeLast(".")
                            if (ip.startsWith("$prefix.")) return true
                        }
                    }
                }
            }
            false
        }.getOrDefault(false)
    }

    fun isLoopbackOrLocalhost(host: String): Boolean {
        val h = host.trim().lowercase().substringBefore(":")
        return h == "localhost" || h == "::1" || h.startsWith("127.")
    }

    fun ipv4Octets(ip: String): IntArray? {
        val trimmed = ip.trim()
        val parts = trimmed.split(".")
        if (parts.size != 4) return null
        val out = IntArray(4)
        for (i in 0 until 4) {
            val part = parts[i]
            if (part.isEmpty() || part.length > 3 || !part.all { it in '0'..'9' }) return null
            val v = part.toIntOrNull() ?: return null
            if (v !in 0..255) return null
            out[i] = v
        }
        return out
    }

    fun isUsableLanIpv4(ip: String): Boolean {
        val o = ipv4Octets(ip) ?: return false
        val a = o[0]
        val b = o[1]
        if (a == 0 || a == 127 || a >= 224) return false
        if (a == 169 && b == 254) return false // APIPA / link-local
        if (a == 100 && b in 64..127) return false // CGNAT / ExpressVPN / Tailscale
        if (a == 198 && b in 18..19) return false // benchmark / fake-ip VPN pools
        return true
    }

    fun isInSubnet(targetIp: String, localIp: String, prefixLength: Int): Boolean {
        val t = ipv4Octets(targetIp) ?: return false
        val l = ipv4Octets(localIp) ?: return false
        if (prefixLength <= 0) return true
        val bits = prefixLength.coerceAtMost(32)
        val mask = if (bits == 32) -1 else (-1 shl (32 - bits))
        val ti = (t[0] shl 24) or (t[1] shl 16) or (t[2] shl 8) or t[3]
        val li = (l[0] shl 24) or (l[1] shl 16) or (l[2] shl 8) or l[3]
        return (ti and mask) == (li and mask)
    }

    fun parseNicsTxt(raw: String): List<PcAdapter> {
        if (raw.isBlank()) return emptyList()
        val seen = LinkedHashSet<String>()
        val out = mutableListOf<PcAdapter>()
        for (entry in raw.split("|")) {
            val eq = entry.indexOf('=')
            if (eq <= 0) continue
            val ip = entry.substring(0, eq).trim()
            val name = entry.substring(eq + 1).trim().ifEmpty { "LAN" }
            if (isUsableLanIpv4(ip) && seen.add(ip)) {
                out.add(PcAdapter(name = name, ip = ip))
            }
        }
        return out
    }

    fun encodeAdaptersJson(adapters: List<PcAdapter>): String {
        val arr = JSONArray()
        for (adapter in adapters) {
            if (!isUsableLanIpv4(adapter.ip)) continue
            arr.put(JSONObject().put("name", adapter.name).put("ip", adapter.ip))
        }
        return arr.toString()
    }

    fun parseAdaptersJson(raw: String): List<PcAdapter> {
        if (raw.isBlank()) return emptyList()
        return runCatching {
            val arr = JSONArray(raw)
            val seen = LinkedHashSet<String>()
            val out = mutableListOf<PcAdapter>()
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val ip = obj.optString("ip", "").trim()
                val name = obj.optString("name", "").trim().ifEmpty { "LAN" }
                if (isUsableLanIpv4(ip) && seen.add(ip)) {
                    out.add(PcAdapter(name = name, ip = ip))
                }
            }
            out
        }.getOrDefault(emptyList())
    }
}
