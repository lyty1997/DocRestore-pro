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
