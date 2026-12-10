package com.southbridge.phone.ui.dialogs

import android.os.SystemClock
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.BottomSheetDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import com.southbridge.phone.service.AirMouseBus
import com.southbridge.phone.service.MonitorBus
import com.southbridge.phone.ui.components.GlyphKind
import com.southbridge.phone.ui.components.HardwareGlyph
import com.southbridge.phone.ui.theme.ObsidianColors
import com.southbridge.phone.ui.theme.ObsidianType
import kotlin.math.abs
import kotlin.math.hypot

data class AdapterEntry(
    val pcName: String,
    val adapterName: String,
    val ip: String,
    val port: Int,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AdapterPickerSheet(
    savedHost: String,
    savedPort: Int,
    savedAdapterLabel: String,
    isWifiConnected: Boolean,
    peerHost: String,
    localWifiIp: String,
    entries: List<AdapterEntry>,
    manualHost: String,
    manualPort: String,
    onManualHostChange: (String) -> Unit,
    onManualPortChange: (String) -> Unit,
    onConnectTarget: (String, Int) -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = ObsidianColors.Surface,
        contentColor = ObsidianColors.TextPrimary,
        dragHandle = { BottomSheetDefaults.DragHandle(color = ObsidianColors.BorderStrong) },
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column {
                    Text("PC Adapters & IP", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "Phone Wi-Fi: ${localWifiIp.ifEmpty { "awaiting non-VPN Wi-Fi" }}",
                        style = ObsidianType.TabularMono,
                        color = ObsidianColors.TextSecondary,
                    )
                }
                TextButton(onClick = onDismiss) {
                    Text("Close", color = ObsidianColors.TextSecondary)
                }
            }

            if (savedHost.isNotEmpty()) {
                val activeSaved = isWifiConnected && peerHost.substringBefore(":") == savedHost
                Text(
                    "SAVED PC IP (AUTO-CONNECT)",
                    style = ObsidianType.MicroLabel,
                    color = ObsidianColors.Cyan,
                )
                Surface(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(14.dp))
                        .clickable {
                            onDismiss()
                            onConnectTarget(savedHost, savedPort)
                        },
                    shape = RoundedCornerShape(14.dp),
                    color = if (activeSaved) ObsidianColors.EmeraldDim else ObsidianColors.CyanDim,
                    border = BorderStroke(
                        1.dp,
                        (if (activeSaved) ObsidianColors.Emerald else ObsidianColors.Cyan).copy(alpha = 0.45f),
                    ),
                ) {
                    Row(
                        modifier = Modifier.padding(14.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(
                                text = if (savedAdapterLabel.isNotEmpty()) {
                                    "★ $savedAdapterLabel"
                                } else {
                                    "★ Saved PC Target"
                                },
                                style = MaterialTheme.typography.titleSmall,
                                color = ObsidianColors.TextPrimary,
                            )
                            Text(
                                text = "$savedHost:$savedPort",
                                style = ObsidianType.TabularMono,
                                color = if (activeSaved) ObsidianColors.Emerald else ObsidianColors.Cyan,
                            )
                            Text(
                                text = if (activeSaved) "Connected · auto-connects on launch" else "Last connected · tap to connect",
                                style = MaterialTheme.typography.bodySmall,
                                color = ObsidianColors.TextSecondary,
                            )
                        }
                        Text(
                            text = if (activeSaved) "Linked" else "Connect",
                            style = MaterialTheme.typography.labelMedium,
                            color = if (activeSaved) ObsidianColors.Emerald else ObsidianColors.Cyan,
                        )
                    }
                }
                HorizontalDivider(color = ObsidianColors.Border)
            }

            Text(
                "PC LOCAL ADAPTERS",
                style = ObsidianType.MicroLabel,
                color = ObsidianColors.TextSecondary,
            )

            if (entries.isEmpty()) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = ObsidianColors.SurfaceElevated,
                    border = BorderStroke(1.dp, ObsidianColors.Border),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        text = "No PC adapters discovered yet. Confirm your PC & phone share Wi-Fi/LAN or enter the PC IP below.",
                        style = MaterialTheme.typography.bodySmall,
                        color = ObsidianColors.TextSecondary,
                        modifier = Modifier.padding(12.dp),
                    )
                }
            } else {
                entries.forEach { entry ->
                    val isCurrent = isWifiConnected && peerHost.substringBefore(":") == entry.ip
                    Surface(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .clickable {
                                onManualHostChange(entry.ip)
                                onManualPortChange(entry.port.toString())
                                onDismiss()
                                onConnectTarget(entry.ip, entry.port)
                            },
                        shape = RoundedCornerShape(12.dp),
                        color = if (isCurrent) ObsidianColors.CyanDim else ObsidianColors.SurfaceElevated,
                        border = BorderStroke(
                            1.dp,
                            if (isCurrent) ObsidianColors.Cyan.copy(alpha = 0.5f) else ObsidianColors.Border,
                        ),
                    ) {
                        Row(
                            modifier = Modifier.padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(34.dp)
                                    .clip(RoundedCornerShape(9.dp))
                                    .background(
                                        if (isCurrent) ObsidianColors.Cyan.copy(alpha = 0.16f) else ObsidianColors.Bg,
                                    ),
                                contentAlignment = Alignment.Center,
                            ) {
                                HardwareGlyph(
                                    kind = GlyphKind.ADAPTER,
                                    tint = if (isCurrent) ObsidianColors.Cyan else ObsidianColors.TextSecondary,
                                    modifier = Modifier.size(18.dp),
                                )
                            }
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "${entry.adapterName} · ${entry.pcName}",
                                    style = MaterialTheme.typography.titleSmall,
                                    color = ObsidianColors.TextPrimary,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    text = "${entry.ip}:${entry.port}",
                                    style = ObsidianType.TabularMono,
                                    color = ObsidianColors.Cyan,
                                )
                            }
                            Text(
                                text = if (isCurrent) "Connected" else "Connect",
                                style = MaterialTheme.typography.labelMedium,
                                color = if (isCurrent) ObsidianColors.Emerald else ObsidianColors.Cyan,
                            )
                        }
                    }
                }
            }

            HorizontalDivider(color = ObsidianColors.Border)
            Text(
                "MANUAL IP ADDRESS",
                style = ObsidianType.MicroLabel,
                color = ObsidianColors.TextSecondary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = manualHost,
                    onValueChange = onManualHostChange,
                    label = { Text("PC IP") },
                    singleLine = true,
                    textStyle = ObsidianType.TabularMono,
                    modifier = Modifier.weight(1f),
                )
                OutlinedTextField(
                    value = manualPort,
                    onValueChange = onManualPortChange,
                    label = { Text("Port") },
                    singleLine = true,
                    textStyle = ObsidianType.TabularMono,
                    modifier = Modifier.weight(0.42f),
                )
            }
            Button(
                onClick = {
                    val cleanHost = manualHost.trim()
                    val parsedPort = manualPort.trim().toIntOrNull() ?: 8710
                    if (cleanHost.isNotEmpty()) {
                        onManualHostChange(cleanHost)
                        onManualPortChange(parsedPort.toString())
                        onDismiss()
                        onConnectTarget(cleanHost, parsedPort)
                    }
                },
                enabled = manualHost.trim().isNotEmpty(),
                shape = RoundedCornerShape(12.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = ObsidianColors.Cyan,
                    contentColor = ObsidianColors.Bg,
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Connect to Manual IP")
            }
        }
    }
}

/** Which PC display to mirror: the list arrives over MONITOR_CTRL ("list"). */
@Composable
fun MonitorPickerDialog(onPick: (String) -> Unit, onDismiss: () -> Unit) {
    val displays by MonitorBus.displays.collectAsState()
    val list = displays
    Dialog(onDismissRequest = onDismiss) {
        Surface(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(20.dp),
            color = ObsidianColors.Surface,
            border = BorderStroke(1.dp, ObsidianColors.Border),
        ) {
            Column(
                modifier = Modifier.padding(18.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    HardwareGlyph(kind = GlyphKind.MONITOR, tint = ObsidianColors.Amber)
                    Text("Choose a display", style = MaterialTheme.typography.titleMedium)
                }
                when {
                    list == null ->
                        Text(
                            "Asking the PC for its displays…",
                            style = MaterialTheme.typography.bodySmall,
                            color = ObsidianColors.TextSecondary,
                        )
                    list.isEmpty() ->
                        Text(
                            "The PC reported no displays.",
                            style = MaterialTheme.typography.bodySmall,
                            color = ObsidianColors.TextSecondary,
                        )
                    else -> list.forEach { display ->
                        Button(
                            onClick = { onPick(display.device) },
                            shape = RoundedCornerShape(12.dp),
                            colors = ButtonDefaults.buttonColors(
                                containerColor = ObsidianColors.SurfaceElevated,
                                contentColor = ObsidianColors.TextPrimary,
                            ),
                            border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(
                                (if (display.primary) "★ " else "") +
                                    "${display.width}×${display.height} · ${display.adapter}" +
                                    if (display.virtual) " (virtual)" else "",
                                style = MaterialTheme.typography.bodyMedium,
                            )
                        }
                    }
                }
                OutlinedButton(
                    onClick = onDismiss,
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, ObsidianColors.Border),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Cancel", color = ObsidianColors.TextSecondary)
                }
            }
        }
    }
}

@Composable
fun AirMouseDialog(connected: Boolean, onDismiss: () -> Unit) {
    val density = LocalDensity.current
    val moveSlopPx = with(density) { 4.dp.toPx() }
    val tapSlopPx = with(density) { 8.dp.toPx() }
    val scale = (3.4f / density.density.coerceAtLeast(1f)).coerceIn(1.1f, 2.0f)

    Dialog(onDismissRequest = onDismiss) {
        Surface(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(22.dp),
            color = ObsidianColors.Surface,
            border = BorderStroke(1.dp, ObsidianColors.Border),
        ) {
            Column(
                modifier = Modifier.padding(18.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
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
                        HardwareGlyph(kind = GlyphKind.MOUSE, tint = ObsidianColors.Cyan)
                        Text("Air Mouse", style = MaterialTheme.typography.titleMedium)
                    }
                    Text(
                        text = if (connected) "LOW-LATENCY COALESCED" else "DISCONNECTED",
                        style = ObsidianType.MicroLabel,
                        color = if (connected) ObsidianColors.Cyan else ObsidianColors.Rose,
                    )
                }
                Text(
                    "Slide to move cursor, tap pad for left click, hold Left Click while sliding to drag, or swipe with 2 fingers to scroll.",
                    style = MaterialTheme.typography.bodySmall,
                    color = ObsidianColors.TextSecondary,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    // Hold, not click: down presses the PC's left button and up
                    // releases it, so holding while the pad slides drags.
                    Button(
                        onClick = {},
                        enabled = connected,
                        shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = ObsidianColors.SurfaceElevated,
                            contentColor = ObsidianColors.TextPrimary,
                        ),
                        border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                        contentPadding = PaddingValues(vertical = 12.dp),
                        modifier = Modifier
                            .weight(1f)
                            .pointerInput(connected) {
                                awaitEachGesture {
                                    awaitFirstDown(requireUnconsumed = false)
                                    if (connected) AirMouseBus.hold(1, true)
                                    try {
                                        while (true) {
                                            val event = awaitPointerEvent()
                                            if (event.changes.none { it.pressed }) break
                                        }
                                    } finally {
                                        if (connected) AirMouseBus.hold(1, false)
                                    }
                                }
                            },
                    ) { Text("Left (Hold)") }
                    Button(
                        onClick = { AirMouseBus.click(2) },
                        enabled = connected,
                        shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = ObsidianColors.SurfaceElevated,
                            contentColor = ObsidianColors.TextPrimary,
                        ),
                        border = BorderStroke(1.dp, ObsidianColors.BorderStrong),
                        contentPadding = PaddingValues(vertical = 12.dp),
                        modifier = Modifier.weight(1f),
                    ) { Text("Right Click") }
                }
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(250.dp)
                        .clip(RoundedCornerShape(16.dp))
                        .background(ObsidianColors.Bg)
                        .border(
                            1.dp,
                            if (connected) ObsidianColors.Cyan.copy(alpha = 0.45f) else ObsidianColors.Border,
                            RoundedCornerShape(16.dp),
                        )
                        .pointerInput(connected, moveSlopPx, tapSlopPx, scale) {
                            awaitEachGesture {
                                val down = awaitFirstDown(requireUnconsumed = false)
                                val downAtMs = SystemClock.uptimeMillis()
                                var prev = down.position
                                var accumFromDownX = 0f
                                var accumFromDownY = 0f
                                var remX = 0f
                                var remY = 0f
                                var slopPassed = false
                                var exceededTapSlop = false
                                var twoFingers = false
                                var sawMultiFinger = false
                                var scrollPrev = down.position.y
                                while (true) {
                                    val event = awaitPointerEvent()
                                    val change = event.changes.firstOrNull { it.id == down.id } ?: break
                                    if (event.changes.size >= 2) {
                                        val centroidY = event.changes.map { it.position.y }.average().toFloat()
                                        if (twoFingers && connected) {
                                            AirMouseBus.scroll(-(centroidY - scrollPrev) / 24f)
                                        }
                                        scrollPrev = centroidY
                                        twoFingers = true
                                        sawMultiFinger = true
                                        prev = change.position
                                        remX = 0f
                                        remY = 0f
                                        if (connected) change.consume()
                                        continue
                                    }
                                    if (twoFingers) {
                                        scrollPrev = change.position.y
                                        twoFingers = false
                                        prev = change.position
                                        remX = 0f
                                        remY = 0f
                                    }
                                    val dx = change.position.x - prev.x
                                    val dy = change.position.y - prev.y
                                    prev = change.position
                                    accumFromDownX += dx
                                    accumFromDownY += dy
                                    val dist = hypot(accumFromDownX, accumFromDownY)
                                    if (dist > tapSlopPx) exceededTapSlop = true
                                    if (!slopPassed) {
                                        if (dist <= moveSlopPx) {
                                            if (!change.pressed) break
                                            continue
                                        }
                                        slopPassed = true
                                        remX += accumFromDownX * scale
                                        remY += accumFromDownY * scale
                                    } else {
                                        remX += dx * scale
                                        remY += dy * scale
                                    }
                                    if (connected && (abs(remX) >= 0.25f || abs(remY) >= 0.25f)) {
                                        change.consume()
                                        AirMouseBus.move(remX, remY)
                                        remX = 0f
                                        remY = 0f
                                    }
                                    if (!change.pressed) {
                                        if (connected &&
                                            !exceededTapSlop &&
                                            !sawMultiFinger &&
                                            SystemClock.uptimeMillis() - downAtMs <= 200L
                                        ) {
                                            AirMouseBus.click(1)
                                        }
                                        break
                                    }
                                }
                            }
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        HardwareGlyph(
                            kind = GlyphKind.MOUSE,
                            tint = if (connected) ObsidianColors.Cyan.copy(alpha = 0.55f) else ObsidianColors.TextMuted,
                            modifier = Modifier.size(28.dp),
                        )
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = if (connected) "Precision Touchpad" else "Connect to use Air Mouse",
                            style = MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.Medium),
                            color = ObsidianColors.TextSecondary,
                        )
                    }
                }
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(54.dp)
                        .clip(RoundedCornerShape(14.dp))
                        .background(ObsidianColors.CyanDim)
                        .border(1.dp, ObsidianColors.Cyan.copy(alpha = 0.35f), RoundedCornerShape(14.dp))
                        .pointerInput(connected) {
                            detectVerticalDragGestures { change, amount ->
                                change.consume()
                                if (connected) AirMouseBus.scroll(-amount / 24f)
                            }
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        "Scroll Strip (Swipe Up / Down)",
                        style = MaterialTheme.typography.labelMedium,
                        color = ObsidianColors.Cyan,
                    )
                }
                Button(
                    onClick = onDismiss,
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = ObsidianColors.Cyan,
                        contentColor = ObsidianColors.Bg,
                    ),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Done")
                }
            }
        }
    }
}
