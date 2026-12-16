/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import { listStages, readStage, type Preview } from "../../src/api/library";
import {
  compare, createBackup, deleteSource, downloadMaterial, entries, pendingRemovals, readPage, sourceInfo,
  reindex, retryRemoval, type ReadingPage, type SourceDetails,
} from "../../src/api/revisions";
import { LibraryWorkbench } from "../../src/features/library/LibraryWorkbench";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(), listStages: vi.fn(), readStage: vi.fn(),
}));
vi.mock("../../src/api/revisions", async (original) => ({
  ...await original<typeof import("../../src/api/revisions")>(),
  compare: vi.fn(), createBackup: vi.fn(), deleteSource: vi.fn(), downloadMaterial: vi.fn(),
  entries: vi.fn(), readPage: vi.fn(),
  sourceInfo: vi.fn(), pendingRemovals: vi.fn(), reindex: vi.fn(), retryRemoval: vi.fn(),
}));

afterEach(() => { cleanup(); vi.resetAllMocks(); });

// 协议使用 null 标明没有父版本、下一页或附加注记。
// eslint-disable-next-line unicorn/no-null
const none = null;
const target = { source_id: "source", revision_id: "fixed" };
const metadata: ReadingPage["metadata"] = {
  format: "txt", name: "合成资料", quality: { warnings: [] }, decision: {
    origin: "unknown", policy: { local_only: true, version: 1 },
    check: "unknown", private_task: false, signals: [],
  },
};
const details: SourceDetails = {
  ...target, current_revision_id: target.revision_id, name: metadata.name,
  metadata, collections: [], created_at: "", jobs: [],
  revisions: [{ revision_id: target.revision_id, created_at: "", parent: none }],
};
function page(text: string, next: string | typeof none): ReadingPage {
  return {
    ...target, current: true, metadata, next_cursor: next,
    units: [{ unit_id: "unit", name: "卷一", ordinal: 0, evidence: {}, assets: [], missing: [] }],
    blocks: [{
      unit_id: "unit", block_id: text, text, anchors: [], kind: "paragraph",
      position: 0, span: { start: 0, end: 10, first_line: 1, last_line: 1 },
      table: none, reason: none, parent_id: none,
    }],
  };
}

const workbench = (open = true): React.JSX.Element =>
  <LibraryWorkbench libraryId="lib" taskId={undefined} open={open} />;
const archive = /已录入|Saved sources/u;
const more = /加载更多|Load more/u;
const retry = /重试|Retry/u;
const badCursor = new ApiError("cursor", { kind: "http", httpStatus: 409, code: "INVALID_CURSOR" });

async function openArchive(listCursor = false): Promise<ReturnType<typeof render>> {
  vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: none });
  vi.mocked(pendingRemovals).mockResolvedValue([]);
  vi.mocked(entries).mockResolvedValue({
    items: [details], collections: [], next_cursor: listCursor ? "old" : none,
  });
  vi.mocked(sourceInfo).mockResolvedValue(details);
  vi.mocked(readPage).mockResolvedValue(page("first page", listCursor ? none : "cursor"));
  const view = render(workbench(), { wrapper: LanguageProvider });
  fireEvent.click(screen.getByRole("button", { name: archive }));
  await screen.findByText("first page");
  return view;
}

it.each(["removed", "uncertain", "offline"])(
  "先前发起的翻页在原件停读后返回，不得重现旧内容 %s", async (mode) => {
    const first = page("first page", "cursor");
    first.units[0]?.assets.push({
      ref: { id: "file", role: "original", size: 10, sha256: "hash" },
      name: "original", retainable: true, media_type: "text/plain",
      requires_original: none, comparison_kind: none,
    });
    let finish!: (value: ReadingPage) => void;
    const later = new Promise<ReadingPage>((resolve) => { finish = resolve; });
    vi.mocked(readPage).mockResolvedValueOnce(first)
      .mockReturnValueOnce(later);
    vi.mocked(downloadMaterial).mockRejectedValue(mode === "offline" ? new TypeError("offline") :
      new ApiError("rejected", { kind: "http", httpStatus: mode === "removed" ? 404 : 503,
        code: mode === "removed" ? "LIBRARY_NOT_FOUND" : "LIBRARY_HEAD_UNCERTAIN" }));
    await openArchive();
    fireEvent.click(screen.getByRole("button", { name: more }));
    fireEvent.click(screen.getByRole("button", { name: /下载|Download/u }));
    await screen.findByRole("alert");
    await act(async () => { finish(page("next page", none)); await later; });
    for (const part of ["first page", "next page"]) {
      if (mode === "offline") expect(screen.getByText(part)).toBeDefined();
      else expect(screen.queryByText(part)).toBeNull();
    }
  },
);

const missing = new ApiError("missing", { kind: "http", httpStatus: 404, code: "LIBRARY_NOT_FOUND" });
const uncertain = new ApiError("uncertain", { kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN" });

it.each(["more", "rebuild", "backup", "cleanup", "other"])(
  "正式资料停读时撤下清单，单个清理操作消失不影响其他来源 %s", async (mode) => {
    vi.mocked(pendingRemovals).mockResolvedValueOnce([{
      operation_id: "cleanup", source_id: "other", state: "cleaning", retryable: true, visibility_version: 2,
      stopped_at: "", pending_objects: 1, shared_objects: 0, reason: none,
    }]);
    vi.mocked(sourceInfo).mockResolvedValueOnce({
      ...details, jobs: [{ kind: "fulltext", state: "failed", attempt: 1, reason: none }],
    });
    await openArchive();
    fireEvent.click(screen.getByRole("button", { name: /合成资料/u }));
    switch (mode) {
      case "more": {
        vi.mocked(readPage).mockRejectedValueOnce(missing);
        fireEvent.click(screen.getByRole("button", { name: more }));
        break;
      }
      case "rebuild": {
        vi.mocked(reindex).mockRejectedValueOnce(missing);
        fireEvent.click(screen.getByRole("button", { name: /重试全文索引|Retry full-text index/u }));
        break;
      }
      case "backup": {
        vi.mocked(createBackup).mockRejectedValueOnce(uncertain);
        fireEvent.click(screen.getByRole("button", { name: /备份正式库|Back up library/u }));
        fireEvent.click(screen.getByRole("button", { name: /确认备份|Confirm backup/u }));
        break;
      }
      default: {
        vi.mocked(retryRemoval).mockRejectedValueOnce(mode === "other" ? missing : uncertain);
        fireEvent.click(screen.getByRole("button", { name: /重试清理|Retry cleanup/u }));
      }
    }
    await screen.findByRole("alert");
    const remaining = mode === "other";
    expect(Boolean(screen.queryByRole("button", { name: /合成资料/u }))).toBe(remaining);
    expect(Boolean(screen.queryByText("first page"))).toBe(remaining);
    if (mode !== "more" && mode !== "rebuild") return;
    const other = { ...details, source_id: "next", name: "可选资料", current_revision_id: "another" };
    vi.mocked(entries).mockResolvedValue({ items: [other], collections: [], next_cursor: none });
    fireEvent.click(screen.getByRole("button", { name: /刷新清单|Refresh list/u }));
    const row = await screen.findByRole("button", { name: /可选资料/u });
    expect(row.getAttribute("aria-pressed")).toBe("false");
    expect(sourceInfo).toHaveBeenCalledTimes(1);
  },
);

it.each(["source", "blocks", "queue"])("首屏其他请求先断网时仍处理明确停读 %s", async (mode) => {
  vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: none });
  vi.mocked(entries).mockResolvedValue({ items: [details], collections: [], next_cursor: none });
  let reject!: () => void;
  const late = new Promise<never>((_, fail) => { reject = () => { fail(uncertain); }; });
  vi.mocked(pendingRemovals).mockReturnValue(mode === "queue" ? late : Promise.resolve([]));
  if (mode === "source") vi.mocked(sourceInfo).mockReturnValue(late);
  else vi.mocked(sourceInfo).mockRejectedValue(new TypeError("offline"));
  if (mode === "blocks") vi.mocked(readPage).mockReturnValue(late);
  else vi.mocked(readPage).mockRejectedValue(new TypeError("offline"));
  render(workbench(), { wrapper: LanguageProvider });
  fireEvent.click(screen.getByRole("button", { name: archive }));
  const offline = await screen.findByRole("alert");
  expect(offline.textContent).toContain("NETWORK_ERROR");
  await act(async () => { reject(); await expect(late).rejects.toBe(uncertain); });
  expect(screen.queryByRole("button", { name: /合成资料/u })).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain(uncertain.code);
});

it("翻页断网保留固定版本已读段落，恢复后可以接着读", async () => {
  await openArchive();
  vi.mocked(readPage).mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValueOnce(page("next page", none));
  fireEvent.click(screen.getByRole("button", { name: more }));
  await screen.findByRole("alert");
  expect(screen.getByText("first page")).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: more }));
  await screen.findByText("next page");
  expect(screen.getAllByText("first page")).toHaveLength(1);
  expect(screen.queryByRole("alert")).toBeNull();
});

it("阅读游标失效会撤下旧内容，按原固定版本重新核对", async () => {
  await openArchive();
  vi.mocked(readPage).mockRejectedValueOnce(badCursor).mockResolvedValueOnce(page("retried", none));
  fireEvent.click(screen.getByRole("button", { name: more }));
  await screen.findByRole("alert");
  expect(screen.queryByText("first page")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await screen.findByText("retried");
  expect(sourceInfo).toHaveBeenCalledTimes(2);
  expect(readPage).toHaveBeenLastCalledWith(target);
});

it("来源清单的失效游标不能反复重送，已停读的来源不得继续显示", async () => {
  await openArchive(true);
  vi.mocked(entries).mockRejectedValueOnce(badCursor)
    .mockResolvedValueOnce({ items: [], collections: [], next_cursor: none });
  fireEvent.click(screen.getByRole("button", { name: more }));
  await screen.findByRole("alert");
  expect(screen.queryByText("first page")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await waitFor(() => { expect(entries).toHaveBeenCalledTimes(3); });
  expect(entries).toHaveBeenLastCalledWith("lib");
  expect(screen.queryByText(metadata.name)).toBeNull();
});

it("删除来源响应丢失后撤下可读内容，切换工作台后仍按原决定键重试", async () => {
  const { rerender } = await openArchive();
  vi.mocked(deleteSource).mockRejectedValueOnce(new TypeError("lost")).mockResolvedValueOnce({
    operation_id: "deletion", source_id: target.source_id, state: "deleted", retryable: false,
    visibility_version: 2, stopped_at: "", pending_objects: 0, shared_objects: 0, reason: none,
  });
  vi.mocked(entries).mockResolvedValue({ items: [], collections: [], next_cursor: none });
  fireEvent.click(screen.getByRole("button", { name: /删除来源|Delete source/u }));
  fireEvent.click(screen.getByRole("button", { name: /^确认$|^Confirm$/u }));
  await screen.findByRole("alert");
  expect(screen.queryByText("first page")).toBeNull();
  rerender(workbench(false));
  rerender(workbench());
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await waitFor(() => { expect(deleteSource).toHaveBeenCalledTimes(2); });
  expect(vi.mocked(deleteSource).mock.calls[1]).toEqual(vi.mocked(deleteSource).mock.calls[0]);
  expect(screen.queryByText("first page")).toBeNull();
});

it("删源重试若发现全库无法核实，撤下当前阅读，原键取回回执后重新加载", async () => {
  await openArchive();
  vi.mocked(deleteSource).mockRejectedValueOnce(new TypeError("offline")).mockRejectedValueOnce(uncertain)
    .mockResolvedValueOnce({
      operation_id: "deletion", source_id: target.source_id, state: "deleted", retryable: false,
      visibility_version: 2, stopped_at: "", pending_objects: 0, shared_objects: 0, reason: none,
    });
  fireEvent.click(screen.getByRole("button", { name: /删除来源|Delete source/u }));
  fireEvent.click(screen.getByRole("button", { name: /^确认$|^Confirm$/u }));
  await screen.findByRole("alert");
  const other = { ...details, source_id: "other", current_revision_id: "new", name: "保留资料" };
  vi.mocked(entries).mockResolvedValue({ items: [other], collections: [], next_cursor: none });
  vi.mocked(sourceInfo).mockResolvedValue(other);
  vi.mocked(readPage).mockResolvedValue({
    ...page("other page", none), source_id: "other", revision_id: "new",
  });
  fireEvent.click(screen.getByRole("button", { name: /^暂存$|^Staging$/u }));
  fireEvent.click(screen.getByRole("button", { name: archive }));
  await screen.findByText("other page");
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await screen.findByText(/LIBRARY_HEAD_UNCERTAIN/u);
  expect(screen.queryByText("other page")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await screen.findByText("other page");
  const calls = vi.mocked(deleteSource).mock.calls;
  expect(calls).toEqual([calls[0], calls[0], calls[0]]);
});

it.each(["delete", "backup", "cleanup", "changed", "cancel", "leave", "first"])(
  "旧回执不能关闭另一份资料的确认框，也不能把删除确认带到新版本 %s", async (mode) => {
    const old = {
      operation_id: "previous", source_id: target.source_id, state: "cleaning" as const, retryable: true,
      visibility_version: 2, stopped_at: "", pending_objects: 1, shared_objects: 0, reason: none,
    };
    const other = { ...details, name: "保留资料", source_id: "other", current_revision_id: "next" };
    const remaining = { items: [other], collections: [], next_cursor: none };
    const cleanupOnly = mode === "cleanup" || mode === "first";
    vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: none });
    vi.mocked(pendingRemovals).mockResolvedValueOnce(cleanupOnly ? [old] : []).mockResolvedValue([]);
    vi.mocked(entries).mockResolvedValueOnce(cleanupOnly ? remaining : {
      ...remaining, items: [details, other],
    }).mockResolvedValue(remaining);
    vi.mocked(sourceInfo).mockImplementation((id) => Promise.resolve(id === "other" ? other : details));
    vi.mocked(readPage).mockImplementation((selected) => Promise.resolve({
      ...page(selected.source_id === "other" ? "other body" : "old body", none), ...selected,
    }));
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    const receipt = held.then(() => ({ ...old, state: "deleted" as const, pending_objects: 0, retryable: false }));
    vi.mocked(deleteSource).mockReturnValue(receipt);
    vi.mocked(retryRemoval).mockReturnValue(receipt);
    const remove = /删除来源|Delete source/u;
    const confirm = /^确认$|^Confirm$/u;
    render(workbench(), { wrapper: LanguageProvider });
    fireEvent.click(screen.getByRole("button", { name: archive }));
    if (cleanupOnly) fireEvent.click(await screen.findByRole("button", { name: /重试清理|Retry cleanup/u }));
    else {
      fireEvent.click(await screen.findByRole("button", { name: remove }));
      fireEvent.click(screen.getByRole("button", { name: confirm }));
    }
    // 默认首项被撤下时仍显示剩余记录。显式改选后再打开新确认框。
    await screen.findByText("other body");
    if (mode !== "first") fireEvent.click(screen.getByRole("button", { name: /保留资料/u }));
    const backup = mode === "backup";
    fireEvent.click(screen.getByRole("button", { name: backup ? /备份正式库|Back up library/u : remove }));
    const prompt = backup ? /确认备份|Confirm backup/u : confirm;
    expect(screen.getByRole("button", { name: prompt })).toBeDefined();
    switch (mode) {
      case "first": {
        const fresh = { ...details, name: "更新的来源", current_revision_id: "fresh", source_id: "newer" };
        vi.mocked(entries).mockResolvedValue({ ...remaining, items: [fresh, other] });
        break;
      }
      case "changed": {
        vi.mocked(sourceInfo).mockResolvedValue({ ...other, current_revision_id: "later" });
        vi.mocked(readPage).mockResolvedValue({ ...page("other body", none), current: false });
        break;
      }
      case "cancel": {
        fireEvent.click(screen.getByRole("button", { name: /取消|Cancel/u }));
        break;
      }
      case "leave": {
        fireEvent.click(screen.getByRole("button", { name: /^暂存$|^Staging$/u }));
        break;
      }
    }
    await act(async () => { release(); await receipt; });
    if (mode === "leave") fireEvent.click(screen.getByRole("button", { name: archive }));
    await screen.findByText("other body");
    expect(screen.queryByText("old body")).toBeNull();
    expect(Boolean(screen.queryByRole("button", { name: prompt }))).toBe(
      ["delete", "backup", "cleanup", "first"].includes(mode),
    );
    expect(deleteSource).toHaveBeenCalledTimes(cleanupOnly ? 0 : 1);
    expect(createBackup).not.toHaveBeenCalled();
  },
);

it.each(["receipt", "working", "navigation"])("删源回执晚到不能丢失独立备份的结果 %s", async (order) => {
  const { rerender } = await openArchive();
  let resume!: () => void;
  const held = new Promise<void>((resolve) => { resume = resolve; });
  let saved!: () => void;
  const backup = new Promise<void>((resolve) => { saved = resolve; });
  vi.mocked(deleteSource).mockImplementation(async () => {
    await held;
    return { operation_id: "deletion", source_id: target.source_id, state: "deleted", retryable: false,
      visibility_version: 2, stopped_at: "", pending_objects: 0, shared_objects: 0, reason: none };
  });
  vi.mocked(createBackup).mockImplementation(async () => {
    await backup;
    return { backup_id: "archived", checkpoint: 5, sources: 0, revisions: 0, objects: 0 };
  });
  vi.mocked(entries).mockResolvedValue({ items: [], collections: [], next_cursor: none });
  fireEvent.click(screen.getByRole("button", { name: /删除来源|Delete source/u }));
  fireEvent.click(screen.getByRole("button", { name: /^确认$|^Confirm$/u }));
  fireEvent.click(screen.getByRole("button", { name: /备份正式库|Back up library/u }));
  fireEvent.click(screen.getByRole("button", { name: /确认备份|Confirm backup/u }));
  if (order === "receipt") {
    await act(async () => { saved(); await backup; });
    expect(screen.getByText("backups/archived/")).toBeDefined();
  }
  await act(async () => { resume(); await held; });
  if (order === "navigation") {
    rerender(workbench(false));
    rerender(workbench());
    await screen.findByRole("button", { name: /正在备份|Backing up/u });
  }
  if (order !== "receipt") await act(async () => { saved(); await backup; });
  expect(screen.getByText("backups/archived/")).toBeDefined();
  expect(screen.queryByText("first page")).toBeNull();
  expect(createBackup).toHaveBeenCalledTimes(1);
});

it.each(["deleted", "offline"])("已确认删源的项不出现在其他暂存的追加清单 %s", async (outcome) => {
  await openArchive();
  const item: Preview = {
    ...metadata, name: "待办", stage_id: "stage", operation_id: "operation", state: "pending",
    state_version: 1, snapshot: "snapshot", policy_hash: "policy", published_at: "", expires_at: "",
    expiring: false, remaining_seconds: 100, remind_at: "",
    units: [{ ordinal: 0, text: "draft", assets: [], missing: [] }],
  };
  vi.mocked(readStage).mockResolvedValue(item);
  vi.mocked(listStages).mockImplementation((group) => Promise.resolve({
    items: group === "pending" ? [{ ...item, can_preview: true }] : [], next_cursor: none,
  }));
  vi.mocked(compare).mockResolvedValue({ reuse: false, changed: [], same_hashes: [] });
  const other = { ...details, source_id: "other", name: "保留资料", current_revision_id: "new" };
  vi.mocked(entries).mockResolvedValue({ items: [details, other], collections: [], next_cursor: none });
  let resume!: () => void;
  const held = new Promise<void>((resolve) => { resume = resolve; });
  vi.mocked(deleteSource).mockImplementation(async () => {
    await held;
    if (outcome === "offline") throw new TypeError("offline");
    return { operation_id: "deletion", source_id: target.source_id, state: "deleted", retryable: false,
      visibility_version: 2, stopped_at: "", pending_objects: 0, shared_objects: 0, reason: none };
  });
  fireEvent.click(screen.getByRole("button", { name: /删除来源|Delete source/u }));
  fireEvent.click(screen.getByRole("button", { name: /^确认$|^Confirm$/u }));
  fireEvent.click(screen.getByRole("button", { name: /^暂存$|^Staging$/u }));
  fireEvent.click(await screen.findByRole("button", { name: /选择录入方式|Review admission/u }));
  await screen.findByRole("option", { name: /保留资料/u });
  const removed = (): number => screen.queryAllByRole("option", { name: /合成资料/u }).length;
  const before = removed();
  await act(async () => { resume(); await held; });
  expect([before, removed()]).toEqual([0, 0]);
  expect(screen.getByRole("option", { name: /保留资料/u })).toBeDefined();
});
