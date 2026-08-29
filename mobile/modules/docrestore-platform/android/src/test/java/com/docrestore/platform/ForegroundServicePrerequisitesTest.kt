// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ForegroundServicePrerequisitesTest {
  @Test
  fun `all manifest prerequisites are required`() {
    assertTrue(READY.areReady())

    val incompleteStates = listOf(
      READY.copy(hasForegroundServicePermission = false),
      READY.copy(hasDataSyncPermission = false),
      READY.copy(servicePresent = false),
      READY.copy(serviceEnabled = false),
      READY.copy(hasDataSyncServiceType = false),
    )
    incompleteStates.forEach { state ->
      assertFalse(state.areReady())
    }
  }

  private companion object {
    val READY = ForegroundServicePrerequisites(
      hasForegroundServicePermission = true,
      hasDataSyncPermission = true,
      servicePresent = true,
      serviceEnabled = true,
      hasDataSyncServiceType = true,
    )
  }
}
