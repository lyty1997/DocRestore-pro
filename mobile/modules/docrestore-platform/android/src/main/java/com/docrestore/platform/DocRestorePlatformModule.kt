// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import expo.modules.kotlin.functions.Coroutine
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

class DocRestorePlatformModule : Module() {
  override fun definition() = ModuleDefinition {
    Name("DocRestorePlatform")

    AsyncFunction("getProbeEnvironment") Coroutine { ->
      val context = requireNotNull(appContext.reactContext) {
        "Android application context is unavailable"
      }
      probeEnvironment(context)
    }

    AsyncFunction("runPlatformProbe") Coroutine { capabilityName: String ->
      val context = requireNotNull(appContext.reactContext) {
        "Android application context is unavailable"
      }
      val capability = requireNotNull(
        PlatformCapability.fromWireName(capabilityName),
      ) {
        "Unsupported platform capability"
      }
      PlatformProbeRunner(context).run(capability).toMap()
    }
  }
}
