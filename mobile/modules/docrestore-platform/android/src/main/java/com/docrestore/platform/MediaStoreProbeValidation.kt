// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

internal data class DecodedProbeImage(
  val width: Int,
  val height: Int,
  val argb: Int,
)

internal fun validateMediaStoreProbePng(
  payload: ByteArray,
  decode: (ByteArray) -> DecodedProbeImage?,
): Boolean {
  if (
    payload.size < PNG_SIGNATURE.size ||
    PNG_SIGNATURE.indices.any { payload[it] != PNG_SIGNATURE[it] }
  ) {
    return false
  }

  val image = decode(payload) ?: return false
  return image.width == 1 &&
    image.height == 1 &&
    image.argb == WHITE_ARGB
}

private val PNG_SIGNATURE = byteArrayOf(
  0x89.toByte(),
  0x50,
  0x4E,
  0x47,
  0x0D,
  0x0A,
  0x1A,
  0x0A,
)

private const val WHITE_ARGB = -1
