package com.southbridge.phone.config

import android.content.Context
import android.content.SharedPreferences
import com.southbridge.phone.net.LanNetworkHelper
import com.southbridge.phone.net.PcAdapter
import java.util.UUID

class AppConfig(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("southbridge", Context.MODE_PRIVATE)

    val deviceId: String
        get() = prefs.getString(KEY_DEVICE_ID, null) ?: UUID.randomUUID().toString().also {
            prefs.edit().putString(KEY_DEVICE_ID, it).apply()
        }

    var deviceName: String
        get() = prefs.getString(KEY_DEVICE_NAME, "Android") ?: "Android"
        set(value) = prefs.edit().putString(KEY_DEVICE_NAME, value).apply()

    var pskHex: String
        get() = prefs.getString(KEY_PSK, "") ?: ""
        set(value) = prefs.edit().putString(KEY_PSK, value).apply()

    var pairCode: String
        get() = prefs.getString(KEY_PAIR_CODE, "") ?: ""
        set(value) = prefs.edit().putString(KEY_PAIR_CODE, value).apply()

    val isPaired: Boolean
        get() = pskHex.isNotBlank()

    var serviceEnabled: Boolean
        get() = prefs.getBoolean(KEY_SERVICE_ENABLED, true)
        set(value) = prefs.edit().putBoolean(KEY_SERVICE_ENABLED, value).apply()

    var manualHost: String
        get() = prefs.getString(KEY_MANUAL_HOST, "") ?: ""
        set(value) = prefs.edit().putString(KEY_MANUAL_HOST, value).apply()

    var manualPort: Int
        get() = prefs.getInt(KEY_MANUAL_PORT, 8710)
        set(value) = prefs.edit().putInt(KEY_MANUAL_PORT, value).apply()

    /** Last successfully connected non-USB LAN PC IP (auto-connected on launch in Wi-Fi mode). */
    var savedLanHost: String
        get() {
            val saved = prefs.getString(KEY_SAVED_LAN_HOST, "")?.trim().orEmpty()
            if (LanNetworkHelper.isUsableLanIpv4(saved) && !LanNetworkHelper.isLoopbackOrLocalhost(saved)) {
                return saved
            }
            val legacy = manualHost.trim()
            return if (
                LanNetworkHelper.isUsableLanIpv4(legacy) &&
                !LanNetworkHelper.isLoopbackOrLocalhost(legacy) &&
                !LanNetworkHelper.isHostOnUsb(legacy)
            ) {
                legacy
            } else {
                ""
            }
        }
        set(value) = prefs.edit().putString(KEY_SAVED_LAN_HOST, value.trim()).apply()

    var savedLanPort: Int
        get() {
            val p = prefs.getInt(KEY_SAVED_LAN_PORT, 0)
            if (p > 0) return p
            return manualPort.takeIf { it > 0 && it != 8715 } ?: 8710
        }
        set(value) = prefs.edit().putInt(KEY_SAVED_LAN_PORT, if (value > 0) value else 8710).apply()

    var savedLanAdapter: String
        get() = prefs.getString(KEY_SAVED_LAN_ADAPTER, "") ?: ""
        set(value) = prefs.edit().putString(KEY_SAVED_LAN_ADAPTER, value.trim()).apply()

    fun getSavedPcAdapters(): List<PcAdapter> =
        LanNetworkHelper.parseAdaptersJson(prefs.getString(KEY_SAVED_PC_ADAPTERS, "") ?: "")

    fun setSavedPcAdapters(adapters: List<PcAdapter>) {
        prefs.edit().putString(KEY_SAVED_PC_ADAPTERS, LanNetworkHelper.encodeAdaptersJson(adapters)).apply()
    }

    var usbMode: Boolean
        get() = prefs.getBoolean(KEY_USB_MODE, false)
        set(value) = prefs.edit().putBoolean(KEY_USB_MODE, value).apply()

    /** Digital capture gain applied per sample before the PCM is streamed. */
    var micGain: Float
        get() = prefs.getFloat(KEY_MIC_GAIN, DEFAULT_MIC_GAIN)
        set(value) = prefs.edit().putFloat(KEY_MIC_GAIN, value).apply()

    /** Platform noise suppression (AudioEffect NoiseSuppressor) on the capture. */
    var micNoiseSuppression: Boolean
        get() = prefs.getBoolean(KEY_MIC_NOISE_SUPPRESSION, true)
        set(value) = prefs.edit().putBoolean(KEY_MIC_NOISE_SUPPRESSION, value).apply()

    /** Gate threshold in dBFS; [NOISE_GATE_OFF] disables the gate entirely. */
    var micNoiseGateDb: Float
        get() = prefs.getFloat(KEY_MIC_NOISE_GATE, DEFAULT_NOISE_GATE_DB)
        set(value) = prefs.edit().putFloat(KEY_MIC_NOISE_GATE, value).apply()

    val modules: Map<String, Boolean>
        get() = ALL_MODULES.associateWith { prefs.getBoolean(modKey(it), it in DEFAULT_ON) }

    fun setModule(name: String, enabled: Boolean) {
        prefs.edit().putBoolean(modKey(name), enabled).apply()
    }

    fun enabledCapabilities(): List<String> = modules.filterValues { it }.keys.toList()

    private fun modKey(name: String) = "module_$name"

    companion object {
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_DEVICE_NAME = "device_name"
        private const val KEY_PSK = "psk"
        private const val KEY_PAIR_CODE = "pair_code"
        private const val KEY_SERVICE_ENABLED = "service_enabled"
        private const val KEY_MANUAL_HOST = "manual_host"
        private const val KEY_MANUAL_PORT = "manual_port"
        private const val KEY_SAVED_LAN_HOST = "saved_lan_host"
        private const val KEY_SAVED_LAN_PORT = "saved_lan_port"
        private const val KEY_SAVED_LAN_ADAPTER = "saved_lan_adapter"
        private const val KEY_SAVED_PC_ADAPTERS = "saved_pc_adapters"
        private const val KEY_USB_MODE = "usb_mode"
        private const val KEY_MIC_GAIN = "mic_gain"
        private const val KEY_MIC_NOISE_SUPPRESSION = "mic_noise_suppression"
        private const val KEY_MIC_NOISE_GATE = "mic_noise_gate_db"

        const val DEFAULT_MIC_GAIN = 2.4f
        const val MIN_MIC_GAIN = 0.5f
        const val MAX_MIC_GAIN = 4.0f

        const val DEFAULT_NOISE_GATE_DB = -55f
        const val MIN_NOISE_GATE_DB = -80f
        const val MAX_NOISE_GATE_DB = -20f

        /** Slider floor: anything at or below this turns the gate off. */
        const val NOISE_GATE_OFF_DB = -78f

        val ALL_MODULES = listOf(
            "imu",
            "camera",
            "mic",
            "macro",
            "biometric",
            "monitor",
            "monitor_control",
            "clipboard",
            "keyboard",
            "volume",
        )
        val DEFAULT_ON = setOf("imu", "macro", "biometric", "clipboard", "monitor_control", "keyboard", "volume")
    }
}
