// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.net.URL
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

class ProbeContractsTest {
  @Test
  fun `wire names are exact and unknown values fail closed`() {
    assertEquals(
      PlatformCapability.TLS13_MTLS,
      PlatformCapability.fromWireName("tls13_mtls"),
    )
    assertEquals(null, PlatformCapability.fromWireName("tls-ish"))
  }

  @Test
  fun `probe result cannot expose identifier fields`() {
    val result = ProbeResult(
      capability = PlatformCapability.KEYSTORE_AES,
      status = ProbeStatus.SUPPORTED,
      code = ProbeCode.OK,
      apiLevel = 36,
      targetSdk = 36,
      cleanup = ProbeCleanup.COMPLETE,
    ).toMap()

    val forbidden = setOf(
      "serial",
      "androidId",
      "mac",
      "ssid",
      "bssid",
      "ip",
      "path",
      "exceptionMessage",
      "stackTrace",
    )
    assertFalse(result.keys.any(forbidden::contains))
  }

  @Test
  fun `contradictory probe result fails closed`() {
    assertThrows(IllegalArgumentException::class.java) {
      ProbeResult(
        capability = PlatformCapability.NSD,
        status = ProbeStatus.SUPPORTED,
        code = ProbeCode.INTERNAL_ERROR,
        apiLevel = 36,
        targetSdk = 36,
        cleanup = ProbeCleanup.NOT_APPLICABLE,
      )
    }
    assertThrows(IllegalArgumentException::class.java) {
      ProbeResult(
        capability = PlatformCapability.NSD,
        status = ProbeStatus.FAILED,
        code = ProbeCode.CLEANUP_FAILED,
        apiLevel = 36,
        targetSdk = 36,
        cleanup = ProbeCleanup.COMPLETE,
      )
    }
  }

  @Test
  fun `LAN transport accepts only HTTPS and disables hidden retry semantics`() {
    LanTransportPolicy.requireHttps(URL("https://docrestore.invalid"))
    assertFalse(LanTransportPolicy.AUTOMATIC_REDIRECTS)
    assertFalse(LanTransportPolicy.AUTOMATIC_RETRIES)
    assertThrows(IllegalArgumentException::class.java) {
      LanTransportPolicy.requireHttps(URL("http://docrestore.invalid"))
    }
  }
}
