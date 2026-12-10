package com.southbridge.phone.files

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.util.Log
import androidx.core.app.NotificationCompat
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import com.southbridge.phone.protocol.MsgType

/** UI-facing snapshot of the current (or last) file transfer. */
data class TransferState(
    val active: Boolean = false,
    val direction: String = "",
    val name: String = "",
    val bytes: Long = 0,
    val total: Long = 0,
    val message: String = "",
    val failed: Boolean = false,
)

object TransferBus {
    private val _state = MutableStateFlow(TransferState())
    val state: StateFlow<TransferState> = _state

    fun publish(state: TransferState) {
        _state.value = state
    }
}

/**
 * File transfer between the phone and the PC.
 *
 * Protocol (shared with the desktop `file_transfer` plugin): a `FILE_OFFER`
 * JSON header declares id/name/size/mime, `FILE_CHUNK` frames carry a 16-byte
 * id + 8-byte little-endian offset + up to 512 KB of data, `FILE_END` closes
 * with a SHA-256 of the stream and the receiver answers with `FILE_RESULT`.
 *
 * Sending reads content URIs (SAF picker or a share sheet), receiving lands in
 * `Download/Southbridge` through MediaStore - no storage permission needed in
 * either direction.
 */
class FileTransferModule(
    context: Context,
    private val send: suspend (msgType: Int, payload: ByteArray) -> Unit,
) {
    private class IncomingState(
        val id: String,
        val name: String,
        val size: Long,
        val uri: Uri,
        val stream: OutputStream,
        val digest: MessageDigest,
        val idBytes: ByteArray,
        var received: Long = 0,
        var lastActivity: Long = System.currentTimeMillis(),
        var lastPct: Int = -1,
    )

    private val appContext = context.applicationContext
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    /** Set by the service: true while the control session is connected. */
    var connectedProbe: (() -> Boolean)? = null

    // One transfer is unpacked at a time, strictly in arrival order: the
    // session thread must never race an offer against its own chunks.
    private val inboxScope = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
    private val pendingResults = ConcurrentHashMap<String, CompletableDeferred<Pair<Boolean, String>>>()

    @Volatile
    private var incoming: IncomingState? = null

    private val diagFile = java.io.File(appContext.filesDir, DIAG_FILE)

    private fun diag(message: String) {
        Log.i(TAG, message)
        runCatching {
            if (diagFile.length() > 64 * 1024) diagFile.writeText("")
            val stamp = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US).format(Date())
            diagFile.appendText("$stamp $message\n")
        }
    }

    fun start() {
        active = this
        val pending = synchronized(queuedUris) {
            val copy = queuedUris.toList()
            queuedUris.clear()
            copy
        }
        if (pending.isNotEmpty()) {
            diag("service up - draining ${pending.size} queued share(s)")
            scope.launch {
                for (uri in pending) sendOne(uri)
            }
        }
        diag("file transfer ready")
    }

    fun destroy() {
        incoming?.let { failCurrent(it, "service stopped") }
        if (active === this) active = null
        inboxScope.cancel()
        scope.cancel()
    }

    // ------------------------------------------------------------------ send

    fun sendFiles(uris: List<Uri>): Boolean {
        if (active !== this || uris.isEmpty()) return false
        scope.launch {
            for (uri in uris) {
                for (attempt in 1..SEND_ATTEMPTS) {
                    if (sendOne(uri)) break
                    if (attempt < SEND_ATTEMPTS) delay(RETRY_DELAY_MS)
                }
            }
        }
        return true
    }

    private suspend fun sendOne(uri: Uri): Boolean {
        val resolver = appContext.contentResolver
        runCatching {
            resolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        var transferId: String? = null
        try {
            // A share can arrive while the service is still dialling the PC.
            if (!awaitConnected()) {
                failSend("file", "not connected to the PC")
                return false
            }
            var rawName = "file"
            var size = -1L
            diag("share uri: $uri")
            runCatching {
                resolver.query(
                    uri,
                    arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
                    null,
                    null,
                    null,
                )?.use { cursor ->
                    diag("query rows=${cursor.count}")
                    if (cursor.moveToFirst()) {
                        if (!cursor.isNull(0)) rawName = cursor.getString(0) ?: rawName
                        if (!cursor.isNull(1)) size = cursor.getLong(1)
                    }
                } ?: diag("query returned null cursor")
            }.onFailure { diag("query failed: ${it.javaClass.simpleName}: ${it.message}") }
            diag("after query: name=$rawName size=$size")
            if (size <= 0) {
                size = runCatching {
                    resolver.openAssetFileDescriptor(uri, "r")?.use { it.length } ?: -1L
                }.onFailure { diag("afd failed: ${it.javaClass.simpleName}: ${it.message}") }
                    .getOrDefault(-1L)
            }
            if (size <= 0) {
                failSend(rawName, "cannot determine the size of $rawName")
                return false
            }
            val name = sanitize(rawName)
            val mime = resolver.getType(uri) ?: "application/octet-stream"
            val id = newId()
            transferId = id
            val result = CompletableDeferred<Pair<Boolean, String>>()
            pendingResults[id] = result
            TransferBus.publish(
                TransferState(active = true, direction = "sending", name = name, total = size),
            )
            diag("sending $name ($size B, $mime)")
            try {
                send(
                    MsgType.FILE_OFFER,
                    JSONObject()
                        .put("id", id)
                        .put("name", name)
                        .put("size", size)
                        .put("mime", mime)
                        .toString()
                        .toByteArray(),
                )
                val digest = MessageDigest.getInstance("SHA-256")
                val idBytes = id.toByteArray(Charsets.US_ASCII)
                var offset = 0L
                var lastPct = -1
                val input = resolver.openInputStream(uri)
                if (input == null) {
                    val reason = "no stream for $name"
                    reply(id, false, reason)
                    failSend(name, reason)
                    return false
                }
                input.use { stream ->
                    val buffer = ByteArray(CHUNK_SIZE)
                    while (true) {
                        val read = stream.read(buffer)
                        if (read < 0) break
                        digest.update(buffer, 0, read)
                        val payload = ByteBuffer
                            .allocate(ID_BYTES + OFFSET_BYTES + read)
                            .order(ByteOrder.LITTLE_ENDIAN)
                        payload.put(idBytes)
                        payload.putLong(offset)
                        payload.put(buffer, 0, read)
                        send(MsgType.FILE_CHUNK, payload.array())
                        offset += read
                        val pct = ((offset * 100) / size).toInt()
                        if (pct != lastPct) {
                            lastPct = pct
                            TransferBus.publish(
                                TransferState(
                                    active = true,
                                    direction = "sending",
                                    name = name,
                                    bytes = offset,
                                    total = size,
                                ),
                            )
                        }
                    }
                }
                if (offset != size) {
                    val reason = "stream ended at $offset of $size bytes"
                    reply(id, false, reason)
                    failSend(name, reason)
                    return false
                }
                send(
                    MsgType.FILE_END,
                    JSONObject()
                        .put("id", id)
                        .put("sha256", hexOf(digest.digest()))
                        .toString()
                        .toByteArray(),
                )
                val outcome = withTimeoutOrNull(RESULT_TIMEOUT_MS) { result.await() }
                if (outcome == null) {
                    failSend(name, "the PC did not answer")
                    return false
                }
                if (!outcome.first) {
                    failSend(name, outcome.second.ifEmpty { "the PC rejected the file" })
                    return false
                }
                TransferBus.publish(
                    TransferState(
                        direction = "sending",
                        name = name,
                        bytes = size,
                        total = size,
                        message = "Sent $name",
                    ),
                )
                diag("sent $name ($size B)")
            } finally {
                pendingResults.remove(id)
            }
            return true
        } catch (exc: Exception) {
            val reason = exc.message ?: exc.javaClass.simpleName
            transferId?.let { id -> reply(id, false, reason) }
            TransferBus.publish(
                TransferState(direction = "sending", failed = true, message = "Send failed: $reason"),
            )
            diag("send failed: $reason")
            return false
        } finally {
            runCatching {
                resolver.releasePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
        }
    }

    private fun failSend(name: String, reason: String) {
        TransferBus.publish(
            TransferState(direction = "sending", failed = true, message = "Send failed: $reason"),
        )
        diag("send $name failed: $reason")
    }

    /** Wait (up to [CONNECT_TIMEOUT_MS]) for the control session to come up. */
    private suspend fun awaitConnected(): Boolean {
        if (settled()) return true
        val deadline = System.currentTimeMillis() + CONNECT_TIMEOUT_MS
        while (System.currentTimeMillis() < deadline) {
            delay(250)
            if (settled()) return true
        }
        return false
    }

    /** True when the session is up and stayed up through a short settle window. */
    private suspend fun settled(): Boolean {
        if (connectedProbe?.invoke() != true) return false
        delay(400)
        return connectedProbe?.invoke() == true
    }

    // --------------------------------------------------------------- receive

    fun onIncoming(msgType: Int, payload: ByteArray) {
        inboxScope.launch {
            when (msgType) {
                MsgType.FILE_OFFER -> onOffer(payload)
                MsgType.FILE_CHUNK -> onChunk(payload)
                MsgType.FILE_END -> onEnd(payload)
                MsgType.FILE_RESULT -> onResult(payload)
            }
        }
    }

    private fun onResult(payload: ByteArray) {
        val meta = runCatching { JSONObject(String(payload, Charsets.UTF_8)) }.getOrNull() ?: return
        val id = meta.optString("id")
        if (id.isEmpty()) return
        pendingResults[id]?.complete(
            meta.optBoolean("ok", false) to meta.optString("error", ""),
        )
    }

    private suspend fun onOffer(payload: ByteArray) {
        val meta = runCatching { JSONObject(String(payload, Charsets.UTF_8)) }.getOrNull()
        if (meta == null) {
            diag("bad FILE_OFFER")
            return
        }
        val id = meta.optString("id")
        if (!ID_PATTERN.matches(id)) {
            diag("FILE_OFFER with bad id")
            return
        }
        val name = sanitize(meta.optString("name", "file"))
        val size = meta.optLong("size", -1)
        val mime = meta.optString("mime", "application/octet-stream")
        if (size <= 0 || size > MAX_RECEIVE_BYTES) {
            reply(id, false, "unsupported file size")
            return
        }
        incoming?.let { stale -> failCurrent(stale, "replaced by a new offer") }
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, name)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                put(MediaStore.Downloads.RELATIVE_PATH, "Download/Southbridge")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
        }
        val resolver = appContext.contentResolver
        val uri = runCatching {
            resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        }.getOrNull()
        if (uri == null) {
            reply(id, false, "media store insert failed")
            return
        }
        val stream = runCatching { resolver.openOutputStream(uri) }.getOrNull()
        if (stream == null) {
            runCatching { resolver.delete(uri, null, null) }
            reply(id, false, "cannot open output stream")
            return
        }
        val state = IncomingState(
            id = id,
            name = name,
            size = size,
            uri = uri,
            stream = stream,
            digest = MessageDigest.getInstance("SHA-256"),
            idBytes = id.toByteArray(Charsets.US_ASCII),
        )
        incoming = state
        TransferBus.publish(
            TransferState(active = true, direction = "receiving", name = name, total = size),
        )
        diag("receiving $name ($size B)")
        armWatchdog(state)
    }

    private fun onChunk(payload: ByteArray) {
        val state = incoming
        if (state == null) {
            diag("FILE_CHUNK with no active receive")
            return
        }
        if (payload.size < ID_BYTES + OFFSET_BYTES) {
            failCurrent(state, "short FILE_CHUNK")
            return
        }
        val idBytes = payload.copyOfRange(0, ID_BYTES)
        if (!idBytes.contentEquals(state.idBytes)) {
            failCurrent(state, "chunk id mismatch")
            return
        }
        val offset = ByteBuffer
            .wrap(payload, ID_BYTES, OFFSET_BYTES)
            .order(ByteOrder.LITTLE_ENDIAN)
            .long
        if (offset != state.received) {
            failCurrent(state, "gap at offset $offset (expected ${state.received})")
            return
        }
        val end = ID_BYTES + OFFSET_BYTES
        val length = payload.size - end
        if (state.received + length > state.size) {
            failCurrent(state, "more bytes than FILE_OFFER declared")
            return
        }
        try {
            state.stream.write(payload, end, length)
        } catch (exc: Exception) {
            failCurrent(state, "write failed: ${exc.message}")
            return
        }
        state.digest.update(payload, end, length)
        state.received += length
        state.lastActivity = System.currentTimeMillis()
        val pct = ((state.received * 100) / state.size).toInt()
        if (pct != state.lastPct) {
            state.lastPct = pct
            TransferBus.publish(
                TransferState(
                    active = true,
                    direction = "receiving",
                    name = state.name,
                    bytes = state.received,
                    total = state.size,
                ),
            )
        }
    }

    private suspend fun onEnd(payload: ByteArray) {
        val state = incoming
        val meta = runCatching { JSONObject(String(payload, Charsets.UTF_8)) }.getOrNull()
        if (state == null || meta == null) {
            diag("FILE_END without an active receive")
            return
        }
        if (meta.optString("id") != state.id) {
            diag("FILE_END id mismatch")
            return
        }
        if (state.received != state.size) {
            failCurrent(state, "short by ${state.size - state.received} bytes")
            return
        }
        val expected = meta.optString("sha256", "")
        val actual = hexOf(state.digest.digest())
        if (expected.isNotEmpty() && !expected.equals(actual, ignoreCase = true)) {
            failCurrent(state, "sha256 mismatch")
            return
        }
        incoming = null
        runCatching { state.stream.close() }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            runCatching {
                appContext.contentResolver.update(
                    state.uri,
                    ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) },
                    null,
                    null,
                )
            }
        }
        reply(state.id, true)
        TransferBus.publish(
            TransferState(
                direction = "receiving",
                name = state.name,
                bytes = state.size,
                total = state.size,
                message = "Received ${state.name}",
            ),
        )
        diag("received ${state.name} (${state.size} B)")
        notifyReceived(state.name, state.size)
    }

    private fun armWatchdog(state: IncomingState) {
        scope.launch {
            while (true) {
                delay(STALL_CHECK_MS)
                val current = incoming
                if (current !== state) return@launch
                if (System.currentTimeMillis() - state.lastActivity > STALL_MS) {
                    failCurrent(state, "transfer stalled")
                    return@launch
                }
            }
        }
    }

    private fun failCurrent(state: IncomingState, reason: String) {
        synchronized(this) {
            if (incoming !== state) return
            incoming = null
        }
        runCatching { state.stream.close() }
        runCatching { appContext.contentResolver.delete(state.uri, null, null) }
        reply(state.id, false, reason)
        TransferBus.publish(
            TransferState(direction = "receiving", failed = true, message = "Receive failed: $reason"),
        )
        diag("receive ${state.name} failed: $reason")
    }

    private fun reply(id: String, ok: Boolean, error: String = "") {
        val payload = JSONObject()
            .put("id", id)
            .put("ok", ok)
            .put("error", error)
            .toString()
            .toByteArray()
        scope.launch { runCatching { send(MsgType.FILE_RESULT, payload) } }
    }

    private fun notifyReceived(name: String, size: Long) {
        runCatching {
            val manager = appContext.getSystemService(NotificationManager::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                manager.createNotificationChannel(
                    NotificationChannel(
                        CHANNEL_ID,
                        "File transfers",
                        NotificationManager.IMPORTANCE_DEFAULT,
                    ),
                )
            }
            val notification = NotificationCompat.Builder(appContext, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle("File received")
                .setContentText("$name (${size / 1024} KB) saved to Download/Southbridge")
                .setAutoCancel(true)
                .build()
            manager.notify(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        const val TAG = "FileTransfer"
        const val DIAG_FILE = "file_transfer_diag.log"
        const val CHANNEL_ID = "southbridge_transfers"
        const val NOTIFICATION_ID = 871
        const val CHUNK_SIZE = 512 * 1024
        const val ID_BYTES = 16
        const val OFFSET_BYTES = 8
        const val MAX_RECEIVE_BYTES = 16L * 1024 * 1024 * 1024
        const val RESULT_TIMEOUT_MS = 60_000L
        const val CONNECT_TIMEOUT_MS = 10_000L
        const val SEND_ATTEMPTS = 3
        const val RETRY_DELAY_MS = 3_000L
        const val STALL_CHECK_MS = 5_000L
        const val STALL_MS = 60_000L
        val ID_PATTERN = Regex("[0-9a-f]{16}")

        @Volatile
        private var active: FileTransferModule? = null

        /** URIs accepted while the service/module was not up yet. */
        private val queuedUris = mutableListOf<Uri>()

        /**
         * Queue files for the PC. Returns false only when nothing will ever
         * pick them up (module never started); otherwise the send is either
         * running now or drained as soon as the service comes up.
         */
        fun sendFiles(uris: List<Uri>): Boolean {
            if (uris.isEmpty()) return false
            val module = active
            if (module != null) {
                return module.sendFiles(uris)
            }
            synchronized(queuedUris) { queuedUris.addAll(uris) }
            return true
        }

        fun newId(): String =
            java.util.UUID.randomUUID().toString().replace("-", "").take(16)

        fun hexOf(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }

        fun sanitize(raw: String): String {
            var name = raw.substringAfterLast('/').substringAfterLast('\\')
            name = Regex("""[<>:"/\\|?*\x00-\x1f]""").replace(name, "_")
            name = name.trim().trimEnd('.', ' ')
            if (name.isEmpty() || name == "." || name == "..") name = "file"
            return name
        }
    }
}
