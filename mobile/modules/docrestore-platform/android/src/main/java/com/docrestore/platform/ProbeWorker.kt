// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters

internal class ProbeWorker(
  context: Context,
  workerParameters: WorkerParameters,
) : Worker(context, workerParameters) {
  override fun doWork(): Result = Result.success()
}
