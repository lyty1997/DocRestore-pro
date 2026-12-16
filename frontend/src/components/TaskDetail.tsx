/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 单任务详情视图：展示任务信息 + 文档预览/编辑 + 源图片 + 操作按钮
 *
 * 从 TaskHistory 中提取，作为右侧主内容区查看历史任务的入口。
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import {
  cancelTask,
  deleteTask,
  getTask,
  getTaskResults,
  isNotFoundError,
  resumeTask,
  retryTask,
} from "../api/client";
import type {
  TaskResponse,
  TaskResultResponse,
} from "../api/schemas";
import { useTaskProgress } from "../features/task/useTaskProgress";
import { useTranslation } from "../i18n";
import { ConfirmDialog } from "./ConfirmDialog";
import { DownloadControls } from "./DownloadControls";
import { TaskProgress } from "./TaskProgress";
import { TaskResult } from "./TaskResult";

interface TaskDetailProps {
  /** 要查看的任务 ID */
  readonly taskId: string;
  /** 同一任务只改变操作栏，分册和编辑器按任务挂载。 */
  readonly recent?: boolean;
  readonly initialResults?: TaskResultResponse[] | undefined;
  /** 打开资料库时当前任务仍挂载，旧操作完成后不能再自动切换。 */
  readonly active?: boolean;
  /** 任务被删除后回调（回到新建模式） */
  readonly onDeleted: () => void;
  /** 侧边栏任务列表刷新回调 */
  readonly onTaskListRefresh: () => void;
  /**
   * 切换到另一个 task 的回调（resume/retry 返回的新 task_id 用它跳转）。
   * 父组件通常绑到 App.setSelectedTaskId。
   */
  readonly onSelectTask: (taskId: string) => void;
}

/** 确认弹窗状态 */
interface ConfirmState {
  action: "cancel" | "delete";
  title: string;
  message: string;
}

export function TaskDetail({
  taskId,
  recent = false,
  initialResults,
  active = true,
  onDeleted,
  onTaskListRefresh,
  onSelectTask,
}: TaskDetailProps): React.JSX.Element {
  const { t } = useTranslation();
  /* 任务元信息 */
  const [task, setTask] = useState<TaskResponse>();
  const [preloaded] = useState(initialResults !== undefined);
  const [taskLoading, setTaskLoading] = useState(!preloaded);
  const infoRequest = useRef(0);
  const [taskError, setTaskError] = useState<string>();
  const [recovering, setRecovering] = useState(false);
  const visit = useRef(0);
  useLayoutEffect(() => () => { visit.current += 1; }, [active, taskId]);

  /* 文档结果（DocCodePreview 内部维持 selectedIdx / source-images / 代码模式
     探测 / 编辑状态，TaskDetail 只持有 results 顶层数组以便 retry 后刷新）。 */
  const [docResults, setDocResults] = useState<TaskResultResponse[]>(initialResults ?? []);
  const [resultsLoading, setResultsLoading] = useState(!preloaded);
  // 结果拉取的真实失败（非 404）：单独成态，避免把 500/网络/鉴权失败伪装成
  // 「暂无可用结果」空态（#30 U14，不埋雷：失败信号必须透到用户侧）。
  const [resultsError, setResultsError] = useState(false);

  /* 确认弹窗 */
  const [confirm, setConfirm] = useState<ConfirmState | undefined>();

  /** 加载任务元信息 */
  const fetchTaskInfo = useCallback(async () => {
    const request = ++infoRequest.current;
    setTaskLoading(true);
    setTaskError(undefined);
    try {
      const resp = await getTask(taskId);
      if (request !== infoRequest.current) return;
      setTask(resp);
    } catch {
      if (request === infoRequest.current) setTaskError("taskDetail.loadError");
    } finally {
      if (request === infoRequest.current) setTaskLoading(false);
    }
  }, [taskId]);

  /** 加载结果（源图 / 代码模式探测在 DocCodePreview 内完成） */
  const fetchResults = useCallback(async () => {
    setResultsLoading(true);
    setResultsError(false);
    try {
      const results = await getTaskResults(taskId);
      setDocResults(results.results);
    } catch (error_: unknown) {
      // 404 = 任务未完成、暂无结果，静默；其它（500/网络/解析/鉴权）是真实失败，
      // 不能伪装成"无结果"空态——记录便于排查 + 透出到 UI（resultsError），避免把
      // 拉取失败当成正常空画面（#30 U14）。
      if (!isNotFoundError(error_)) {
        console.error("加载任务结果失败", error_);
        setResultsError(true);
      }
    } finally {
      setResultsLoading(false);
    }
  }, [taskId]);

  useEffect(() => {
    if (!preloaded) void fetchTaskInfo();
  }, [fetchTaskInfo, preloaded]);

  /* 实时进度订阅：pending/processing 时建 WS，终态自动停 + 刷新任务信息/结果 */
  const status = preloaded ? "completed" : task?.status ?? "unknown";
  const isLive = status === "pending" || status === "processing";
  const terminal = status === "completed" || status === "failed";
  useEffect(() => {
    // 并发首查可能先得到尚无结果的 404，再得到已完成的任务状态。
    if (terminal && !preloaded) void fetchResults();
  }, [terminal, fetchResults, preloaded]);
  const handleTerminal = useCallback(
    (info: TaskResponse): void => {
      // 订阅的终态已由 REST 核实，旧的查询不能再覆盖它或误报加载失败。
      infoRequest.current += 1;
      setTask(info);
      setTaskLoading(false);
      setTaskError(undefined);
      onTaskListRefresh();
    },
    [onTaskListRefresh],
  );
  const {
    progresses,
    wsState,
    pollingEnabled,
    llmUnavailable,
  } = useTaskProgress({
    taskId,
    enabled: isLive,
    onTerminal: handleTerminal,
  });

  /* 操作 */
  const handleConfirm = async (): Promise<void> => {
    if (confirm === undefined) return;
    try {
      if (confirm.action === "cancel") {
        await cancelTask(taskId);
        onTaskListRefresh();
        void fetchTaskInfo();
      } else {
        await deleteTask(taskId);
        onTaskListRefresh();
        onDeleted();
      }
    } catch {
      setTaskError(confirm.action === "cancel" ? "taskDetail.cancelFailed" : "taskDetail.deleteFailed");
    } finally {
      setConfirm(undefined);
    }
  };

  const recover = async (action: "retry" | "resume"): Promise<void> => {
    const origin = visit.current;
    setRecovering(true);
    setTaskError(undefined);
    try {
      const resp = await (action === "retry" ? retryTask(taskId) : resumeTask(taskId));
      onTaskListRefresh();
      if (active && origin === visit.current) onSelectTask(resp.task_id);
    } catch {
      setTaskError(action === "retry" ? "taskDetail.retryFailed" : "taskDetail.resumeFailed");
    } finally {
      setRecovering(false);
    }
  };

  /* 加载中 */
  if (taskLoading && task === undefined) {
    return <div className="task-detail-loading">{t("taskDetail.loadingTask")}</div>;
  }

  if (taskError !== undefined && task === undefined && !preloaded) {
    return <div className="task-detail-error" role="alert">{t(taskError)}</div>;
  }

  return (
    <div className={recent ? "section-result" : "task-detail"}>
      {/* 确认弹窗 */}
      {confirm !== undefined && (
        <ConfirmDialog
          title={confirm.title}
          message={confirm.message}
          onConfirm={() => void handleConfirm()}
          onCancel={() => {
            setConfirm(undefined);
          }}
        />
      )}

      {/* 任务信息头 */}
      {!recent && (
        <div className="task-detail-header">
          <h2>{t("taskDetail.title")}</h2>
          <div className="task-detail-meta">
            <span className="task-detail-id">{t("taskDetail.idLabel", { taskId })}</span>
            <span className={`status-badge status-${status}`}>
              {t(`status.${status}`)}
            </span>
          </div>

          {/* 操作按钮 */}
          <div className="task-detail-actions">
            {isLive && (
              <button
                type="button"
                className="action-btn btn-cancel"
                onClick={() => {
                  setConfirm({
                    action: "cancel",
                    title: t("taskDetail.cancelTask"),
                    message: t("taskDetail.cancelConfirm", { taskId }),
                  });
                }}
              >
                {t("taskDetail.cancelTask")}
              </button>
            )}

            {status === "completed" && (
              <>
                <DownloadControls
                  taskId={taskId}
                  downloadLabelKey="taskDetail.downloadZip"
                />
                <button
                  type="button"
                  className="action-btn btn-delete"
                  onClick={() => {
                    setConfirm({
                      action: "delete",
                      title: t("taskDetail.deleteTask"),
                      message: t("taskDetail.deleteConfirm", { taskId }),
                    });
                  }}
                >
                  {t("common.delete")}
                </button>
              </>
            )}

            {status === "failed" && (
              <>
                <button
                  type="button"
                  className="action-btn btn-resume"
                  disabled={recovering}
                  onClick={() => void recover("resume")}
                  title={t("taskDetail.resumeHint")}
                >
                  {t("taskDetail.resumeTask")}
                </button>
                <button
                  type="button"
                  className="action-btn btn-retry"
                  disabled={recovering}
                  onClick={() => void recover("retry")}
                  title={t("taskDetail.retryHint")}
                >
                  {t("common.retry")}
                </button>
                <button
                  type="button"
                  className="action-btn btn-delete"
                  onClick={() => {
                    setConfirm({
                      action: "delete",
                      title: t("taskDetail.deleteTask"),
                      message: t("taskDetail.deleteConfirm", { taskId }),
                    });
                  }}
                >
                  {t("common.delete")}
                </button>
              </>
            )}
          </div>
        </div>
      )}

      {/* 错误信息 */}
      {taskError !== undefined && (
        <div className="task-detail-error" role="alert">{t(taskError)}</div>
      )}
      {task?.error && (
        <div className="task-detail-error-box">
          <strong>{t("taskDetail.errorLabel")}</strong>
          {task.error}
        </div>
      )}

      {/* 运行中任务的实时进度（含 process_tree 多子目录分轨） */}
      {isLive && (
        <section className="task-detail-progress">
          <TaskProgress
            taskId={taskId}
            progresses={progresses}
            wsState={wsState}
            pollingEnabled={pollingEnabled}
            llmUnavailable={llmUnavailable}
            refineEnabled={task?.enable_refine ?? true}
            mode={task?.mode ?? "doc"}
          />
        </section>
      )}

      {/* 结果加载中 */}
      {terminal && resultsLoading && (
        <div className="task-detail-loading">{t("taskDetail.loadingResults")}</div>
      )}

      {/* 文档/代码模式预览（共享组件） */}
      {docResults.length > 0 && (
        <TaskResult
          recent={recent}
          taskId={taskId}
          results={docResults}
          onResultsChange={(next) => { setDocResults([...next]); }}
        />
      )}

      {/* 结果拉取真实失败：透出错误，不伪装成空态（#30 U14） */}
      {!resultsLoading && resultsError && (
        <div className="task-detail-error" role="alert">
          {t("taskDetail.resultsError")}
        </div>
      )}

      {/* 无结果提示（非加载中、无结果、且不是拉取失败） */}
      {!resultsLoading &&
        !resultsError &&
        docResults.length === 0 &&
        status !== "pending" &&
        status !== "processing" && (
          <div className="task-detail-empty">{t("taskDetail.noResults")}</div>
        )}
    </div>
  );
}
