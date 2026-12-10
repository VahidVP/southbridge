package com.southbridge.phone.net

import org.junit.Assert.assertEquals
import org.junit.Test

class ControlSessionMicTest {

    @Test
    fun normalizeWelcomeMicInfoHandlesUnitraAndRejectsLegacyLabels() {
        val unitra = normalizeWelcomeMicInfo(
            backend = " unitra ",
            captureDevice = " Microphone Array (Unitra Virtual Audio Cable) ",
        )
        assertEquals("unitra", unitra.backend)
        assertEquals("Microphone Array (Unitra Virtual Audio Cable)", unitra.captureDevice)

        val fallback = normalizeWelcomeMicInfo(backend = "", captureDevice = null)
        assertEquals("none", fallback.backend)
        assertEquals("", fallback.captureDevice)

        val legacyRejected = normalizeWelcomeMicInfo(
            backend = "vb-cable",
            captureDevice = "CABLE Output (VB-Audio Virtual Cable)",
        )
        assertEquals("none", legacyRejected.backend)
        assertEquals("", legacyRejected.captureDevice)
    }
}
