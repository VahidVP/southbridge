package com.southbridge.phone.ui.theme

import android.app.Activity
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.view.WindowCompat

/**
 * Shared "Obsidian Silicon" design tokens synchronized with the desktop
 * Southbridge dashboard so desktop and phone feel like one cohesive bridge.
 */
object ObsidianColors {
    val Bg = Color(0xFF0B0E14)
    val Surface = Color(0xFF121722)
    val SurfaceElevated = Color(0xFF18202E)
    val SurfacePressed = Color(0xFF1E293B)
    val Border = Color(0xFF232E42)
    val BorderStrong = Color(0xFF334155)

    val TextPrimary = Color(0xFFF1F5F9)
    val TextSecondary = Color(0xFF94A3B8)
    val TextMuted = Color(0xFF64748B)

    val Cyan = Color(0xFF38BDF8)
    val CyanDim = Color(0xFF162C3D)
    val Emerald = Color(0xFF34D399)
    val EmeraldDim = Color(0xFF112A24)
    val Amber = Color(0xFFF59E0B)
    val AmberDim = Color(0xFF2B2111)
    val Rose = Color(0xFFF43F5E)
    val RoseDim = Color(0xFF2E141C)
    val Violet = Color(0xFFA78BFA)
}

private val ObsidianDarkScheme = darkColorScheme(
    primary = ObsidianColors.Cyan,
    onPrimary = ObsidianColors.Bg,
    primaryContainer = ObsidianColors.CyanDim,
    onPrimaryContainer = ObsidianColors.Cyan,
    secondary = ObsidianColors.Emerald,
    onSecondary = ObsidianColors.Bg,
    secondaryContainer = ObsidianColors.EmeraldDim,
    onSecondaryContainer = ObsidianColors.Emerald,
    tertiary = ObsidianColors.Amber,
    onTertiary = ObsidianColors.Bg,
    tertiaryContainer = ObsidianColors.AmberDim,
    onTertiaryContainer = ObsidianColors.Amber,
    error = ObsidianColors.Rose,
    onError = ObsidianColors.TextPrimary,
    errorContainer = ObsidianColors.RoseDim,
    onErrorContainer = ObsidianColors.Rose,
    background = ObsidianColors.Bg,
    onBackground = ObsidianColors.TextPrimary,
    surface = ObsidianColors.Surface,
    onSurface = ObsidianColors.TextPrimary,
    surfaceVariant = ObsidianColors.SurfaceElevated,
    onSurfaceVariant = ObsidianColors.TextSecondary,
    outline = ObsidianColors.Border,
    outlineVariant = ObsidianColors.Border,
)

object ObsidianType {
    val TabularMono = TextStyle(
        fontFamily = FontFamily.Monospace,
        fontFeatureSettings = "tnum",
        fontSize = 12.sp,
        lineHeight = 16.sp,
        color = ObsidianColors.TextPrimary,
    )

    val TabularMonoLarge = TextStyle(
        fontFamily = FontFamily.Monospace,
        fontFeatureSettings = "tnum",
        fontWeight = FontWeight.SemiBold,
        fontSize = 15.sp,
        lineHeight = 20.sp,
        color = ObsidianColors.TextPrimary,
    )

    val MicroLabel = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.SemiBold,
        fontSize = 10.sp,
        lineHeight = 14.sp,
        letterSpacing = 0.8.sp,
        color = ObsidianColors.TextMuted,
    )
}

private val ObsidianTypography = Typography(
    headlineSmall = TextStyle(
        fontWeight = FontWeight.Bold,
        fontSize = 20.sp,
        lineHeight = 26.sp,
        color = ObsidianColors.TextPrimary,
    ),
    titleMedium = TextStyle(
        fontWeight = FontWeight.SemiBold,
        fontSize = 16.sp,
        lineHeight = 22.sp,
        color = ObsidianColors.TextPrimary,
    ),
    titleSmall = TextStyle(
        fontWeight = FontWeight.SemiBold,
        fontSize = 14.sp,
        lineHeight = 18.sp,
        color = ObsidianColors.TextPrimary,
    ),
    bodyMedium = TextStyle(
        fontWeight = FontWeight.Normal,
        fontSize = 13.sp,
        lineHeight = 18.sp,
        color = ObsidianColors.TextPrimary,
    ),
    bodySmall = TextStyle(
        fontWeight = FontWeight.Normal,
        fontSize = 12.sp,
        lineHeight = 16.sp,
        color = ObsidianColors.TextSecondary,
    ),
    labelMedium = TextStyle(
        fontWeight = FontWeight.SemiBold,
        fontSize = 12.sp,
        lineHeight = 16.sp,
        color = ObsidianColors.TextPrimary,
    ),
    labelSmall = TextStyle(
        fontWeight = FontWeight.Medium,
        fontSize = 11.sp,
        lineHeight = 14.sp,
        color = ObsidianColors.TextSecondary,
    ),
)

private val ObsidianShapes = Shapes(
    small = RoundedCornerShape(10.dp),
    medium = RoundedCornerShape(14.dp),
    large = RoundedCornerShape(18.dp),
)

@Composable
fun SouthbridgeTheme(content: @Composable () -> Unit) {
    val view = LocalView.current
    if (!view.isInEditMode) {
        SideEffect {
            val window = (view.context as? Activity)?.window ?: return@SideEffect
            @Suppress("DEPRECATION")
            window.statusBarColor = android.graphics.Color.TRANSPARENT
            @Suppress("DEPRECATION")
            window.navigationBarColor = android.graphics.Color.TRANSPARENT
            val controller = WindowCompat.getInsetsController(window, view)
            controller.isAppearanceLightStatusBars = false
            controller.isAppearanceLightNavigationBars = false
        }
    }
    MaterialTheme(
        colorScheme = ObsidianDarkScheme,
        typography = ObsidianTypography,
        shapes = ObsidianShapes,
        content = content,
    )
}
