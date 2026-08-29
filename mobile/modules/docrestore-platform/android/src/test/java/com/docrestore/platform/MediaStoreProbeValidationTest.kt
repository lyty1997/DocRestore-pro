// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaStoreProbeValidationTest {
  @Test
  fun `valid signature and decoded white one pixel image pass`() {
    assertTrue(
      validateMediaStoreProbePng(pngPayload()) {
        DecodedProbeImage(width = 1, height = 1, argb = WHITE_ARGB)
      },
    )
  }

  @Test
  fun `invalid signature fails before decoding`() {
    var decodeCalled = false

    val valid = validateMediaStoreProbePng(ByteArray(16)) {
      decodeCalled = true
      DecodedProbeImage(width = 1, height = 1, argb = WHITE_ARGB)
    }

    assertFalse(valid)
    assertFalse(decodeCalled)
  }

  @Test
  fun `decode failure is rejected`() {
    assertFalse(validateMediaStoreProbePng(pngPayload()) { null })
  }

  @Test
  fun `wrong dimensions or pixel content are rejected`() {
    val invalidImages = listOf(
      DecodedProbeImage(width = 2, height = 1, argb = WHITE_ARGB),
      DecodedProbeImage(width = 1, height = 2, argb = WHITE_ARGB),
      DecodedProbeImage(width = 1, height = 1, argb = 0),
    )

    invalidImages.forEach { image ->
      assertFalse(validateMediaStoreProbePng(pngPayload()) { image })
    }
  }

  private fun pngPayload(): ByteArray = PNG_SIGNATURE + byteArrayOf(0)

  private companion object {
    const val WHITE_ARGB = -1
    val PNG_SIGNATURE = byteArrayOf(
      0x89.toByte(),
      0x50,
      0x4E,
      0x47,
      0x0D,
      0x0A,
      0x1A,
      0x0A,
    )
  }
}
