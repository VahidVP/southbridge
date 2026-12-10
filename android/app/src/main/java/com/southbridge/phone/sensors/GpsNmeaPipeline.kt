package com.southbridge.phone.sensors

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import androidx.core.content.ContextCompat
import java.util.Locale
import kotlin.math.abs
import kotlin.math.floor

/**
 * GPS → NMEA ($GPGGA/$GPRMC) pipeline built on the platform LocationManager.
 * No Google Play Services dependency — keeps the APK small and works offline.
 */
class GpsNmeaPipeline(private val context: Context) {
    private val locationManager =
        context.getSystemService(Context.LOCATION_SERVICE) as LocationManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private var running = false
    private var lastLocation: Location? = null

    private val listener = object : LocationListener {
        override fun onLocationChanged(location: Location) {
            lastLocation = location
            if (!running) return
            emit(gpgga(location.latitude, location.longitude, location.altitude, location.time))
            emit(gprmc(location.latitude, location.longitude, location.time))
        }

        @Deprecated("Deprecated in Java")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) = Unit

        override fun onProviderEnabled(provider: String) = Unit

        override fun onProviderDisabled(provider: String) {
            if (running) emit(errorSentence())
        }
    }

    fun start(emitter: (String) -> Unit) {
        onSentence = emitter
        running = true
        if (!hasPermission()) {
            emit(errorSentence())
            return
        }
        try {
            // Warm start from last known fix while satellites acquire.
            lastLocation = bestLastKnown() ?: lastLocation
            lastLocation?.let { listener.onLocationChanged(it) }
            locationManager.requestLocationUpdates(
                LocationManager.GPS_PROVIDER,
                1_000L,
                0f,
                listener,
                Looper.getMainLooper(),
            )
        } catch (_: SecurityException) {
            emit(errorSentence())
        }
    }

    fun stop() {
        running = false
        runCatching { locationManager.removeUpdates(listener) }
        onSentence = null
    }

    private var onSentence: ((String) -> Unit)? = null

    private fun emit(sentence: String) {
        val target = onSentence ?: return
        if (Looper.myLooper() == Looper.getMainLooper()) target(sentence) else mainHandler.post { target(sentence) }
    }

    private fun hasPermission(): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED

    @SuppressLint("MissingPermission")
    private fun bestLastKnown(): Location? {
        val providers = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
        return providers.mapNotNull { p ->
            runCatching { locationManager.getLastKnownLocation(p) }.getOrNull()
        }.maxByOrNull { it.time }
    }

    private fun errorSentence(): String = "\u0024GPGGA,,,,,,0,00,99.99,M,,,,,,*48\r\n"

    fun gpgga(lat: Double, lon: Double, alt: Double, timeMillis: Long): String {
        val time = utcHms(timeMillis)
        val body = String.format(
            Locale.US,
            "GPGGA,%s,%s,%s,%s,%s,1,08,1.0,%.1f,M,0.0,M,,",
            time,
            toNmea(lat, 2),
            if (lat >= 0) "N" else "S",
            toNmea(lon, 3),
            if (lon >= 0) "E" else "W",
            alt,
        )
        return '$' + body + "*" + checksum(body) + "\r\n"
    }

    fun gprmc(lat: Double, lon: Double, timeMillis: Long): String {
        val time = utcHms(timeMillis)
        val date = utcDmy(timeMillis)
        val body = String.format(
            Locale.US,
            "GPRMC,%s,A,%s,%s,%s,%s,0.0,0.0,%s,,,A",
            time,
            toNmea(lat, 2),
            if (lat >= 0) "N" else "S",
            toNmea(lon, 3),
            if (lon >= 0) "E" else "W",
            date,
        )
        return '$' + body + "*" + checksum(body) + "\r\n"
    }

    private fun checksum(body: String): String {
        var cs = 0
        for (c in body) cs = cs xor c.code
        return String.format(Locale.US, "%02X", cs)
    }

    private fun utcHms(millis: Long): String {
        val cal = java.util.Calendar.getInstance(java.util.TimeZone.getTimeZone("UTC"))
        cal.timeInMillis = millis
        val h = cal.get(java.util.Calendar.HOUR_OF_DAY)
        val m = cal.get(java.util.Calendar.MINUTE)
        val s = cal.get(java.util.Calendar.SECOND)
        val cs = cal.get(java.util.Calendar.MILLISECOND) / 10
        return String.format(Locale.US, "%02d%02d%02d.%02d", h, m, s, cs)
    }

    private fun utcDmy(millis: Long): String {
        val cal = java.util.Calendar.getInstance(java.util.TimeZone.getTimeZone("UTC"))
        cal.timeInMillis = millis
        return String.format(
            Locale.US,
            "%02d%02d%02d",
            cal.get(java.util.Calendar.DAY_OF_MONTH),
            cal.get(java.util.Calendar.MONTH) + 1,
            cal.get(java.util.Calendar.YEAR) % 100,
        )
    }

    private fun toNmea(value: Double, degDigits: Int): String {
        val absVal = abs(value)
        val degrees = floor(absVal).toInt()
        val minutes = (absVal - degrees) * 60.0
        val degStr = degrees.toString().padStart(degDigits, '0')
        val minStr = String.format(Locale.US, "%07.4f", minutes)
        return degStr + minStr
    }
}
