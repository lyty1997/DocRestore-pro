// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: Apache-2.0

package com.docrestore.platform

internal data class ForegroundServicePrerequisites(
  val hasForegroundServicePermission: Boolean,
  val hasDataSyncPermission: Boolean,
  val servicePresent: Boolean,
  val serviceEnabled: Boolean,
  val hasDataSyncServiceType: Boolean,
)

internal fun ForegroundServicePrerequisites.areReady(): Boolean =
  hasForegroundServicePermission &&
    hasDataSyncPermission &&
    servicePresent &&
    serviceEnabled &&
    hasDataSyncServiceType
