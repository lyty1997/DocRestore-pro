/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import {
  discard, downloadAsset, exportStage, listStages, operation, readStage, type Preview,
} from "../../src/api/library";
import { admit, compare, entries } from "../../src/api/revisions";
import { LibraryWorkbench } from "../../src/features/library/LibraryWorkbench";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(),
  listStages: vi.fn(), operation: vi.fn(), readStage: vi.fn(),
  discard: vi.fn(), downloadAsset: vi.fn(), exportStage: vi.fn(),
}));
vi.mock("../../src/api/revisions", async (original) => ({
  ...await original<typeof import("../../src/api/revisions")>(),
  admit: vi.fn(), compare: vi.fn(), entries: vi.fn(),
}));
vi.mock("../../src/features/library/Archive", () => ({
  Archive: () => createElement("output", {}, "saved"),
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.resetAllMocks();
});

async function advance(ms: number): Promise<void> {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

const preview: Preview = {
  stage_id: "current", operation_id: "first", state: "pending", state_version: 1,
  snapshot: "snapshot", policy_hash: "policy", format: "txt",
  published_at: "", expires_at: "", expiring: false, remind_at: "", remaining_seconds: 120,
  units: [{ ordinal: 0, text: "draft", assets: [], missing: [] }],
  decision: { policy: { version: 1, local_only: true }, origin: "unknown",
    check: "unknown", signals: [], private_task: false },
};
// 接口以 null 标识末页。
// eslint-disable-next-line unicorn/no-null
const end = null;

async function click(name: RegExp): Promise<void> {
  fireEvent.click(screen.getByRole("button", { name }));
  await advance(0);
}

it.each(["next", "asset", "export", "review", "submit", "replay", "discard", "offline", "choice"])(
  "各入口先收到明确停读结果时撤下内容，普通失败允许继续核对 %s", async (mode) => {
    vi.useFakeTimers();
    const current: Preview = {
      ...preview, name: "row-name", expiring: true, units: [{
        ordinal: 0, text: "draft", missing: [], assets: [{
          ref: { id: "file", role: "original", size: 5, sha256: "hash" }, media_type: "text/plain",
          name: "original", retainable: true, requires_original: end, comparison_kind: end,
        }],
      }],
    };
    const unavailable = new ApiError("uncertain", {
      kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN",
    });
    const closed = new ApiError("closed", { kind: "http", httpStatus: 409, code: "STAGE_CLOSED" });
    vi.mocked(listStages).mockImplementation((group, cursor) => {
      if (cursor) return Promise.reject(unavailable);
      return Promise.resolve(group === "pending"
        ? { items: [{ ...current, can_preview: true }], next_cursor: "cursor" }
        : { items: [], next_cursor: end });
    });
    vi.mocked(readStage).mockResolvedValueOnce(current).mockRejectedValue(closed);
    vi.mocked(discard).mockRejectedValue(closed);
    vi.mocked(downloadAsset).mockRejectedValue(mode === "offline" ? new TypeError("offline") : closed);
    vi.mocked(exportStage).mockRejectedValue(closed);
    vi.mocked(entries).mockResolvedValue({ items: [], collections: [], next_cursor: end });
    vi.mocked(compare).mockResolvedValue({ reuse: false, same_hashes: [], changed: [] });
    if (mode === "review") vi.mocked(compare).mockRejectedValue(closed);
    if (mode === "choice") vi.mocked(compare).mockRejectedValue(
      new ApiError("choice", { kind: "http", httpStatus: 409, code: "COLLECTION_CHANGED" }),
    );
    vi.mocked(admit).mockRejectedValueOnce(mode === "replay" ? unavailable : closed)
      .mockResolvedValue({ state: "admitted", source_id: "s", revision_id: "r",
        operation_id: current.operation_id, reused: false });
    render(createElement(LibraryWorkbench, { libraryId: "test", taskId: undefined }),
      { wrapper: LanguageProvider });
    await advance(0);
    expect(screen.getByText("draft")).toBeDefined();
    if (mode === "next") await click(/加载更多|Load more/u);
    if (mode === "asset" || mode === "offline") await click(/下载|Download/u);
    if (mode === "export") await click(/^仅导出$|^Export only$/u);
    if (mode === "discard") { await click(/丢弃|Discard/u); await click(/^确认$|^Confirm$/u); }
    if (["review", "choice", "submit", "replay"].includes(mode)) await click(/选择录入方式|Review admission/u);
    const confirm = /确认录入|Confirm admission/u;
    if (mode === "submit" || mode === "replay") await click(confirm);
    if (mode === "offline" || mode === "choice") {
      expect(screen.getByText("draft")).toBeDefined();
      expect(screen.getByRole("alert")).toBeDefined();
      return;
    }
    expect(screen.queryByText("draft")).toBeNull();
    expect(screen.queryAllByText("row-name")).toHaveLength(0);
    if (mode === "replay") {
      await click(confirm);
      expect(vi.mocked(admit).mock.calls[1]).toEqual(vi.mocked(admit).mock.calls[0]);
      expect(screen.getByText("saved")).toBeDefined();
    }
  },
);

it.each(["sibling", "delay", "more", "visible", "soon", "valid"])(
  "清单独立核对各页的期限，保留另一份有效预览 %s", async (mode) => {
    vi.useFakeTimers();
    const draft = { ...preview, remaining_seconds: mode === "soon" ? 86_403 : 120 };
    const other = {
      ...draft, can_preview: true, stage_id: "other", operation_id: "second", name: "old name",
      remaining_seconds: mode === "valid" ? 4 : (mode === "soon" ? 86_403 : 3),
    };
    let release!: () => void;
    vi.mocked(listStages).mockImplementation(async (group, cursor) => {
      if (group !== "pending") return { items: [], next_cursor: end };
      if (cursor) return { items: [other], next_cursor: end };
      if (mode === "delay") await new Promise<void>((resolve) => { release = resolve; });
      return { items: [{ ...draft, can_preview: true }, ...(mode === "more" ? [] : [other])],
        next_cursor: mode === "more" ? "more" : end };
    });
    vi.mocked(readStage).mockResolvedValue(draft);
    vi.mocked(operation).mockRejectedValue(new TypeError("offline"));
    const { container } = render(createElement(LibraryWorkbench, { libraryId: "test", taskId: undefined }),
      { wrapper: LanguageProvider });
    await advance(0);
    if (mode === "more") {
      await advance(1000);
      fireEvent.click(screen.getByRole("button", { name: /加载更多|Load more/u }));
      await advance(0);
    }
    if (mode === "delay") {
      await advance(3000);
      await act(async () => { release(); await vi.advanceTimersByTimeAsync(0); });
    } else {
      expect(screen.getByText("old name")).toBeDefined();
      vi.setSystemTime(Date.now() + (mode === "visible" ? 4000 : -60_000));
      act(() => { document.dispatchEvent(new Event("visibilitychange")); });
      if (mode !== "visible") {
        await advance(2999);
        expect(screen.getByText("old name")).toBeDefined();
        await advance(1);
      }
    }
    if (mode === "soon") expect(container.querySelectorAll(".lib-soon")).toHaveLength(3);
    else if (mode === "valid") expect(screen.getByText("old name")).toBeDefined();
    else expect(screen.queryByText("old name")).toBeNull();
    expect(screen.getByText("draft")).toBeDefined();
    expect(readStage).toHaveBeenCalledOnce();
  },
);

it.each(["offline", "poll", "delayed", "fraction"])(
  "时钟回拨、延迟响应和不足一秒的剩余时间不能延长预览 %s", async (mode) => {
    vi.useFakeTimers();
    const data = { ...preview, expiring: true, remaining_seconds: mode === "fraction" ? 0.125 : 10 };
    vi.mocked(listStages).mockImplementation((group) => Promise.resolve({
      items: group === "pending" ? [{ ...data, can_preview: true }] : [], next_cursor: end,
    }));
    let publish!: (value: Preview) => void;
    vi.mocked(readStage).mockReturnValue(new Promise((resolve) => { publish = resolve; }));
    vi.mocked(operation).mockRejectedValue(new TypeError("offline"));
    render(createElement(LibraryWorkbench, { libraryId: "test", taskId: undefined }),
      { wrapper: LanguageProvider });
    await advance(0);
    if (mode === "delayed") {
      vi.setSystemTime(Date.now() - 60_000);
      await advance(10_001);
    }
    await act(async () => { publish(data); await vi.advanceTimersByTimeAsync(0); });
    if (mode !== "delayed") {
      expect(screen.getByText("draft")).toBeDefined();
      if (mode === "poll") vi.mocked(operation).mockResolvedValue({ ...data, remaining_seconds: 2 });
      vi.setSystemTime(Date.now() - 60_000);
      await act(async () => {
        globalThis.dispatchEvent(new Event("focus"));
        await vi.advanceTimersByTimeAsync(0);
      });
      if (mode === "poll") vi.setSystemTime(Date.now() - 60_000);
      const ms = mode === "poll" ? 2000 : data.remaining_seconds * 1000;
      await advance(ms - 1);
      expect(screen.getByText("draft")).toBeDefined();
      await advance(1);
    }
    expect(screen.queryByText("draft")).toBeNull();
  },
);
