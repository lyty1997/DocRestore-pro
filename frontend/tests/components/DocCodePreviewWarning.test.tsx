/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { getFilesIndex, getTaskLayout, listSourceImages } from "../../src/api/client";
import { FilesIndexSchema, type LayoutPayload } from "../../src/api/schemas";
import { DocCodePreview } from "../../src/components/DocCodePreview";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../src/api/client")>();
  return {
    ...original,
    listSourceImages: vi.fn().mockResolvedValue({ images: [] }),
    getTaskLayout: vi.fn(() => Promise.resolve()),
    getFilesIndex: vi.fn().mockResolvedValue([]),
  };
});

vi.mock("../../src/components/CodeViewer", () => ({
  CodeViewer: () => <div>合成代码查看器<input aria-label="代码草稿" /></div>,
}));

afterEach(cleanup);

it("切换同名页分册期间不能沿用上册的处理图和版面", async () => {
  const user = userEvent.setup();
  vi.mocked(listSourceImages).mockResolvedValueOnce({
    task_id: "sample", images: ["one/p.png", "two/p.png"], files: [],
  });
  let loaded!: (page: LayoutPayload) => void;
  vi.mocked(getTaskLayout)
    .mockResolvedValueOnce({ pages: [], processed: true })
    .mockImplementationOnce(() => new Promise((resolve) => { loaded = resolve; }));
  const { container } = render(
    <LanguageProvider>
      <DocCodePreview
        taskId="sample" onResultsChange={vi.fn()}
        results={["one", "two"].map((doc_dir) => ({
          task_id: "sample", output_path: "document.md", doc_dir,
          markdown: "<!-- page: p.png -->\n合成正文", error: "", warnings: [],
        }))}
      />
    </LanguageProvider>,
  );
  await user.click(await screen.findByRole("button", { name: "版面全览" }));
  expect(container.querySelector("img")?.src).toContain("/processed-image");
  await user.click(screen.getByRole("button", { name: /two/u }));
  expect(decodeURIComponent(container.querySelector("img")?.src ?? ""))
    .toContain("/source-images/two/p.png");
  expect(screen.queryByRole("button", { name: "版面全览" })).toBeNull();
  loaded({ pages: [], processed: true });
  await screen.findByRole("button", { name: "版面全览" });
  expect(container.querySelector("img")?.src).toContain("/processed-image?name=p.png&doc_dir=two");
});

it("在同一任务对照文档后返回代码视图，未保存的草稿仍在", async () => {
  const user = userEvent.setup();
  vi.mocked(getFilesIndex).mockResolvedValueOnce(FilesIndexSchema.parse([{
    path: "sample.c", filename: "sample.c", source_pages: [],
  }]));
  render(
    <LanguageProvider>
      <DocCodePreview taskId="sample" onResultsChange={vi.fn()} results={[{
        task_id: "sample", output_path: "", markdown: "合成正文", error: "", warnings: [],
      }]} />
    </LanguageProvider>,
  );
  await user.click(await screen.findByRole("button", { name: "代码模式" }));
  await user.type(screen.getByRole("textbox"), "draft");
  await user.click(screen.getByRole("button", { name: "文档模式" }));
  expect(screen.queryByRole("textbox")).toBeNull();
  await user.click(screen.getByRole("button", { name: "代码模式" }));
  expect(screen.getByRole<HTMLInputElement>("textbox").value).toBe("draft");
});

it("提示出现在双栏上方，源图和正文仍在同一分栏中", () => {
  const { container } = render(
    <LanguageProvider>
      <DocCodePreview
        taskId="sample"
        onResultsChange={vi.fn()}
        results={[{
          task_id: "sample", output_path: "", markdown: "A document paragraph.", error: "",
          warnings: [{ code: "ppvl_review_required", params: { count: 12, groups: 3 } }],
        }]}
      />
    </LanguageProvider>,
  );
  const warning = screen.getByRole("alert");
  const columns = container.querySelector(".preview-split");
  expect(columns).not.toBeNull();
  expect(columns?.contains(warning)).toBe(false);
  expect(warning.compareDocumentPosition(columns as Node) & Node.DOCUMENT_POSITION_FOLLOWING)
    .not.toBe(0);
  expect(columns?.querySelector(".preview-source-images")).not.toBeNull();
  expect(columns?.querySelector(".markdown-preview")).not.toBeNull();
  expect(warning.textContent).toContain("12");
  expect(warning.textContent).toContain("3");
});

it("隐私检查与回退提示可读并包含受影响页数", () => {
  render(
    <LanguageProvider>
      <DocCodePreview
        taskId="sample"
        onResultsChange={vi.fn()}
        results={[{
          task_id: "sample", output_path: "", markdown: "A document paragraph.", error: "",
          warnings: [
            { code: "pii_entity_check_incomplete", params: {} },
            { code: "pii_layout_unavailable", params: { count: 2 } },
            { code: "pii_reply_projection_failed", params: {} },
            { code: "pii_reply_redaction_fallback", params: {} },
            { code: "pii_record_preservation_fallback", params: {} },
            { code: "pii_profiling_disabled", params: {} },
          ],
        }]}
      />
    </LanguageProvider>,
  );
  const warning = screen.getByRole("alert");
  expect(warning.textContent).toContain("脱敏检查未完成");
  expect(warning.textContent).toContain("2 页的脱敏文字");
  expect(warning.textContent).toContain("部分原图定位不可用");
  expect(warning.textContent).toContain("已回退原文");
  expect(warning.textContent).toContain("已遮盖并回退受影响的精修内容");
  expect(warning.textContent).toContain("已回退至来源");
  expect(warning.textContent).toContain("已关闭性能剖析");
});

it.each([
  ["repeat_review_skipped", "跳过相关精修或补缺"],
  ["repeat_review_required", "已保留识别结果"],
])("长重复提示 %s 在文档和代码视图都可见", async (code, text) => {
  vi.mocked(getFilesIndex).mockResolvedValueOnce(FilesIndexSchema.parse([{
    path: "sample.c", filename: "sample.c", source_pages: [],
  }]));
  render(
    <LanguageProvider>
      <DocCodePreview
        taskId="sample"
        onResultsChange={vi.fn()}
        results={[{
          task_id: "sample", output_path: "", markdown: "合成正文", error: "",
          warnings: [{ code, params: {} }],
        }]}
      />
    </LanguageProvider>,
  );
  expect(screen.getByRole("alert").textContent).toContain(text);
  await userEvent.click(await screen.findByRole("button", { name: "代码模式" }));
  expect(screen.getByText("合成代码查看器")).not.toBeNull();
  expect(screen.getByRole("alert").textContent).toContain("对照原图和质量报告");
});
