package com.southbridge.phone.service

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONArray

/** One PC display the phone can mirror (device id, size, role). */
data class MonitorDisplay(
    val device: String,
    val width: Int,
    val height: Int,
    val primary: Boolean,
    val virtual: Boolean,
    val adapter: String,
)

/** One frame of the mirrored PC screen: a JPEG in ``width`` x ``height`` pixels. */
data class MonitorFrame(
    val width: Int,
    val height: Int,
    val jpeg: ByteArray,
    val ts: Long = System.nanoTime(),
) {
    override fun equals(other: Any?): Boolean = other is MonitorFrame && other.ts == ts

    override fun hashCode(): Int = ts.hashCode()
}

/** Pointer on the mirrored display, normalized 0..1; the viewer draws the sprite. */
data class MonitorCursor(val x: Float, val y: Float)

/**
 * Bridge between the second-monitor viewer and the control session.
 *
 * The viewer asks the PC to mirror a display with [MonitorBus.control] and renders
 * whatever arrives through [MonitorBus.publish]; touch is normalized (0..1 on the
 * mirrored display) and handed to the service, which packs it onto the wire.
 */
object MonitorBus {
    private val _frame = MutableStateFlow<MonitorFrame?>(null)
    val frame: StateFlow<MonitorFrame?> = _frame

    // The PC reports the pointer as its own tiny message so moving it never
    // re-encodes the screen; null (hidden or off the mirrored display) means
    // the sprite must not be drawn at all.
    private val _cursor = MutableStateFlow<MonitorCursor?>(null)
    val cursor: StateFlow<MonitorCursor?> = _cursor

    private val _running = MutableStateFlow(false)
    val running: StateFlow<Boolean> = _running

    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error

    // The PC's display list: null until a "list" request is answered, so the
    // picker can tell "loading" apart from "the PC reported nothing".
    private val _displays = MutableStateFlow<List<MonitorDisplay>?>(null)
    val displays: StateFlow<List<MonitorDisplay>?> = _displays

    @Volatile
    private var controlSender: ((ByteArray) -> Unit)? = null

    @Volatile
    private var touchSender: ((Float, Float, Int, Float) -> Unit)? = null

    // Buttons held by the navbar (left = hold-to-drag): every touch frame
    // carries them, so the PC keeps the button pressed while the finger moves
    // the cursor or scrolls elsewhere.
    @Volatile
    private var heldButtons = 0

    // Where the pointer was last told to be, so pressing a navbar hold button
    // can emit a frame without a finger on the mirrored screen.
    @Volatile
    private var lastX = 0.5f

    @Volatile
    private var lastY = 0.5f

    // Health counters: frames arriving over the wire vs frames the viewer
    // actually decoded, so a phone-side stall shows up in logcat as recv > decoded.
    @Volatile
    var receivedFrames: Long = 0
        private set

    @Volatile
    var receivedBytes: Long = 0
        private set

    @Volatile
    var decodedFrames: Long = 0
        private set

    fun attachControl(send: (ByteArray) -> Unit) {
        controlSender = send
    }

    fun attachTouch(send: (Float, Float, Int, Float) -> Unit) {
        touchSender = send
    }

    fun detach() {
        controlSender = null
        touchSender = null
        heldButtons = 0
        _running.value = false
        _frame.value = null
        _cursor.value = null
        _error.value = null
        _displays.value = null
    }

    fun setRunning(running: Boolean) {
        _running.value = running
        _frame.value = null
        _cursor.value = null
        if (running) _error.value = null
    }

    fun publish(frame: MonitorFrame) {
        if (!_running.value) return
        receivedFrames++
        receivedBytes += frame.jpeg.size
        _frame.value = frame
    }

    fun cursor(x: Float, y: Float) {
        if (!_running.value) return
        _cursor.value = if (x < 0f || y < 0f) null else MonitorCursor(x, y)
    }

    fun noteDecoded() {
        decodedFrames++
    }

    fun reportError(message: String) {
        _error.value = message
        _running.value = false
        _frame.value = null
        _cursor.value = null
    }

    fun control(command: String) {
        controlSender?.invoke(command.toByteArray(Charsets.US_ASCII))
    }

    /** Ask the PC which displays exist; the answer lands in [displays]. */
    fun requestList() {
        _displays.value = null
        control("list")
    }

    /** MONITOR_CTRL replies from the PC ("displays <json>"). */
    fun onControlMessage(text: String) {
        if (!text.startsWith("displays ")) return
        val raw = text.removePrefix("displays ").trim()
        val parsed = runCatching {
            val array = JSONArray(raw)
            buildList {
                for (i in 0 until array.length()) {
                    val entry = array.getJSONObject(i)
                    add(
                        MonitorDisplay(
                            device = entry.optString("device"),
                            width = entry.optInt("width"),
                            height = entry.optInt("height"),
                            primary = entry.optBoolean("primary"),
                            virtual = entry.optBoolean("virtual"),
                            adapter = entry.optString("adapter"),
                        ),
                    )
                }
            }
        }.getOrElse {
            reportError("Bad display list from the PC")
            return
        }
        _displays.value = parsed
    }

    fun touch(x: Float, y: Float, buttons: Int, scroll: Float) {
        lastX = x
        lastY = y
        if (!_running.value) return
        val effective = buttons or heldButtons
        if (effective != 0 || scroll != 0f) {
            android.util.Log.d("MonitorBus", "touch b=$effective s=$scroll")
        }
        touchSender?.invoke(x, y, effective, scroll)
    }

    /**
     * Press or release a navbar-held mouse button immediately: the PC treats
     * the byte as held *state* (press/release on edges), so this frame is the
     * edge itself - no finger on the screen required.
     */
    fun setHeld(bit: Int, on: Boolean) {
        heldButtons = if (on) heldButtons or bit else heldButtons and bit.inv()
        if (!_running.value) return
        android.util.Log.d("MonitorBus", "setHeld b=$heldButtons")
        touchSender?.invoke(lastX, lastY, heldButtons, 0f)
    }
}
