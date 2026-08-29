// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.net.SocketTimeoutException
import java.util.concurrent.CompletionException
import java.util.concurrent.ExecutionException
import java.util.concurrent.TimeoutException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProbeDeadlineTest {
  @Test
  fun `direct and standard wrapped deadline failures are recognized`() {
    val failures = listOf(
      TimeoutException(),
      SocketTimeoutException(),
      ExecutionException(TimeoutException()),
      ExecutionException(SocketTimeoutException()),
      CompletionException(TimeoutException()),
      CompletionException(SocketTimeoutException()),
    )

    failures.forEach { failure ->
      assertTrue(failure.isProbeDeadlineExceeded())
      assertEquals(
        ProbeCode.TIMEOUT,
        classifyProbeBodyFailure(failure, ProbeCode.INTERNAL_ERROR),
      )
    }
  }

  @Test
  fun `unrelated failures keep the caller fallback`() {
    val failure = ExecutionException(IllegalStateException("failed"))

    assertFalse(failure.isProbeDeadlineExceeded())
    assertEquals(
      ProbeCode.OPERATION_REJECTED,
      classifyProbeBodyFailure(failure, ProbeCode.OPERATION_REJECTED),
    )
  }

  @Test
  fun `direct interruption restores the interrupt flag and is not a timeout`() {
    Thread.interrupted()
    try {
      val failure = InterruptedException("interrupted")

      assertFalse(failure.isProbeDeadlineExceeded())
      assertTrue(Thread.currentThread().isInterrupted)
    } finally {
      Thread.interrupted()
    }
  }

  @Test
  fun `wrapped interruption does not claim the caller thread was interrupted`() {
    Thread.interrupted()
    val failure = ExecutionException(InterruptedException("worker interrupted"))

    assertFalse(failure.isProbeDeadlineExceeded())
    assertFalse(Thread.currentThread().isInterrupted)
  }

  @Test
  fun `executor termination timeout makes cleanup incomplete`() {
    val calls = mutableListOf<String>()

    val cleanupComplete = confirmProbeExecutorCleanup(
      closeResource = { calls += "close" },
      cancelOperation = { calls += "cancel" },
      shutdownExecutor = { calls += "shutdown" },
      awaitExecutorTermination = {
        calls += "await"
        false
      },
    )

    assertFalse(cleanupComplete)
    assertEquals(listOf("close", "cancel", "shutdown", "await"), calls)
  }

  @Test
  fun `cleanup continues after an earlier cleanup step fails`() {
    val calls = mutableListOf<String>()

    val cleanupComplete = confirmProbeExecutorCleanup(
      closeResource = {
        calls += "close"
        throw IllegalStateException("close failed")
      },
      cancelOperation = { calls += "cancel" },
      shutdownExecutor = { calls += "shutdown" },
      awaitExecutorTermination = {
        calls += "await"
        true
      },
    )

    assertFalse(cleanupComplete)
    assertEquals(listOf("close", "cancel", "shutdown", "await"), calls)
  }
}
