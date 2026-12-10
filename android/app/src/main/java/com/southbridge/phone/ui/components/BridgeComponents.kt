package com.southbridge.phone.ui.components

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import com.southbridge.phone.service.BridgeForegroundService
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.southbridge.phone.ui.theme.ObsidianColors
import com.southbridge.phone.ui.theme.ObsidianType

enum class GlyphKind {
    WIFI,
    USB,
    MOUSE,
    KEYBOARD,
    MONITOR,
    FILE,
    MIC,
    CAMERA,
    MACRO,
    VOLUME,
    POWER,
    ADAPTER,
    BATTERY,
    CHIP,
}

@Composable
fun HardwareGlyph(
    kind: GlyphKind,
    tint: Color,
    modifier: Modifier = Modifier.size(20.dp),
    strokeDp: Dp = 1.8.dp,
) {
    Canvas(modifier = modifier) {
        val w = size.width
        val h = size.height
        val stroke = Stroke(width = strokeDp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
        when (kind) {
            GlyphKind.WIFI -> {
                drawArc(
                    color = tint,
                    startAngle = 225f,
                    sweepAngle = 90f,
                    useCenter = false,
                    topLeft = Offset(w * 0.1f, h * 0.18f),
                    size = Size(w * 0.8f, h * 0.8f),
                    style = stroke,
                )
                drawArc(
                    color = tint,
                    startAngle = 225f,
                    sweepAngle = 90f,
                    useCenter = false,
                    topLeft = Offset(w * 0.27f, h * 0.37f),
                    size = Size(w * 0.46f, h * 0.46f),
                    style = stroke,
                )
                drawCircle(color = tint, radius = w * 0.08f, center = Offset(w * 0.5f, h * 0.78f))
            }

            GlyphKind.USB -> {
                val cx = w * 0.5f
                drawLine(tint, Offset(cx, h * 0.85f), Offset(cx, h * 0.18f), stroke.width, StrokeCap.Round)
                drawCircle(tint, radius = w * 0.09f, center = Offset(cx, h * 0.85f))
                val arrow = Path().apply {
                    moveTo(cx - w * 0.11f, h * 0.25f)
                    lineTo(cx, h * 0.10f)
                    lineTo(cx + w * 0.11f, h * 0.25f)
                }
                drawPath(arrow, tint, style = stroke)
                val branchL = Path().apply {
                    moveTo(cx, h * 0.62f)
                    lineTo(w * 0.24f, h * 0.48f)
                    lineTo(w * 0.24f, h * 0.34f)
                }
                drawPath(branchL, tint, style = stroke)
                drawCircle(tint, radius = w * 0.075f, center = Offset(w * 0.24f, h * 0.31f))
                val branchR = Path().apply {
                    moveTo(cx, h * 0.52f)
                    lineTo(w * 0.76f, h * 0.40f)
                    lineTo(w * 0.76f, h * 0.28f)
                }
                drawPath(branchR, tint, style = stroke)
                drawRect(
                    tint,
                    topLeft = Offset(w * 0.69f, h * 0.21f),
                    size = Size(w * 0.14f, h * 0.12f),
                    style = stroke,
                )
            }

            GlyphKind.MOUSE -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.22f, h * 0.10f),
                    size = Size(w * 0.56f, h * 0.80f),
                    cornerRadius = CornerRadius(w * 0.28f, w * 0.28f),
                    style = stroke,
                )
                drawLine(tint, Offset(w * 0.50f, h * 0.22f), Offset(w * 0.50f, h * 0.40f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.KEYBOARD -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.08f, h * 0.22f),
                    size = Size(w * 0.84f, h * 0.56f),
                    cornerRadius = CornerRadius(w * 0.12f, w * 0.12f),
                    style = stroke,
                )
                val r = w * 0.045f
                listOf(0.26f, 0.42f, 0.58f, 0.74f).forEach { x ->
                    drawCircle(tint, radius = r, center = Offset(w * x, h * 0.41f))
                }
                drawLine(tint, Offset(w * 0.28f, h * 0.61f), Offset(w * 0.72f, h * 0.61f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.MONITOR -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.10f, h * 0.15f),
                    size = Size(w * 0.80f, h * 0.54f),
                    cornerRadius = CornerRadius(w * 0.08f, w * 0.08f),
                    style = stroke,
                )
                drawLine(tint, Offset(w * 0.50f, h * 0.69f), Offset(w * 0.50f, h * 0.84f), stroke.width, StrokeCap.Round)
                drawLine(tint, Offset(w * 0.30f, h * 0.85f), Offset(w * 0.70f, h * 0.85f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.FILE -> {
                val p = Path().apply {
                    moveTo(w * 0.12f, h * 0.22f)
                    lineTo(w * 0.42f, h * 0.22f)
                    lineTo(w * 0.50f, h * 0.32f)
                    lineTo(w * 0.88f, h * 0.32f)
                    lineTo(w * 0.88f, h * 0.80f)
                    lineTo(w * 0.12f, h * 0.80f)
                    close()
                }
                drawPath(p, tint, style = stroke)
            }

            GlyphKind.MIC -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.36f, h * 0.12f),
                    size = Size(w * 0.28f, h * 0.46f),
                    cornerRadius = CornerRadius(w * 0.14f, w * 0.14f),
                    style = stroke,
                )
                drawArc(
                    color = tint,
                    startAngle = 0f,
                    sweepAngle = 180f,
                    useCenter = false,
                    topLeft = Offset(w * 0.24f, h * 0.34f),
                    size = Size(w * 0.52f, h * 0.38f),
                    style = stroke,
                )
                drawLine(tint, Offset(w * 0.50f, h * 0.72f), Offset(w * 0.50f, h * 0.88f), stroke.width, StrokeCap.Round)
                drawLine(tint, Offset(w * 0.34f, h * 0.88f), Offset(w * 0.66f, h * 0.88f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.CAMERA -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.10f, h * 0.24f),
                    size = Size(w * 0.58f, h * 0.52f),
                    cornerRadius = CornerRadius(w * 0.10f, w * 0.10f),
                    style = stroke,
                )
                val lens = Path().apply {
                    moveTo(w * 0.68f, h * 0.42f)
                    lineTo(w * 0.90f, h * 0.28f)
                    lineTo(w * 0.90f, h * 0.72f)
                    lineTo(w * 0.68f, h * 0.58f)
                }
                drawPath(lens, tint, style = stroke)
            }

            GlyphKind.MACRO -> {
                val bolt = Path().apply {
                    moveTo(w * 0.56f, h * 0.10f)
                    lineTo(w * 0.24f, h * 0.54f)
                    lineTo(w * 0.48f, h * 0.54f)
                    lineTo(w * 0.40f, h * 0.90f)
                    lineTo(w * 0.76f, h * 0.44f)
                    lineTo(w * 0.52f, h * 0.44f)
                    close()
                }
                drawPath(bolt, tint, style = stroke)
            }

            GlyphKind.VOLUME -> {
                val spk = Path().apply {
                    moveTo(w * 0.14f, h * 0.38f)
                    lineTo(w * 0.32f, h * 0.38f)
                    lineTo(w * 0.52f, h * 0.20f)
                    lineTo(w * 0.52f, h * 0.80f)
                    lineTo(w * 0.32f, h * 0.62f)
                    lineTo(w * 0.14f, h * 0.62f)
                    close()
                }
                drawPath(spk, tint, style = stroke)
                drawArc(
                    color = tint,
                    startAngle = -45f,
                    sweepAngle = 90f,
                    useCenter = false,
                    topLeft = Offset(w * 0.46f, h * 0.32f),
                    size = Size(w * 0.24f, h * 0.36f),
                    style = stroke,
                )
                drawArc(
                    color = tint,
                    startAngle = -55f,
                    sweepAngle = 110f,
                    useCenter = false,
                    topLeft = Offset(w * 0.52f, h * 0.18f),
                    size = Size(w * 0.36f, h * 0.64f),
                    style = stroke,
                )
            }

            GlyphKind.POWER -> {
                drawArc(
                    color = tint,
                    startAngle = -55f,
                    sweepAngle = 290f,
                    useCenter = false,
                    topLeft = Offset(w * 0.16f, h * 0.18f),
                    size = Size(w * 0.68f, h * 0.68f),
                    style = stroke,
                )
                drawLine(tint, Offset(w * 0.50f, h * 0.10f), Offset(w * 0.50f, h * 0.48f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.ADAPTER -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.16f, h * 0.20f),
                    size = Size(w * 0.68f, h * 0.48f),
                    cornerRadius = CornerRadius(w * 0.10f, w * 0.10f),
                    style = stroke,
                )
                listOf(0.32f, 0.50f, 0.68f).forEach { x ->
                    drawLine(tint, Offset(w * x, h * 0.68f), Offset(w * x, h * 0.84f), stroke.width, StrokeCap.Round)
                }
                drawCircle(tint, radius = w * 0.07f, center = Offset(w * 0.38f, h * 0.44f))
                drawLine(tint, Offset(w * 0.52f, h * 0.44f), Offset(w * 0.70f, h * 0.44f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.BATTERY -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.12f, h * 0.26f),
                    size = Size(w * 0.70f, h * 0.48f),
                    cornerRadius = CornerRadius(w * 0.10f, w * 0.10f),
                    style = stroke,
                )
                drawLine(tint, Offset(w * 0.88f, h * 0.42f), Offset(w * 0.88f, h * 0.58f), stroke.width, StrokeCap.Round)
                drawLine(tint, Offset(w * 0.28f, h * 0.50f), Offset(w * 0.62f, h * 0.50f), stroke.width, StrokeCap.Round)
            }

            GlyphKind.CHIP -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.24f, h * 0.24f),
                    size = Size(w * 0.52f, h * 0.52f),
                    cornerRadius = CornerRadius(w * 0.08f, w * 0.08f),
                    style = stroke,
                )
                listOf(0.38f, 0.62f).forEach { p ->
                    drawLine(tint, Offset(w * p, h * 0.10f), Offset(w * p, h * 0.24f), stroke.width, StrokeCap.Round)
                    drawLine(tint, Offset(w * p, h * 0.76f), Offset(w * p, h * 0.90f), stroke.width, StrokeCap.Round)
                    drawLine(tint, Offset(w * 0.10f, h * p), Offset(w * 0.24f, h * p), stroke.width, StrokeCap.Round)
                    drawLine(tint, Offset(w * 0.76f, h * p), Offset(w * 0.90f, h * p), stroke.width, StrokeCap.Round)
                }
            }
        }
    }
}

@Composable
fun ObsidianCard(
    modifier: Modifier = Modifier,
    accentColor: Color? = null,
    containerColor: Color = ObsidianColors.Surface,
    onClick: (() -> Unit)? = null,
    contentPadding: Dp = 16.dp,
    content: @Composable ColumnScope.() -> Unit,
) {
    val shape = RoundedCornerShape(16.dp)
    val clickMod = if (onClick != null) modifier.clip(shape).clickable(onClick = onClick) else modifier
    Surface(
        modifier = clickMod.fillMaxWidth(),
        shape = shape,
        color = containerColor,
        border = BorderStroke(1.dp, ObsidianColors.Border),
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            if (accentColor != null) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(2.dp)
                        .background(accentColor),
                )
            }
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(contentPadding),
                verticalArrangement = Arrangement.spacedBy(10.dp),
                content = content,
            )
        }
    }
}

@Composable
fun StatusPill(
    label: String,
    color: Color,
    dimColor: Color,
    pulse: Boolean = false,
) {
    val dotAlpha = if (pulse) {
        val transition = rememberInfiniteTransition(label = "status_pulse")
        val a by transition.animateFloat(
            initialValue = 0.35f,
            targetValue = 1f,
            animationSpec = infiniteRepeatable(tween(650), RepeatMode.Reverse),
            label = "dot_alpha",
        )
        a
    } else {
        1f
    }
    Row(
        modifier = Modifier
            .clip(RoundedCornerShape(999.dp))
            .background(dimColor)
            .border(1.dp, color.copy(alpha = 0.35f), RoundedCornerShape(999.dp))
            .padding(horizontal = 10.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(
            modifier = Modifier
                .size(7.dp)
                .alpha(dotAlpha)
                .clip(CircleShape)
                .background(color),
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.Bold),
            color = color,
        )
    }
}

@Composable
fun CornerToggle(
    checked: Boolean,
    enabled: Boolean,
    accent: Color = ObsidianColors.Cyan,
    onCheckedChange: (Boolean) -> Unit,
) {
    val trackColor by animateColorAsState(
        targetValue = when {
            !enabled -> ObsidianColors.SurfaceElevated
            checked -> accent.copy(alpha = 0.28f)
            else -> ObsidianColors.Bg
        },
        label = "corner_toggle_track",
    )
    val thumbColor by animateColorAsState(
        targetValue = when {
            !enabled -> ObsidianColors.TextMuted.copy(alpha = 0.6f)
            checked -> accent
            else -> ObsidianColors.TextSecondary
        },
        label = "corner_toggle_thumb",
    )
    val borderColor = when {
        !enabled -> ObsidianColors.Border.copy(alpha = 0.6f)
        checked -> accent.copy(alpha = 0.65f)
        else -> ObsidianColors.BorderStrong
    }
    val thumbOffset by animateDpAsState(
        targetValue = if (checked) 18.dp else 2.dp,
        animationSpec = tween(160),
        label = "corner_toggle_offset",
    )

    Box(
        modifier = Modifier
            .size(width = 38.dp, height = 22.dp)
            .clip(RoundedCornerShape(999.dp))
            .background(trackColor)
            .border(1.dp, borderColor, RoundedCornerShape(999.dp))
            .clickable(enabled = enabled) { onCheckedChange(!checked) },
        contentAlignment = Alignment.CenterStart,
    ) {
        Box(
            modifier = Modifier
                .offset(x = thumbOffset)
                .size(16.dp)
                .clip(CircleShape)
                .background(thumbColor),
        )
    }
}

@Composable
fun SegmentedTransportBar(
    usbMode: Boolean,
    enabled: Boolean = true,
    onSelectUsb: (Boolean) -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .alpha(if (enabled) 1f else 0.5f)
            .clip(RoundedCornerShape(12.dp))
            .background(ObsidianColors.Bg)
            .border(1.dp, ObsidianColors.Border, RoundedCornerShape(12.dp))
            .padding(4.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        val wifiBg by animateColorAsState(
            targetValue = if (!usbMode) ObsidianColors.CyanDim else Color.Transparent,
            label = "wifi_bg",
        )
        val usbBg by animateColorAsState(
            targetValue = if (usbMode) ObsidianColors.EmeraldDim else Color.Transparent,
            label = "usb_bg",
        )
        TransportSegmentButton(
            label = "Wi-Fi LAN",
            glyph = GlyphKind.WIFI,
            selected = !usbMode,
            enabled = enabled,
            bgColor = wifiBg,
            accentColor = ObsidianColors.Cyan,
            modifier = Modifier.weight(1f),
            onClick = { if (usbMode) onSelectUsb(false) },
        )
        TransportSegmentButton(
            label = "USB Tunnel",
            glyph = GlyphKind.USB,
            selected = usbMode,
            enabled = enabled,
            bgColor = usbBg,
            accentColor = ObsidianColors.Emerald,
            modifier = Modifier.weight(1f),
            onClick = { if (!usbMode) onSelectUsb(true) },
        )
    }
}

@Composable
private fun TransportSegmentButton(
    label: String,
    glyph: GlyphKind,
    selected: Boolean,
    enabled: Boolean,
    bgColor: Color,
    accentColor: Color,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val contentColor = if (selected) accentColor else ObsidianColors.TextSecondary
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(9.dp))
            .background(bgColor)
            .then(
                if (selected) Modifier.border(1.dp, accentColor.copy(alpha = 0.4f), RoundedCornerShape(9.dp)) else Modifier,
            )
            .clickable(enabled = enabled, onClick = onClick)
            .padding(vertical = 8.dp, horizontal = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        HardwareGlyph(kind = glyph, tint = contentColor, modifier = Modifier.size(16.dp))
        Spacer(Modifier.width(6.dp))
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            color = contentColor,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
fun HeroLinkCard(
    serviceOn: Boolean,
    sessionState: String,
    paired: Boolean,
    usbMode: Boolean,
    savedAdapterName: String,
    peerHost: String,
    phoneWifiIp: String,
    linkNotice: String,
    adapterCount: Int,
    onConnectClick: () -> Unit,
    onDisconnectClick: () -> Unit,
    onSelectUsb: (Boolean) -> Unit,
    onOpenAdapters: () -> Unit,
) {
    val isConnected = serviceOn && sessionState == "connected"
    val isConnecting = serviceOn && (sessionState == "connecting" || sessionState == "handshaking")
    val accent = when {
        !serviceOn -> ObsidianColors.Border
        isConnected && usbMode -> ObsidianColors.Emerald
        isConnected -> ObsidianColors.Cyan
        isConnecting -> ObsidianColors.Amber
        else -> ObsidianColors.BorderStrong
    }
    val dimAccent = when {
        !serviceOn -> ObsidianColors.SurfaceElevated
        isConnected && usbMode -> ObsidianColors.EmeraldDim
        isConnected -> ObsidianColors.CyanDim
        isConnecting -> ObsidianColors.AmberDim
        else -> ObsidianColors.SurfaceElevated
    }
    val statusText = when {
        !serviceOn -> "APP OFF"
        isConnected && usbMode -> "USB LINKED"
        isConnected -> "LAN LINKED"
        isConnecting -> "CONNECTING"
        else -> "OFFLINE"
    }

    ObsidianCard(
        accentColor = accent,
        modifier = Modifier.alpha(if (serviceOn) 1f else 0.52f),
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
                StatusPill(
                    label = statusText,
                    color = if (isConnected || isConnecting) accent else ObsidianColors.TextSecondary,
                    dimColor = dimAccent,
                    pulse = isConnecting,
                )
                if (paired && serviceOn) {
                    Text(
                        text = "PAIRED",
                        style = ObsidianType.MicroLabel,
                        color = ObsidianColors.Emerald,
                        modifier = Modifier
                            .clip(RoundedCornerShape(6.dp))
                            .background(ObsidianColors.EmeraldDim)
                            .padding(horizontal = 6.dp, vertical = 3.dp),
                    )
                }
            }
            Button(
                onClick = if (isConnected) onDisconnectClick else onConnectClick,
                enabled = serviceOn,
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 6.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = if (isConnected) ObsidianColors.SurfaceElevated else ObsidianColors.Cyan,
                    contentColor = if (isConnected) ObsidianColors.TextPrimary else ObsidianColors.Bg,
                    disabledContainerColor = ObsidianColors.SurfaceElevated,
                    disabledContentColor = ObsidianColors.TextMuted,
                ),
                border = if (isConnected || !serviceOn) BorderStroke(1.dp, ObsidianColors.BorderStrong) else null,
            ) {
                Text(
                    text = if (isConnected) "Disconnect" else "Connect",
                    style = MaterialTheme.typography.labelMedium,
                )
            }
        }

        HeroLinkMetricsStrip(
            serviceOn = serviceOn,
            isConnected = isConnected,
            usbMode = usbMode,
        )

        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "TARGET PC",
                        style = ObsidianType.MicroLabel,
                    )
                    val targetHeadline = when {
                        !serviceOn -> "App switch is off · turn on above"
                        peerHost.isNotEmpty() && savedAdapterName.isNotEmpty() && !usbMode ->
                            "$savedAdapterName  ·  $peerHost"
                        peerHost.isNotEmpty() -> peerHost
                        savedAdapterName.isNotEmpty() && !usbMode -> "$savedAdapterName (Saved)"
                        usbMode -> "127.0.0.1:8710 (ADB / RNDIS)"
                        else -> "Ready to connect"
                    }
                    Text(
                        text = targetHeadline,
                        style = ObsidianType.TabularMonoLarge,
                        color = if (serviceOn) ObsidianColors.TextPrimary else ObsidianColors.TextMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Text(
                text = if (!serviceOn) {
                    "Phone Wi-Fi IP: paused"
                } else if (phoneWifiIp.isNotEmpty()) {
                    "Phone Wi-Fi IP: $phoneWifiIp"
                } else {
                    "Phone Wi-Fi IP: awaiting non-VPN Wi-Fi"
                },
                style = ObsidianType.TabularMono,
                color = ObsidianColors.TextSecondary,
            )
        }

        if (serviceOn && linkNotice.isNotEmpty()) {
            Surface(
                shape = RoundedCornerShape(10.dp),
                color = ObsidianColors.AmberDim,
                border = BorderStroke(1.dp, ObsidianColors.Amber.copy(alpha = 0.45f)),
            ) {
                Text(
                    text = linkNotice,
                    style = MaterialTheme.typography.bodySmall,
                    color = ObsidianColors.Amber,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                )
            }
        }

        SegmentedTransportBar(usbMode = usbMode, enabled = serviceOn, onSelectUsb = onSelectUsb)

        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(ObsidianColors.SurfaceElevated)
                .border(1.dp, ObsidianColors.Border, RoundedCornerShape(12.dp))
                .clickable(enabled = serviceOn, onClick = onOpenAdapters)
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                modifier = Modifier.weight(1f),
            ) {
                HardwareGlyph(
                    kind = GlyphKind.ADAPTER,
                    tint = if (serviceOn) ObsidianColors.Cyan else ObsidianColors.TextMuted,
                    modifier = Modifier.size(18.dp),
                )
                Column {
                    Text(
                        text = "PC Adapters & IP",
                        style = MaterialTheme.typography.labelMedium,
                        color = if (serviceOn) ObsidianColors.TextPrimary else ObsidianColors.TextMuted,
                    )
                    Text(
                        text = if (!serviceOn) {
                            "Enable app above to browse adapters"
                        } else if (adapterCount > 0) {
                            "$adapterCount local adapter(s) available"
                        } else {
                            "Enter IP manually or pick discovered PC"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = ObsidianColors.TextSecondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Text(
                text = "Choose ›",
                style = MaterialTheme.typography.labelMedium,
                color = if (serviceOn) ObsidianColors.Cyan else ObsidianColors.TextMuted,
            )
        }
    }
}

@Composable
private fun HeroLinkMetricsStrip(
    serviceOn: Boolean,
    isConnected: Boolean,
    usbMode: Boolean,
) {
    val metrics by BridgeForegroundService.linkMetrics.collectAsState()
    val rtt = metrics.rttMs
    val peak = metrics.peakMs
    val loss = metrics.lossPct
    val proto = metrics.transport

    val statusColor = when {
        !serviceOn || !isConnected -> ObsidianColors.TextMuted
        proto == "udp_blocked" -> ObsidianColors.Amber
        (loss ?: 0) >= 5 || (rtt ?: 0) > 100 -> ObsidianColors.Rose
        (loss ?: 0) > 0 || (rtt ?: 0) > 30 || (peak ?: 0) > 80 -> ObsidianColors.Amber
        rtt != null -> ObsidianColors.Emerald
        else -> ObsidianColors.TextSecondary
    }

    val pingText = when {
        !serviceOn || !isConnected -> "PING  --"
        proto == "udp_blocked" -> "TCP  ${rtt?.let { "$it ms" } ?: "--"}"
        rtt != null -> {
            val peakNote = if (peak != null && peak > rtt + 25) " (pk ${peak}ms)" else ""
            val tcpTag = if (proto == "tcp") " USB" else ""
            "PING  ${rtt}ms$peakNote$tcpTag"
        }
        usbMode -> "PING  <1ms"
        else -> "PROBING..."
    }

    val lossText = when {
        !serviceOn || !isConnected -> "LOSS  --"
        proto == "udp_blocked" -> "UDP BLOCKED"
        loss != null -> "LOSS  $loss%"
        else -> "LOSS  --"
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(ObsidianColors.SurfaceElevated)
            .border(1.dp, ObsidianColors.Border, RoundedCornerShape(10.dp))
            .padding(horizontal = 10.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(7.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(7.dp)
                    .clip(CircleShape)
                    .background(statusColor),
            )
            Text(
                text = pingText,
                style = ObsidianType.TabularMono,
                color = if (serviceOn && isConnected) statusColor else ObsidianColors.TextMuted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Text(
            text = lossText,
            style = ObsidianType.TabularMono,
            color = if (serviceOn && isConnected) statusColor else ObsidianColors.TextMuted,
            maxLines = 1,
        )
    }
}

@Composable
fun SectionHeader(
    title: String,
    badge: String? = null,
    accent: Color = ObsidianColors.Cyan,
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = title.uppercase(),
            style = ObsidianType.MicroLabel.copy(fontSize = 11.sp, letterSpacing = 1.1.sp),
            color = ObsidianColors.TextSecondary,
        )
        if (!badge.isNullOrEmpty()) {
            Text(
                text = badge,
                style = ObsidianType.MicroLabel,
                color = accent,
                modifier = Modifier
                    .clip(RoundedCornerShape(6.dp))
                    .background(accent.copy(alpha = 0.14f))
                    .padding(horizontal = 7.dp, vertical = 2.dp),
            )
        }
    }
}

@Composable
fun PeripheralLaunchTile(
    title: String,
    subtitle: String,
    glyph: GlyphKind,
    accent: Color,
    enabled: Boolean,
    badge: String? = null,
    toggleChecked: Boolean? = null,
    toggleEnabled: Boolean = false,
    onToggle: ((Boolean) -> Unit)? = null,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val active = toggleChecked ?: enabled
    val bg = if (enabled) ObsidianColors.Surface else ObsidianColors.Surface.copy(alpha = 0.65f)
    val border = when {
        enabled && active -> accent.copy(alpha = 0.45f)
        enabled -> ObsidianColors.Border
        else -> ObsidianColors.Border.copy(alpha = 0.55f)
    }
    val effectiveTint = if (enabled || (toggleChecked == true && toggleEnabled)) accent else ObsidianColors.TextMuted
    Surface(
        modifier = modifier
            .clip(RoundedCornerShape(14.dp))
            .clickable(enabled = enabled, onClick = onClick),
        shape = RoundedCornerShape(14.dp),
        color = bg,
        border = BorderStroke(1.dp, border),
    ) {
        Column(
            modifier = Modifier.padding(13.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    modifier = Modifier
                        .size(34.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(effectiveTint.copy(alpha = 0.14f)),
                    contentAlignment = Alignment.Center,
                ) {
                    HardwareGlyph(kind = glyph, tint = effectiveTint, modifier = Modifier.size(18.dp))
                }
                if (toggleChecked != null && onToggle != null) {
                    CornerToggle(
                        checked = toggleChecked,
                        enabled = toggleEnabled,
                        accent = accent,
                        onCheckedChange = onToggle,
                    )
                } else if (!badge.isNullOrEmpty()) {
                    Text(
                        text = badge,
                        style = ObsidianType.MicroLabel,
                        color = effectiveTint,
                    )
                }
            }
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    text = title,
                    style = MaterialTheme.typography.titleSmall,
                    color = if (enabled) ObsidianColors.TextPrimary else ObsidianColors.TextMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = if (enabled) ObsidianColors.TextSecondary else ObsidianColors.TextMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
fun TelemetryMetricBar(
    label: String,
    valueText: String,
    fraction: Float?,
    color: Color,
) {
    val clamped = fraction?.coerceIn(0f, 1f)
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(text = label, style = MaterialTheme.typography.bodySmall, color = ObsidianColors.TextSecondary)
            Text(text = valueText, style = ObsidianType.TabularMono, color = ObsidianColors.TextPrimary)
        }
        if (clamped != null) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(6.dp)
                    .clip(RoundedCornerShape(999.dp))
                    .background(ObsidianColors.Bg),
            ) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth(clamped.coerceAtLeast(0.02f))
                        .height(6.dp)
                        .clip(RoundedCornerShape(999.dp))
                        .background(color),
                )
            }
        }
    }
}
