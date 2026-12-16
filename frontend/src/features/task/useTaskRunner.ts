/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 任务执行 hook：创建任务 → WS 订阅 → 轮询降级 → 拉取结果
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { createTask, getTaskResults, type CreateTaskBody } from "../../api/client";
import type { ProcessingMode, TaskResponse, TaskResultResponse } from "../../api/schemas";
import { fromUnknown, type LocalizedError } from "../../i18n";
import {
  mergeProgressFrame,
  type ProgressBuckets,
} from "./progressPhase";
import { subscribeTask, type WsState } from "./taskSubscription";
import type { LlmUnavailableWarning } from "./useTaskProgress";

export { isConnectionLive, isPostCloseConfirmLive } from "./taskSubscription";
export type { LlmUnavailableWarning } from "./useTaskProgress";

/** 页面状态 */
type TaskStatus = "idle" | "pending" | "processing" | "completed" | "failed";

/** hook 返回值 */
interface UseTaskRunnerReturn {
  /** 当前任务 ID */
  taskId: string | undefined;
  /** 页面状态 */
  status: TaskStatus;
  /**
   * 按 (subtask, phase) 双层分轨的最新进度帧：
   * - 外层 key "" 为任务级/单目录主进度，其它 key 为 process_tree 并行的子目录
   * - 内层 key ∈ {ocr, llm}：流式 Pipeline 并发的 OCR 与 LLM 精修两条轨
   */
  progresses: ProgressBuckets;
  /**
   * LLM 熔断器 OPEN 事件通知（stage="llm_unavailable" 帧）。
   * 同一 task 内只保留最新一条，UI 按时间戳判新旧。undefined 表示从未触发。
   */
  llmUnavailable: LlmUnavailableWarning | undefined;
  /** 完成后的 markdown 结果（第一篇，向下兼容） */
  resultMarkdown: string | undefined;
  /** 全部文档结果 */
  allResults: TaskResultResponse[];
  /** 结构化结果（第一篇，向下兼容） */
  taskResult: TaskResultResponse | undefined;
  /** 错误信息 */
  error: LocalizedError | undefined;
  /** WS 连接状态 */
  wsState: WsState;
  /** 是否在轮询 */
  pollingEnabled: boolean;
  /** 本任务是否启用 LLM 精修（关精修时进度区隐藏/改名第二轨）。默认 true */
  refineEnabled: boolean;
  /** 处理模式（doc/code/ppt），供进度区按模式调整第二轨展示 */
  mode: ProcessingMode;
  /** 启动任务 */
  startTask: (
    imageDir: string,
    outputDir?: string,
    llm?: CreateTaskBody["llm"],
    pii?: CreateTaskBody["pii"],
    ocr?: CreateTaskBody["ocr"],
    code?: CreateTaskBody["code"],
    ppt?: CreateTaskBody["ppt"],
    cropBoxes?: CreateTaskBody["crop_boxes"],
  ) => void;
  /** 重置到 idle */
  reset: () => void;
}

export function useTaskRunner(): UseTaskRunnerReturn {
  const [taskId, setTaskId] = useState<string | undefined>();
  const [status, setStatus] = useState<TaskStatus>("idle");
  const [progresses, setProgresses] = useState<ProgressBuckets>({});
  const [llmUnavailable, setLlmUnavailable] = useState<
    LlmUnavailableWarning | undefined
  >();
  const [resultMarkdown, setResultMarkdown] = useState<string | undefined>();
  const [allResults, setAllResults] = useState<TaskResultResponse[]>([]);
  const [taskResult, setTaskResult] = useState<
    TaskResultResponse | undefined
  >();
  const [error, setError] = useState<LocalizedError | undefined>();
  const [wsState, setWsState] = useState<WsState>("closed");
  const [pollingEnabled, setPollingEnabled] = useState(false);
  const [refineEnabled, setRefineEnabled] = useState(true);
  const [mode, setMode] = useState<ProcessingMode>("doc");

  const unsubscribe = useRef<(() => void) | undefined>(undefined);
  // 订阅结束后还可能正在获取分册，因此创建和结果交付也要核对本轮身份。
  const generation = useRef(0);
  const cleanup = useCallback(() => {
    generation.current += 1;
    unsubscribe.current?.();
    unsubscribe.current = undefined;
  }, []);
  useEffect(() => cleanup, [cleanup]);

  /** 拉取最终结果。成功返回 true；失败（重试耗尽）setError + 返回 false，
   *  调用方据此**不**翻 completed（#48：原空 catch 静默吞 → 完成态空白无重试）。 */
  const fetchResult = useCallback(async (tid: string, run: number): Promise<boolean> => {
    const maxAttempts = 3;
    let delay = 500;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      if (generation.current !== run) return false;
      try {
        const resp = await getTaskResults(tid);
        if (generation.current !== run) return false;
        setAllResults(resp.results);
        const first = resp.results[0];
        if (first !== undefined) {
          setResultMarkdown(first.markdown);
          setTaskResult(first);
        }
        return true;
      } catch (error_: unknown) {
        if (generation.current !== run) return false;
        console.error("拉取结果失败", error_);
        if (attempt < maxAttempts) {
          await new Promise<void>((resolve) => setTimeout(resolve, delay));
          delay *= 2; // 指数退避：0.5s → 1s
        }
      }
    }
    if (generation.current === run) {
      setError({
        key: "errors.task.resultFetchFailed",
        fallback: "结果拉取失败，请稍后重试",
      });
    }
    return false;
  }, []);

  /** 断连确认和轮询共用终态处理，首个终态清理同一轮的其他查询。 */
  const handleStatus = useCallback(
    async (resp: TaskResponse, tid: string, run: number) => {
      if (generation.current !== run) return;

      switch (resp.status) {
        case "completed": {
          cleanup();
          setPollingEnabled(false);
          // 必须先拉到结果再翻 completed，详情只在本次交付首次挂载时读取初值。
          // 拉取失败（重试耗尽）→ 翻 failed 而非 completed，避免空白完成态（#48）。
          const delivery = generation.current;
          const ok = await fetchResult(tid, delivery);
          if (generation.current === delivery) setStatus(ok ? "completed" : "failed");
          break;
        }
        case "failed": {
          setStatus("failed");
          setError(
            resp.error
              ? {
                  key: "errors.task.runFailedWithReason",
                  params: { reason: resp.error },
                  fallback: `任务失败：${resp.error}`,
                }
              : { key: "errors.task.runFailed", fallback: "任务失败" },
          );
          cleanup();
          setPollingEnabled(false);
          break;
        }
        case "processing": {
          setStatus("processing");
          break;
        }
        default: {
          break;
        }
      }
    },
    [cleanup, fetchResult],
  );

  const connect = useCallback((tid: string, run: number) => {
    unsubscribe.current = subscribeTask(tid, {
      first: "connect",
      onFrame(frame) {
        setProgresses((prev) => mergeProgressFrame(prev, frame));
        if (frame.stage === "llm_unavailable") captureLlmUnavailable(frame, setLlmUnavailable);
      },
      onStatus(info) { void handleStatus(info, tid, run); },
      onSocket: setWsState,
      onPolling: setPollingEnabled,
    });
  }, [handleStatus]);

  /** 启动任务 */
  const startTask = useCallback<UseTaskRunnerReturn["startTask"]>(
    (imageDir, outputDir, llm, pii, ocr, code, ppt, cropBoxes) => {
      // 重置状态
      cleanup();
      const run = generation.current;
      setTaskId(undefined);
      setStatus("pending");
      setProgresses({});
      setLlmUnavailable(undefined);
      setResultMarkdown(undefined);
      setAllResults([]);
      setTaskResult(undefined);
      setError(undefined);
      setWsState("closed");
      setPollingEnabled(false);
      // 记录本次任务的精修开关与模式，供进度区决定第二轨隐藏（关精修+文档）
      // 还是改名「后处理」（关精修+PPT/代码）。llm 省略时后端默认开精修。
      setRefineEnabled(llm?.enable_refine ?? true);
      setMode(
        code?.enable === true
          ? "code"
          : (ppt?.enable === true ? "ppt" : "doc"),
      );

      void (async () => {
        try {
          const resp = await createTask({
            image_dir: imageDir,
            output_dir: outputDir,
            llm,
            pii,
            ocr,
            code,
            ppt,
            crop_boxes: cropBoxes,
          });
          if (generation.current !== run) return;
          setTaskId(resp.task_id);
          setStatus("processing");
          connect(resp.task_id, run);
        } catch (error_: unknown) {
          if (generation.current !== run) return;
          setStatus("failed");
          setError(fromUnknown(error_, "errors.task.createFailed"));
        }
      })();
    },
    [cleanup, connect],
  );

  /** 重置 */
  const reset = useCallback(() => {
    cleanup();
    setTaskId(undefined);
    setStatus("idle");
    setProgresses({});
    setLlmUnavailable(undefined);
    setResultMarkdown(undefined);
    setAllResults([]);
    setTaskResult(undefined);
    setError(undefined);
    setWsState("closed");
    setPollingEnabled(false);
    setRefineEnabled(true);
    setMode("doc");
  }, [cleanup]);

  return {
    taskId,
    status,
    progresses,
    llmUnavailable,
    resultMarkdown,
    allResults,
    taskResult,
    error,
    wsState,
    pollingEnabled,
    refineEnabled,
    mode,
    startTask,
    reset,
  };
}

/** 从进度帧抽取 LLM 熔断告警；state setter 幂等写入最新一条。 */
function captureLlmUnavailable(
  frame: {
    message: string;
    message_key: string;
    message_params: Readonly<Record<string, string>>;
  },
  setter: (w: LlmUnavailableWarning) => void,
): void {
  setter({
    timestamp: Date.now(),
    message: frame.message,
    messageKey: frame.message_key,
    messageParams: { ...frame.message_params },
  });
}
