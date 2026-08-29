// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.util.concurrent.Future
import java.util.concurrent.TimeUnit

internal enum class WorkManagerEnqueueOutcome {
  CONFIRMED,
  TIMED_OUT,
  REJECTED,
}

internal enum class WorkManagerCleanupOutcome {
  NOT_APPLICABLE,
  COMPLETE,
  FAILED,
}

internal data class WorkManagerProbeLifecycleOutcome(
  val enqueue: WorkManagerEnqueueOutcome,
  val cleanup: WorkManagerCleanupOutcome,
)

internal fun runWorkManagerProbeLifecycle(
  workName: String,
  timeoutSeconds: Long,
  enqueue: (String) -> Future<*>,
  cancel: (String) -> Future<*>,
): WorkManagerProbeLifecycleOutcome {
  var ownsSubmittedWork = false
  val enqueueOutcome = try {
    val enqueueResult = enqueue(workName)
    ownsSubmittedWork = true
    enqueueResult.get(timeoutSeconds, TimeUnit.SECONDS)
    WorkManagerEnqueueOutcome.CONFIRMED
  } catch (failure: Exception) {
    if (failure.isProbeDeadlineExceeded()) {
      WorkManagerEnqueueOutcome.TIMED_OUT
    } else {
      WorkManagerEnqueueOutcome.REJECTED
    }
  }

  val cleanupOutcome = if (!ownsSubmittedWork) {
    WorkManagerCleanupOutcome.NOT_APPLICABLE
  } else {
    try {
      cancel(workName).get(timeoutSeconds, TimeUnit.SECONDS)
      WorkManagerCleanupOutcome.COMPLETE
    } catch (failure: Exception) {
      failure.isProbeDeadlineExceeded()
      WorkManagerCleanupOutcome.FAILED
    }
  }
  return WorkManagerProbeLifecycleOutcome(enqueueOutcome, cleanupOutcome)
}
