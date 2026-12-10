package com.southbridge.phone.ui.screens

import android.app.Activity
import android.content.Intent
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.southbridge.phone.MonitorViewer
import com.southbridge.phone.config.AppConfig
import com.southbridge.phone.files.FileTransferModule
import com.southbridge.phone.files.TransferBus
import com.southbridge.phone.macro.MacroDeckModule
import com.southbridge.phone.net.LanNetworkHelper
import com.southbridge.phone.net.PcMicInfo
import com.southbridge.phone.service.BridgeForegroundService
import com.southbridge.phone.service.MonitorBus
import com.southbridge.phone.service.VolumeBus
import com.southbridge.phone.telemetry.TelemetryStore
import com.southbridge.phone.ui.components.CornerToggle
import com.southbridge.phone.ui.components.GlyphKind
import com.southbridge.phone.ui.components.HardwareGlyph
import com.southbridge.phone.ui.components.HeroLinkCard
import com.southbridge.phone.ui.components.ObsidianCard
import com.southbridge.phone.ui.components.PeripheralLaunchTile
import com.southbridge.phone.ui.components.SectionHeader
import com.southbridge.phone.ui.components.TelemetryMetricBar
import com.southbridge.phone.ui.dialogs.AdapterEntry
import com.southbridge.phone.ui.dialogs.AdapterPickerSheet
import com.southbridge.phone.ui.dialogs.AirMouseDialog
import com.southbridge.phone.ui.dialogs.MonitorPickerDialog
import com.southbridge.phone.ui.theme.ObsidianColors
import com.southbridge.phone.ui.theme.ObsidianType
import kotlin.math.abs
import kotlinx.coroutines.delay

private enum class WorkbenchTab(val label: String) {
    INPUT("Input & Clipboard"),
    AUDIO("Audio & Camera"),
    SYSTEM("Power & Files"),
}

@Composable
fun SouthbridgeDashboard(
    config: AppConfig,
    resumeTick: Int = 0,
    onToggleService: (Boolean) -> Unit,
    onConnect: () -> Unit,
    onDisconnect: () -> Unit,
    onSelectMode: (Boolean) -> Unit,
    onManualConnect: (String, Int) -> Unit,
    onConnectUsb: () -> Unit,
    onToggleModule: (String, Boolean) -> Unit,
    onMacro: (Int) -> Unit,
    onSetGain: (Float) -> Unit,
    onSetMicNoise: (Boolean, Float) -> Unit,
    onOpenMonitor: (String) -> Unit,
    onCloseMonitor: () -> Unit,
    onPower: (String) -> Unit,
    isIgnoringBattery: () -> Boolean,
    onOpenBatterySettings: () -> Unit,
) {
    val scopeState by BridgeForegroundService.sessionState.collectAsState()
    val peerHost by BridgeForegroundService.peerHost.collectAsState()
    val discoveredPeers by BridgeForegroundService.discoveredPeers.collectAsState()
    val pcAdapters by BridgeForegroundService.pcAdapters.collectAsState()
    val savedTarget by BridgeForegroundService.savedTarget.collectAsState()
    val linkNotice by BridgeForegroundService.linkNotice.collectAsState()
    val localWifiIp by LanNetworkHelper.localWifiIp.collectAsState()
    val paired by BridgeForegroundService.paired.collectAsState()
    val modules by BridgeForegroundService.modules.collectAsState()
    val pcMicInfo by BridgeForegroundService.pcMicInfo.collectAsState()

    val context = LocalContext.current
    val viewerActivity = context as? Activity

    var isUsbMode by remember { mutableStateOf(config.usbMode) }
    var serviceOn by remember { mutableStateOf(config.serviceEnabled) }
    var host by remember { mutableStateOf(config.savedLanHost.ifEmpty { config.manualHost }) }
    var port by remember { mutableStateOf(config.savedLanPort.toString()) }
    var showAdapterSheet by remember { mutableStateOf(false) }
    var showAirMouse by remember { mutableStateOf(false) }
    var showMonitor by remember { mutableStateOf(false) }
    var showMonitorPicker by remember { mutableStateOf(false) }
    var monitorControlMode by remember { mutableStateOf(false) }
    var lastAirMouseEnabled by remember { mutableStateOf(modules["imu"] == true) }
    var activeTab by remember { mutableStateOf(WorkbenchTab.INPUT) }
    var pendingPowerAction by remember { mutableStateOf<String?>(null) }

    val batteryOk = remember { mutableStateOf(isIgnoringBattery()) }
    LaunchedEffect(resumeTick) {
        batteryOk.value = isIgnoringBattery()
        serviceOn = config.serviceEnabled
    }
    LaunchedEffect(serviceOn) {
        if (!serviceOn) {
            showAdapterSheet = false
            showAirMouse = false
            showMonitorPicker = false
            pendingPowerAction = null
        }
    }

    val connected = serviceOn && scopeState == "connected"
    val isUsbHost = remember(peerHost) { LanNetworkHelper.isHostOnUsb(peerHost) }
    val isUsbConnected = connected && isUsbHost
    val isWifiConnected = connected && !isUsbHost
    val localIp = localWifiIp.ifEmpty {
        remember(scopeState, serviceOn) { LanNetworkHelper.getPhoneWifiIpv4() }
    }

    val pickFiles = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenMultipleDocuments(),
    ) { uris ->
        if (uris.isNotEmpty() && !FileTransferModule.sendFiles(uris)) {
            Toast.makeText(
                viewerActivity ?: context,
                "Southbridge is not connected to the PC",
                Toast.LENGTH_SHORT,
            ).show()
        }
    }

    LaunchedEffect(savedTarget, isUsbMode) {
        if (!isUsbMode && savedTarget != null && savedTarget!!.ip.isNotEmpty()) {
            host = savedTarget!!.ip
            port = config.savedLanPort.toString()
        }
    }
    LaunchedEffect(modules["imu"], serviceOn, connected) {
        val enabled = serviceOn && connected && modules["imu"] == true
        if (enabled && !lastAirMouseEnabled) showAirMouse = true
        if (!enabled) showAirMouse = false
        lastAirMouseEnabled = enabled
    }

    val savedHost = savedTarget?.ip?.takeIf { it.isNotEmpty() } ?: config.savedLanHost
    val savedPort = config.savedLanPort
    val savedAdapterLabel = savedTarget?.name?.takeIf { it.isNotEmpty() }
        ?: config.savedLanAdapter.takeIf { it.isNotEmpty() }
        ?: pcAdapters.firstOrNull { it.ip == savedHost }?.name
        ?: ""
    val activeAdapterName = remember(peerHost, pcAdapters, savedHost, savedAdapterLabel) {
        val activeIp = peerHost.substringBefore(":")
        pcAdapters.firstOrNull { it.ip == activeIp }?.name?.takeIf { it.isNotEmpty() }
            ?: if (activeIp == savedHost) savedAdapterLabel else ""
    }

    val mergedAdapters = remember(discoveredPeers, pcAdapters, savedPort) {
        val byIp = LinkedHashMap<String, AdapterEntry>()
        for (peer in discoveredPeers) {
            val pcName = peer.name.ifEmpty { "Southbridge PC" }
            if (peer.adapters.isNotEmpty()) {
                for (adapter in peer.adapters) {
                    if (LanNetworkHelper.isUsableLanIpv4(adapter.ip)) {
                        byIp.putIfAbsent(
                            adapter.ip,
                            AdapterEntry(
                                pcName = pcName,
                                adapterName = adapter.name.ifEmpty { "LAN" },
                                ip = adapter.ip,
                                port = peer.tcpPort,
                            ),
                        )
                    }
                }
            } else {
                for (addr in peer.addresses) {
                    if (LanNetworkHelper.isUsableLanIpv4(addr)) {
                        byIp.putIfAbsent(
                            addr,
                            AdapterEntry(
                                pcName = pcName,
                                adapterName = "LAN",
                                ip = addr,
                                port = peer.tcpPort,
                            ),
                        )
                    }
                }
            }
        }
        for (adapter in pcAdapters) {
            if (LanNetworkHelper.isUsableLanIpv4(adapter.ip)) {
                byIp.putIfAbsent(
                    adapter.ip,
                    AdapterEntry(
                        pcName = "Southbridge PC",
                        adapterName = adapter.name.ifEmpty { "LAN" },
                        ip = adapter.ip,
                        port = savedPort,
                    ),
                )
            }
        }
        byIp.values.toList()
    }

    fun toggleModuleAndSyncUi(name: String, checked: Boolean) {
        if (!serviceOn || !connected) return
        onToggleModule(name, checked)
        if (name == "imu") showAirMouse = checked
        if (name == "monitor_control" && !checked) {
            monitorControlMode = false
            showMonitorPicker = false
        }
    }

    Scaffold(
        containerColor = ObsidianColors.Bg,
        contentWindowInsets = WindowInsets.safeDrawing,
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            // Top Brand Header + Master App On/Off Toggle
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(36.dp)
                            .clip(RoundedCornerShape(10.dp))
                            .background(if (serviceOn) ObsidianColors.CyanDim else ObsidianColors.SurfaceElevated)
                            .border(
                                1.dp,
                                if (serviceOn) ObsidianColors.Cyan.copy(alpha = 0.4f) else ObsidianColors.Border,
                                RoundedCornerShape(10.dp),
                            ),
                        contentAlignment = Alignment.Center,
                    ) {
                        HardwareGlyph(
                            kind = GlyphKind.CHIP,
                            tint = if (serviceOn) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                    Column {
                        Text("Southbridge", style = MaterialTheme.typography.headlineSmall)
                        Text(
                            "Virtual motherboard bridge",
                            style = MaterialTheme.typography.bodySmall,
                            color = ObsidianColors.TextSecondary,
                        )
                    }
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = if (serviceOn) "APP ON" else "APP OFF",
                        style = ObsidianType.MicroLabel,
                        color = if (serviceOn) ObsidianColors.Emerald else ObsidianColors.TextMuted,
                    )
                    Switch(
                        checked = serviceOn,
                        onCheckedChange = { enabled ->
                            serviceOn = enabled
                            onToggleService(enabled)
                        },
                    )
                }
            }

            // Primary Hero Link Card
            HeroLinkCard(
                serviceOn = serviceOn,
                sessionState = scopeState,
                paired = paired,
                usbMode = isUsbMode,
                savedAdapterName = activeAdapterName.ifEmpty { savedAdapterLabel },
                peerHost = peerHost,
                phoneWifiIp = localIp,
                linkNotice = if (!isWifiConnected) linkNotice else "",
                adapterCount = mergedAdapters.size,
                onConnectClick = {
                    if (!serviceOn) return@HeroLinkCard
                    if (isUsbMode) {
                        onConnectUsb()
                    } else {
                        val targetIp = host.trim().ifEmpty { savedHost }
                        val parsedPort = port.trim().toIntOrNull() ?: savedPort
                        if (targetIp.isNotEmpty()) {
                            onManualConnect(targetIp, parsedPort)
                        } else if (discoveredPeers.isNotEmpty()) {
                            onConnect()
                        } else {
                            showAdapterSheet = true
                        }
                    }
                },
                onDisconnectClick = {
                    if (serviceOn) onDisconnect()
                },
                onSelectUsb = { usb ->
                    if (!serviceOn) return@HeroLinkCard
                    isUsbMode = usb
                    config.usbMode = usb
                    if (!usb && savedHost.isNotEmpty()) {
                        host = savedHost
                        port = savedPort.toString()
                    }
                    onSelectMode(usb)
                },
                onOpenAdapters = { if (serviceOn) showAdapterSheet = true },
            )

            // USB Tethering Utility Card when USB Tunnel is selected
            if (isUsbMode) {
                UsbTunnelCard(
                    serviceOn = serviceOn,
                    isUsbConnected = isUsbConnected,
                    peerHost = peerHost,
                    connected = connected,
                    onConnectUsb = {
                        if (!serviceOn) return@UsbTunnelCard
                        config.usbMode = true
                        onConnectUsb()
                    },
                )
            }

            // Everything below stays dimmed and disabled while the master app toggle is OFF
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .alpha(if (serviceOn) 1f else 0.42f),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                // Peripheral Launchpad Grid (2x2 with corner On/Off toggles)
                SectionHeader(
                    title = "Peripheral Launchpad",
                    badge = if (!serviceOn) "DISABLED" else if (connected) "LIVE" else "STANDBY",
                    accent = if (!serviceOn) ObsidianColors.TextMuted else if (connected) ObsidianColors.Emerald else ObsidianColors.TextMuted,
                )
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        val imuOn = modules["imu"] == true
                        PeripheralLaunchTile(
                            title = "Air Mouse",
                            subtitle = if (!connected) "Connect PC to use" else if (imuOn) "Tap to open touchpad" else "Toggle switch on",
                            glyph = GlyphKind.MOUSE,
                            accent = ObsidianColors.Cyan,
                            enabled = connected && imuOn,
                            toggleChecked = imuOn,
                            toggleEnabled = connected,
                            onToggle = { toggleModuleAndSyncUi("imu", it) },
                            onClick = { showAirMouse = true },
                            modifier = Modifier.weight(1f),
                        )
                        val monitorOn = modules["monitor"] == true
                        PeripheralLaunchTile(
                            title = "Second Screen",
                            subtitle = if (!connected) "Connect PC to use" else if (monitorOn) "Tap to mirror display" else "Toggle switch on",
                            glyph = GlyphKind.MONITOR,
                            accent = ObsidianColors.Emerald,
                            enabled = connected && monitorOn,
                            toggleChecked = monitorOn,
                            toggleEnabled = connected,
                            onToggle = { toggleModuleAndSyncUi("monitor", it) },
                            onClick = {
                                monitorControlMode = false
                                showMonitor = true
                                onOpenMonitor("")
                            },
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        val monCtrlOn = modules["monitor_control"] == true
                        PeripheralLaunchTile(
                            title = "Control Monitor",
                            subtitle = if (!connected) "Connect PC to use" else if (monCtrlOn) "Tap to pick display" else "Toggle switch on",
                            glyph = GlyphKind.CHIP,
                            accent = ObsidianColors.Amber,
                            enabled = connected && monCtrlOn,
                            toggleChecked = monCtrlOn,
                            toggleEnabled = connected,
                            onToggle = { toggleModuleAndSyncUi("monitor_control", it) },
                            onClick = {
                                showMonitorPicker = true
                                MonitorBus.requestList()
                            },
                            modifier = Modifier.weight(1f),
                        )
                        QuickFileTile(
                            connected = connected,
                            serviceOn = serviceOn,
                            onPickFiles = { pickFiles.launch(arrayOf("*/*")) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }

                // Live PC Telemetry Card (always active when connected)
                TelemetrySection(
                    serviceOn = serviceOn,
                    connected = connected,
                )

                // 3-Tab Workbench (no separate Modules tab; each card owns its corner toggle)
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    WorkbenchTab.entries.forEach { tab ->
                        val selected = tab == activeTab
                        Surface(
                            modifier = Modifier
                                .clip(RoundedCornerShape(10.dp))
                                .clickable(enabled = serviceOn) { activeTab = tab },
                            shape = RoundedCornerShape(10.dp),
                            color = if (selected && serviceOn) ObsidianColors.CyanDim else ObsidianColors.Surface,
                            border = BorderStroke(
                                1.dp,
                                if (selected && serviceOn) ObsidianColors.Cyan.copy(alpha = 0.5f) else ObsidianColors.Border,
                            ),
                        ) {
                            Text(
                                text = tab.label,
                                style = MaterialTheme.typography.labelMedium,
                                color = if (!serviceOn) ObsidianColors.TextMuted else if (selected) ObsidianColors.Cyan else ObsidianColors.TextSecondary,
                                modifier = Modifier.padding(horizontal = 14.dp, vertical = 9.dp),
                            )
                        }
                    }
                }

                when (activeTab) {
                    WorkbenchTab.INPUT -> {
                        val kbModuleOn = modules["keyboard"] == true
                        TypeOnPcSection(
                            connected = connected,
                            serviceOn = serviceOn,
                            keyboardModuleOn = kbModuleOn,
                            onToggleKeyboard = { toggleModuleAndSyncUi("keyboard", it) },
                        )
                        val clipOn = modules["clipboard"] == true
                        ClipboardSection(
                            connected = connected,
                            clipboardOn = clipOn,
                            onToggleClipboard = { toggleModuleAndSyncUi("clipboard", it) },
                        )
                        val macroOn = modules["macro"] == true
                        MacroDeckSection(
                            connected = connected,
                            macroOn = macroOn,
                            onToggleMacro = { toggleModuleAndSyncUi("macro", it) },
                            onMacro = onMacro,
                        )
                    }

                    WorkbenchTab.AUDIO -> {
                        val volumeOn = modules["volume"] == true
                        VolumeMixerSection(
                            connected = connected,
                            serviceOn = serviceOn,
                            volumeEnabled = volumeOn,
                            onToggleVolume = { toggleModuleAndSyncUi("volume", it) },
                        )
                        val micOn = modules["mic"] == true
                        MicControlSection(
                            config = config,
                            connected = connected,
                            serviceOn = serviceOn,
                            micEnabled = micOn,
                            pcMicInfo = pcMicInfo,
                            onToggleMic = { toggleModuleAndSyncUi("mic", it) },
                            onSetGain = onSetGain,
                            onSetMicNoise = onSetMicNoise,
                        )
                        val camOn = modules["camera"] == true
                        VirtualCameraSection(
                            connected = connected,
                            cameraOn = camOn,
                            usbMode = isUsbMode,
                            onToggleCamera = { toggleModuleAndSyncUi("camera", it) },
                        )
                    }

                    WorkbenchTab.SYSTEM -> {
                        FileTransferSection(
                            connected = connected,
                            serviceOn = serviceOn,
                            onPickFiles = { pickFiles.launch(arrayOf("*/*")) },
                        )
                        PowerControlSection(
                            connected = connected,
                            serviceOn = serviceOn,
                            onImmediatePower = onPower,
                            onConfirmPower = { pendingPowerAction = it },
                        )
                        BatterySection(
                            enabled = serviceOn,
                            batteryOk = batteryOk,
                            isIgnoringBattery = isIgnoringBattery,
                            onOpenBatterySettings = onOpenBatterySettings,
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(16.dp))
        }
    }

    if (showAdapterSheet && serviceOn) {
        AdapterPickerSheet(
            savedHost = savedHost,
            savedPort = savedPort,
            savedAdapterLabel = savedAdapterLabel,
            isWifiConnected = isWifiConnected,
            peerHost = peerHost,
            localWifiIp = localIp,
            entries = mergedAdapters,
            manualHost = host,
            manualPort = port,
            onManualHostChange = { host = it },
            onManualPortChange = { port = it },
            onConnectTarget = { ip, p ->
                host = ip
                port = p.toString()
                onManualConnect(ip, p)
            },
            onDismiss = { showAdapterSheet = false },
        )
    }

    if (showMonitorPicker && serviceOn) {
        MonitorPickerDialog(
            onPick = { device ->
                showMonitorPicker = false
                monitorControlMode = true
                onOpenMonitor(device)
                showMonitor = true
            },
            onDismiss = { showMonitorPicker = false },
        )
    }

    if (showAirMouse && serviceOn && connected && modules["imu"] == true) {
        AirMouseDialog(connected = connected, onDismiss = { showAirMouse = false })
    }

    if (showMonitor) {
        MonitorViewer(
            activity = viewerActivity,
            controlMode = monitorControlMode,
            onDismiss = {
                showMonitor = false
                onCloseMonitor()
            },
        )
    }

    pendingPowerAction?.let { action ->
        AlertDialog(
            onDismissRequest = { pendingPowerAction = null },
            containerColor = ObsidianColors.Surface,
            titleContentColor = ObsidianColors.TextPrimary,
            textContentColor = ObsidianColors.TextSecondary,
            title = { Text("Confirm PC ${action.replaceFirstChar { it.uppercase() }}") },
            text = {
                Text("Proceeding will ask for your fingerprint and immediately send $action to your PC.")
            },
            confirmButton = {
                Button(
                    onClick = {
                        val confirmed = pendingPowerAction
                        pendingPowerAction = null
                        if (confirmed != null && serviceOn) onPower(confirmed)
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = ObsidianColors.Rose,
                        contentColor = ObsidianColors.TextPrimary,
                    ),
                ) {
                    Text("Approve & Send")
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingPowerAction = null }) {
                    Text("Cancel", color = ObsidianColors.TextSecondary)
                }
            },
        )
    }
}

@Composable
private fun QuickFileTile(
    connected: Boolean,
    serviceOn: Boolean,
    onPickFiles: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val transfer by TransferBus.state.collectAsState()
    val badge = if (!serviceOn) {
        "OFF"
    } else if (transfer.active && transfer.total > 0) {
        "${transfer.bytes * 100 / transfer.total}%"
    } else if (connected) {
        "SEND"
    } else {
        "OFF"
    }
    PeripheralLaunchTile(
        title = "Send Files",
        subtitle = if (!serviceOn || !connected) "Connect PC to send" else if (transfer.active) transfer.message else "Stream to Downloads",
        glyph = GlyphKind.FILE,
        accent = ObsidianColors.Violet,
        enabled = connected && serviceOn && !transfer.active,
        badge = badge,
        onClick = onPickFiles,
        modifier = modifier,
    )
}

@Composable
private fun UsbTunnelCard(
    serviceOn: Boolean,
    isUsbConnected: Boolean,
    peerHost: String,
    connected: Boolean,
    onConnectUsb: () -> Unit,
) {
    val context = LocalContext.current
    val hasUsbTether = remember(connected, peerHost) {
        runCatching {
            java.net.NetworkInterface.getNetworkInterfaces()?.toList()?.any { iface ->
                val n = iface.name.lowercase()
                (n.contains("rndis") || n.contains("usb") || n.contains("ncm")) &&
                    iface.inetAddresses.toList().any { it is java.net.Inet4Address && !it.isLoopbackAddress }
            } == true
        }.getOrDefault(false)
    }
    ObsidianCard(
        accentColor = if (!serviceOn) ObsidianColors.Border else if (isUsbConnected) ObsidianColors.Emerald else ObsidianColors.Amber,
        containerColor = ObsidianColors.Surface,
        modifier = Modifier.alpha(if (serviceOn) 1f else 0.52f),
    ) {
        Text(
            text = when {
                !serviceOn -> "USB Tunnel Disabled"
                isUsbConnected -> "USB Tunnel Active (Low Latency)"
                hasUsbTether -> "USB RNDIS Interface Detected · Negotiating..."
                else -> "USB Tunnel Ready"
            },
            style = MaterialTheme.typography.titleSmall,
            color = if (!serviceOn) ObsidianColors.TextMuted else if (isUsbConnected) ObsidianColors.Emerald else ObsidianColors.TextPrimary,
        )
        Text(
            text = when {
                !serviceOn -> "Turn the top app switch ON to use USB tunneling."
                isUsbConnected -> "Streaming unfragmented camera, mic & controls over physical USB ($peerHost)."
                hasUsbTether -> "Auto-negotiating high-speed link with your PC."
                else -> "Works over ADB reverse or USB Tethering (RNDIS). Enable USB Tethering below if unplugged."
            },
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!isUsbConnected && !hasUsbTether) {
                OutlinedButton(
                    onClick = {
                        runCatching {
                            context.startActivity(
                                Intent("android.settings.TETHER_SETTINGS")
                                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                            )
                        }
                    },
                    enabled = serviceOn,
                    shape = RoundedCornerShape(10.dp),
                    border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                    modifier = Modifier.weight(1f),
                ) {
                    Text("USB Tether Settings", color = if (serviceOn) ObsidianColors.Amber else ObsidianColors.TextMuted, maxLines = 1)
                }
            }
            Button(
                onClick = onConnectUsb,
                enabled = serviceOn,
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = ObsidianColors.Emerald,
                    contentColor = ObsidianColors.Bg,
                    disabledContainerColor = ObsidianColors.SurfaceElevated,
                    disabledContentColor = ObsidianColors.TextMuted,
                ),
                modifier = Modifier.weight(1f),
            ) {
                Text(if (isUsbConnected) "Reconnect USB" else "Connect USB Now", maxLines = 1)
            }
        }
    }
}

@Composable
private fun TelemetrySection(
    serviceOn: Boolean,
    connected: Boolean,
) {
    val telemetry by TelemetryStore.state.collectAsState()
    val liveActive = serviceOn && connected
    val cpuUsage = if (liveActive) telemetry.cpuUsage else 0f
    val gpuUsage = if (liveActive) telemetry.gpuUsage else 0f
    val memUsage = if (liveActive) telemetry.memUsage else 0f
    val cpuTemp = if (liveActive) telemetry.cpuTemp else null
    val gpuTemp = if (liveActive) telemetry.gpuTemp else null

    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.CHIP,
                    tint = if (liveActive) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("PC Telemetry", style = MaterialTheme.typography.titleSmall)
            }
            Text(
                text = if (liveActive) "LIVE" else "IDLE",
                style = ObsidianType.MicroLabel,
                color = if (liveActive) ObsidianColors.Emerald else ObsidianColors.TextMuted,
            )
        }
        TelemetryMetricBar(
            label = "CPU  ·  ${temperatureLabel(cpuTemp)}",
            valueText = "${"%.0f".format(cpuUsage)}%",
            fraction = cpuUsage / 100f,
            color = if (liveActive) ObsidianColors.Cyan else ObsidianColors.TextMuted,
        )
        TelemetryMetricBar(
            label = "GPU  ·  ${temperatureLabel(gpuTemp)}",
            valueText = "${"%.0f".format(gpuUsage)}%",
            fraction = gpuUsage / 100f,
            color = if (liveActive) ObsidianColors.Emerald else ObsidianColors.TextMuted,
        )
        TelemetryMetricBar(
            label = "Memory",
            valueText = "${"%.0f".format(memUsage)}%",
            fraction = memUsage / 100f,
            color = if (liveActive) ObsidianColors.Amber else ObsidianColors.TextMuted,
        )
    }
}

@Composable
private fun VolumeMixerSection(
    connected: Boolean,
    serviceOn: Boolean,
    volumeEnabled: Boolean,
    onToggleVolume: (Boolean) -> Unit,
) {
    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.VOLUME,
                    tint = if (volumeEnabled && connected) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Volume & Mixer", style = MaterialTheme.typography.titleMedium)
            }
            CornerToggle(
                checked = volumeEnabled,
                enabled = connected,
                accent = ObsidianColors.Cyan,
                onCheckedChange = onToggleVolume,
            )
        }
        if (!volumeEnabled) {
            Text(
                "Toggle ON in the top-right corner to control PC master & per-app volume.",
                style = MaterialTheme.typography.bodySmall,
                color = ObsidianColors.TextSecondary,
            )
        } else {
            val vol by VolumeBus.state.collectAsState()
            val volumeState = if (serviceOn && connected) vol else null
            if (volumeState == null) {
                Text(
                    if (connected) "Waiting for audio state from PC…" else "Connect to inspect PC volume.",
                    style = MaterialTheme.typography.bodySmall,
                    color = ObsidianColors.TextSecondary,
                )
            } else {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "Master ${"%.0f".format(volumeState.master * 100)}%" +
                            if (volumeState.mute) " (muted)" else "",
                        style = ObsidianType.TabularMonoLarge,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        "Mute",
                        style = MaterialTheme.typography.bodySmall,
                        color = ObsidianColors.TextSecondary,
                        modifier = Modifier.padding(end = 8.dp),
                    )
                    Switch(
                        checked = volumeState.mute,
                        enabled = connected && serviceOn,
                        onCheckedChange = { VolumeBus.setMute(it) },
                    )
                }
                Slider(
                    value = volumeState.master,
                    onValueChange = { VolumeBus.setMaster(it) },
                    enabled = connected && serviceOn,
                )
                if (volumeState.apps.isEmpty()) {
                    Text(
                        "No active audio sessions on the PC.",
                        style = MaterialTheme.typography.bodySmall,
                        color = ObsidianColors.TextSecondary,
                    )
                } else {
                    HorizontalDivider(color = ObsidianColors.Border)
                    Text("ACTIVE APPS", style = ObsidianType.MicroLabel)
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        volumeState.apps.forEach { app ->
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    "${app.name.removeSuffix(".exe")} · ${"%.0f".format(app.vol * 100)}%",
                                    modifier = Modifier.weight(1f),
                                    style = ObsidianType.TabularMono,
                                    color = ObsidianColors.TextPrimary,
                                )
                                Switch(
                                    checked = app.mute,
                                    enabled = connected && serviceOn,
                                    onCheckedChange = { VolumeBus.setAppMute(app.pid, it) },
                                )
                            }
                            Slider(
                                value = app.vol,
                                onValueChange = { VolumeBus.setAppVolume(app.pid, it) },
                                enabled = connected && serviceOn,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun MicControlSection(
    config: AppConfig,
    connected: Boolean,
    serviceOn: Boolean,
    micEnabled: Boolean,
    pcMicInfo: PcMicInfo,
    onToggleMic: (Boolean) -> Unit,
    onSetGain: (Float) -> Unit,
    onSetMicNoise: (Boolean, Float) -> Unit,
) {
    var micGain by remember { mutableStateOf(config.micGain) }
    var noiseSuppression by remember { mutableStateOf(config.micNoiseSuppression) }
    var noiseGateDb by remember { mutableStateOf(config.micNoiseGateDb) }
    val atDefault = abs(micGain - AppConfig.DEFAULT_MIC_GAIN) < 0.01f
    val gateOff = noiseGateDb <= AppConfig.NOISE_GATE_OFF_DB
    val active = serviceOn && connected && micEnabled

    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.MIC,
                    tint = if (active) ObsidianColors.Emerald else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Studio Microphone", style = MaterialTheme.typography.titleMedium)
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    text = "${"%.1f".format(micGain)}×",
                    style = ObsidianType.TabularMonoLarge,
                    color = if (active) ObsidianColors.Emerald else ObsidianColors.TextMuted,
                )
                CornerToggle(
                    checked = micEnabled,
                    enabled = connected,
                    accent = ObsidianColors.Emerald,
                    onCheckedChange = onToggleMic,
                )
            }
        }
        Slider(
            value = micGain,
            onValueChange = { micGain = it },
            onValueChangeFinished = { onSetGain(micGain) },
            valueRange = AppConfig.MIN_MIC_GAIN..AppConfig.MAX_MIC_GAIN,
            steps = (((AppConfig.MAX_MIC_GAIN - AppConfig.MIN_MIC_GAIN) / 0.1f).toInt() - 1),
            enabled = active,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val micStatusText = when {
                connected && pcMicInfo.captureDevice.isNotBlank() && active ->
                    "Streaming to PC · Select '${pcMicInfo.captureDevice}' in voice apps"
                connected && pcMicInfo.captureDevice.isNotBlank() ->
                    "PC ready (${pcMicInfo.captureDevice}) · Toggle ON to stream mic"
                connected && pcMicInfo.backend == "none" ->
                    "Built-in Unitra Virtual Mic unavailable on PC — re-run Southbridge Setup"
                active -> "Applied live to microphone stream"
                else -> "Toggle ON in the corner to stream mic to PC"
            }
            Text(
                micStatusText,
                style = MaterialTheme.typography.bodySmall,
                color = if (connected && pcMicInfo.backend == "none") ObsidianColors.Amber else ObsidianColors.TextSecondary,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(
                onClick = {
                    micGain = AppConfig.DEFAULT_MIC_GAIN
                    onSetGain(micGain)
                },
                enabled = !atDefault && active,
                shape = RoundedCornerShape(9.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                border = BorderStroke(1.dp, ObsidianColors.Border),
            ) { Text("Reset") }
        }
        HorizontalDivider(color = ObsidianColors.Border)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Noise suppression", style = MaterialTheme.typography.titleSmall, modifier = Modifier.weight(1f))
            Switch(
                checked = noiseSuppression,
                enabled = active,
                onCheckedChange = { value ->
                    noiseSuppression = value
                    onSetMicNoise(value, noiseGateDb)
                },
            )
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("Noise gate", style = MaterialTheme.typography.titleSmall)
            Text(
                if (gateOff) "OFF" else "${"%.0f".format(noiseGateDb)} dBFS",
                style = ObsidianType.TabularMono,
                color = ObsidianColors.TextSecondary,
            )
        }
        Slider(
            value = noiseGateDb,
            onValueChange = { noiseGateDb = it },
            onValueChangeFinished = { onSetMicNoise(noiseSuppression, noiseGateDb) },
            valueRange = AppConfig.MIN_NOISE_GATE_DB..AppConfig.MAX_NOISE_GATE_DB,
            steps = (((AppConfig.MAX_NOISE_GATE_DB - AppConfig.MIN_NOISE_GATE_DB) / 2f).toInt() - 1),
            enabled = active,
        )
    }
}

@Composable
private fun VirtualCameraSection(
    connected: Boolean,
    cameraOn: Boolean,
    usbMode: Boolean,
    onToggleCamera: (Boolean) -> Unit,
) {
    val active = connected && cameraOn
    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.CAMERA,
                    tint = if (active) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Virtual Camera", style = MaterialTheme.typography.titleMedium)
            }
            CornerToggle(
                checked = cameraOn,
                enabled = connected,
                accent = ObsidianColors.Cyan,
                onCheckedChange = onToggleCamera,
            )
        }
        Text(
            text = when {
                !connected -> "Connect to the PC to toggle the 720p virtual webcam feed."
                cameraOn && usbMode -> "Streaming unfragmented H.264 video directly over USB to Southbridge Camera."
                cameraOn -> "Streaming 720p H.264 camera feed over UDP to Southbridge Camera on the PC."
                else -> "Off — toggle ON in the corner to use your phone as a PC webcam."
            },
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
    }
}

@Composable
private fun TypeOnPcSection(
    connected: Boolean,
    serviceOn: Boolean,
    keyboardModuleOn: Boolean,
    onToggleKeyboard: (Boolean) -> Unit,
) {
    val kbEnabled = connected && serviceOn && keyboardModuleOn
    var kbText by remember { mutableStateOf("") }
    var lastSent by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(kbText, kbEnabled) {
        if (!kbEnabled || lastSent == kbText) return@LaunchedEffect
        delay(40)
        BridgeForegroundService.sendKeystrokes(kbText)
        lastSent = kbText
    }
    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.KEYBOARD,
                    tint = if (kbEnabled) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Type on PC", style = MaterialTheme.typography.titleMedium)
            }
            CornerToggle(
                checked = keyboardModuleOn,
                enabled = connected && serviceOn,
                accent = ObsidianColors.Cyan,
                onCheckedChange = onToggleKeyboard,
            )
        }
        Text(
            "Mirrors your phone keyboard (English, Persian, emoji) straight to the focused PC cursor.",
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
        OutlinedTextField(
            value = kbText,
            onValueChange = { kbText = it },
            label = { Text(if (kbEnabled) "Type here…" else "Toggle ON in the corner to type") },
            modifier = Modifier.fillMaxWidth(),
            enabled = kbEnabled,
            minLines = 2,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                if (kbEnabled) "Live diff sync active" else if (connected && serviceOn) "Remote keyboard off" else "Connect to PC first",
                style = MaterialTheme.typography.bodySmall,
                color = if (kbEnabled) ObsidianColors.Emerald else ObsidianColors.TextSecondary,
            )
            OutlinedButton(
                onClick = { kbText = "" },
                enabled = kbEnabled && kbText.isNotEmpty(),
                shape = RoundedCornerShape(10.dp),
                border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
            ) {
                Text("Clear on PC")
            }
        }
    }
}

@Composable
private fun ClipboardSection(
    connected: Boolean,
    clipboardOn: Boolean,
    onToggleClipboard: (Boolean) -> Unit,
) {
    val active = connected && clipboardOn
    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.FILE,
                    tint = if (active) ObsidianColors.Emerald else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Shared Clipboard", style = MaterialTheme.typography.titleMedium)
            }
            CornerToggle(
                checked = clipboardOn,
                enabled = connected,
                accent = ObsidianColors.Emerald,
                onCheckedChange = onToggleClipboard,
            )
        }
        Text(
            "Text and screenshots sync automatically while Southbridge is open; use File Transfer for other files.",
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
    }
}

@Composable
private fun MacroDeckSection(
    connected: Boolean,
    macroOn: Boolean,
    onToggleMacro: (Boolean) -> Unit,
    onMacro: (Int) -> Unit,
) {
    val macroButtons = remember { MacroDeckModule.buttons }
    val active = connected && macroOn
    ObsidianCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.MACRO,
                    tint = if (active) ObsidianColors.Amber else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Text("Macro Deck", style = MaterialTheme.typography.titleMedium)
                Text(
                    text = if (active) "ARMED" else "OFF",
                    style = ObsidianType.MicroLabel,
                    color = if (active) ObsidianColors.Amber else ObsidianColors.TextMuted,
                )
            }
            CornerToggle(
                checked = macroOn,
                enabled = connected,
                accent = ObsidianColors.Amber,
                onCheckedChange = onToggleMacro,
            )
        }
        LazyVerticalGrid(
            columns = GridCells.Fixed(2),
            modifier = Modifier.height(126.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(macroButtons) { button ->
                Button(
                    onClick = { onMacro(button.id) },
                    enabled = active,
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = ObsidianColors.SurfaceElevated,
                        contentColor = ObsidianColors.TextPrimary,
                    ),
                    border = BorderStroke(
                        1.dp,
                        if (active) ObsidianColors.Amber.copy(alpha = 0.4f) else ObsidianColors.Border,
                    ),
                    modifier = Modifier.fillMaxWidth().height(54.dp),
                ) {
                    Text(button.label, maxLines = 1, style = MaterialTheme.typography.labelMedium)
                }
            }
        }
    }
}

@Composable
private fun FileTransferSection(
    connected: Boolean,
    serviceOn: Boolean,
    onPickFiles: () -> Unit,
) {
    val transfer by TransferBus.state.collectAsState()
    ObsidianCard {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            HardwareGlyph(kind = GlyphKind.FILE, tint = ObsidianColors.Violet, modifier = Modifier.size(18.dp))
            Text("File Transfer", style = MaterialTheme.typography.titleMedium)
        }
        if (transfer.message.isNotEmpty()) {
            val percent = if (transfer.active && transfer.total > 0) {
                " (${transfer.bytes * 100 / transfer.total}%)"
            } else {
                ""
            }
            Text(
                transfer.message + percent,
                style = MaterialTheme.typography.bodySmall,
                color = if (transfer.failed) ObsidianColors.Rose else ObsidianColors.TextSecondary,
            )
        }
        if (transfer.active && transfer.total > 0) {
            LinearProgressIndicator(
                progress = { (transfer.bytes.toFloat() / transfer.total).coerceIn(0f, 1f) },
                modifier = Modifier.fillMaxWidth(),
                color = ObsidianColors.Violet,
                trackColor = ObsidianColors.Bg,
            )
        }
        Button(
            onClick = onPickFiles,
            enabled = connected && serviceOn && !transfer.active,
            shape = RoundedCornerShape(12.dp),
            colors = ButtonDefaults.buttonColors(
                containerColor = ObsidianColors.Cyan,
                contentColor = ObsidianColors.Bg,
            ),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Send Files to PC")
        }
        Text(
            "PC -> Phone: drop files into Downloads\\Southbridge\\outbox on the PC.",
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
    }
}

@Composable
private fun PowerControlSection(
    connected: Boolean,
    serviceOn: Boolean,
    onImmediatePower: (String) -> Unit,
    onConfirmPower: (String) -> Unit,
) {
    ObsidianCard {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            HardwareGlyph(kind = GlyphKind.POWER, tint = ObsidianColors.Rose, modifier = Modifier.size(18.dp))
            Text("PC Power", style = MaterialTheme.typography.titleMedium)
        }
        Text(
            "Approved with your fingerprint on the phone before the PC executes.",
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(
                onClick = { onImmediatePower("lock") },
                enabled = connected && serviceOn,
                shape = RoundedCornerShape(10.dp),
                border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                modifier = Modifier.weight(1f),
            ) { Text("Lock", maxLines = 1) }
            OutlinedButton(
                onClick = { onConfirmPower("sleep") },
                enabled = connected && serviceOn,
                shape = RoundedCornerShape(10.dp),
                border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                modifier = Modifier.weight(1f),
            ) { Text("Sleep", maxLines = 1) }
            OutlinedButton(
                onClick = { onConfirmPower("hibernate") },
                enabled = connected && serviceOn,
                shape = RoundedCornerShape(10.dp),
                border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                modifier = Modifier.weight(1f),
            ) { Text("Hibern.", maxLines = 1) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = { onConfirmPower("restart") },
                enabled = connected && serviceOn,
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = ObsidianColors.AmberDim,
                    contentColor = ObsidianColors.Amber,
                ),
                border = BorderStroke(1.dp, ObsidianColors.Amber.copy(alpha = 0.4f)),
                modifier = Modifier.weight(1f),
            ) { Text("Restart", maxLines = 1) }
            Button(
                onClick = { onConfirmPower("shutdown") },
                enabled = connected && serviceOn,
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = ObsidianColors.RoseDim,
                    contentColor = ObsidianColors.Rose,
                ),
                border = BorderStroke(1.dp, ObsidianColors.Rose.copy(alpha = 0.45f)),
                modifier = Modifier.weight(1.4f),
            ) { Text("Shut Down", maxLines = 1) }
        }
    }
}

@Composable
private fun BatterySection(
    enabled: Boolean,
    batteryOk: MutableState<Boolean>,
    isIgnoringBattery: () -> Boolean,
    onOpenBatterySettings: () -> Unit,
) {
    val oemAutostart = remember {
        val maker = android.os.Build.MANUFACTURER.lowercase()
        maker.contains("xiaomi") || maker.contains("poco") || maker.contains("redmi")
    }
    ObsidianCard(
        accentColor = if (batteryOk.value) ObsidianColors.Emerald else ObsidianColors.Amber,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.BATTERY,
                    tint = if (batteryOk.value) ObsidianColors.Emerald else ObsidianColors.Amber,
                    modifier = Modifier.size(18.dp),
                )
                Text("Background Reliability", style = MaterialTheme.typography.titleMedium)
            }
            Text(
                text = if (batteryOk.value) "EXEMPT" else "OPTIMIZED",
                style = ObsidianType.MicroLabel,
                color = if (batteryOk.value) ObsidianColors.Emerald else ObsidianColors.Amber,
            )
        }
        Text(
            text = if (batteryOk.value) {
                "Battery optimisation excluded — link will persist reliably."
            } else {
                "Exclude Southbridge from battery optimisation so Android keeps the PC link alive."
            },
            style = MaterialTheme.typography.bodySmall,
            color = ObsidianColors.TextSecondary,
        )
        if (oemAutostart) {
            Text(
                text = "Xiaomi/Poco/Redmi: also switch on Autostart in Settings -> Apps -> Manage apps.",
                style = MaterialTheme.typography.bodySmall,
                color = ObsidianColors.Amber,
            )
        }
        OutlinedButton(
            onClick = {
                onOpenBatterySettings()
                batteryOk.value = isIgnoringBattery()
            },
            enabled = enabled,
            shape = RoundedCornerShape(10.dp),
            border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Open Battery Settings", color = if (enabled) ObsidianColors.TextPrimary else ObsidianColors.TextMuted)
        }
    }
}

private fun temperatureLabel(value: Float?): String = value?.let { "${"%.0f".format(it)}°C" } ?: "N/A"
