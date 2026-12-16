/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 已交付任务的主视图：标题 + 下载 + DocCodePreview。
 *
 * 多文档切换、源图、文档/代码视图、编辑保存等公共行为全部委托给
 * `<DocCodePreview>`，此处仅负责任务级 header（标题 + 下载按钮）。
 */

import type { TaskResultResponse } from "../api/schemas";
import { useTranslation } from "../i18n";
import { DocCodePreview } from "./DocCodePreview";
import { DownloadControls } from "./DownloadControls";

interface TaskResultProps {
  readonly recent: boolean;
  readonly taskId: string;
  readonly results: readonly TaskResultResponse[];
  readonly onResultsChange: (next: readonly TaskResultResponse[]) => void;
}

export function TaskResult({
  recent,
  taskId,
  results,
  onResultsChange,
}: TaskResultProps): React.JSX.Element {
  const { t } = useTranslation();

  return (
    <div className={recent ? "task-result" : "task-detail-preview"}>
      <div className={recent ? "result-header" : "preview-header"}>
        {recent ? <h2>{t("taskResult.title")}</h2> : <h3>{t("taskDetail.docPreview")}</h3>}
      </div>
      <DocCodePreview
        taskId={taskId}
        results={results}
        onResultsChange={onResultsChange}
        failedDocStyle="panel"
        headerExtras={recent && (
          <DownloadControls
            taskId={taskId}
            downloadLabelKey="taskResult.downloadZip"
          />
        )}
      />
    </div>
  );
}
