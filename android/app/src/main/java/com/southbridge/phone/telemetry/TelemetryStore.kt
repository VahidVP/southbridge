package com.southbridge.phone.telemetry

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject

data class Telemetry(
    val cpuUsage: Float = 0f,
    val cpuTemp: Float? = null,
    val gpuUsage: Float = 0f,
    val gpuTemp: Float? = null,
    val memUsage: Float = 0f,
    val updatedAt: Long = 0L,
)

object TelemetryStore {
    private val _state = MutableStateFlow(Telemetry())
    val state: StateFlow<Telemetry> = _state

    fun ingest(json: String) {
        runCatching {
            val obj = JSONObject(json)
            fun temperature(key: String): Float? {
                val value = obj.optDouble(key, Double.NaN).toFloat()
                return value.takeIf { it.isFinite() && it > 0f && it < 150f }
            }
            _state.value = Telemetry(
                cpuUsage = obj.optDouble("cpu_u", 0.0).toFloat(),
                cpuTemp = temperature("cpu_t"),
                gpuUsage = obj.optDouble("gpu_u", 0.0).toFloat(),
                gpuTemp = temperature("gpu_t"),
                memUsage = obj.optDouble("mem_u", 0.0).toFloat(),
                updatedAt = obj.optLong("ts", System.currentTimeMillis()),
            )
        }
    }

    fun reset() {
        _state.value = Telemetry()
    }
}
