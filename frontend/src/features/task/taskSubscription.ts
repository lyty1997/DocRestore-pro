/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

import { getTask, getWsProgressUrl } from "../../api/client";
import { TaskProgressSchema, type TaskProgress, type TaskResponse } from "../../api/schemas";

export type WsState = "connecting" | "open" | "closed" | "error";

interface Subscriber {
  readonly first: "query" | "connect";
  readonly onFrame: (frame: TaskProgress) => void;
  readonly onStatus: (info: TaskResponse) => void;
  readonly onSocket: (state: WsState) => void;
  readonly onPolling: (enabled: boolean) => void;
}

const POLL_INTERVAL = 1000;
const WS_CONNECT_TIMEOUT = 5000;

export function isConnectionLive(
  active: boolean, current: WebSocket | undefined, source: WebSocket,
): boolean {
  return active && current === source;
}

export function isPostCloseConfirmLive(active: boolean, current: WebSocket | undefined): boolean {
  return active && current === undefined;
}

/** 每次订阅独占自己的连接和定时器，退出后在途请求不能再通知、轮询或重连。 */
export function subscribeTask(taskId: string, events: Subscriber): () => void {
  let active = true;
  let requested = 0;
  let reported = 0;
  let socket: WebSocket | undefined;
  let polling: ReturnType<typeof setInterval> | undefined;
  let timeout: ReturnType<typeof setTimeout> | undefined;

  function stop(): void {
    active = false;
    clearInterval(polling);
    clearTimeout(timeout);
    const previous = socket;
    socket = undefined;
    previous?.close();
  }

  /** 返回是否仍需要订阅。只有 REST 确认的首个终态才能触发调用方的交付。 */
  async function checkStatus(): Promise<boolean> {
    const query = ++requested;
    let info: TaskResponse;
    try {
      info = await getTask(taskId);
    } catch {
      if (active) console.warn("暂未取得任务状态，继续订阅");
      return active;
    }
    if (!active) return false;
    if (info.status === "completed" || info.status === "failed") {
      stop();
      events.onPolling(false);
      events.onSocket("closed");
    } else if (query < reported) {
      // 轮询可能乱序，按请求先后判断新旧。阶段切换时百分比本身允许重新起算。
      return true;
    }
    reported = query;
    if (info.progress) events.onFrame(info.progress);
    events.onStatus(info);
    return active;
  }

  function poll(): void {
    if (!active || polling !== undefined) return;
    events.onPolling(true);
    polling = setInterval(() => { if (active) void checkStatus(); }, POLL_INTERVAL);
  }

  function connect(): void {
    if (!active) return;
    events.onSocket("connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(getWsProgressUrl(taskId));
    } catch {
      console.warn("无法建立任务进度连接，改用轮询");
      events.onSocket("error");
      poll();
      return;
    }
    socket = ws;
    const live = (): boolean => isConnectionLive(active, socket, ws);
    timeout = setTimeout(() => {
      if (!live() || ws.readyState === WebSocket.OPEN) return;
      events.onSocket("error");
      ws.close();
      poll();
    }, WS_CONNECT_TIMEOUT);

    ws.addEventListener("open", () => {
      if (!live()) return;
      clearTimeout(timeout);
      events.onSocket("open");
    });
    ws.addEventListener("message", (event: MessageEvent<unknown>) => {
      if (!live()) return;
      let frame: TaskProgress;
      try {
        frame = TaskProgressSchema.parse(
          typeof event.data === "string" ? JSON.parse(event.data) : event.data,
        );
      } catch {
        console.warn("进度帧校验失败，改用轮询");
        ws.close();
        poll();
        return;
      }
      events.onFrame(frame);
    });
    ws.addEventListener("error", () => {
      if (live()) events.onSocket("error");
    });
    ws.addEventListener("close", () => {
      if (!live()) return;
      clearTimeout(timeout);
      socket = undefined;
      events.onSocket("closed");
      void checkStatus().then((pending) => {
        if (pending && isPostCloseConfirmLive(active, socket)) poll();
      });
    });
  }

  if (events.first === "query") {
    void checkStatus().then((pending) => { if (pending) connect(); });
  } else {
    connect();
  }
  return stop;
}
