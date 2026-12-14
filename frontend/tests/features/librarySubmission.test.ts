/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
