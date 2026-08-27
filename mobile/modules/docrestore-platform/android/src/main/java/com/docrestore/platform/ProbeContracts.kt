// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import android.content.Context
import android.os.Build

internal enum class PlatformCapability(val wireName: String) {
  CAMERA("camera"),
  MEDIA_STORE("media_store"),
  NO_BACKUP_STORAGE("no_backup_storage"),
  KEYSTORE_AES("keystore_aes"),
  KEYSTORE_DEVICE_KEY("keystore_device_key"),
  NSD("nsd"),
  QR_DECODE("qr_decode"),
  TLS13_MTLS("tls13_mtls"),
  WIFI_NETWORK("wifi_network"),
  NOTIFICATIONS("notifications"),
  WORK_MANAGER("work_manager"),
  FOREGROUND_SERVICE("foreground_service");

  companion object {
    fun fromWireName(value: String): PlatformCapability? =
      entries.firstOrNull { it.wireName == value }
  }
}

internal enum class ProbeStatus(val wireName: String) {
  SUPPORTED("supported"),
  NEEDS_PERMISSION("needs_permission"),
  MANUAL_REQUIRED("manual_required"),
  BLOCKED("blocked"),
  UNSUPPORTED("unsupported"),
  FAILED("failed"),
}

internal enum class ProbeCode(val wireName: String) {
  OK("ok"),
  FEATURE_ABSENT("feature_absent"),
  PERMISSION_REQUIRED("permission_required"),
  API_UNAVAILABLE("api_unavailable"),
  NO_WIFI_NETWORK("no_wifi_network"),
  OPERATION_REJECTED("operation_rejected"),
  MANUAL_TRANSITION_REQUIRED("manual_transition_required"),
  DEPENDENCY_NOT_READY("dependency_not_ready"),
  TIMEOUT("timeout"),
  CLEANUP_FAILED("cleanup_failed"),
  INTERNAL_ERROR("internal_error"),
}

internal enum class ProbeCleanup(val wireName: String) {
  NOT_APPLICABLE("not_applicable"),
  COMPLETE("complete"),
  FAILED("failed"),
}

internal data class ProbeResult(
  val capability: PlatformCapability,
  val status: ProbeStatus,
  val code: ProbeCode,
  val apiLevel: Int,
  val targetSdk: Int,
  val cleanup: ProbeCleanup,
) {
  init {
    require((status == ProbeStatus.SUPPORTED) == (code == ProbeCode.OK)) {
      "supported and ok must appear together"
    }
    require(
      (cleanup == ProbeCleanup.FAILED) ==
        (status == ProbeStatus.FAILED && code == ProbeCode.CLEANUP_FAILED),
    ) {
      "cleanup failure must use failed/cleanup_failed"
    }
  }

  fun toMap(): Map<String, Any> = mapOf(
    "schemaVersion" to 1,
    "capability" to capability.wireName,
    "status" to status.wireName,
    "code" to code.wireName,
    "apiLevel" to apiLevel,
    "targetSdk" to targetSdk,
    "cleanup" to cleanup.wireName,
  )

  companion object {
    fun create(
      context: Context,
      capability: PlatformCapability,
      status: ProbeStatus,
      code: ProbeCode,
      cleanup: ProbeCleanup = ProbeCleanup.NOT_APPLICABLE,
    ): ProbeResult = ProbeResult(
      capability = capability,
      status = status,
      code = code,
      apiLevel = Build.VERSION.SDK_INT,
      targetSdk = context.applicationInfo.targetSdkVersion,
      cleanup = cleanup,
    )
  }
}

internal fun probeEnvironment(context: Context): Map<String, Any> = mapOf(
  "schemaVersion" to 1,
  "apiLevel" to Build.VERSION.SDK_INT,
  "targetSdk" to context.applicationInfo.targetSdkVersion,
  "deviceKind" to if (isProbablyEmulator()) "emulator" else "physical",
)

private fun isProbablyEmulator(): Boolean =
  Build.FINGERPRINT.startsWith("generic") ||
    Build.FINGERPRINT.contains("emulator") ||
    Build.MODEL.contains("sdk_gphone") ||
    Build.PRODUCT.contains("sdk")
