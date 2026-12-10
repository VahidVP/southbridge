package com.southbridge.phone.net

import kotlin.math.roundToInt

data class LinkMetrics(
    val rttMs: Int? = null,
    val peakMs: Int? = null,
    val lossPct: Int? = null,
    val transport: String = "",
    val sampleCount: Int = 0,
)

/**
 * Pure rolling-window RTT & packet-loss tracker across sequenced probes.
 * Distinguishes blocked UDP (`repliesTotal == 0` after several timed-out probes)
 * from real radio packet loss (`repliesTotal > 0` with missed sequences).
 */
class LinkProbeTracker(
    private val windowSize: Int = 20,
    private val timeoutNs: Long = 1_200_000_000L,
    private val blockedAfterTimeouts: Int = 3,
) {
    private data class Sample(val rttMs: Int?, val lost: Boolean)

    private val lock = Any()
    private val inFlight = LinkedHashMap<Int, Long>()
    private val window = ArrayDeque<Sample>(windowSize)
    private var lastRttMs: Int? = null
    private var repliesTotal = 0
    private var sentTotal = 0

    fun recordSent(seq: Int, sentNs: Long) {
        synchronized(lock) {
            inFlight[seq] = sentNs
            sentTotal++
        }
    }

    fun recordAck(seq: Int, ackNs: Long): LinkMetrics {
        synchronized(lock) {
            val sentNs = inFlight.remove(seq)
            if (sentNs == null) {
                repliesTotal++
                return snapshotLocked()
            }
            val rtt = ((ackNs - sentNs) / 1_000_000.0).roundToInt().coerceAtLeast(1)
            repliesTotal++
            lastRttMs = rtt
            appendLocked(Sample(rttMs = rtt, lost = false))
            return snapshotLocked()
        }
    }

    fun expireOld(nowNs: Long): LinkMetrics {
        synchronized(lock) {
            val it = inFlight.entries.iterator()
            while (it.hasNext()) {
                val entry = it.next()
                if (nowNs - entry.value > timeoutNs) {
                    it.remove()
                    appendLocked(Sample(rttMs = null, lost = true))
                }
            }
            return snapshotLocked()
        }
    }

    fun snapshot(): LinkMetrics = synchronized(lock) { snapshotLocked() }

    fun reset() {
        synchronized(lock) {
            inFlight.clear()
            window.clear()
            lastRttMs = null
            repliesTotal = 0
            sentTotal = 0
        }
    }

    private fun appendLocked(sample: Sample) {
        while (window.size >= windowSize) {
            window.removeFirst()
        }
        window.addLast(sample)
    }

    private fun snapshotLocked(): LinkMetrics {
        if (window.isEmpty()) {
            return LinkMetrics()
        }
        val lostCount = window.count { it.lost }
        val peak = window.mapNotNull { it.rttMs }.maxOrNull()
        val lossPct = ((lostCount * 100f) / window.size).roundToInt().coerceIn(0, 100)
        val blocked = repliesTotal == 0 && lostCount >= blockedAfterTimeouts && sentTotal >= blockedAfterTimeouts
        return LinkMetrics(
            rttMs = lastRttMs,
            peakMs = peak,
            lossPct = lossPct,
            transport = if (blocked) "udp_blocked" else "udp",
            sampleCount = window.size,
        )
    }
}
