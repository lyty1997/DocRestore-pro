/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError, getTaskResults, listTasks } from "../../src/api/client";
import { listStages, operation, submitFile, submitStage } from "../../src/api/library";
import { AddMaterial } from "../../src/features/library/AddMaterial";
import { LibraryWorkbench } from "../../src/features/library/LibraryWorkbench";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", async (original) => ({
  ...await original<typeof import("../../src/api/client")>(),
  listTasks: vi.fn(), getTaskResults: vi.fn(),
}));
vi.mock("../../src/api/library", async (original) => ({
  ...await original<typeof import("../../src/api/library")>(),
  listStages: vi.fn(), operation: vi.fn(), submitFile: vi.fn(), submitStage: vi.fn(),
}));

afterEach(() => { cleanup(); vi.resetAllMocks(); });

const clickSubmit = (): void => {
  fireEvent.click(screen.getByRole("button", { name: /生成暂存预览|Prepare preview/u }));
};

const more = /加载更多|Load more/u;
const retry = /重试|Retry/u;
function taskPage(page: number): Awaited<ReturnType<typeof listTasks>> {
  return { page, page_size: 40, total: 81, tasks: [{
    task_id: "id" + String(page), image_dir: "volume" + String(page), output_dir: "out", created_at: "",
    status: "completed", result_count: 1,
  }] };
}

it.each(["double", "offline", "first"])("添加资料时任务翻页不能跳过未收到的页 %s", async (mode) => {
  let resume!: () => void;
  const held = new Promise<void>((resolve) => { resume = resolve; });
  const failed = mode === "first" ? 1 : 2;
  let first = true;
  vi.mocked(listTasks).mockImplementation(async ({ page = 1 } = {}) => {
    if (page === failed && first) {
      first = false;
      if (mode === "double") await held;
      else throw new TypeError("offline");
    }
    return taskPage(page);
  });
  render(createElement(AddMaterial, { taskId: undefined, cancel: vi.fn(), submitted: vi.fn() }),
    { wrapper: LanguageProvider });
  fireEvent.click(screen.getByRole("button", { name: /任务结果|Task results/u }));
  if (failed === 2) fireEvent.click(await screen.findByRole("button", { name: more }));
  if (mode === "double") {
    const button = screen.queryByRole("button", { name: more });
    if (button) fireEvent.click(button);
    await act(async () => { resume(); await held; });
  } else {
    await screen.findByRole("alert");
    fireEvent.click(screen.queryByRole("button", { name: retry }) ?? screen.getByRole("button", { name: more }));
  }
  expect(vi.mocked(listTasks).mock.calls.map(([params]) => params?.page)).toEqual(
    mode === "double" ? [1, 2] : (failed === 1 ? [1, 1] : [1, 2, 2]),
  );
  await screen.findByRole("option", { name: new RegExp("volume" + String(failed), "u") });
  expect(screen.queryByRole("alert")).toBeNull();
});

it("重新进入任务模式后，不能在结果加载失败时提交上一次勾选的分册", async () => {
  vi.mocked(listTasks).mockResolvedValue(taskPage(1));
  const results = {
    task_id: "id1", results: [{ task_id: "id1", doc_title: "卷一", output_path: "one",
      markdown: "one", warnings: [], error: "" }],
  };
  vi.mocked(getTaskResults).mockResolvedValueOnce(results).mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValueOnce(results);
  vi.mocked(submitStage).mockResolvedValue("submitted");
  render(createElement(AddMaterial, { taskId: "id1", cancel: vi.fn(), submitted: vi.fn() }),
    { wrapper: LanguageProvider });
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: /粘贴文本|Paste text/u }));
  fireEvent.click(screen.getByRole("button", { name: /任务结果|Task results/u }));
  await screen.findByRole("alert");
  clickSubmit();
  expect(submitStage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: retry }));
  fireEvent.click(await screen.findByRole("checkbox", { checked: false }));
  clickSubmit();
  await waitFor(() => { expect(submitStage).toHaveBeenCalledTimes(1); });
  expect(vi.mocked(submitStage).mock.calls[0]?.[0]).toMatchObject({ task_id: "id1", result_index: 0 });
});

it.each(["paste", "file"])("响应丢失后重用原请求和上传回执，改变输入才换键 %s", async (mode) => {
  const submitted = vi.fn();
  vi.mocked(submitFile).mockResolvedValue({ upload_id: "saved", policy_hash: "hash" });
  vi.mocked(submitStage).mockRejectedValueOnce(new TypeError("connection lost"))
    .mockRejectedValueOnce(new TypeError("connection lost")).mockResolvedValueOnce("accepted");
  render(createElement(AddMaterial, { taskId: undefined, cancel: vi.fn(), submitted }),
    { wrapper: LanguageProvider });
  if (mode === "file") {
    fireEvent.click(screen.getByRole("button", { name: /上传文件|Upload file/u }));
    fireEvent.change(screen.getByLabelText(/上传文件|Upload file/u), {
      target: { files: [new File(["note"], "note.txt")] },
    });
  } else {
    fireEvent.change(screen.getByRole("textbox", { name: /粘贴 Markdown|Paste Markdown/u }),
      { target: { value: "note" } });
  }
  clickSubmit();
  await screen.findByRole("alert");
  clickSubmit();
  await screen.findByRole("alert");
  const calls = vi.mocked(submitStage).mock.calls;
  expect(calls[1]).toEqual(calls[0]);
  expect(submitFile).toHaveBeenCalledTimes(mode === "file" ? 1 : 0);
  fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "15" } });
  clickSubmit();
  await waitFor(() => { expect(submitted).toHaveBeenCalledOnce(); });
  expect(calls[2]?.[1]).not.toEqual(calls[0]?.[1]);
  expect(calls[2]?.[0]).toMatchObject({ retention_days: 15 });
});

it("轮询完成及切换分组后仍保留各未确认分册，重试只提交原失败项", async () => {
  const taskId = "task-a";
  const labels = ["one", "two", "three"];
  vi.mocked(listTasks).mockResolvedValue({ tasks: [], total: 0, page: 1, page_size: 40 });
  vi.mocked(getTaskResults).mockResolvedValue({
    task_id: taskId, results: labels.map((name) => ({
      task_id: taskId, doc_title: name, output_path: name, markdown: name, warnings: [], error: "",
    })),
  });
  // 服务端用 null 表示末页。
  // eslint-disable-next-line unicorn/no-null
  vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: null });
  vi.mocked(operation).mockResolvedValue({ operation_id: "done", state: "pending", stage_id: "s" });
  vi.mocked(submitStage).mockResolvedValueOnce("done")
    .mockRejectedValueOnce(new TypeError("private content"))
    .mockRejectedValueOnce(new ApiError("private detail", {
      kind: "http", httpStatus: 422, code: "INVALID_RETENTION",
    })).mockResolvedValueOnce("recovered");
  const workbench = (open: boolean): React.ReactElement =>
    createElement(LibraryWorkbench, { libraryId: "test", taskId, open });
  const { rerender } = render(workbench(true), { wrapper: LanguageProvider });
  fireEvent.click(screen.getByRole("button", { name: /添加资料|Add material/u }));
  for (const box of await screen.findAllByRole("checkbox")) fireEvent.click(box);
  clickSubmit();
  await waitFor(() => { expect(operation).toHaveBeenCalledWith("done"); });
  rerender(workbench(false));
  expect(screen.queryByRole("button", { name: /重试|Retry/u })).toBeNull();
  rerender(workbench(true));
  const retry = await screen.findByRole("button", { name: /重试|Retry/u });
  expect(screen.getByText(/NETWORK_ERROR/u).parentElement?.textContent).toContain("2");
  expect(screen.getByText(/INVALID_RETENTION/u).parentElement?.textContent).toContain("3");
  expect(screen.queryByText(/private/u)).toBeNull();
  fireEvent.click(retry);
  await waitFor(() => { expect(operation).toHaveBeenCalledWith("recovered"); });
  const calls = vi.mocked(submitStage).mock.calls;
  expect(calls).toHaveLength(4);
  expect(calls[3]).toEqual(calls[1]);
  expect(screen.queryByText(/NETWORK_ERROR/u)).toBeNull();
  expect(screen.getByText(/INVALID_RETENTION/u)).toBeDefined();
});

it("重试登记时全库停读，保留分册的原请求并撤下旧清单", async () => {
  vi.mocked(listTasks).mockResolvedValue(taskPage(1));
  vi.mocked(getTaskResults).mockResolvedValue({
    task_id: "id1", results: [{ task_id: "id1", doc_title: "卷一", output_path: "one",
      markdown: "one", warnings: [], error: "" }],
  });
  vi.mocked(listStages).mockImplementation((group) => Promise.resolve({
    items: group === "pending" ? [{
      operation_id: "other", stage_id: "unavailable", name: "待核资料", state: "pending", can_preview: false,
    }] : [],
    // eslint-disable-next-line unicorn/no-null
    next_cursor: null,
  }));
  vi.mocked(operation).mockResolvedValue({ operation_id: "done", state: "pending", stage_id: "target" });
  vi.mocked(submitStage).mockRejectedValueOnce(new TypeError("offline"))
    .mockRejectedValueOnce(new ApiError("stopped", { kind: "http", httpStatus: 503, code: "LIBRARY_HEAD_UNCERTAIN" }))
    .mockResolvedValueOnce("done");
  render(createElement(LibraryWorkbench, { libraryId: "test", taskId: "id1" }), { wrapper: LanguageProvider });
  fireEvent.click(screen.getByRole("button", { name: /添加资料|Add material/u }));
  fireEvent.click(await screen.findByRole("checkbox"));
  clickSubmit();
  await screen.findByRole("button", { name: retry });
  fireEvent.click(screen.getByRole("button", { name: /待决定|Pending/u }));
  await screen.findByText("待核资料");
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await screen.findAllByText(/LIBRARY_HEAD_UNCERTAIN/u);
  expect(screen.queryByText("待核资料")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: retry }));
  await waitFor(() => { expect(operation).toHaveBeenCalledWith("done"); });
  const calls = vi.mocked(submitStage).mock.calls;
  expect(calls).toEqual([calls[0], calls[0], calls[0]]);
});

it.each(["switch", "reopen"])("分册登记重试期间切组或重开表单，回执只更新原项 %s", async (mode) => {
  vi.mocked(listTasks).mockResolvedValue(taskPage(1));
  vi.mocked(getTaskResults).mockResolvedValue({
    task_id: "id1", results: [{ task_id: "id1", doc_title: "卷一", output_path: "one",
      markdown: "one", warnings: [], error: "" }],
  });
  // 服务端用 null 表示末页。
  // eslint-disable-next-line unicorn/no-null
  vi.mocked(listStages).mockResolvedValue({ items: [], next_cursor: null });
  vi.mocked(operation).mockResolvedValue({ operation_id: "confirmed", state: "pending", stage_id: "target" });
  let resume!: () => void;
  const held = new Promise<string>((resolve) => { resume = () => { resolve("confirmed"); }; });
  vi.mocked(submitStage).mockRejectedValueOnce(new TypeError("offline")).mockReturnValue(held);
  render(createElement(LibraryWorkbench, { libraryId: "test", taskId: "id1" }), { wrapper: LanguageProvider });
  const add = /添加资料|Add material/u;
  fireEvent.click(screen.getByRole("button", { name: add }));
  fireEvent.click(await screen.findByRole("checkbox"));
  clickSubmit();
  fireEvent.click(await screen.findByRole("button", { name: retry }));
  const group = /待清理|Cleanup/u;
  fireEvent.click(screen.getByRole("button", { name: group }));
  if (mode === "reopen") {
    fireEvent.click(screen.getByRole("button", { name: add }));
    fireEvent.click(screen.getByRole("button", { name: /取消|Cancel/u }));
    const action = screen.queryByRole("button", { name: retry });
    if (action) fireEvent.click(action);
  }
  await act(async () => { resume(); await held; });
  expect(submitStage).toHaveBeenCalledTimes(2);
  expect(vi.mocked(submitStage).mock.calls[0]).toEqual(vi.mocked(submitStage).mock.calls[1]);
  expect(screen.getByRole("button", { name: group, pressed: true })).toBeDefined();
  expect(screen.queryByText(/NETWORK_ERROR/u)).toBeNull();
  expect(screen.getByText(/confirmed/u)).toBeDefined();
});
