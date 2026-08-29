// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeoutException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkManagerProbeLifecycleTest {
  @Test
  fun `successful enqueue is cancelled with the same unique name`() {
    val enqueuedNames = mutableListOf<String>()
    val cancelledNames = mutableListOf<String>()

    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = { name ->
        enqueuedNames += name
        CompletableFuture.completedFuture(Unit)
      },
      cancel = { name ->
        cancelledNames += name
        CompletableFuture.completedFuture(Unit)
      },
    )

    assertEquals(WorkManagerEnqueueOutcome.CONFIRMED, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.COMPLETE, outcome.cleanup)
    assertEquals(listOf(WORK_NAME), enqueuedNames)
    assertEquals(enqueuedNames, cancelledNames)
  }

  @Test
  fun `enqueue timeout retains ownership and still cancels the work`() {
    val pendingEnqueue = CompletableFuture<Unit>()
    var workActive = false
    var cancelCalls = 0

    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = {
        workActive = true
        pendingEnqueue
      },
      cancel = {
        cancelCalls += 1
        pendingEnqueue.complete(Unit)
        workActive = false
        CompletableFuture.completedFuture(Unit)
      },
    )

    assertEquals(WorkManagerEnqueueOutcome.TIMED_OUT, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.COMPLETE, outcome.cleanup)
    assertEquals(1, cancelCalls)
    assertFalse(workActive)
    assertTrue(pendingEnqueue.isDone)
  }

  @Test
  fun `failed enqueue future still cancels a possibly persisted work`() {
    val failedEnqueue = CompletableFuture<Unit>().apply {
      completeExceptionally(IllegalStateException("scheduler failed"))
    }
    var workActive = false
    var cancelCalls = 0

    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = {
        workActive = true
        failedEnqueue
      },
      cancel = {
        cancelCalls += 1
        workActive = false
        CompletableFuture.completedFuture(Unit)
      },
    )

    assertEquals(WorkManagerEnqueueOutcome.REJECTED, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.COMPLETE, outcome.cleanup)
    assertEquals(1, cancelCalls)
    assertFalse(workActive)
  }

  @Test
  fun `wrapped timeout still cancels a possibly persisted work`() {
    val timedOutEnqueue = CompletableFuture<Unit>().apply {
      completeExceptionally(TimeoutException("scheduler deadline"))
    }
    var cancelCalls = 0

    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = { timedOutEnqueue },
      cancel = {
        cancelCalls += 1
        CompletableFuture.completedFuture(Unit)
      },
    )

    assertEquals(WorkManagerEnqueueOutcome.TIMED_OUT, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.COMPLETE, outcome.cleanup)
    assertEquals(1, cancelCalls)
  }

  @Test
  fun `cancel timeout overrides the successful body result`() {
    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = { CompletableFuture.completedFuture(Unit) },
      cancel = { CompletableFuture<Unit>() },
    )

    assertEquals(WorkManagerEnqueueOutcome.CONFIRMED, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.FAILED, outcome.cleanup)
  }

  @Test
  fun `synchronous submit failure has no cleanup responsibility`() {
    var cancelCalled = false

    val outcome = runWorkManagerProbeLifecycle(
      workName = WORK_NAME,
      timeoutSeconds = 0,
      enqueue = { throw IllegalStateException("submit failed") },
      cancel = {
        cancelCalled = true
        CompletableFuture.completedFuture(Unit)
      },
    )

    assertEquals(WorkManagerEnqueueOutcome.REJECTED, outcome.enqueue)
    assertEquals(WorkManagerCleanupOutcome.NOT_APPLICABLE, outcome.cleanup)
    assertFalse(cancelCalled)
  }

  private companion object {
    const val WORK_NAME = "docrestore-platform-probe-test"
  }
}
