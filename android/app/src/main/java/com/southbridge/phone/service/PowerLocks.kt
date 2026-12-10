package com.southbridge.phone.service

import android.content.Context
import android.net.wifi.WifiManager
import android.os.Build
import android.os.PowerManager

class PowerLocks(context: Context) {
    private val appContext = context.applicationContext
    private var wakeLock: PowerManager.WakeLock? = null
    private var highPerfWifiLock: WifiManager.WifiLock? = null
    private var lowLatencyWifiLock: WifiManager.WifiLock? = null

    val isHeld: Boolean get() = wakeLock?.isHeld == true

    fun acquire() {
        if (wakeLock == null) {
            val power = appContext.getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "southbridge:link").apply {
                setReferenceCounted(false)
            }
        }
        wakeLock?.takeIf { !it.isHeld }?.acquire()

        val wifi = appContext.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        // Always hold HIGH_PERF so chipsets lacking LOW_LATENCY HAL support (and screen-off /
        // background camera & mic streams) never drop into DTIM Wi-Fi power-save ticks.
        if (highPerfWifiLock == null) {
            @Suppress("DEPRECATION")
            highPerfWifiLock = wifi.createWifiLock(
                WifiManager.WIFI_MODE_FULL_HIGH_PERF,
                "southbridge:wifi-hp",
            ).apply {
                setReferenceCounted(false)
            }
        }
        highPerfWifiLock?.takeIf { !it.isHeld }?.acquire()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            if (lowLatencyWifiLock == null) {
                lowLatencyWifiLock = wifi.createWifiLock(
                    WifiManager.WIFI_MODE_FULL_LOW_LATENCY,
                    "southbridge:wifi-ll",
                ).apply {
                    setReferenceCounted(false)
                }
            }
            lowLatencyWifiLock?.takeIf { !it.isHeld }?.acquire()
        }
    }

    fun release() {
        wakeLock?.takeIf { it.isHeld }?.release()
        highPerfWifiLock?.takeIf { it.isHeld }?.release()
        lowLatencyWifiLock?.takeIf { it.isHeld }?.release()
    }
}
