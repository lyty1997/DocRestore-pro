/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import { listStages, type LibraryItem, type StagePage } from "../../src/api/library";
import { LibraryWorkbench } from "../../src/features/library/LibraryWorkbench";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(),
  listStages: vi.fn(),
}));
vi.mock("../../src/features/library/StageDetail", () => ({
  StageDetail: ({ id }: { id: string }) => createElement("output", {}, id),
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.resetAllMocks();
});

function item(id: string): LibraryItem {
  return {
    operation_id: id, stage_id: id, state: "pending", can_preview: true,
    name: "item-" + id, expires_at: "2030-01-01T00:00:00Z",
  };
}

// API 以 null 表示没有下一页。
// eslint-disable-next-line unicorn/no-null
const end = null;

async function openInbox(): Promise<void> {
  await act(() => {
    render(createElement(LibraryWorkbench, { libraryId: "test", taskId: undefined }),
      { wrapper: LanguageProvider });
    return vi.advanceTimersByTimeAsync(0);
  });
}

async function loadMore(): Promise<void> {
  await act(() => {
    fireEvent.click(screen.getByRole("button", { name: /加载更多|Load more/u }));
    return vi.advanceTimersByTimeAsync(0);
  });
}

it("刷新按新游标取回已展开的各页，移出列表后详情跟随可见选择", async () => {
  vi.useFakeTimers();
  let cursor: StagePage["next_cursor"] = "old";
  const first = item("first");
  const second = item("second");
  vi.mocked(listStages).mockImplementation((group, after) => {
    if (group !== "pending") return Promise.resolve({ items: [], next_cursor: end });
    if (after === undefined) return Promise.resolve({ items: [first], next_cursor: cursor });
    if (after !== cursor) throw new Error("旧游标不可复用");
    return Promise.resolve({ items: [second], next_cursor: end });
  });
  await openInbox();
  await loadMore();
  fireEvent.click(screen.getByText(String(second.name)));
  expect(screen.getByRole("status").textContent).toBe(second.stage_id);
  cursor = "new";
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(screen.getByText(String(second.name)).closest("button")?.getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByRole("status").textContent).toBe(second.stage_id);
  cursor = end;
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(screen.queryByText(String(second.name))).toBeNull();
  expect(screen.getByRole("status").textContent).toBe(first.stage_id);
});

it("先发出的自动刷新晚于翻页返回时，不覆盖新加载的第二页", async () => {
  vi.useFakeTimers();
  const first = { items: [item("first")], next_cursor: "cursor" };
  const second = { items: [item("second")], next_cursor: end };
  let initial = true;
  let finishRefresh: (page: StagePage) => void;
  vi.mocked(listStages).mockImplementation((group, after) => {
    if (group !== "pending") return Promise.resolve({ items: [], next_cursor: end });
    if (after) return Promise.resolve(second);
    if (initial) return Promise.resolve(first);
    return new Promise<StagePage>((resolve) => { finishRefresh = resolve; });
  });
  await openInbox();
  initial = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  await loadMore();
  fireEvent.click(screen.getByText("item-second"));
  await act(() => {
    finishRefresh(first);
    return vi.advanceTimersByTimeAsync(0);
  });
  expect(screen.getByText("item-second").closest("button")?.getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByRole("status").textContent).toBe("second");
});

it.each(["before", "during", "error", "return", "normal"])(
  "翻页失败或重新选回原项后不采纳旧刷新 %s", async (mode) => {
    vi.useFakeTimers();
    const denied = new ApiError("inactive", { kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN" });
    const page = { items: [item("first"), item("other")], next_cursor: "cursor" };
    let initial = true;
    let release: (() => void) | undefined;
    let rejectPage!: () => void;
    vi.mocked(listStages).mockImplementation((group, cursor) => {
      if (group !== "pending") return Promise.resolve({ items: [], next_cursor: end });
      if (cursor) return new Promise((_, reject) => { rejectPage = () => { reject(denied); }; });
      if (initial) return Promise.resolve(page);
      return new Promise((resolve, reject) => {
        release = () => {
          if (mode === "error") reject(new TypeError("offline"));
          else resolve({ items: [item("first")], next_cursor: end });
        };
      });
    });
    await openInbox();
    initial = false;
    if (mode === "during") await loadMore();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    if (mode === "return") {
      fireEvent.click(screen.getByText("item-other"));
      fireEvent.click(screen.getByText("item-first"));
    } else if (mode !== "normal") {
      if (mode !== "during") await loadMore();
      await act(async () => { rejectPage(); await vi.advanceTimersByTimeAsync(0); });
      expect(screen.queryByText("item-first")).toBeNull();
    }
    await act(async () => { release?.(); await vi.advanceTimersByTimeAsync(0); });
    if (mode === "normal" || mode === "return") {
      expect(screen.getByRole("status").textContent).toBe("first");
      expect(Boolean(screen.queryByText("item-other"))).toBe(mode === "return");
    } else {
      expect(screen.queryByText("item-first")).toBeNull();
      expect(screen.getByRole("alert").textContent).toContain(denied.code);
    }
  },
);

it.each(["pending", "cleanup"])("并发重取分组，断网不能遮住另一组的停读结果 %s", async (group) => {
  vi.useFakeTimers();
  const denied = new ApiError("inactive", { kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN" });
  vi.mocked(listStages).mockImplementation((name) => Promise.resolve({
    items: name === "pending" ? [item("first")] : [], next_cursor: end,
  }));
  await openInbox();
  let reject!: () => void;
  vi.mocked(listStages).mockImplementation((name) => name === group
    ? new Promise((_, fail) => { reject = () => { fail(denied); }; })
    : Promise.reject(new TypeError("offline")));
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(screen.getByText("item-first")).toBeDefined();
  await act(() => { reject(); return vi.advanceTimersByTimeAsync(0); });
  expect(screen.queryByText("item-first")).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain(denied.code);
});

it("新记录把当前选中项推到下一页，刷新仍维持正在核对的文档", async () => {
  vi.useFakeTimers();
  let inserted = false;
  vi.mocked(listStages).mockImplementation((group, after) => {
    if (group !== "pending") return Promise.resolve({ items: [], next_cursor: end });
    if (inserted && !after) {
      return Promise.resolve({ items: [item("newer")], next_cursor: "new-cursor" });
    }
    return Promise.resolve({ items: [item("target")], next_cursor: end });
  });
  await openInbox();
  expect(screen.getByRole("status").textContent).toBe("target");
  inserted = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(screen.getByRole("status").textContent).toBe("target");
  expect(screen.getByText("item-target").closest("button")?.getAttribute("aria-pressed")).toBe("true");
});

it("跨组查找期间改选另一份文档，迟到的导出页不抢回选择", async () => {
  vi.useFakeTimers();
  const target = item("target");
  const other = item("other");
  let moved = false;
  let finish!: (page: StagePage) => void;
  vi.mocked(listStages).mockImplementation((group, after) => {
    if (group === "pending") return Promise.resolve({ items: moved ? [other] : [target, other], next_cursor: end });
    if (!moved || group !== "exported") return Promise.resolve({ items: [], next_cursor: end });
    if (after) return new Promise((resolve) => { finish = resolve; });
    return Promise.resolve({ items: [item("newer")], next_cursor: "next" });
  });
  await openInbox();
  moved = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(listStages).toHaveBeenCalledWith("exported", "next");
  fireEvent.click(screen.getByText("item-other"));
  await act(() => {
    finish({ items: [{ ...target, state: "exported" }], next_cursor: end });
    return vi.advanceTimersByTimeAsync(0);
  });
  expect(screen.getByRole("status").textContent).toBe("other");
  expect(screen.getByText("item-other").closest("button")?.getAttribute("aria-pressed")).toBe("true");
});
