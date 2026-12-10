package com.southbridge.phone.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LanNetworkHelperTest {

    @Test
    fun usableLanIpv4FiltersVpnCgnatLoopbackAndApipa() {
        assertTrue(LanNetworkHelper.isUsableLanIpv4("192.168.100.21"))
        assertTrue(LanNetworkHelper.isUsableLanIpv4("10.0.0.15"))
        assertTrue(LanNetworkHelper.isUsableLanIpv4("172.16.5.2"))

        assertFalse(LanNetworkHelper.isUsableLanIpv4("100.64.0.6"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("100.127.255.254"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("169.254.29.159"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("127.0.0.1"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("0.0.0.0"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("198.18.0.1"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("224.0.0.251"))
        assertFalse(LanNetworkHelper.isUsableLanIpv4("not-an-ip"))
    }

    @Test
    fun subnetMatchRespectsCidrPrefix() {
        assertTrue(LanNetworkHelper.isInSubnet("192.168.100.21", "192.168.100.5", 24))
        assertFalse(LanNetworkHelper.isInSubnet("192.168.33.220", "192.168.100.5", 24))
        assertTrue(LanNetworkHelper.isInSubnet("10.20.30.40", "10.20.0.1", 16))
        assertFalse(LanNetworkHelper.isInSubnet("10.21.0.1", "10.20.0.1", 16))
    }

    @Test
    fun parseNicsTxtExtractsNamesAndRejectsInvalidIps() {
        val parsed = LanNetworkHelper.parseNicsTxt(
            "192.168.100.21=Fiber|100.64.0.6=ExpressVPN|192.168.1.50=Wi-Fi|169.254.1.2=APIPA",
        )
        assertEquals(
            listOf(
                PcAdapter("Fiber", "192.168.100.21"),
                PcAdapter("Wi-Fi", "192.168.1.50"),
            ),
            parsed,
        )
    }

    @Test
    fun loopbackPredicateMatchesLocalhostAnd127Range() {
        assertTrue(LanNetworkHelper.isLoopbackOrLocalhost("127.0.0.1"))
        assertTrue(LanNetworkHelper.isLoopbackOrLocalhost("127.0.0.1:8715"))
        assertTrue(LanNetworkHelper.isLoopbackOrLocalhost("localhost"))
        assertFalse(LanNetworkHelper.isLoopbackOrLocalhost("192.168.100.21"))
    }
}
