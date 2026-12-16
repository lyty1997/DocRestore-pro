/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { createTask, getTask, getTaskResults } from "../../../src/api/client";
import type { TaskResponse, TaskResultsResponse } from "../../../src/api/schemas";
import { useTaskRunner } from "../../../src/features/task/useTaskRunner";
import { useTaskProgress } from "../../../src/features/task/useTaskProgress";

vi.mock("../../../src/api/client", async (original) => ({
  ...await original<typeof import("../../../src/api/client")>(),
  createTask: vi.fn(), getTask: vi.fn(), getTaskResults: vi.fn(),
  getWsProgressUrl: vi.fn(() => "ws://localhost/progress"),
}));

const current = (task_id: string, status = "completed"): TaskResponse => ({
  task_id, status, enable_refine: false, mode: "doc",
});
const results = (task_id: string): TaskResultsResponse => ({
  task_id, results: [{ task_id, markdown: task_id, output_path: "document.md", warnings: [], error: "" }],
});

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

let emit: (type: string) => void;
let message: (data: unknown) => void;
class ProgressSocket extends EventTarget {
  static OPEN = 1;
  readonly readyState = 1;
  constructor() {
    super();
    emit = (type) => { this.dispatchEvent(new Event(type)); };
    message = (data) => {
      this.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(data) }));
    };
  }
  close(): void { /* 由测试指定断连事件的到达时间。 */ }
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", ProgressSocket);
  vi.mocked(createTask).mockImplementation((body) => Promise.resolve(current(body.image_dir, "pending")));
  vi.mocked(getTask).mockImplementation((id) => Promise.resolve(current(id)));
  vi.mocked(getTaskResults).mockImplementation((id) => Promise.resolve(results(id)));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

async function dispatch(action: () => void): Promise<void> {
  await act(() => Promise.resolve().then(action));
}

async function running(): Promise<{ current: ReturnType<typeof useTaskRunner> }> {
  const { result } = renderHook(useTaskRunner);
  await dispatch(() => { result.current.startTask("first"); });
  expect(result.current.taskId).toBe("first");
  return result;
}

async function disconnect(): Promise<void> {
  await dispatch(() => { emit("close"); });
}

const progress = (percent: number, stage = "ocr"): NonNullable<TaskResponse["progress"]> => ({
  stage, percent, current: percent, total: 100, subtask: "vol", message: "report",
  message_key: "", message_params: {},
});

it.each(["new", "history"])("慢轮询不能覆盖已经显示的新进度 %s", async (entry) => {
  vi.useFakeTimers();
  const gate = deferred<TaskResponse>();
  const frame = (value: number): TaskResponse => ({
    ...current("first", "processing"), progress: progress(value),
  });
  vi.mocked(getTask).mockResolvedValue(frame(10));
  const runner = entry === "new" ? await running() : renderHook(() => useTaskProgress({
    taskId: "first", enabled: true,
  })).result;
  await act(() => Promise.resolve());
  await disconnect();
  vi.mocked(getTask).mockReturnValueOnce(gate.promise).mockResolvedValueOnce(frame(75));
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(runner.current.progresses["vol"]?.ocr?.percent).toBe(75);
  await dispatch(() => { gate.resolve(frame(20)); });
  expect(runner.current.progresses["vol"]?.ocr?.percent).toBe(75);
  vi.mocked(getTask).mockResolvedValueOnce(current("first"));
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(runner.current.status).toBe("completed");
  expect(runner.current.pollingEnabled).toBe(false);
  expect(vi.getTimerCount()).toBe(0);
});

it("有效进度与告警分轨，异常帧后轮询直到确认交付", async () => {
  vi.useFakeTimers();
  const runner = await running();
  await dispatch(() => {
    emit("open");
    message(progress(50, "preprocess"));
    message(progress(60, "llm_unavailable"));
  });
  expect(runner.current.wsState).toBe("open");
  expect(runner.current.progresses["vol"]?.ocr?.percent).toBe(50);
  expect(runner.current.llmUnavailable?.message).toBe("report");
  const warn = vi.spyOn(console, "warn").mockImplementation(vi.fn());
  await dispatch(() => { message({ stage: "completed" }); });
  expect(warn).toHaveBeenCalledOnce();
  expect(runner.current.pollingEnabled).toBe(true);
  expect(getTaskResults).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(runner.current.status).toBe("completed");
  expect(runner.current.resultMarkdown).toBe("first");
  await disconnect();
  expect(getTaskResults).toHaveBeenCalledOnce();
  expect(vi.getTimerCount()).toBe(0);
});

it.each([false, true])("分册拉取断连重试，末次成功 %s", async (success) => {
  vi.useFakeTimers();
  const runner = await running();
  vi.spyOn(console, "error").mockImplementation(vi.fn());
  vi.mocked(getTaskResults).mockRejectedValueOnce(new Error("offline"))
    .mockRejectedValueOnce(new Error("offline"));
  if (!success) vi.mocked(getTaskResults).mockRejectedValueOnce(new Error("offline"));
  await disconnect();
  await act(async () => { await vi.advanceTimersByTimeAsync(1499); });
  expect(getTaskResults).toHaveBeenCalledTimes(2);
  expect(runner.current.status).toBe("processing");
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(runner.current.status).toBe(success ? "completed" : "failed");
  expect(runner.current.resultMarkdown).toBe(success ? "first" : undefined);
  expect(getTaskResults).toHaveBeenCalledTimes(3);
  expect(vi.getTimerCount()).toBe(0);
});

it.each([0, 0.2])("任务创建链路接受并传递 PPT 顶边扩展比例 %s", async (ratio) => {
  const { result } = renderHook(useTaskRunner);
  await dispatch(() => {
    result.current.startTask("synthetic", undefined, undefined, undefined, undefined, undefined,
      { enable: true, rectify: true, rectify_top_extend_ratio: ratio });
  });
  expect(createTask).toHaveBeenCalledWith(expect.objectContaining({
    ppt: { enable: true, rectify: true, rectify_top_extend_ratio: ratio },
  }));
  expect(result.current.mode).toBe("ppt");
});

it("新登记失败时不把已完成的上一任务交给资料库", async () => {
  const runner = await running();
  await disconnect();
  expect(runner.current.resultMarkdown).toBe("first");
  vi.mocked(createTask).mockRejectedValueOnce(new Error("offline"));
  await dispatch(() => { runner.current.startTask("second"); });
  expect(runner.current.status).toBe("failed");
  expect(runner.current.taskId).toBeUndefined();
  expect(runner.current.allResults).toEqual([]);
});

it.each(["create", "status", "results", "poll"])("重置后丢弃迟到的 %s 回执", async (stage) => {
  vi.useFakeTimers();
  const gate = deferred<string>();
  const runner = await running();
  if (stage === "create") {
    vi.mocked(createTask).mockImplementationOnce(async () => current(await gate.promise, "pending"));
    await dispatch(() => { runner.current.startTask("second"); });
  } else if (stage === "results") {
    vi.mocked(getTaskResults).mockImplementationOnce(async () => results(await gate.promise));
    await disconnect();
    expect(getTaskResults).toHaveBeenCalledOnce();
  } else {
    if (stage === "poll") vi.mocked(getTask).mockResolvedValueOnce(current("first", "processing"));
    vi.mocked(getTask).mockImplementationOnce(async () => current(await gate.promise));
    await disconnect();
    if (stage === "poll") {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(getTask).toHaveBeenCalledTimes(2);
    }
  }
  act(() => { runner.current.reset(); });
  await dispatch(() => { gate.resolve(stage === "create" ? "second" : "first"); });
  expect(runner.current.status).toBe("idle");
  expect(runner.current.taskId).toBeUndefined();
  expect(runner.current.allResults).toEqual([]);
  expect(runner.current.pollingEnabled).toBe(false);
});

it("回到新任务后迟到的旧分册不能替换显示和保存的正文", async () => {
  const runner = await running();
  const gate = deferred<TaskResultsResponse>();
  vi.mocked(getTaskResults).mockReturnValueOnce(gate.promise);
  await disconnect();
  expect(getTaskResults).toHaveBeenCalledWith("first");
  act(() => { runner.current.reset(); });
  await dispatch(() => { runner.current.startTask("second"); });
  await disconnect();
  expect(runner.current.resultMarkdown).toBe("second");
  await dispatch(() => { gate.resolve(results("first")); });
  expect(runner.current.taskId).toBe("second");
  expect(runner.current.resultMarkdown).toBe("second");
  expect(runner.current.allResults).toEqual(results("second").results);
});

it("较早的轮询晚于完成结果返回，任务仍保持可交付", async () => {
  vi.useFakeTimers();
  const runner = await running();
  const gate = deferred<TaskResponse>();
  vi.mocked(getTask).mockResolvedValueOnce(current("first", "processing"))
    .mockReturnValueOnce(gate.promise);
  await disconnect();
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(runner.current.status).toBe("completed");
  await dispatch(() => { gate.resolve(current("first", "processing")); });
  expect(runner.current.status).toBe("completed");
  expect(runner.current.pollingEnabled).toBe(false);
  expect(getTaskResults).toHaveBeenCalledOnce();
});

it.each(["switch", "disable", "close"])("历史订阅过期后不再回报终态 %s", async (operation) => {
  const gate = deferred<TaskResponse>();
  const terminal = vi.fn();
  if (operation === "close") vi.mocked(getTask).mockResolvedValueOnce(current("first", "processing"));
  vi.mocked(getTask).mockReturnValueOnce(gate.promise).mockResolvedValueOnce(current("second", "processing"));
  const view = renderHook(({ id, enabled }) => useTaskProgress({
    taskId: id, enabled, onTerminal: terminal,
  }), { initialProps: { id: "first", enabled: true } });
  if (operation === "close") {
    await act(() => Promise.resolve());
    await disconnect();
  }
  view.rerender({ id: "second", enabled: operation !== "disable" });
  await dispatch(() => { gate.resolve(current("first", "failed")); });
  expect(terminal).not.toHaveBeenCalled();
  if (operation !== "disable") {
    expect(view.result.current.status).toBe("processing");
    await disconnect();
    expect(terminal).toHaveBeenCalledOnce();
    expect(terminal).toHaveBeenCalledWith(current("second"));
  }
});

it("关闭上一任务的连接不能清掉新的进度订阅", async () => {
  const terminal = vi.fn();
  vi.mocked(getTask).mockResolvedValueOnce(current("first", "processing"))
    .mockResolvedValueOnce(current("second", "processing"));
  const view = renderHook((id: string) => useTaskProgress({
    taskId: id, enabled: true, onTerminal: terminal,
  }), { initialProps: "first" });
  await act(() => Promise.resolve());
  const old = emit;
  view.rerender("second");
  await act(() => Promise.resolve());
  expect(emit).not.toBe(old);
  await dispatch(() => { old("close"); });
  expect(terminal).not.toHaveBeenCalled();
  expect(view.result.current.status).toBe("processing");
  expect(getTask).toHaveBeenCalledTimes(2);
  await disconnect();
  expect(terminal).toHaveBeenCalledWith(current("second"));
});

it("历史任务停订后不能因迟到的首查重连", async () => {
  vi.useFakeTimers();
  const gate = deferred<TaskResponse>();
  vi.mocked(getTask).mockReturnValueOnce(gate.promise);
  const view = renderHook((enabled: boolean) => useTaskProgress({
    taskId: "first", enabled,
  }), { initialProps: true });
  view.rerender(false);
  await dispatch(() => { gate.resolve(current("first", "processing")); });
  expect(view.result.current.wsState).toBe("closed");
  expect(vi.getTimerCount()).toBe(0);
});
