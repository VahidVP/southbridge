package com.southbridge.phone.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LinkProbeTrackerTest {

    @Test
    fun tracksRttPeakPacketLossAndUdpBlockedState() {
        val tracker = LinkProbeTracker(
            windowSize = 20,
            timeoutNs = 1_200_000_000L,
            blockedAfterTimeouts = 3,
        )

        // Initial timeouts with zero replies report udp_blocked rather than normal RF loss.
        tracker.recordSent(1, 0L)
        tracker.recordSent(2, 500_000_000L)
        tracker.recordSent(3, 1_000_000_000L)
        val blocked = tracker.expireOld(2_500_000_000L)
        assertEquals("udp_blocked", blocked.transport)
        assertEquals(100, blocked.lossPct)
        assertNull(blocked.rttMs)

        // Fresh probes after unblock flip cleanly back to udp and ignore late seq=1 double-count.
        val late = tracker.recordAck(1, 2_600_000_000L)
        assertEquals(3, late.sampleCount)
        assertEquals("udp", late.transport)

        tracker.reset()
        tracker.recordSent(10, 10_000_000_000L)
        val s1 = tracker.recordAck(10, 10_006_000_000L)
        assertEquals(6, s1.rttMs)
        assertEquals(6, s1.peakMs)
        assertEquals(0, s1.lossPct)
        assertEquals("udp", s1.transport)

        tracker.recordSent(11, 10_500_000_000L)
        val s2 = tracker.recordAck(11, 10_695_000_000L)
        assertEquals(195, s2.rttMs)
        assertEquals(195, s2.peakMs)
        assertEquals(0, s2.lossPct)

        tracker.recordSent(12, 11_000_000_000L)
        tracker.recordSent(13, 11_500_000_000L)
        val s4 = tracker.recordAck(13, 11_512_000_000L)
        assertEquals(12, s4.rttMs)
        assertEquals(195, s4.peakMs)
        assertEquals(0, s4.lossPct)

        // Expiring seq=12 yields 1 lost out of 4 completed probes = 25% loss.
        val afterLoss = tracker.expireOld(12_300_000_000L)
        assertEquals(25, afterLoss.lossPct)
        assertEquals(12, afterLoss.rttMs)
        assertEquals(195, afterLoss.peakMs)
        assertEquals("udp", afterLoss.transport)
    }
}
