/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

/**
 * TaskDetail 结果拉取失败透出测试（#30 U14）。
 *
 * 修复前：`getTaskResults` 非 404 失败只 console.error，docResults 保持空数组，
 * UI 落入「暂无可用结果」空态，把 500/网络/鉴权失败伪装成无结果（不埋雷红线）。
 * 修复后：非 404 失败 → 单独的 `.task-detail-error` 提示；404 → 仍走空态。
 *
 * 断言走结构类名（error 态 vs empty 态），与 locale 无关；不写死具体文案。
 */

import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import { TaskDetail } from "../../src/components/TaskDetail";
import { LanguageProvider } from "../../src/i18n";

// 重型子组件与进度 hook 打桩，隔离出「结果拉取失败如何透出」这一条逻辑
vi.mock("../../src/components/DownloadControls", () => ({
  DownloadControls: (): React.JSX.Element => <></>,
}));
vi.mock("../../src/components/DocCodePreview", () => ({
  DocCodePreview: (): React.JSX.Element => <></>,
}));
vi.mock("../../src/features/task/useTaskProgress", () => ({
  useTaskProgress: (): Record<string, unknown> => ({
    progresses: {},
    status: "completed",
    wsState: "closed",
    pollingEnabled: false,
    llmUnavailable: undefined,
  }),
}));

const { getTask, getTaskResults } = vi.hoisted(() => ({
  getTask: vi.fn(),
  getTaskResults: vi.fn(),
}));

vi.mock("../../src/api/client", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../src/api/client")>();
  return {
    ...actual,
    getTask: (...args: readonly unknown[]): unknown => getTask(...args),
    getTaskResults: (...args: readonly unknown[]): unknown =>
      getTaskResults(...args),
  };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderDetail(): ReturnType<typeof render> {
  return render(
    <LanguageProvider>
      <TaskDetail
        taskId="t1"
        onDeleted={vi.fn()}
        onTaskListRefresh={vi.fn()}
        onSelectTask={vi.fn()}
      />
    </LanguageProvider>,
  );
}

const COMPLETED_TASK = {
  task_id: "t1",
  status: "completed",
  enable_refine: true,
  mode: "doc",
};

describe("TaskDetail 结果拉取失败透出（#30 U14）", () => {
  it("非 404 失败：透出错误态，不伪装成空态", async () => {
    getTask.mockResolvedValue(COMPLETED_TASK);
    getTaskResults.mockRejectedValue(
      new ApiError("server error", { kind: "http", httpStatus: 500 }),
    );

    const { container } = renderDetail();

    await waitFor(() => {
      expect(container.querySelector(".task-detail-error")).not.toBeNull();
    });
    // 关键：失败时不能落到「暂无可用结果」空态
    expect(container.querySelector(".task-detail-empty")).toBeNull();
    // 失败信号必须有可见文案
    const errText =
      container.querySelector(".task-detail-error")?.textContent ?? "";
    expect(errText.trim().length).toBeGreaterThan(0);
  });

  it("404（未就绪）：仍走空态，不误报错误", async () => {
    getTask.mockResolvedValue(COMPLETED_TASK);
    getTaskResults.mockRejectedValue(
      new ApiError("not found", { kind: "http", httpStatus: 404 }),
    );

    const { container } = renderDetail();

    await waitFor(() => {
      expect(container.querySelector(".task-detail-empty")).not.toBeNull();
    });
    expect(container.querySelector(".task-detail-error")).toBeNull();
  });
});
