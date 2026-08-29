// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.net.SocketTimeoutException
import java.util.concurrent.CompletionException
import java.util.concurrent.ExecutionException
import java.util.concurrent.TimeoutException

internal fun Throwable.isProbeDeadlineExceeded(): Boolean {
  if (this is InterruptedException) {
    Thread.currentThread().interrupt()
    return false
  }

  var failure = this
  while (failure is ExecutionException || failure is CompletionException) {
    failure = failure.cause ?: return false
  }
  return failure is TimeoutException || failure is SocketTimeoutException
}

internal fun classifyProbeBodyFailure(
  failure: Throwable,
  fallback: ProbeCode,
): ProbeCode = if (failure.isProbeDeadlineExceeded()) {
  ProbeCode.TIMEOUT
} else {
  fallback
}

internal fun confirmProbeExecutorCleanup(
  closeResource: () -> Unit,
  cancelOperation: () -> Unit,
  shutdownExecutor: () -> Unit,
  awaitExecutorTermination: () -> Boolean,
): Boolean {
  var cleanupComplete = runCleanupStep(closeResource)
  cleanupComplete = runCleanupStep(cancelOperation) && cleanupComplete
  cleanupComplete = runCleanupStep(shutdownExecutor) && cleanupComplete
  val terminated = try {
    awaitExecutorTermination()
  } catch (failure: Exception) {
    failure.isProbeDeadlineExceeded()
    false
  }
  return cleanupComplete && terminated
}

private fun runCleanupStep(action: () -> Unit): Boolean = try {
  action()
  true
} catch (failure: Exception) {
  failure.isProbeDeadlineExceeded()
  false
}
