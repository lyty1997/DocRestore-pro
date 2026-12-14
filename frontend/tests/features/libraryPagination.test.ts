/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, expect, it, vi } from "vitest";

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
