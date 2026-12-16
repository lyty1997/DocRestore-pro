/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * useTaskProgress — 按 taskId 订阅实时进度（WS + 轮询降级）。
 *
 * 与 `useTaskRunner` 的差别：
 * - 不负责**创建**任务（用于 resume/retry 后或打开历史 task 时的"附加订阅"）
 * - 仅订阅进度并发布到外部；拉结果、刷新列表等副作用由调用方通过 `onTerminal`
 *   回调自己处理，保持 hook 纯粹
 * - `taskId` 变化（如 resume 后自动切到新 task）时自动重新订阅
 *
 * 终态判断：WS 收到 close 或状态推送后确认任务进入 completed/failed，
 * 触发 `onTerminal` 回调一次，调用方据此更新 UI（刷新任务信息、拉结果等）。
 */

import { useEffect, useRef, useState } from "react";

import type { TaskResponse } from "../../api/schemas";
import { subscribeTask, type WsState } from "./taskSubscription";
import {
  mergeProgressFrame,
  type ProgressBuckets,
} from "./progressPhase";

type TrackedStatus = "pending" | "processing" | "completed" | "failed" | "unknown";

interface UseTaskProgressOptions {
  /** taskId 为 undefined 时不订阅（占位） */
  readonly taskId: string | undefined;
  /**
   * 是否启用订阅。传入历史 task 时如果业务层已知是 completed/failed，可直接
   * 传 false 避免无谓 WS 连接；hook 内部也会在收到终态时自动停。
   */
  readonly enabled: boolean;
  /**
   * 进入终态时（completed/failed）触发一次，调用方用于刷新任务元信息、拉结果等。
   * 同一 taskId 的同一次订阅生命周期内最多触发一次；taskId 切换后重新武装。
   */
  readonly onTerminal?: (info: TaskResponse) => void;
}

/** LLM 熔断告警（与 useTaskRunner 对齐，避免循环 import 重新声明） */
export interface LlmUnavailableWarning {
  readonly timestamp: number;
  readonly message: string;
  readonly messageKey: string;
  readonly messageParams: Readonly<Record<string, string>>;
}

interface UseTaskProgressReturn {
  readonly progresses: ProgressBuckets;
  readonly status: TrackedStatus;
  readonly wsState: WsState;
  readonly pollingEnabled: boolean;
  /** LLM provider 熔断告警：stage="llm_unavailable" 帧触发，undefined=未触发 */
  readonly llmUnavailable: LlmUnavailableWarning | undefined;
}

export function useTaskProgress(
  options: UseTaskProgressOptions,
): UseTaskProgressReturn {
  const { taskId, enabled, onTerminal } = options;

  const currentId = enabled ? taskId : undefined;
  const initialStatus = currentId === undefined ? "unknown" : "pending";
  const [observed, setObserved] = useState(currentId);
  const [progresses, setProgresses] = useState<ProgressBuckets>({});
  const [status, setStatus] = useState<TrackedStatus>(initialStatus);
  const [wsState, setWsState] = useState<WsState>("closed");
  const [pollingEnabled, setPollingEnabled] = useState(false);
  const [llmUnavailable, setLlmUnavailable] = useState<
    LlmUnavailableWarning | undefined
  >();

  const onTerminalRef = useRef(onTerminal);
  useEffect(() => {
    onTerminalRef.current = onTerminal;
  }, [onTerminal]);

  // 在渲染新任务前清空上一份快照，避免短暂显示相邻任务的进度和告警。
  if (observed !== currentId) {
    setObserved(currentId);
    setWsState("closed");
    setPollingEnabled(false);
    setProgresses({});
    setLlmUnavailable(undefined);
    setStatus(initialStatus);
  }

  useEffect(() => {
    if (currentId === undefined) return;
    return subscribeTask(currentId, {
      first: "query",
      onFrame(frame) {
        setProgresses((prev) => mergeProgressFrame(prev, frame));
        if (frame.stage === "llm_unavailable") {
          setLlmUnavailable({
            timestamp: Date.now(),
            message: frame.message,
            messageKey: frame.message_key,
            messageParams: { ...frame.message_params },
          });
        } else if (frame.stage === "completed" || frame.stage === "failed") {
          setStatus(frame.stage);
        } else {
          setStatus("processing");
        }
      },
      onStatus(info) {
        const current = info.status;
        if (current === "completed" || current === "failed") {
          setStatus(current);
          onTerminalRef.current?.(info);
        } else if (current === "pending" || current === "processing") {
          setStatus(current);
        }
      },
      onSocket: setWsState,
      onPolling: setPollingEnabled,
    });
  }, [currentId]);

  return { progresses, status, wsState, pollingEnabled, llmUnavailable };
}
