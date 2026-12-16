/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { createElement, useState, type ChangeEvent } from "react";
import { afterEach, expect, it, vi } from "vitest";

import App from "../../src/App";
import { libraryId } from "../../src/api/library";
import { useLibrary } from "../../src/features/library/useLibrary";
import { FilesIndexSchema } from "../../src/api/schemas";
import {
  ApiError, deleteTask, getFilesIndex, getTask, getTaskResults, resumeTask, retryTask,
  updateCodeFileContent, updateResultMarkdown,
} from "../../src/api/client";
import { DocCodePreview } from "../../src/components/DocCodePreview";
import { LanguageProvider, useTranslation } from "../../src/i18n";
import { STORAGE_KEY } from "../../src/i18n/config";

const { result } = vi.hoisted(() => ({
  result: { task_id: "sample", output_path: "document.md", markdown: "source", error: "", warnings: [] },
}));

vi.mock("../../src/api/client", async (original) => ({
  ...await original<typeof import("../../src/api/client")>(),
  getTask: vi.fn((task_id: string) => Promise.resolve({
    task_id, status: "completed", mode: "doc", enable_refine: true,
  })),
  getTaskResults: vi.fn((task_id: string) => Promise.resolve({ task_id, results: [{ ...result, task_id }] })),
  retryTask: vi.fn(), resumeTask: vi.fn(), deleteTask: vi.fn(),
  listSourceImages: vi.fn().mockResolvedValue({ images: [] }),
  getFilesIndex: vi.fn(), getCodeFileContent: vi.fn().mockResolvedValue(result.markdown),
  getTaskLayout: vi.fn(() => Promise.resolve()),
  getTaskCodeLayout: vi.fn(() => Promise.resolve()),
  updateResultMarkdown: vi.fn(), updateCodeFileContent: vi.fn(),
}));
vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(),
  libraryId: vi.fn().mockResolvedValue("id"),
  // API 在末页返回空游标。
  // eslint-disable-next-line unicorn/no-null
  listStages: vi.fn().mockResolvedValue({ items: [], next_cursor: null }),
}));
vi.mock("../../src/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({ loading: false, authRequired: true, hasToken: true }),
}));
vi.mock("../../src/features/task/useTaskRunner", () => ({
  useTaskRunner: () => {
    const [present, setPresent] = useState(true);
    return present
      ? { taskId: "recent", status: "completed", allResults: [{ ...result, task_id: "recent" }],
        reset: () => { setPresent(false); } }
      : { taskId: undefined, status: "idle", allResults: [] };
  },
}));
vi.mock("../../src/components/TaskForm", () => ({ TaskForm: () => false }));
vi.mock("../../src/components/DownloadControls", () => ({ DownloadControls: () => false }));
function SwitchLanguage(): React.JSX.Element {
  const { setLanguage } = useTranslation();
  return createElement("button", { onClick: () => { setLanguage("en"); } }, "English");
}
vi.mock("../../src/components/Sidebar", () => ({
  Sidebar: ({ onLibrary, onSelectTask, onNewTask, onTaskDeleted }: {
    onLibrary?: () => void; onSelectTask: (id: string) => void; onNewTask: () => void;
    onTaskDeleted: (id: string) => void;
  }) => createElement("nav", {},
    createElement(SwitchLanguage),
    createElement("button", { onClick: onLibrary, disabled: !onLibrary }, "Library"),
    createElement("button", { onClick: () => { onSelectTask(result.task_id); } }, "History"),
    createElement("button", { onClick: () => { onSelectTask("recent"); } }, "SameTask"),
    createElement("button", { onClick: () => { onTaskDeleted("recent"); } }, "Erase"),
    createElement("button", { onClick: onNewTask }, "Recent")),
}));
// 只替换富文本输入框。草稿仍由实际的 DocCodePreview 和 CodeViewer 管理。
vi.mock("../../src/components/MarkdownWysiwygEditor", () => ({
  MarkdownWysiwygEditor: ({ value, onChange }: { value: string; onChange: (s: string) => void }) =>
    createElement("textarea", { value, onChange: (event: ChangeEvent<HTMLTextAreaElement>) => {
      onChange(event.target.value);
    } }),
}));

afterEach(() => {
  cleanup();
  history.replaceState({}, "", "/");
  localStorage.removeItem(STORAGE_KEY);
  document.documentElement.lang = "zh-CN";
  vi.mocked(getTask).mockReset();
  vi.mocked(getTaskResults).mockReset();
  vi.mocked(updateResultMarkdown).mockReset();
  vi.clearAllMocks();
});

it("重新探测资料库时不挂载上次的库", async () => {
  history.replaceState({}, "", "/#library");
  const { result: access, rerender } = renderHook((loading: boolean) => useLibrary({
    loading, authRequired: true, hasToken: true, tokenFile: undefined, tokenSource: undefined,
    needsToken: false, refresh: vi.fn(),
  }), { initialProps: false });
  await waitFor(() => { expect(access.current.open).toBe(true); });
  rerender(true);
  expect(access.current.open).toBe(false);
  let resolve!: (id: string) => void;
  vi.mocked(libraryId).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  rerender(false);
  expect(access.current.id).toBeUndefined();
  expect(access.current.open).toBe(false);
  resolve("new");
  await waitFor(() => { expect(access.current.id).toBe("new"); });
  expect(access.current.open).toBe(true);
});

it.each(["History", "Recent", "SameTask"])("切换资料库保留 %s 的文档和代码草稿", async (view) => {
  vi.mocked(getFilesIndex).mockResolvedValue(FilesIndexSchema.parse([{
    path: "src/file.py", filename: "file.py", source_pages: [],
  }]));
  render(createElement(App), { wrapper: LanguageProvider });
  const go = (name: string): void => { fireEvent.click(screen.getByRole("button", { name })); };
  const roundTrip = async (draft: string): Promise<void> => {
    fireEvent.change(await screen.findByRole("textbox"), { target: { value: draft } });
    go("Library");
    await screen.findByRole("heading", { name: /资料库|Library/u });
    expect(screen.queryByRole("textbox")).toBeNull();
    go(view);
    expect(await screen.findByRole("textbox")).toHaveProperty("value", draft);
  };
  go(view === "SameTask" ? "Recent" : view);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  await roundTrip("document draft");
  go("代码模式");
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "编辑" })).toHaveProperty("disabled", false);
  });
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  await roundTrip("code draft");
  go("文档模式");
  expect(screen.getByRole("textbox")).toHaveProperty("value", "document draft");
  expect(updateResultMarkdown).not.toHaveBeenCalled();
  expect(updateCodeFileContent).not.toHaveBeenCalled();
});

function press(name: string): void {
  fireEvent.click(screen.getByRole("button", { name }));
}

async function openPartial(): Promise<void> {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  vi.mocked(getTask).mockResolvedValueOnce({
    task_id: result.task_id, status: "failed", enable_refine: false, mode: "doc",
  });
  render(createElement(App), { wrapper: LanguageProvider });
  press("History");
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "partial draft" } });
}

it("在资料库切换语言后仍保留历史任务成功分册的草稿", async () => {
  await openPartial();
  press("Library");
  await screen.findByRole("heading", { name: /资料库/u });
  press("English");
  await screen.findByRole("heading", { name: /Library/iu });
  press("History");
  expect(screen.queryByRole("textbox")).toHaveProperty("value", "partial draft");
  expect(getTask).toHaveBeenCalledOnce();
  expect(getTaskResults).toHaveBeenCalledOnce();
});

it.each([
  ["重试", retryTask, "重试失败"],
  ["继续", resumeTask, "继续任务失败"],
] as const)("%s失败仍保留当前草稿", async (label, run, error) => {
  await openPartial();
  vi.mocked(run).mockRejectedValueOnce(new Error("offline"));
  press(label);
  await screen.findByText(error);
  expect(screen.queryByRole("textbox")).toHaveProperty("value", "partial draft");
});

it.each([
  ["重试", retryTask],
  ["继续", resumeTask],
] as const)("%s请求完成时不抢走已经打开的资料库", async (label, run) => {
  await openPartial();
  let resolve!: (value: { task_id: string }) => void;
  vi.mocked(run).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  press(label);
  press("Library");
  await screen.findByRole("heading", { name: /资料库/u });
  await act(() => Promise.resolve({ task_id: "new" }).then(resolve));
  expect(location.hash).toBe("#library");
  expect(screen.getByRole("heading", { name: /资料库/u })).toBeDefined();
  press("History");
  expect(screen.queryByRole("textbox")).toHaveProperty("value", "partial draft");
});

it.each(["stay", "switch", "delete"])("历史任务回执按最新选择跳转 %s", async (action) => {
  await openPartial();
  let resolve!: (value: { task_id: string }) => void;
  const run = action === "delete" ? deleteTask : retryTask;
  vi.mocked(run).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  if (action === "delete") {
    press("删除");
    press("确认");
    // 收到回执之前可以关掉确认弹窗，再改选另一篇。
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
  } else {
    press("重试");
  }
  if (action !== "stay") {
    press("SameTask");
    await screen.findByText("ID: recent");
  }
  await act(() => Promise.resolve({ task_id: action === "delete" ? result.task_id : "new" }).then(resolve));
  expect(screen.getByText(action === "stay" ? "ID: new" : "ID: recent")).toBeDefined();
});

it.each(["completed", "failed"])("详情首次查到终态 %s 时按该状态读取已交付分册", async (status) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  let ready = false;
  vi.mocked(getTask).mockImplementationOnce(async () => {
    await Promise.resolve();
    ready = true;
    return { task_id: result.task_id, status, mode: "doc", enable_refine: false };
  });
  vi.mocked(getTaskResults).mockImplementationOnce(() => ready
    ? Promise.resolve({ task_id: result.task_id, results: [result] })
    : Promise.reject(new ApiError("not ready", { kind: "http", httpStatus: 404 })));
  render(createElement(App), { wrapper: LanguageProvider });
  press("History");
  await screen.findByText(status === "failed" ? "已失败" : "已完成");
  expect(await screen.findByText("source")).toBeDefined();
  expect(getTaskResults).toHaveBeenCalledOnce();
});

it.each(["completed", "failed"])("订阅核实 %s 后直接保留终态信息和已交付的正文", async (status) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  const base = { task_id: result.task_id, mode: "doc" as const, enable_refine: false };
  vi.mocked(getTask)
    .mockResolvedValueOnce({ ...base, status: "processing" })
    .mockResolvedValueOnce({
      ...base, status, error: status === "failed" ? "volume failed" : undefined,
    })
    .mockRejectedValueOnce(new Error("offline"));
  render(createElement(App), { wrapper: LanguageProvider });
  press("History");
  await screen.findByText("source");
  expect(screen.getByText(status === "completed" ? "已完成" : "已失败")).toBeDefined();
  if (status === "failed") expect(screen.getByText(/volume failed/u)).toBeDefined();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(getTask).toHaveBeenCalledTimes(2);
  expect(getTaskResults).toHaveBeenCalledOnce();
});

it.each(["corrected", "mismatch", "plain"])("保存后按回执核对实际预览 %s", async (kind) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  const notice = "脱敏检查未完成。仍可能包含敏感内容。";
  const effective = kind === "corrected" ? notice + "\n\nsaved" : "saved";
  const reply = kind === "plain" ? { task_id: "recent" } :
    { task_id: kind === "mismatch" ? "another" : "recent", markdown: effective };
  vi.mocked(updateResultMarkdown).mockResolvedValueOnce(reply);
  render(createElement(App), { wrapper: LanguageProvider });
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "saved" } });
  press("保存");
  if (kind === "mismatch") {
    await screen.findByText("保存失败");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "saved");
    return;
  }
  await screen.findByText("saved");
  if (kind === "corrected") expect(screen.queryByText(notice)).not.toBeNull();
  press("编辑");
  expect(screen.getByRole("textbox")).toHaveProperty("value", effective);
});

it.each(["Recent", "SameTask"])("从 %s 保存的正文切换任务后仍是最新成稿", async (view) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  vi.mocked(updateResultMarkdown).mockResolvedValueOnce({ task_id: "recent" });
  render(createElement(App), { wrapper: LanguageProvider });
  press(view);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "saved" } });
  press("保存");
  await screen.findByText("saved");
  expect(updateResultMarkdown).toHaveBeenCalledWith("recent", 0, "saved");
  press("History");
  await screen.findByText("ID: sample");
  await screen.findByText("source");
  vi.mocked(getTask).mockResolvedValueOnce({
    task_id: "recent", status: "completed", mode: "doc", enable_refine: false,
  });
  vi.mocked(getTaskResults).mockResolvedValueOnce({
    task_id: "recent", results: [{ ...result, task_id: "recent", markdown: "saved" }],
  });
  press("Recent");
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  expect(screen.getByRole("textbox")).toHaveProperty("value", "saved");
});

it("离开刚完成的任务后，重返时交付无效不能重用旧成稿", async () => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  render(createElement(App), { wrapper: LanguageProvider });
  await screen.findByText("source");
  press("History");
  await screen.findByText("ID: sample");
  await screen.findByText("source");
  vi.mocked(getTaskResults).mockResolvedValueOnce({
    task_id: "recent", results: [{ ...result, task_id: "recent", markdown: "", error: "superseded" }],
  });
  press("Recent");
  expect(screen.queryByText("source")).toBeNull();
  expect(await screen.findByText("superseded")).toBeDefined();
  expect(screen.queryByRole("button", { name: "编辑" })).toBeNull();
});

it.each(["Recent", "SameTask"])("同一任务在两个入口间切换保留 %s 的文档草稿", async (view) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  render(createElement(App), { wrapper: LanguageProvider });
  press(view);
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "draft" } });
  press(view === "Recent" ? "SameTask" : "Recent");
  expect(screen.queryByRole("textbox")).toHaveProperty("value", "draft");
  expect(updateResultMarkdown).not.toHaveBeenCalled();
});

it.each(["sidebar", "detail"])("删除后返回新建任务不能再显示已删除的正文 %s", async (where) => {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  vi.mocked(deleteTask).mockResolvedValueOnce({ task_id: "recent" });
  render(createElement(App), { wrapper: LanguageProvider });
  await screen.findByText("source");
  if (where === "sidebar") {
    press("Library");
    await screen.findByRole("heading", { name: /资料库/u });
    press("Erase");
    press("Recent");
  } else {
    press("SameTask");
    await screen.findByText("ID: recent");
    press("删除");
    press("确认");
    await waitFor(() => { expect(screen.queryByText("ID: recent")).toBeNull(); });
  }
  expect(screen.queryByText("source")).toBeNull();
});

function openVolumes(): (name: string | RegExp) => void {
  vi.mocked(getFilesIndex).mockResolvedValue([]);
  render(createElement(DocCodePreview, {
    taskId: result.task_id, onResultsChange: vi.fn(),
    results: ["one", "two"].map((doc_dir) => ({ ...result, doc_dir })),
  }), { wrapper: LanguageProvider });
  const go = (name: string | RegExp): void => {
    fireEvent.click(screen.getByRole("button", { name }));
  };
  go("编辑");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "first draft" } });
  return go;
}

it.each(["编辑", "预览", "分册"])("重复点选和切换%s不丢失同一任务的文档草稿", (action) => {
  const go = openVolumes();
  if (action === "分册") {
    go(/one/u);
    go(/two/u);
    go("编辑");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "source");
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "second draft" } });
    go(/one/u);
  } else {
    go(action);
    if (action === "预览") expect(screen.getByText("first draft")).toBeTruthy();
  }
  go("编辑");
  expect(screen.getByRole("textbox")).toHaveProperty("value", "first draft");
  go("取消");
  go("编辑");
  expect(screen.getByRole("textbox")).toHaveProperty("value", "source");
  if (action === "分册") {
    go(/two/u);
    go("编辑");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "second draft");
  }
  expect(updateResultMarkdown).not.toHaveBeenCalled();
});

it("文档保存期间锁定编辑器和分册，失败后仍可重试原稿", async () => {
  const go = openVolumes();
  let fail!: (error: Error) => void;
  vi.mocked(updateResultMarkdown).mockImplementationOnce(() =>
    new Promise((_, reject) => { fail = reject; }));
  go("保存");
  try {
    expect(screen.getByRole("textbox").closest("[inert]")).not.toBeNull();
    expect(screen.getByRole("button", { name: /two/u })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "预览" })).toHaveProperty("disabled", true);
  } finally {
    fail(new Error("network"));
    await screen.findByText("保存失败");
  }
  expect(screen.getByRole("textbox").closest("[inert]")).toBeNull();
  expect(screen.getByRole("textbox")).toHaveProperty("value", "first draft");
  expect(updateResultMarkdown).toHaveBeenCalledWith("sample", 0, "first draft");
});
