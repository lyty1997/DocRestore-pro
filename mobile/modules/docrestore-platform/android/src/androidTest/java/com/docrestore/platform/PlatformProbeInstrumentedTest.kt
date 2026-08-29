// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class PlatformProbeInstrumentedTest {
  private val instrumentation = InstrumentationRegistry.getInstrumentation()
  private val context = instrumentation.targetContext
  private val runner = PlatformProbeRunner(context)

  @Suppress("DEPRECATION")
  private fun getTestPackageInfo(): PackageInfo {
    val flags =
      PackageManager.GET_CONFIGURATIONS or
        PackageManager.GET_PERMISSIONS or
        PackageManager.GET_SERVICES

    return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
      context.packageManager.getPackageInfo(
        context.packageName,
        PackageManager.PackageInfoFlags.of(flags.toLong()),
      )
    } else {
      context.packageManager.getPackageInfo(context.packageName, flags)
    }
  }

  @Test
  fun instrumentationPackageMatchesSelectedTargetProfile() {
    val packageInfo = getTestPackageInfo()
    val requestedPermissions = packageInfo.requestedPermissions?.toSet().orEmpty()
    val targetSdkVersion = context.applicationInfo.targetSdkVersion

    assertEquals(TEST_PACKAGE_NAME, instrumentation.context.packageName)
    assertEquals(TEST_PACKAGE_NAME, context.packageName)
    assertEquals(TEST_PACKAGE_NAME, packageInfo.packageName)

    when (targetSdkVersion) {
      36 -> assertFalse(requestedPermissions.contains(ACCESS_LOCAL_NETWORK_PERMISSION))
      37 -> assertTrue(requestedPermissions.contains(ACCESS_LOCAL_NETWORK_PERMISSION))
      else -> fail("未定义的 Android probe targetSdk：$targetSdkVersion")
    }
  }

  @Test
  fun instrumentationPackageCarriesStaticProbePrerequisites() {
    val packageInfo = getTestPackageInfo()
    val requestedPermissions = packageInfo.requestedPermissions?.toSet().orEmpty()

    assertTrue(requestedPermissions.contains(android.Manifest.permission.CAMERA))
    assertTrue(requestedPermissions.contains(android.Manifest.permission.FOREGROUND_SERVICE))
    assertTrue(
      requestedPermissions.contains(
        FOREGROUND_SERVICE_DATA_SYNC_PERMISSION,
      ),
    )

    val features = packageInfo.reqFeatures?.associateBy { feature -> feature.name }.orEmpty()
    listOf(
      PackageManager.FEATURE_CAMERA,
      PackageManager.FEATURE_CAMERA_ANY,
      PackageManager.FEATURE_CAMERA_AUTOFOCUS,
    ).forEach { featureName ->
      val feature = features[featureName]
      assertNotNull("缺少硬件特性声明：$featureName", feature)
      assertEquals(
        "硬件特性必须可选：$featureName",
        0,
        feature!!.flags and android.content.pm.FeatureInfo.FLAG_REQUIRED,
      )
    }

    val foregroundService = packageInfo.services?.singleOrNull { service ->
      service.name == WORK_MANAGER_FOREGROUND_SERVICE
    }
    assertNotNull("缺少 WorkManager 前台服务声明", foregroundService)
    assertTrue("WorkManager 前台服务必须启用", foregroundService!!.enabled)
    assertTrue(
      foregroundService.foregroundServiceType and
        ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC != 0,
    )
  }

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

  private companion object {
    const val TEST_PACKAGE_NAME = "com.docrestore.platform.test"
    const val ACCESS_LOCAL_NETWORK_PERMISSION =
      "android.permission.ACCESS_LOCAL_NETWORK"
    const val FOREGROUND_SERVICE_DATA_SYNC_PERMISSION =
      "android.permission.FOREGROUND_SERVICE_DATA_SYNC"
    const val WORK_MANAGER_FOREGROUND_SERVICE =
      "androidx.work.impl.foreground.SystemForegroundService"
  }
}
