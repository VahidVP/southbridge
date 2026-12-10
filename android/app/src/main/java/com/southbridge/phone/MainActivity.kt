package com.southbridge.phone

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.widget.Toast
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.lifecycleScope
import com.southbridge.phone.biometrics.AuthBridge
import com.southbridge.phone.biometrics.AuthHost
import com.southbridge.phone.biometrics.BiometricAuthenticator
import com.southbridge.phone.biometrics.CryptoHex
import com.southbridge.phone.clipboard.ClipboardSyncModule
import com.southbridge.phone.config.AppConfig
import com.southbridge.phone.files.FileTransferModule
import com.southbridge.phone.macro.MacroBus
import com.southbridge.phone.protocol.BioStatus
import com.southbridge.phone.service.BridgeForegroundService
import com.southbridge.phone.ui.screens.SouthbridgeDashboard
import com.southbridge.phone.ui.theme.ObsidianColors
import com.southbridge.phone.ui.theme.SouthbridgeTheme
import kotlinx.coroutines.launch

class MainActivity : FragmentActivity() {
    private lateinit var config: AppConfig
    private val biometric = BiometricAuthenticator()
    private var resumeTick by mutableIntStateOf(0)

    /** PC challenges land here whenever the activity is in the foreground. */
    private val authHost = object : AuthHost {
        override fun launchPrompt(nonce: ByteArray, responder: (Int, ByteArray?) -> Unit) {
            lifecycleScope.launch {
                val (status, signature) = biometric.signNonce(this@MainActivity, nonce)
                responder(status, signature)
            }
        }
    }

    private val permissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { _ ->
            // Start the bridge even if optional sensors (camera/mic) were declined.
            ensureService()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        config = AppConfig(this)
        requestRuntimePermissions()
        if (handleShare(intent)) {
            // Arrived from a share sheet: enqueue the files and leave.
            finish()
            return
        }
        handleUsbIntent(intent)
        setContent {
            SouthbridgeTheme {
                Box(modifier = Modifier.fillMaxSize().background(ObsidianColors.Bg)) {
                    SouthbridgeDashboard(
                        config = config,
                        resumeTick = resumeTick,
                        onToggleService = { enabled ->
                            config.serviceEnabled = enabled
                            if (enabled) ensureService() else BridgeForegroundService.stop(this@MainActivity)
                        },
                        onConnect = {
                            if (config.serviceEnabled) BridgeForegroundService.connect(this@MainActivity)
                        },
                        onDisconnect = {
                            BridgeForegroundService.disconnectLink(this@MainActivity)
                        },
                        onSelectMode = { usbMode ->
                            if (config.serviceEnabled) {
                                BridgeForegroundService.setConnectionMode(this@MainActivity, usbMode)
                            }
                        },
                        onManualConnect = { host, port ->
                            if (config.serviceEnabled) {
                                BridgeForegroundService.connectManual(this@MainActivity, host, port)
                            }
                        },
                        onConnectUsb = {
                            if (config.serviceEnabled) BridgeForegroundService.connectUsb(this@MainActivity)
                        },
                        onToggleModule = { name, enabled ->
                            if (config.serviceEnabled) {
                                BridgeForegroundService.setModule(this@MainActivity, name, enabled)
                            }
                        },
                        onMacro = { id -> MacroBus.publish(id) },
                        onSetGain = { gain -> BridgeForegroundService.setMicGain(this@MainActivity, gain) },
                        onSetMicNoise = { suppression, gate ->
                            BridgeForegroundService.setMicNoise(this@MainActivity, suppression, gate)
                        },
                        onOpenMonitor = { device ->
                            BridgeForegroundService.openSecondMonitor(this@MainActivity, device)
                        },
                        onCloseMonitor = { BridgeForegroundService.closeSecondMonitor(this@MainActivity) },
                        onPower = ::requestPower,
                        isIgnoringBattery = ::isIgnoringBattery,
                        onOpenBatterySettings = ::openBatterySettings,
                    )
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        resumeTick++
        // Android only lets a focused app read the clipboard: re-read anything
        // that was copied while the app was backgrounded.
        ClipboardSyncModule.notifyForeground()
        // Foreground: PC challenges can be answered with a fingerprint prompt now.
        AuthBridge.host = authHost
    }

    override fun onPause() {
        AuthBridge.detachHost(authHost)
        super.onPause()
    }

    /**
     * A power action the PC is about to execute: sign it with the phone
     * fingerprint first, then hand the signature to the service to send.
     */
    private fun requestPower(action: String) {
        if (!biometric.isAvailable(this)) {
            Toast.makeText(
                this,
                "Add a fingerprint in Android settings — power actions need it",
                Toast.LENGTH_LONG,
            ).show()
            return
        }
        val ts = System.currentTimeMillis()
        lifecycleScope.launch {
            val (status, signature) = biometric.signNonce(
                this@MainActivity,
                "power:$action:$ts".toByteArray(),
                title = "PC power",
                subtitle = "Approve: $action the computer",
            )
            when {
                status == BioStatus.OK && signature != null ->
                    BridgeForegroundService.sendPower(action, ts, CryptoHex.bytesToHex(signature))
                status == BioStatus.TIMEOUT ->
                    Toast.makeText(this@MainActivity, "Power action cancelled", Toast.LENGTH_SHORT).show()
                else ->
                    Toast.makeText(
                        this@MainActivity,
                        "Fingerprint not recognised — power action not sent",
                        Toast.LENGTH_LONG,
                    ).show()
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        // singleTask: the app was already open - keep it open after enqueueing.
        handleShare(intent)
        handleUsbIntent(intent)
    }

    private fun handleUsbIntent(intent: Intent?) {
        if (intent == null) return
        if (intent.action == "com.southbridge.phone.ACTION_USB" || intent.getBooleanExtra("connect_usb", false)) {
            if (!config.serviceEnabled) return
            config.usbMode = true
            BridgeForegroundService.connectUsb(this)
        }
    }

    /**
     * ACTION_SEND / SEND_MULTIPLE from another app: queue the shared URIs for
     * the PC transfer and report back whether anything was accepted.
     */
    private fun handleShare(intent: Intent?): Boolean {
        val action = intent?.action
        if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) return false
        val uris = mutableListOf<Uri>()
        intent.clipData?.let { clip ->
            for (index in 0 until clip.itemCount) {
                clip.getItemAt(index).uri?.let { uris += it }
            }
        }
        if (uris.isEmpty()) {
            @Suppress("DEPRECATION")
            intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)?.let { uris += it }
        }
        if (uris.isEmpty()) {
            @Suppress("DEPRECATION")
            intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)?.forEach { uri ->
                if (uri != null) uris += uri
            }
        }
        if (uris.isEmpty()) return false
        android.util.Log.i("FileTransfer", "share uris: ${uris.joinToString { it.toString() }}")
        if (!config.serviceEnabled) {
            Toast.makeText(this, "Southbridge is switched off — turn the service on first", Toast.LENGTH_LONG).show()
            return true
        }
        // A share can arrive with the service down: boot it so the queued
        // URIs are drained as soon as the module comes up.
        ensureService()
        val queued = FileTransferModule.sendFiles(uris)
        android.util.Log.i("FileTransfer", "share intent: ${uris.size} uri(s), accepted=$queued")
        Toast.makeText(
            this,
            if (queued) {
                "Sending ${uris.size} file(s) to the PC"
            } else {
                "Southbridge is not running or not connected to the PC"
            },
            Toast.LENGTH_LONG,
        ).show()
        return true
    }

    private fun requestRuntimePermissions() {
        val needed = mutableListOf(
            Manifest.permission.RECORD_AUDIO,
            Manifest.permission.CAMERA,
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            needed += Manifest.permission.POST_NOTIFICATIONS
            val hasFullMedia = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.READ_MEDIA_IMAGES,
            ) == PackageManager.PERMISSION_GRANTED
            val hasSelectedMedia = Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE &&
                ContextCompat.checkSelfPermission(
                    this,
                    Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED,
                ) == PackageManager.PERMISSION_GRANTED
            if (!hasFullMedia && !hasSelectedMedia) {
                needed += Manifest.permission.READ_MEDIA_IMAGES
            }
        } else {
            needed += Manifest.permission.READ_EXTERNAL_STORAGE
        }
        val missing = needed.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) ensureService() else permissionLauncher.launch(missing.toTypedArray())
    }

    private fun ensureService() {
        if (config.serviceEnabled) BridgeForegroundService.start(this)
    }

    private fun isIgnoringBattery(): Boolean {
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        return pm.isIgnoringBatteryOptimizations(packageName)
    }

    private fun openBatterySettings() {
        val packageUri = Uri.parse("package:$packageName")
        val candidates = buildList {
            if (!isIgnoringBattery()) {
                add(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, packageUri))
            }
            add(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            add(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, packageUri))
            add(Intent(Settings.ACTION_SETTINGS))
        }
        for (intent in candidates) {
            if (runCatching { startActivity(intent) }.isSuccess) {
                return
            }
        }
        Toast.makeText(this, "Could not open Battery Settings on this device", Toast.LENGTH_SHORT).show()
    }
}
