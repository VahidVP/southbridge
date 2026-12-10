package com.southbridge.phone.macro

import android.content.Context
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import com.southbridge.phone.protocol.Channel
import com.southbridge.phone.protocol.Frame
import com.southbridge.phone.protocol.MsgType
import java.nio.ByteBuffer
import java.nio.ByteOrder

data class MacroButton(val id: Int, val label: String)

object MacroBus {
    fun publish(buttonId: Int) {
        listener?.invoke(buttonId)
    }

    @Volatile
    private var listener: ((Int) -> Unit)? = null

    fun attach(l: (Int) -> Unit) {
        listener = l
    }

    fun detach() {
        listener = null
    }
}

class MacroDeckModule(private val context: Context) {
    companion object {
        val buttons: List<MacroButton> = listOf(
            MacroButton(1, "Ctrl+Shift+Esc"),
            MacroButton(2, "Alt+Tab"),
            MacroButton(3, "Copy"),
            MacroButton(4, "Paste"),
        )
    }

    var onFrame: ((Frame) -> Unit)? = null

    fun press(buttonId: Int, pressed: Boolean = true) {
        haptic()
        val payload = ByteBuffer.allocate(5).order(ByteOrder.LITTLE_ENDIAN)
            .putInt(buttonId)
            .put(if (pressed) 1 else 0)
            .array()
        onFrame?.invoke(
            Frame(
                msgType = MsgType.MACRO_EVENT,
                channel = Channel.MACRO,
                tsNs = System.nanoTime(),
                payload = payload,
            ),
        )
    }

    private fun haptic() {
        runCatching {
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val manager = context.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager
                manager.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vibrator.vibrate(VibrationEffect.createOneShot(18, VibrationEffect.DEFAULT_AMPLITUDE))
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(18)
            }
        }
    }
}
