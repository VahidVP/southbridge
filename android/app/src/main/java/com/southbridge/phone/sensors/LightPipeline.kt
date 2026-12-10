package com.southbridge.phone.sensors

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import java.nio.ByteBuffer
import java.nio.ByteOrder

class LightPipeline(context: Context) : SensorEventListener {
    private val sensorManager =
        context.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private var sensor: Sensor? = null
    var onFrame: ((Frame) -> Unit)? = null
    @Volatile
    var lastLux: Float = -1f
        private set

    fun start(emitter: (Frame) -> Unit) {
        onFrame = emitter
        sensor = sensorManager.getDefaultSensor(Sensor.TYPE_LIGHT)
        sensor?.let { sensorManager.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL) }
    }

    fun stop() {
        sensorManager.unregisterListener(this)
        onFrame = null
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (event.sensor.type != Sensor.TYPE_LIGHT) return
        val lux = event.values[0]
        if (lux == lastLux) return
        lastLux = lux
        val payload = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
            .putFloat(lux)
            .putLong(System.currentTimeMillis() * 1_000_000L)
            .array()
        onFrame?.invoke(
            Frame(
                msgType = MsgType.LIGHT_LUX,
                channel = Channel.AMBIENT,
                tsNs = System.nanoTime(),
                payload = payload,
            ),
        )
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
}
