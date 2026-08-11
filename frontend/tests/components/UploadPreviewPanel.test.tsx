/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modifications made after 2026-07-03 are proprietary.
 */

import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { UploadFileItem } from "../../src/api/schemas";
import { UploadPreviewPanel } from "../../src/components/UploadPreviewPanel";
import { LanguageProvider } from "../../src/i18n";
import { zhCN } from "../../src/i18n/zh-CN";

afterEach(cleanup);

function item(filename: string, fileId: string): UploadFileItem {
  return {
    session_id: "s1",
    file_id: fileId,
    filename,
    relative_path: filename,
    size_bytes: 10,
    created_at: "2026-06-18T00:00:00Z",
  };
}

function renderPanel(files: readonly UploadFileItem[]): void {
  render(
    <LanguageProvider>
      <UploadPreviewPanel files={files} deletingFileIds={[]} onDelete={vi.fn()} />
    </LanguageProvider>,
  );
}

/** 展开面板与第一个分组，露出文件卡片 */
async function expandAll(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(screen.getByText(zhCN["uploadPreview.title"]));
  await user.click(screen.getByText(zhCN["uploadPreview.ungrouped"]));
}

describe("UploadPreviewPanel 文档占位", () => {
  it("PDF 文件渲染占位卡（无 img，链接在新标签页打开）", async () => {
    const user = userEvent.setup();
    renderPanel([item("doc.pdf", "f1")]);
    await expandAll(user);

    const link = screen.getByTitle(zhCN["uploadPreview.pdfDocument"]);
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("PDF")).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("PPTX 文件渲染占位卡（无 img，链接在新标签页打开）", async () => {
    const user = userEvent.setup();
    renderPanel([item("slides.pptx", "f2")]);
    await expandAll(user);

    const link = screen.getByTitle(zhCN["uploadPreview.pptxDocument"]);
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("PPTX")).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("图片文件仍渲染 <img>（alt = 文件名）", async () => {
    const user = userEvent.setup();
    renderPanel([item("photo.jpg", "f3")]);
    await expandAll(user);

    const img = screen.getByAltText("photo.jpg");
    expect(img.tagName).toBe("IMG");
    expect(screen.queryByTitle(zhCN["uploadPreview.pdfDocument"])).toBeNull();
    expect(screen.queryByTitle(zhCN["uploadPreview.pptxDocument"])).toBeNull();
  });
});
