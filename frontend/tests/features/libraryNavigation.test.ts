/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement, type ChangeEvent } from "react";
import { afterEach, expect, it, vi } from "vitest";

import App from "../../src/App";
import { FilesIndexSchema } from "../../src/api/schemas";
import { getFilesIndex, updateCodeFileContent, updateResultMarkdown } from "../../src/api/client";
import { LanguageProvider } from "../../src/i18n";

const { result } = vi.hoisted(() => ({
  result: { task_id: "sample", output_path: "document.md", markdown: "source", error: "", warnings: [] },
}));

vi.mock("../../src/api/client", async (original) => ({
  ...await original<typeof import("../../src/api/client")>(),
  getTask: vi.fn().mockResolvedValue({ task_id: result.task_id, status: "completed", mode: "doc" }),
  getTaskResults: vi.fn().mockResolvedValue({ results: [result] }),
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
  useTaskRunner: () => ({ taskId: "recent", status: "completed", allResults: [result] }),
}));
vi.mock("../../src/components/TaskForm", () => ({ TaskForm: () => false }));
vi.mock("../../src/components/DownloadControls", () => ({ DownloadControls: () => false }));
vi.mock("../../src/components/Sidebar", () => ({
  Sidebar: ({ onLibrary, onSelectTask, onNewTask }: {
    onLibrary?: () => void; onSelectTask: (id: string) => void; onNewTask: () => void;
  }) => createElement("nav", {},
    createElement("button", { onClick: onLibrary, disabled: !onLibrary }, "Library"),
    createElement("button", { onClick: () => { onSelectTask(result.task_id); } }, "History"),
    createElement("button", { onClick: () => { onSelectTask("recent"); } }, "SameTask"),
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
  vi.clearAllMocks();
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
  fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
  await roundTrip("code draft");
  expect(updateResultMarkdown).not.toHaveBeenCalled();
  expect(updateCodeFileContent).not.toHaveBeenCalled();
});
