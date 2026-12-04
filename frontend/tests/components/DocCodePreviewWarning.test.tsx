/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { DocCodePreview } from "../../src/components/DocCodePreview";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../src/api/client")>();
  return {
    ...original,
    listSourceImages: vi.fn().mockResolvedValue({ images: [] }),
    getFilesIndex: vi.fn().mockResolvedValue([]),
  };
});

afterEach(cleanup);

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
  expect(warning.textContent).toContain("已回退并保留来源内容");
  expect(warning.textContent).toContain("已关闭性能剖析");
});
