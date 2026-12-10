package com.southbridge.phone

import android.app.Activity
import android.content.pm.ActivityInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.southbridge.phone.service.MonitorBus
import com.southbridge.phone.service.MonitorCursor
import com.southbridge.phone.ui.theme.ObsidianColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlin.math.min

/** Geometry the gesture handler needs, kept off the composition so frames don't restart it. */
private class MirrorGeometry {
    var boxWidth = 0f
    var boxHeight = 0f
    var imageWidth = 0
    var imageHeight = 0
    // Last touch in display coordinates: the navbar clicks here when no
    // pointer sprite is being reported by the PC.
    var touchX = 0.5f
    var touchY = 0.5f
    // Control mode's virtual cursor (touchpad position). The finger deltas
    // integrate into this instead of teleporting the pointer to the finger.
    var relX = 0.5f
    var relY = 0.5f
}

// Control mode steers the pointer like a laptop touchpad: finger travel
// scales at this rate against the drawn picture, chosen so one swipe across
// it carries the pointer roughly 1.4 screens - a touchpad maps ~100 mm of
// finger to one screen and this picture is ~120 mm wide in landscape.
private const val TOUCHPAD_GAIN = 1.4f

/**
 * Full-screen viewer for the PC screen mirrored by the desktop daemon.
 * Touch on the image is normalized to the mirrored display and injected there.
 *
 * The viewer takes the whole screen: it rotates to landscape, hides the system
 * bars and keeps the display awake until it is closed.
 *
 * Touch interaction steers the PC pointer like a laptop touchpad: finger
 * movement moves it from where it already is (never teleporting or holding
 * down a click while sliding); a tap clicks, two fingers scroll, and in
 * [controlMode] the bottom navbar offers Hold Left / Right / Middle clicks.
 */
@Composable
fun MonitorViewer(activity: Activity?, controlMode: Boolean = false, onDismiss: () -> Unit) {
    val geometry = remember { MirrorGeometry() }
    val density = LocalDensity.current
    val tapSlopPx = with(density) { 6.dp.toPx() }
    var controlsVisible by remember(controlMode) { mutableStateOf(controlMode) }
    var buttonInteractionSeq by remember { mutableIntStateOf(0) }
    var activeButtonPresses by remember { mutableIntStateOf(0) }

    LaunchedEffect(controlMode, controlsVisible, buttonInteractionSeq, activeButtonPresses) {
        if (controlMode && controlsVisible && activeButtonPresses == 0) {
            delay(5_000L)
            controlsVisible = false
        }
    }

    val currentOnScreenClick by rememberUpdatedState {
        if (controlMode) {
            controlsVisible = true
            buttonInteractionSeq++
        }
    }

    DisposableEffect(activity) {
        val window = activity?.window
        val previousOrientation = activity?.requestedOrientation
            ?: ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        activity?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
        window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (window != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            window.insetsController?.let { controller ->
                controller.hide(WindowInsets.Type.systemBars())
                controller.systemBarsBehavior =
                    WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        }
        onDispose {
            // Whatever tears the viewer down (dismiss, activity teardown, recomposition)
            // must release the PC-side stream as well.
            onDismiss()
            if (window != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                window.insetsController?.show(WindowInsets.Type.systemBars())
            }
            window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            activity?.requestedOrientation = previousOrientation
        }
    }

    BackHandler(onBack = onDismiss)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
            .onSizeChanged { size ->
                geometry.boxWidth = size.width.toFloat()
                geometry.boxHeight = size.height.toFloat()
            },
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .pointerInput(controlMode, tapSlopPx) {
                    detectMirrorTouches(geometry, tapSlopPx) { currentOnScreenClick() }
                },
            contentAlignment = Alignment.Center,
        ) {
            MirrorScreenLayer(geometry = geometry)
            // Cursor draws inside an isolated leaf overlay so high-rate pointer updates
            // only redraw the Canvas instead of recomposing the image or navbar.
            MirrorCursorOverlay(geometry = geometry)
        }
        TextButton(
            onClick = onDismiss,
            modifier = Modifier.align(Alignment.TopEnd).padding(4.dp),
        ) { Text("Close", color = Color.White) }

        // Floating translucent mouse buttons for Control Monitor: no background strip
        // under or around them so the Windows taskbar stays visible; auto-hides after 5s
        // without button activity and reappears on the next screen click.
        if (controlMode) {
            val clickTarget = {
                MonitorBus.cursor.value?.let { it.x to it.y } ?: (geometry.touchX to geometry.touchY)
            }
            Box(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(horizontal = 16.dp, vertical = 10.dp),
            ) {
                AnimatedVisibility(
                    visible = controlsVisible,
                    enter = fadeIn(tween(150)),
                    exit = fadeOut(tween(250)),
                ) {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(10.dp, Alignment.CenterHorizontally),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        NavbarHoldButton(
                            label = "Left click",
                            bit = 0x01,
                            onHoldStart = {
                                activeButtonPresses++
                                buttonInteractionSeq++
                            },
                            onHoldEnd = {
                                activeButtonPresses = (activeButtonPresses - 1).coerceAtLeast(0)
                                buttonInteractionSeq++
                            },
                        )
                        NavbarClickButton(
                            label = "Right click",
                            bit = 0x02,
                            targetProvider = clickTarget,
                            onPressChange = { pressed ->
                                activeButtonPresses = (activeButtonPresses + if (pressed) 1 else -1).coerceAtLeast(0)
                                buttonInteractionSeq++
                            },
                            onInteracted = { buttonInteractionSeq++ },
                        )
                        NavbarClickButton(
                            label = "Middle click",
                            bit = 0x04,
                            targetProvider = clickTarget,
                            onPressChange = { pressed ->
                                activeButtonPresses = (activeButtonPresses + if (pressed) 1 else -1).coerceAtLeast(0)
                                buttonInteractionSeq++
                            },
                            onInteracted = { buttonInteractionSeq++ },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun MirrorScreenLayer(geometry: MirrorGeometry) {
    val error by MonitorBus.error.collectAsState()
    var bitmap by remember { mutableStateOf<Bitmap?>(null) }

    // Triple-buffered Bitmap pool + StateFlow conflation: reuses matching RGB_565 slots
    // safely across frames without modifying a Bitmap currently held by HWUI/Compose.
    LaunchedEffect(Unit) {
        val pool = arrayOfNulls<Bitmap>(3)
        var slot = 0
        MonitorBus.frame.collect { current ->
            if (current == null) return@collect
            geometry.imageWidth = current.width
            geometry.imageHeight = current.height
            val nextSlot = (slot + 1) % pool.size
            val reusable = pool[nextSlot]
                ?.takeIf { !it.isRecycled && it.isMutable && it.width == current.width && it.height == current.height }
            val decoded = withContext(Dispatchers.Default) {
                val pooledOpts = BitmapFactory.Options().apply {
                    inPreferredConfig = Bitmap.Config.RGB_565
                    inMutable = true
                    if (reusable != null) inBitmap = reusable
                }
                val firstTry = runCatching {
                    BitmapFactory.decodeByteArray(current.jpeg, 0, current.jpeg.size, pooledOpts)
                }.getOrNull()
                firstTry ?: runCatching {
                    val freshOpts = BitmapFactory.Options().apply {
                        inPreferredConfig = Bitmap.Config.RGB_565
                        inMutable = true
                    }
                    BitmapFactory.decodeByteArray(current.jpeg, 0, current.jpeg.size, freshOpts)
                }.getOrNull()
            }
            if (decoded != null) {
                pool[nextSlot] = decoded
                slot = nextSlot
                bitmap = decoded
                MonitorBus.noteDecoded()
            }
        }
    }

    Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        bitmap?.let { image ->
            Image(
                bitmap = image.asImageBitmap(),
                contentDescription = "PC screen",
                modifier = Modifier.fillMaxSize(),
            )
        }
        if (bitmap == null) {
            Text(
                text = error ?: "Waiting for the PC screen…",
                color = Color.White,
                fontSize = 15.sp,
                modifier = Modifier.align(Alignment.TopCenter).padding(top = 48.dp, start = 24.dp, end = 24.dp),
            )
        }
    }
}

@Composable
private fun MirrorCursorOverlay(geometry: MirrorGeometry) {
    val cursorState = remember { mutableStateOf<MonitorCursor?>(null) }
    LaunchedEffect(Unit) {
        MonitorBus.cursor.collect { pointer ->
            cursorState.value = pointer
        }
    }
    Canvas(modifier = Modifier.fillMaxSize()) {
        val pointer = cursorState.value ?: return@Canvas
        if (geometry.imageWidth > 0 && geometry.imageHeight > 0 && geometry.boxWidth > 0f) {
            val scale = min(
                geometry.boxWidth / geometry.imageWidth,
                geometry.boxHeight / geometry.imageHeight,
            )
            val offsetX = (geometry.boxWidth - geometry.imageWidth * scale) / 2f
            val offsetY = (geometry.boxHeight - geometry.imageHeight * scale) / 2f
            val tipX = offsetX + pointer.x * geometry.imageWidth * scale
            val tipY = offsetY + pointer.y * geometry.imageHeight * scale
            val unit = 1.4f
            val arrow = Path().apply {
                moveTo(tipX, tipY)
                lineTo(tipX, tipY + 16f * unit)
                lineTo(tipX + 4f * unit, tipY + 12f * unit)
                lineTo(tipX + 7f * unit, tipY + 19f * unit)
                lineTo(tipX + 9f * unit, tipY + 18f * unit)
                lineTo(tipX + 6f * unit, tipY + 11f * unit)
                lineTo(tipX + 11f * unit, tipY + 11f * unit)
                close()
            }
            drawPath(arrow, color = Color.White)
            drawPath(arrow, color = Color.Black, style = Stroke(width = 2f))
        }
    }
}

@Composable
private fun NavbarClickButton(
    label: String,
    bit: Int,
    targetProvider: () -> Pair<Float, Float>,
    onPressChange: (Boolean) -> Unit,
    onInteracted: () -> Unit,
) {
    val interactionSource = remember { MutableInteractionSource() }
    val pressed by interactionSource.collectIsPressedAsState()
    var wasPressed by remember { mutableStateOf(false) }
    LaunchedEffect(pressed) {
        if (pressed != wasPressed) {
            wasPressed = pressed
            onPressChange(pressed)
        }
    }
    DisposableEffect(Unit) {
        onDispose {
            if (wasPressed) onPressChange(false)
        }
    }
    Button(
        onClick = {
            onInteracted()
            val target = targetProvider()
            MonitorBus.touch(target.first, target.second, bit, 0f)
            MonitorBus.touch(target.first, target.second, 0, 0f)
        },
        interactionSource = interactionSource,
        shape = RoundedCornerShape(12.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = if (pressed) {
                ObsidianColors.Cyan.copy(alpha = 0.45f)
            } else {
                ObsidianColors.SurfaceElevated.copy(alpha = 0.48f)
            },
            contentColor = ObsidianColors.TextPrimary.copy(alpha = 0.94f),
        ),
        border = BorderStroke(
            1.dp,
            if (pressed) ObsidianColors.Cyan.copy(alpha = 0.7f) else ObsidianColors.BorderStrong.copy(alpha = 0.55f),
        ),
        elevation = ButtonDefaults.buttonElevation(defaultElevation = 0.dp, pressedElevation = 0.dp),
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
    ) {
        Text(label, fontSize = 13.sp)
    }
}

/**
 * Navbar button whose press *is* the PC's button state: down presses, up
 * releases ([MonitorBus.setHeld] emits the edge immediately, and every later
 * touch frame carries the held bit). onClick is inert - a tap still clicks,
 * and holding while another finger slides drags.
 */
@Composable
private fun NavbarHoldButton(
    label: String,
    bit: Int,
    onHoldStart: () -> Unit,
    onHoldEnd: () -> Unit,
) {
    var held by remember { mutableStateOf(false) }
    Button(
        onClick = {},
        shape = RoundedCornerShape(12.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = if (held) {
                ObsidianColors.Cyan.copy(alpha = 0.48f)
            } else {
                ObsidianColors.SurfaceElevated.copy(alpha = 0.48f)
            },
            contentColor = ObsidianColors.TextPrimary.copy(alpha = 0.94f),
        ),
        border = BorderStroke(
            1.dp,
            if (held) ObsidianColors.Cyan.copy(alpha = 0.75f) else ObsidianColors.BorderStrong.copy(alpha = 0.55f),
        ),
        elevation = ButtonDefaults.buttonElevation(defaultElevation = 0.dp, pressedElevation = 0.dp),
        modifier = Modifier.pointerInput(bit) {
            awaitEachGesture {
                awaitFirstDown(requireUnconsumed = false)
                held = true
                onHoldStart()
                MonitorBus.setHeld(bit, true)
                try {
                    while (true) {
                        val event = awaitPointerEvent()
                        if (event.changes.none { it.pressed }) break
                    }
                } finally {
                    held = false
                    MonitorBus.setHeld(bit, false)
                    onHoldEnd()
                }
            }
        },
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
    ) {
        Text(label, fontSize = 13.sp)
    }
}

private suspend fun androidx.compose.ui.input.pointer.PointerInputScope.detectMirrorTouches(
    geometry: MirrorGeometry,
    tapSlopPx: Float,
    onScreenClick: () -> Unit,
) {
    fun drawnSize(): Pair<Float, Float> {
        if (geometry.imageWidth <= 0 || geometry.imageHeight <= 0 || geometry.boxWidth <= 0f) return 0f to 0f
        val scale = min(
            geometry.boxWidth / geometry.imageWidth,
            geometry.boxHeight / geometry.imageHeight,
        )
        return (geometry.imageWidth * scale) to (geometry.imageHeight * scale)
    }

    // The closing frames of a gesture: a tap turns into the press/release pair
    // that clicks and wakes hidden navbar controls; anything that slid (or
    // scrolled) just keeps the button up.
    fun finish(tapMoved: Boolean, at: Pair<Float, Float>) {
        if (!tapMoved) {
            onScreenClick()
            MonitorBus.touch(at.first, at.second, 1, 0f)
            MonitorBus.touch(at.first, at.second, 0, 0f)
        } else {
            MonitorBus.touch(at.first, at.second, 0, 0f)
        }
    }

    awaitEachGesture {
        // requireUnconsumed (default true): a down that another node already
        // consumed is not mirrored onto the PC screen. Interactive overlays
        // (navbar, Close) are siblings outside this node, so a finger held on
        // them never reaches awaitFirstDown - it waits until *every* pointer
        // it sees changes-to-down, and would otherwise never start a gesture.
        val down = awaitFirstDown()
        val downPosition = down.position
        var prev = down.position
        var tapMoved = false
        // Touchpad steering: re-anchor on the pointer the PC last
        // reported (it may have been moved at the desk while no finger
        // was down), then only deltas move it from there.
        MonitorBus.cursor.value?.let {
            geometry.relX = it.x.coerceIn(0f, 1f)
            geometry.relY = it.y.coerceIn(0f, 1f)
        }
        var last = geometry.relX to geometry.relY
        geometry.touchX = last.first
        geometry.touchY = last.second
        MonitorBus.touch(last.first, last.second, 0, 0f)
        var scrollAnchor = down.position.y
        var twoFingers = false
        while (true) {
            val event = awaitPointerEvent(PointerEventPass.Main)
            val change = event.changes.firstOrNull { it.id == down.id }
            if (change == null) {
                finish(tapMoved, last)
                break
            }
            if (event.changes.size >= 2) {
                val centroidY = event.changes.map { it.position.y }.average().toFloat()
                if (twoFingers) {
                    MonitorBus.touch(last.first, last.second, 0, (scrollAnchor - centroidY) / 40f)
                }
                scrollAnchor = centroidY
                twoFingers = true
                // Scrolling is not a tap: lifting off must not click.
                tapMoved = true
                continue
            }
            if (twoFingers) {
                scrollAnchor = change.position.y
                twoFingers = false
                // The finger coming back may be a different one; a stale
                // anchor would read as a jump.
                prev = change.position
            }
            val (drawnWidth, drawnHeight) = drawnSize()
            if (drawnWidth > 0f && drawnHeight > 0f) {
                geometry.relX = (geometry.relX +
                    (change.position.x - prev.x) / drawnWidth * TOUCHPAD_GAIN).coerceIn(0f, 1f)
                geometry.relY = (geometry.relY +
                    (change.position.y - prev.y) / drawnHeight * TOUCHPAD_GAIN).coerceIn(0f, 1f)
            }
            prev = change.position
            last = geometry.relX to geometry.relY
            val dx = change.position.x - downPosition.x
            val dy = change.position.y - downPosition.y
            if (dx * dx + dy * dy > tapSlopPx * tapSlopPx) tapMoved = true
            geometry.touchX = last.first
            geometry.touchY = last.second
            if (!change.pressed) {
                finish(tapMoved, last)
                break
            }
            // Slide carries button=0 so moving the finger moves the cursor
            // without holding down left click.
            MonitorBus.touch(last.first, last.second, 0, 0f)
        }
    }
}
