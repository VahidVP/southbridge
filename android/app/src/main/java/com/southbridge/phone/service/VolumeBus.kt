package com.southbridge.phone.service

import org.json.JSONObject

/**
 * Desktop volume state (master + per-app mixer), pushed by the PC on every
 * change: the phone only sends VOLUME_SET commands and renders whatever the
 * desktop confirms, so PC-side changes arrive through the same channel.
 */
object VolumeBus {
    data class AppVolume(
        val pid: Int,
        val name: String,
        val vol: Float,
        val mute: Boolean,
    )

    data class VolumeState(
        val master: Float,
        val mute: Boolean,
        val apps: List<AppVolume>,
    )

    private val _state = kotlinx.coroutines.flow.MutableStateFlow<VolumeState?>(null)
    val state: kotlinx.coroutines.flow.StateFlow<VolumeState?> = _state

    @Volatile
    private var sender: ((ByteArray) -> Unit)? = null

    fun attach(onSend: (ByteArray) -> Unit) {
        sender = onSend
    }

    fun clear() {
        _state.value = null
    }

    fun publish(payload: ByteArray) {
        val json = runCatching { JSONObject(String(payload, Charsets.UTF_8)) }.getOrNull() ?: return
        val apps = buildList {
            val array = json.optJSONArray("apps") ?: return@buildList
            for (i in 0 until array.length()) {
                val entry = array.optJSONObject(i) ?: continue
                add(
                    AppVolume(
                        pid = entry.optInt("pid", -1),
                        name = entry.optString("name", "app"),
                        vol = entry.optDouble("vol", 0.0).toFloat(),
                        mute = entry.optBoolean("mute", false),
                    ),
                )
            }
        }
        _state.value = VolumeState(
            master = json.optDouble("master", 0.0).toFloat(),
            mute = json.optBoolean("mute", false),
            apps = apps,
        )
    }

    fun setMaster(value: Float) = send(JSONObject().put("master", value.toDouble().coerceIn(0.0, 1.0)))

    fun setMute(muted: Boolean) = send(JSONObject().put("mute", muted))

    fun setAppVolume(pid: Int, value: Float) =
        send(JSONObject().put("pid", pid).put("vol", value.toDouble().coerceIn(0.0, 1.0)))

    fun setAppMute(pid: Int, muted: Boolean) =
        send(JSONObject().put("pid", pid).put("mute", muted))

    private fun send(json: JSONObject) {
        sender?.invoke(json.toString().toByteArray())
    }
}
