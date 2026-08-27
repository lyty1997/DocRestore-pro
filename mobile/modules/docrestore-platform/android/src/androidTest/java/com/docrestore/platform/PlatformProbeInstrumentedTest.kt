// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class PlatformProbeInstrumentedTest {
  private val context = InstrumentationRegistry.getInstrumentation().targetContext
  private val runner = PlatformProbeRunner(context)

  @Test
  fun deterministicProbesSucceedAndCleanUp() {
    val deterministicCapabilities = listOf(
      PlatformCapability.MEDIA_STORE,
      PlatformCapability.NO_BACKUP_STORAGE,
      PlatformCapability.KEYSTORE_AES,
      PlatformCapability.KEYSTORE_DEVICE_KEY,
      PlatformCapability.QR_DECODE,
      PlatformCapability.TLS13_MTLS,
    )

    deterministicCapabilities.forEach { capability ->
      val result = runner.run(capability)
      assertEquals(capability, result.capability)
      assertEquals(ProbeStatus.SUPPORTED, result.status)
      assertEquals(ProbeCode.OK, result.code)
      if (result.cleanup != ProbeCleanup.NOT_APPLICABLE) {
        assertEquals(ProbeCleanup.COMPLETE, result.cleanup)
      }
    }
  }

  @Test
  fun everyCapabilityReturnsOnlyTheRedactedSchema() {
    val expectedKeys = setOf(
      "schemaVersion",
      "capability",
      "status",
      "code",
      "apiLevel",
      "targetSdk",
      "cleanup",
    )

    PlatformCapability.entries.forEach { capability ->
      val evidence = runner.run(capability).toMap()
      assertEquals(expectedKeys, evidence.keys)
      assertTrue(evidence["apiLevel"] is Int)
      assertTrue(evidence["targetSdk"] is Int)
    }
  }
}
