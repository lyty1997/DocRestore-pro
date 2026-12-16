/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import {
  discard, dismiss, exportStage, listStages, operation, readStage, retryCleanup, submitStage, type Preview,
} from "../../src/api/library";
import { admit, compare, entries } from "../../src/api/revisions";
import { LibraryWorkbench } from "../../src/features/library/LibraryWorkbench";
import { LanguageProvider, useTranslation } from "../../src/i18n";

vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(),
  discard: vi.fn(), dismiss: vi.fn(), exportStage: vi.fn(), listStages: vi.fn(),
  operation: vi.fn(), readStage: vi.fn(), retryCleanup: vi.fn(),
  submitStage: vi.fn(),
}));
vi.mock("../../src/api/revisions", async (original) => ({
  ...await original<typeof import("../../src/api/revisions")>(),
  admit: vi.fn(), compare: vi.fn(), entries: vi.fn(),
}));
vi.mock("../../src/features/library/Archive", () => ({
  Archive: () => createElement("output", {}, "saved"),
}));
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); });

// 接口以 null 标识末页。
// eslint-disable-next-line unicorn/no-null
const end = null;
const item: Preview = {
  stage_id: "target", operation_id: "op", name: "target", state: "pending",
  state_version: 4, snapshot: "snapshot", policy_hash: "policy", format: "txt",
  published_at: "", expires_at: "", expiring: false, remaining_seconds: 100, remind_at: "",
  units: [{ ordinal: 0, text: "draft", assets: [], missing: [] }],
  decision: { policy: { version: 1, local_only: true }, origin: "unknown",
    check: "unknown", signals: [], private_task: false },
};
const row = { ...item, can_preview: true };
const workbench = (open: boolean): React.ReactElement =>
  createElement(LibraryWorkbench, { libraryId: "test", taskId: undefined, open });

async function showItem(): Promise<void> {
  vi.useFakeTimers();
  vi.mocked(listStages).mockImplementation((group) =>
    Promise.resolve({ items: group === "pending" ? [row] : [], next_cursor: end }));
  vi.mocked(readStage).mockResolvedValue(item);
  render(workbench(true), { wrapper: LanguageProvider });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
}

async function click(name: RegExp): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
    await vi.advanceTimersByTimeAsync(0);
  });
}

it.each(["admitted", "offline", "expired"])("回执丢失后聚焦、轮询和列表刷新仍能重放原决定 %s", async (state) => {
  vi.useFakeTimers();
  vi.mocked(listStages).mockImplementation((group) =>
    Promise.resolve({ items: group === "pending" ? [row] : [], next_cursor: end }));
  vi.mocked(readStage).mockResolvedValue(state === "expired" ? { ...item, remaining_seconds: 5 } : item);
  vi.mocked(entries).mockResolvedValue({ items: [], collections: [], next_cursor: end });
  vi.mocked(compare).mockResolvedValue({ reuse: false, changed: [], same_hashes: ["same"] });
  vi.mocked(admit).mockRejectedValueOnce(new TypeError("lost"))
    .mockResolvedValueOnce({ state: "admitted", operation_id: item.operation_id,
      revision_id: "revision", source_id: "source", reused: false });
  if (state === "admitted") vi.mocked(operation).mockResolvedValue({
    state: "admitted", operation_id: item.operation_id,
  });
  else vi.mocked(operation).mockRejectedValue(new TypeError("lost"));
  const { rerender } = render(workbench(true), { wrapper: LanguageProvider });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await click(/选择录入方式|Review admission/u);
  fireEvent.click(screen.getByRole("checkbox"));
  const confirm = /确认录入|Confirm admission/u;
  await click(confirm);
  expect(screen.getByText(/未收到回执|No receipt/u)).toBeDefined();
  expect(vi.mocked(admit).mock.calls[0]?.[0]).toEqual({ stage_id: "target", operation_id: "op" });
  vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: end });
  await act(async () => {
    globalThis.dispatchEvent(new Event("focus"));
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(screen.getByRole("button", { name: confirm })).toBeDefined();
  if (state === "offline") expect(screen.getByText("draft")).toBeDefined();
  if (state === "expired") expect(screen.queryByText("draft")).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  rerender(workbench(false));
  rerender(workbench(true));
  expect(admit).toHaveBeenCalledOnce();
  await click(confirm);
  expect(vi.mocked(admit).mock.calls[1]).toEqual(vi.mocked(admit).mock.calls[0]);
  expect(vi.mocked(admit).mock.calls[1]?.[2]).toEqual(["same"]);
  expect(screen.getByText("saved")).toBeDefined();
});

it("终点不明时停止展示暂存内容，不能当成普通离线", async () => {
  await showItem();
  vi.mocked(operation).mockRejectedValue(new ApiError("unavailable", {
    kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN",
  }));
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(screen.queryByText("draft")).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain("LIBRARY_HEAD_UNCERTAIN");
});

function SwitchLanguage(): React.ReactElement {
  const { language, setLanguage } = useTranslation();
  return createElement("button", { onClick: () => {
    setLanguage(language === "en" ? "zh-CN" : "en");
  } }, "switch");
}

it.each(["normal", "language", "suspend", "shorter", "restricted"])(
  "离线或聚焦重查不能延长暂存可见时间 %s", async (change) => {
    vi.useFakeTimers();
    const duration = change === "suspend" ? 30 * 86_400 : 15;
    const sample: Preview = {
      ...item, remaining_seconds: duration, expiring: duration === 15,
      state: change === "restricted" ? "isolated" : "pending",
    };
    vi.mocked(listStages).mockImplementation((group) =>
      Promise.resolve({ items: group === sample.state ? [{ ...sample, can_preview: true }] : [], next_cursor: end }));
    vi.mocked(readStage).mockResolvedValue(sample);
    vi.mocked(operation).mockRejectedValue(new TypeError("offline"));
    render(createElement("div", {}, workbench(true), createElement(SwitchLanguage)), {
      wrapper: LanguageProvider,
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    if (change === "restricted") await click(/隔离|Isolated/u);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(screen.getByText("draft")).toBeDefined();
    vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: end });
    if (change === "language") await click(/switch/u);
    if (change === "suspend") vi.setSystemTime(Date.now() + duration * 1000);
    if (change === "shorter" || change === "restricted") {
      vi.mocked(operation).mockResolvedValue({
        ...sample, remaining_seconds: change === "restricted" ? 5 : 2,
        can_preview: change !== "restricted",
      });
    }
    await act(async () => {
      globalThis.dispatchEvent(new Event("focus"));
      await vi.advanceTimersByTimeAsync(["language", "normal"].includes(change) ? 5000 : 2500);
    });
    expect(screen.queryByText("draft")).toBeNull();
  },
);

it("丢弃回执丢失后按原键重试", async () => {
  await showItem();
  vi.mocked(discard).mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValueOnce({ operation_id: item.operation_id, state: "deleted" });
  await click(/丢弃|Discard/u);
  await click(/^确认$|^Confirm$/u);
  await click(/^确认$|^Confirm$/u);
  const calls = vi.mocked(discard).mock.calls;
  expect(calls).toHaveLength(2);
  expect(calls[0]).toEqual([item.stage_id, expect.stringMatching(/^[a-f0-9]{32}$/u)]);
  expect(calls[1]).toEqual(calls[0]);
});

it.each(["offline", "committed", "invalid"])("丢弃回执待确认时撤下正文，重进工作台仍能重放 %s", async (outcome) => {
  vi.useFakeTimers();
  vi.mocked(listStages).mockResolvedValue({ items: [row], next_cursor: end });
  vi.mocked(readStage).mockResolvedValue(item);
  const done = { operation_id: item.operation_id, state: "deleted" as const };
  const mock = vi.mocked(discard);
  if (outcome === "invalid") mock.mockResolvedValueOnce({ ...done, operation_id: "wrong" });
  else mock.mockRejectedValueOnce(new TypeError("offline"));
  mock.mockResolvedValueOnce(done);
  const { rerender } = render(workbench(true), { wrapper: LanguageProvider });
  await act(() => vi.advanceTimersByTimeAsync(0));
  await click(/丢弃|Discard/u);
  await click(/^确认$|^Confirm$/u);
  expect(screen.queryByText("draft")).toBeNull();
  if (outcome !== "offline") {
    vi.mocked(operation).mockResolvedValue(done);
    vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: end });
  }
  rerender(workbench(false));
  rerender(workbench(true));
  await act(() => vi.advanceTimersByTimeAsync(65_000));
  expect(screen.queryByText("draft")).toBeNull();
  expect(mock).toHaveBeenCalledOnce();
  await click(/^确认$|^Confirm$/u);
  expect(mock.mock.calls[1]).toEqual(mock.mock.calls[0]);
  expect(screen.getByText(/已丢弃暂存|Staged copy discarded/u)).toBeDefined();
});

it.each(["admit", "discard", "refresh"])("先前文档的迟到回执不关闭当前文档的选择 %s", async (action) => {
  vi.useFakeTimers();
  const second = { ...row, name: "第二份", operation_id: "other", stage_id: "second" };
  vi.mocked(listStages).mockResolvedValue({ items: [row, second], next_cursor: end });
  vi.mocked(readStage).mockImplementation((id) => Promise.resolve(id === second.stage_id ? second : item));
  vi.mocked(entries).mockResolvedValue({ items: [], collections: [], next_cursor: end });
  vi.mocked(compare).mockResolvedValue({ reuse: false, changed: [], same_hashes: ["same"] });
  let finish!: () => void;
  const held = new Promise<void>((resolve) => { finish = resolve; });
  vi.mocked(admit).mockImplementation(async () => {
    await held;
    return { state: "admitted", operation_id: item.operation_id,
      revision_id: "revision", source_id: "source", reused: false };
  });
  vi.mocked(discard).mockImplementation(async () => {
    await held;
    return { operation_id: item.operation_id, state: "deleted" };
  });
  render(workbench(true), { wrapper: LanguageProvider });
  await act(() => vi.advanceTimersByTimeAsync(0));
  const review = /选择录入方式|Review admission/u;
  if (action === "discard") {
    await click(/丢弃|Discard/u);
    await click(/^确认$|^Confirm$/u);
  } else {
    await click(review);
    fireEvent.click(screen.getByRole("checkbox"));
    await click(/确认录入|Confirm admission/u);
  }
  if (action === "refresh") {
    vi.mocked(listStages).mockResolvedValue({ items: [second], next_cursor: end });
    vi.mocked(operation).mockResolvedValue({ state: "admitted", operation_id: item.operation_id });
    await act(() => vi.advanceTimersByTimeAsync(30_000));
  } else await click(/第二份/u);
  await click(review);
  if (action !== "refresh") fireEvent.click(screen.getByRole("checkbox"));
  expect(screen.getByRole("heading", { name: "第二份" })).toBeDefined();
  await act(async () => { finish(); await held; });
  expect(screen.getByRole("heading", { name: "第二份" })).toBeDefined();
  expect(screen.getByRole("checkbox", { checked: action !== "refresh" })).toBeDefined();
  expect(admit).toHaveBeenCalledTimes(action === "discard" ? 0 : 1);
  expect(discard).toHaveBeenCalledTimes(action === "discard" ? 1 : 0);
});

it.each(["preparing", "cleanup"])("已离开 %s 时旧行的迟到回执不改写当前分组", async (group) => {
  vi.useFakeTimers();
  const record = { operation_id: "earlier",
    state: group === "preparing" ? "failed" as const : "discarding" as const };
  vi.mocked(listStages).mockImplementation((name) => Promise.resolve({
    items: name === group ? [record] : (name === "pending" ? [row] : []), next_cursor: end,
  }));
  vi.mocked(readStage).mockResolvedValue(item);
  let finish!: () => void;
  const held = new Promise<void>((resolve) => { finish = resolve; });
  vi.mocked(dismiss).mockReturnValue(held);
  vi.mocked(retryCleanup).mockImplementation(async () => {
    await held;
    return { operation_id: "earlier", state: "deleted" };
  });
  render(workbench(true), { wrapper: LanguageProvider });
  await act(() => vi.advanceTimersByTimeAsync(0));
  await click(group === "preparing" ? /准备中|Preparing/u : /待清理|Cleanup/u);
  await click(group === "preparing" ? /移除记录|Dismiss/u : /重试清理|Retry cleanup/u);
  await click(/待决定|Pending/u);
  expect(screen.getByText("draft")).toBeDefined();
  await act(async () => { finish(); await held; });
  expect(screen.getByText("draft")).toBeDefined();
});

it("追加资料翻页换版后找不到原来源，不能自动创建新来源", async () => {
  await showItem();
  const source = { source_id: "source", current_revision_id: "revision", created_at: "",
    name: "合成", jobs: [], collections: [] };
  vi.mocked(entries).mockResolvedValueOnce({ items: [source], collections: [], next_cursor: "stale" })
    .mockRejectedValueOnce(new ApiError("stale", { kind: "http", httpStatus: 409, code: "INVALID_CURSOR" }))
    .mockResolvedValueOnce({ items: [], collections: [], next_cursor: end });
  vi.mocked(compare).mockResolvedValue({ reuse: false, changed: [], same_hashes: [] });
  await click(/选择录入方式|Review admission/u);
  await act(async () => {
    fireEvent.change(screen.getByRole("combobox"), { target: { value: source.source_id } });
    await vi.advanceTimersByTimeAsync(0);
  });
  await click(/加载更多|Load more/u);
  await click(/^重试$|^Retry$/u);
  expect(screen.queryByRole("button", { name: /确认录入|Confirm admission/u })).toBeNull();
  expect(vi.mocked(compare).mock.calls.at(-1)?.[1].intent).toBe("append");
});

it("仅导出后定位在下一页的原暂存项", async () => {
  vi.useFakeTimers();
  vi.mocked(listStages).mockImplementation((group, cursor) => {
    if (group === "exported" && !cursor) {
      return Promise.resolve({ items: [{ ...row, stage_id: "newer", name: "newer" }], next_cursor: "next" });
    }
    return Promise.resolve({ items: ["pending", "exported"].includes(group) ? [row] : [], next_cursor: end });
  });
  vi.mocked(readStage).mockResolvedValue(item);
  vi.mocked(exportStage).mockResolvedValue();
  render(workbench(true), { wrapper: LanguageProvider });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await click(/^仅导出$|^Export only$/u);
  expect(readStage).toHaveBeenLastCalledWith(item.stage_id);
  expect(screen.getByText(item.stage_id, { selector: ".lib-item span" })
    .closest("button")?.getAttribute("aria-pressed")).toBe("true");
  expect(listStages).toHaveBeenCalledWith("exported", "next");
});

it.each(["registration", "focus", "list"])("另一窗口已导出目标时仍定位原暂存项 %s", async (entry) => {
  await showItem();
  const exported = { ...row, state: "exported" as const, state_version: 5 };
  const other = { ...row, stage_id: "other", operation_id: "other-op", name: "other" };
  vi.mocked(listStages).mockImplementation((group, cursor) => {
    if (group === "pending") return Promise.resolve({ items: [other], next_cursor: end });
    if (group !== "exported") return Promise.resolve({ items: [], next_cursor: end });
    if (cursor) return Promise.resolve({ items: [exported], next_cursor: end });
    return Promise.resolve({ items: [{ ...exported, name: "new", stage_id: "new" }], next_cursor: "next" });
  });
  vi.mocked(readStage).mockImplementation((stage) => Promise.resolve(stage === item.stage_id ? exported : other));
  vi.mocked(operation).mockResolvedValue(exported);
  if (entry === "registration") {
    vi.mocked(submitStage).mockRejectedValueOnce(new TypeError("lost")).mockResolvedValueOnce(item.operation_id);
    await click(/添加资料|Add material/u);
    fireEvent.change(screen.getByRole("textbox", { name: /粘贴 Markdown|Paste Markdown/u }),
      { target: { value: "note" } });
    await click(/生成暂存预览|Prepare preview/u);
    await click(/生成暂存预览|Prepare preview/u);
    expect(vi.mocked(submitStage).mock.calls[1]).toEqual(vi.mocked(submitStage).mock.calls[0]);
  } else if (entry === "list") {
    // 清单先返回，详情的 30 秒轮询尚未完成。
    let resume!: () => void;
    const delayed = new Promise<typeof exported>((resolve) => { resume = () => { resolve(exported); }; });
    vi.mocked(operation).mockReturnValue(delayed);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await act(async () => { resume(); await vi.advanceTimersByTimeAsync(0); });
  } else {
    await act(async () => {
      globalThis.dispatchEvent(new Event("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });
  }
  expect(operation).toHaveBeenCalledWith(item.operation_id);
  expect(readStage).toHaveBeenLastCalledWith(item.stage_id);
  expect(listStages).toHaveBeenCalledWith("exported", "next");
  expect(screen.getByText(item.stage_id, { selector: ".lib-item span" })
    .closest("button")?.getAttribute("aria-pressed")).toBe("true");
});

it.each([30_000, 60_000])("慢下载跨过聚焦和清单轮询后仍打开该项 %i", async (delay) => {
  vi.useFakeTimers();
  let exported = false;
  let finish!: () => void;
  vi.mocked(exportStage).mockImplementation(() => new Promise<void>((resolve) => {
    exported = true;
    finish = resolve;
  }));
  vi.mocked(listStages).mockImplementation((group) => Promise.resolve({
    items: group === (exported ? "exported" : "pending") ? [row] : [], next_cursor: end,
  }));
  vi.mocked(readStage).mockImplementation(() => Promise.resolve(exported ?
    { ...item, state: "exported", state_version: 5 } : item));
  vi.mocked(operation).mockResolvedValue({ ...row, state: "exported", state_version: 5 });
  render(workbench(true), { wrapper: LanguageProvider });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await click(/^仅导出$|^Export only$/u);
  await act(async () => {
    globalThis.dispatchEvent(new Event("focus"));
    await vi.advanceTimersByTimeAsync(delay);
  });
  await act(async () => {
    finish();
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(screen.getByText("draft")).toBeDefined();
  expect(screen.getByRole("button", { name: /仅导出 1|Exported 1/u })
    .getAttribute("aria-pressed")).toBe("true");
});
