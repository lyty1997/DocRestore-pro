/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * DocRestore 前端主页面
 *
 * 左侧边栏（任务列表） + 右侧内容区（新建/详情）布局
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { cancelTask } from "./api/client";
import { BackToTopButton } from "./components/BackToTopButton";
import { MissingTokenBanner } from "./components/MissingTokenBanner";
import { Sidebar } from "./components/Sidebar";
import { renderLocalized, useTranslation } from "./i18n";
import { useAuthStatus } from "./hooks/useAuthStatus";
import { useTheme } from "./hooks/useTheme";
import type { SidebarTaskListHandle } from "./components/SidebarTaskList";
import { TaskDetail } from "./components/TaskDetail";
import { TaskForm } from "./components/TaskForm";
import { TaskProgress } from "./components/TaskProgress";
import { TokenSettings } from "./components/TokenSettings";
import { useTaskRunner } from "./features/task/useTaskRunner";
import { useLibrary } from "./features/library/useLibrary";
import { LibraryWorkbench } from "./features/library/LibraryWorkbench";
import "./App.css";

function App(): React.JSX.Element {
  const [selectedTaskId, setSelectedTaskId] = useState<string | undefined>();
  const [departedTaskId, setDepartedTaskId] = useState<string>();
  const [sidebarWidth, setSidebarWidth] = useState(220);
  const [showTokenSettings, setShowTokenSettings] = useState(false);
  const [cancelError, setCancelError] = useState<string | undefined>();
  const { theme, toggleTheme } = useTheme();
  const { t } = useTranslation();
  const authStatus = useAuthStatus();
  const { id: library, open: libraryOpen, navigate, error: libraryError } = useLibrary(authStatus);

  const taskListRef = useRef<SidebarTaskListHandle>(null);

  const {
    taskId,
    status,
    progresses,
    llmUnavailable,
    allResults,
    error,
    wsState,
    pollingEnabled,
    refineEnabled,
    mode,
    startTask,
    reset,
  } = useTaskRunner();

  const isProcessing = status === "pending" || status === "processing";
  const latestTaskId = useRef(taskId);
  useLayoutEffect(() => { latestTaskId.current = taskId; }, [taskId]);

  const handleWidthChange = useCallback((w: number) => {
    setSidebarWidth(w);
  }, []);

  /** 新建任务模式 */
  const handleNewTask = useCallback(() => {
    navigate(false);
    setSelectedTaskId(undefined);
  }, [navigate]);

  /** 选中历史任务 */
  const handleSelectTask = useCallback((tid: string) => {
    navigate(false);
    // 离开后原始交付可能已被手工修改或被另一任务取代，返回时要重读。
    if (tid !== taskId) setDepartedTaskId(taskId);
    setSelectedTaskId(tid);
  }, [navigate, taskId]);

  /** 刷新侧边栏任务列表 */
  const refreshTaskList = useCallback(() => {
    taskListRef.current?.refresh();
  }, []);

  /**
   * 取消处理中的任务（#30 C3）：原实现 `void cancelTask(id).then(...)` 无 .catch，
   * 取消失败会产生 unhandled promise rejection，且用户以为已取消却仍在跑。这里补
   * .catch —— 失败时透出提示并记录，不静默吞掉（不埋雷）。
   */
  const handleCancelTask = useCallback((): void => {
    if (taskId === undefined) return;
    setCancelError(undefined);
    void cancelTask(taskId)
      .then(() => {
        if (latestTaskId.current === taskId) reset();
        refreshTaskList();
      })
      .catch((error_: unknown) => {
        if (latestTaskId.current !== taskId) return;
        console.error("取消任务失败", error_);
        setCancelError(t("taskDetail.cancelFailed"));
      });
  }, [taskId, reset, refreshTaskList, t]);

  /** 侧边栏删除任务回调：若被删的是当前选中的任务，退回新建模式 */
  const handleTaskDeleted = useCallback((tid: string) => {
    setSelectedTaskId((current) => (current === tid ? undefined : current));
    if (latestTaskId.current === tid) reset();
  }, [reset]);

  /** 任务完成/失败后刷新侧边栏 */
  const isTerminal = status === "completed" || status === "failed";
  const prevTerminalRef = useRef(false);
  useEffect(() => {
    if (isTerminal && !prevTerminalRef.current) {
      prevTerminalRef.current = true;
      refreshTaskList();
    } else if (!isTerminal) {
      prevTerminalRef.current = false;
    }
  }, [isTerminal, refreshTaskList]);

  /** 是否处于新建任务模式 */
  const isCreateMode = selectedTaskId === undefined;
  const detailId = selectedTaskId ?? (status === "completed" ? taskId : undefined);

  return (
    <div
      className="app"
      style={{ "--sidebar-width": `${String(sidebarWidth)}px` } as React.CSSProperties}
    >
      <Sidebar
        selectedTaskId={libraryOpen ? undefined : selectedTaskId}
        libraryOpen={libraryOpen}
        onLibrary={library === undefined ? undefined : () => { navigate(true); }}
        onSelectTask={handleSelectTask}
        onNewTask={handleNewTask}
        onTaskDeleted={handleTaskDeleted}
        onWidthChange={handleWidthChange}
        onTokenSettings={() => { setShowTokenSettings(true); }}
        theme={theme}
        onToggleTheme={toggleTheme}
        taskListRef={taskListRef}
      />

      {/* 右侧主内容 */}
      <main className="main-content">
        {/* 缺少 API Token 提示（仅在服务要求 token 且本地未配置时显示） */}
        {authStatus.needsToken && (
          <MissingTokenBanner
            onOpenSettings={() => { setShowTokenSettings(true); }}
          />
        )}

        {libraryError !== undefined && (
          <p role="alert">{t("library.error", { reason: libraryError })}</p>
        )}
        {library !== undefined && (
          <LibraryWorkbench key={library} libraryId={library} open={libraryOpen}
            taskId={selectedTaskId ?? (isTerminal ? taskId : undefined)} />
        )}

        {/* 资料库切换只隐藏当前任务，保留文档和源码编辑器的内存草稿。 */}
        <div hidden={libraryOpen}>
          {isCreateMode && (
            <>
              <section className="section-form">
                <TaskForm onSubmit={startTask} disabled={isProcessing} />
              </section>

              {isProcessing && (
                <section className="section-progress">
                  <TaskProgress
                    taskId={taskId}
                    progresses={progresses}
                    wsState={wsState}
                    pollingEnabled={pollingEnabled}
                    llmUnavailable={llmUnavailable}
                    refineEnabled={refineEnabled}
                    mode={mode}
                  />
                  {taskId !== undefined && (
                    <>
                      <button
                        type="button"
                        className="cancel-btn"
                        onClick={handleCancelTask}
                      >
                        {t("taskDetail.cancelTask")}
                      </button>
                      {cancelError !== undefined && (
                        <p className="cancel-error" role="alert">
                          {cancelError}
                        </p>
                      )}
                    </>
                  )}
                </section>
              )}

              {status === "failed" && (
                <section className="section-error">
                  <div className="error-box">
                    <h2>{t("app.processingFailed")}</h2>
                    <p>
                      {error === undefined
                        ? t("app.unknownError")
                        : renderLocalized(error, t)}
                    </p>
                    <button type="button" onClick={reset}>
                      {t("taskResult.resetBtn")}
                    </button>
                  </div>
                </section>
              )}
            </>
          )}
          {detailId !== undefined && (
            <TaskDetail
              key={detailId}
              taskId={detailId}
              recent={isCreateMode}
              initialResults={status === "completed" && detailId === taskId && taskId !== departedTaskId
                ? allResults : undefined}
              active={!libraryOpen}
              onDeleted={() => {
                handleTaskDeleted(detailId);
              }}
              onTaskListRefresh={refreshTaskList}
              onSelectTask={handleSelectTask}
            />
          )}
          {isCreateMode && status === "completed" && (
            <button type="button" className="reset-btn" onClick={reset}>
              {t("taskResult.processNew")}
            </button>
          )}
        </div>
      </main>

      {/* Token 设置弹窗：关闭时 refresh 鉴权状态，让横幅按新 token 即时隐藏 */}
      {showTokenSettings && (
        <TokenSettings
          authRequired={authStatus.authRequired}
          tokenSource={authStatus.tokenSource}
          tokenFile={authStatus.tokenFile}
          onClose={() => {
            setShowTokenSettings(false);
            authStatus.refresh();
          }}
        />
      )}

      {/* 回到顶部悬浮按钮（常驻右下角） */}
      <BackToTopButton />
    </div>
  );
}

export default App;
