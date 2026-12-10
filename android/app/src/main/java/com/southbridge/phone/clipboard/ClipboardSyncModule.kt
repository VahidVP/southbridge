package com.southbridge.phone.clipboard

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.database.ContentObserver
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Two-way clipboard mirror.
 *
 * Copies on the phone are read when the platform delivers a change callback
 * and shipped to the PC as [com.southbridge.phone.protocol.MsgType.CLIPBOARD_TEXT]
 * or `CLIPBOARD_IMAGE`; frames from the PC are written back into the Android
 * clipboard.  Every copy (ours or the PC's) is remembered by digest so the
 * change callback it triggers cannot bounce the same payload straight back.
 */
class ClipboardSyncModule(
    context: Context,
    private val send: (msgType: Int, payload: ByteArray) -> Unit,
) {
    private sealed class ClipContent {
        class Text(val value: String) : ClipContent()
        class Image(val bytes: ByteArray) : ClipContent()
    }

    private val appContext = context.applicationContext
    private val clipboard = appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var listener: ClipboardManager.OnPrimaryClipChangedListener? = null
    private var screenshotObserver: ContentObserver? = null

    @Volatile
    private var known: String? = null

    private val diagFile = File(appContext.filesDir, DIAG_FILE)

    /**
     * Log to logcat AND a small on-disk file: logcat's ring buffer is shared
     * with the camera HAL and can evict our lines within seconds, while this
     * survives until it is read (kept under 64 KB by truncation).
     */
    private fun diag(message: String) {
        Log.i(TAG, message)
        runCatching {
            if (diagFile.length() > 64 * 1024) diagFile.writeText("")
            val stamp = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US).format(Date())
            diagFile.appendText("$stamp $message\n")
        }
    }

    fun start() {
        startScreenshotWatch()
        if (clipboard == null || listener != null) return
        val registered = ClipboardManager.OnPrimaryClipChangedListener {
            scope.launch { publish() }
        }
        listener = registered
        clipboard.addPrimaryClipChangedListener(registered)
        active = this
        diag("clipboard watcher started")
    }

    fun stop() {
        screenshotObserver?.let { observer ->
            screenshotObserver = null
            runCatching { appContext.contentResolver.unregisterContentObserver(observer) }
        }
        val registered = listener ?: return
        listener = null
        if (active === this) active = null
        runCatching { clipboard?.removePrimaryClipChangedListener(registered) }
        diag("clipboard watcher stopped")
    }

    fun destroy() {
        stop()
        scope.cancel()
    }

    /**
     * Screenshots often never reach the clipboard at all, so watch the
     * `Pictures/Screenshots` collection instead: any new capture ships to the
     * PC immediately, even while this app sits in the background (MediaStore
     * needs no window focus, unlike the clipboard).
     */
    private fun startScreenshotWatch() {
        if (screenshotObserver != null) return
        val observer = object : ContentObserver(Handler(Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean, uri: Uri?) {
                val changed = uri ?: MediaStore.Images.Media.EXTERNAL_CONTENT_URI
                scope.launch { onScreenshot(changed) }
            }
        }
        runCatching {
            appContext.contentResolver.registerContentObserver(
                MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                true,
                observer,
            )
        }.onSuccess {
            screenshotObserver = observer
            diag("screenshot watcher started")
        }.onFailure {
            diag("screenshot watcher failed: ${it.message}")
        }
    }

    private suspend fun onScreenshot(uri: Uri) {
        if (!isScreenshotUri(uri)) return
        // The insert notification arrives while the file is still being
        // written; give it a few beats before reading.
        var payload: ByteArray? = null
        for (attempt in 1..5) {
            payload = readUri(uri, quiet = true)
            if (payload != null) break
            delay(500)
        }
        val bytes = payload ?: run {
            diag("screenshot unreadable: $uri")
            return
        }
        val digest = digestOf(ClipContent.Image(bytes))
        if (digest == known) return
        known = digest
        diag("screenshot -> PC: ${bytes.size}B")
        send(CLIPBOARD_IMAGE, bytes)
    }

    /**
     * Screenshot folders differ per OEM: DCIM/Screenshots (Samsung),
     * Pictures/Screenshots (stock, Xiaomi/Poco/Redmi, Oppo, Vivo) - and a
     * few launchers rename files, so the display name is a fallback.
     */
    private fun isScreenshotUri(uri: Uri): Boolean = runCatching {
        appContext.contentResolver.query(
            uri,
            arrayOf(MediaStore.Images.Media.RELATIVE_PATH, MediaStore.Images.Media.DISPLAY_NAME),
            null,
            null,
            null,
        )?.use { cursor ->
            if (!cursor.moveToFirst()) return@use false
            val path = cursor.getString(0) ?: ""
            val name = cursor.getString(1) ?: ""
            path.contains("Screenshots") ||
                name.startsWith("Screenshot", ignoreCase = true)
        } ?: false
    }.getOrDefault(false)

    /** A frame arrived from the PC: put it on the Android clipboard. */
    fun onIncoming(msgType: Int, payload: ByteArray) {
        scope.launch { applyIncoming(msgType, payload) }
    }

    /**
     * Diagnostic probe: answer "can a backgrounded app read the clipboard on
     * this device?" - the whole phone -> PC copy story hinges on it.
     */
    fun probe() {
        scope.launch {
            val content = readClip()
            val detail = when (content) {
                is ClipContent.Text -> "text (${content.value.length} chars)"
                is ClipContent.Image -> "image (${content.bytes.size}B)"
                null -> "null / unreadable"
            }
            diag("probe result: $detail")
        }
    }

    private fun applyIncoming(msgType: Int, payload: ByteArray) {
        val clip = when (msgType) {
            CLIPBOARD_TEXT -> {
                val text = String(payload, Charsets.UTF_8)
                // Remember before the setter: the change callback races us.
                known = digestOf(ClipContent.Text(text))
                ClipData.newPlainText(LABEL, text)
            }
            CLIPBOARD_IMAGE -> {
                if (payload.isEmpty()) return
                val uri = saveImage(payload) ?: return
                known = digestOf(ClipContent.Image(payload))
                ClipData.newUri(appContext.contentResolver, LABEL, uri)
            }
            else -> return
        }
        runCatching { clipboard?.setPrimaryClip(clip) }
            .onFailure { diag("setPrimaryClip failed: ${it.message}") }
        diag("PC clipboard -> phone: ${payload.size}B")
    }

    private fun publish() {
        diag("clipboard change event")
        val content = readClip()
        if (content == null) {
            // Android hides the clipboard from apps that are not focused; the
            // change callback still arrives, the data does not.
            diag("clipboard unreadable right now (app not focused?)")
            return
        }
        val digest = digestOf(content)
        if (digest == known) return
        known = digest
        when (content) {
            is ClipContent.Text -> {
                val bytes = content.value.toByteArray(Charsets.UTF_8)
                diag("phone clipboard -> PC: text ${bytes.size}B")
                send(CLIPBOARD_TEXT, bytes)
            }
            is ClipContent.Image -> {
                diag("phone clipboard -> PC: image ${content.bytes.size}B")
                send(CLIPBOARD_IMAGE, content.bytes)
            }
        }
    }

    /**
     * Foreground hook: Android only lets a window with input focus read the
     * clipboard, and that focus lands a beat after onResume - so check a few
     * times, a short pause apart, to cover slow devices and sources that
     * commit their clip a moment after the copy.  The digest guard makes the
     * repeats free.
     */
    private fun recheck() {
        scope.launch {
            delay(600)
            diag("app foregrounded - checking clipboard")
            publish()
            delay(1_500)
            publish()
            delay(5_000)
            publish()
        }
    }

    /**
     * The clip advertises an image mime type - the picture lives in the item
     * uri, and a stray text label next to it must not win (that is how copies
     * showed up on the PC as a few characters of text instead of the picture).
     * Text is still preferred when the description is text-only, so
     * spreadsheet copies never turn into pictures.
     */
    private fun readClip(): ClipContent? {
        val clip = runCatching { clipboard?.primaryClip }
            .onFailure { diag("primaryClip failed: ${it.javaClass.simpleName}: ${it.message}") }
            .getOrNull()
        if (clip == null) {
            diag("primaryClip is null - Android hides it from non-focused apps")
            return null
        }
        if (clip.itemCount == 0) {
            diag("clip has 0 items - nothing to sync")
            return null
        }
        val description = clip.description
        val mimes = (0 until description.mimeTypeCount)
            .joinToString { description.getMimeType(it) }
        val imageFirst = (0 until description.mimeTypeCount)
            .any { description.getMimeType(it).startsWith("image/") }
        diag("clip: ${clip.itemCount} item(s), mimes=[$mimes]")
        for (index in 0 until clip.itemCount) {
            val item = clip.getItemAt(index)
            val text = item.text ?: item.htmlText
            val uri = item.uri ?: item.intent?.let { intent ->
                @Suppress("DEPRECATION")
                intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
            }
            val uriFirst = imageFirst || text.isNullOrEmpty()
            if (uriFirst && uri != null) {
                val bytes = readUri(uri)
                if (bytes != null) return ClipContent.Image(bytes)
                if (!text.isNullOrEmpty()) {
                    diag("uri unreadable for item $index - falling back to its text")
                    return ClipContent.Text(text.toString())
                }
                continue
            }
            if (!text.isNullOrEmpty()) {
                if (uri != null) {
                    diag("item $index has text (${text.length} chars) and a uri - sending the text")
                }
                diag("clip text preview: \"${text.take(48)}\"")
                return ClipContent.Text(text.toString())
            }
            if (uri == null) {
                diag("item $index has neither text nor a uri (intent=${item.intent != null}) - nothing to sync")
                continue
            }
            val bytes = readUri(uri) ?: continue
            return ClipContent.Image(bytes)
        }
        return null
    }

    private fun readUri(uri: Uri, quiet: Boolean = false): ByteArray? {
        try {
            val input = appContext.contentResolver.openInputStream(uri)
            if (input == null) {
                if (!quiet) diag("no stream for clip uri $uri")
                return null
            }
            input.use { stream ->
                val out = ByteArrayOutputStream()
                val buffer = ByteArray(64 * 1024)
                var total = 0
                while (true) {
                    val read = stream.read(buffer)
                    if (read < 0) break
                    total += read
                    if (total > MAX_IMAGE_BYTES) {
                        diag("clip image over $MAX_IMAGE_BYTES bytes - dropped ($uri)")
                        return null
                    }
                    out.write(buffer, 0, read)
                }
                val bytes = out.toByteArray()
                diag("clip image read: ${bytes.size}B from $uri")
                return bytes
            }
        } catch (e: SecurityException) {
            if (!quiet) diag("no permission to read clip image: $uri (${e.message})")
        } catch (e: Exception) {
            if (!quiet) diag("clip image read failed: $uri (${e.javaClass.simpleName}: ${e.message})")
        }
        return null
    }

    /**
     * Park the image in the shared `Pictures/Southbridge` collection so the
     * URI handed to other apps is a MediaStore one.  A FileProvider URI is only
     * readable by the package it is granted to, which made Telegram and friends
     * fall back to pasting the URI text instead of the picture.
     */
    private fun saveImage(bytes: ByteArray): Uri? {
        val extension = extensionFor(bytes)
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, "southbridge_${System.currentTimeMillis()}.$extension")
            put(MediaStore.Images.Media.MIME_TYPE, mimeFor(extension))
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Southbridge")
            }
        }
        val resolver = appContext.contentResolver
        val uri = runCatching { resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values) }
            .onFailure { diag("media store insert failed: ${it.message}") }
            .getOrNull() ?: return null
        runCatching {
            resolver.openOutputStream(uri)?.use { output -> output.write(bytes) }
        }.onFailure {
            diag("clipboard image write failed: ${it.message}")
            runCatching { resolver.delete(uri, null, null) }
            return null
        }
        pruneOldImages(resolver)
        return uri
    }

    /** Keep the newest [KEEP_IMAGES] pictures so the collection cannot grow. */
    private fun pruneOldImages(resolver: android.content.ContentResolver) {
        runCatching {
            val projection = arrayOf(MediaStore.Images.Media._ID)
            val selection = "${MediaStore.Images.Media.RELATIVE_PATH}=?"
            val args = arrayOf("Pictures/Southbridge")
            resolver.query(
                MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                projection,
                selection,
                args,
                "${MediaStore.Images.Media.DATE_ADDED} DESC",
            )?.use { cursor ->
                val stale = mutableListOf<Uri>()
                while (cursor.count > KEEP_IMAGES && cursor.moveToNext()) {
                    stale += android.content.ContentUris.withAppendedId(
                        MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                        cursor.getLong(0),
                    )
                }
                stale.forEach { resolver.delete(it, null, null) }
            }
        }.onFailure { diag("clipboard cleanup failed: ${it.message}") }
    }

    private fun mimeFor(extension: String): String = when (extension) {
        "jpg" -> "image/jpeg"
        "gif" -> "image/gif"
        "bmp" -> "image/bmp"
        "webp" -> "image/webp"
        else -> "image/png"
    }

    private fun extensionFor(bytes: ByteArray): String = when {
        bytes.size >= 8 && bytes[0] == 0x89.toByte() && bytes[1] == 0x50.toByte() -> "png"
        bytes.size >= 3 && bytes[0] == 0xFF.toByte() && bytes[1] == 0xD8.toByte() -> "jpg"
        bytes.size >= 4 && bytes[0] == 'G'.code.toByte() && bytes[1] == 'I'.code.toByte() -> "gif"
        bytes.size >= 4 && bytes[0] == 'B'.code.toByte() && bytes[1] == 'M'.code.toByte() -> "bmp"
        bytes.size >= 12 && bytes[8] == 'W'.code.toByte() && bytes[9] == 'E'.code.toByte() -> "webp"
        else -> "png"
    }

    private fun digestOf(content: ClipContent): String {
        val digest = MessageDigest.getInstance("SHA-256")
        when (content) {
            is ClipContent.Text -> {
                digest.update(TEXT_TAG)
                digest.update(content.value.toByteArray(Charsets.UTF_8))
            }
            is ClipContent.Image -> {
                digest.update(IMAGE_TAG)
                digest.update(content.bytes)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    companion object {
        private const val TAG = "ClipboardSync"
        private const val LABEL = "Southbridge"

        const val CLIPBOARD_TEXT = 0x53
        const val CLIPBOARD_IMAGE = 0x54

        @Volatile
        private var active: ClipboardSyncModule? = null

        private val notifyScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        /**
         * The app UI came to the foreground: pick up a clip we could not read
         * before.  On a cold launch the service (and with it this module) may
         * not exist yet when the activity resumes, so retry for a few seconds.
         */
        fun notifyForeground() {
            val current = active
            if (current != null) {
                current.recheck()
                return
            }
            notifyScope.launch {
                repeat(10) {
                    delay(300)
                    val module = active
                    if (module != null) {
                        module.recheck()
                        return@launch
                    }
                }
            }
        }

        private const val DIAG_FILE = "clipboard_diag.log"
        private const val MAX_IMAGE_BYTES = 8 * 1024 * 1024
        private const val KEEP_IMAGES = 3
        private val TEXT_TAG = byteArrayOf(0x74)
        private val IMAGE_TAG = byteArrayOf(0x69)
    }
}
