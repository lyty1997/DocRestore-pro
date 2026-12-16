/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  detectCropBoxes,
  getOcrStatus,
  listGpus,
  warmupOcrEngine,
} from "../../src/api/client";
import type { OcrStatusResponse } from "../../src/api/schemas";
import { TaskForm } from "../../src/components/TaskForm";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", () => ({
  getOcrStatus: vi.fn(),
  listGpus: vi.fn(),
  warmupOcrEngine: vi.fn(),
  detectCropBoxes: vi.fn(),
  getCropImageUrl: vi.fn((_dir: string, name: string) => `mock://${name}`),
  getNerStatus: vi.fn(),
  startNerSetup: vi.fn(),
  getNerSetupStatus: vi.fn(),
}));

vi.mock("../../src/components/SourcePicker", () => ({
  SourcePicker: ({
    onComplete,
  }: {
    readonly onComplete: (imageDir: string, kind: "image" | "pdf") => void;
  }): React.JSX.Element => (
    <>
      <button
        type="button"
        onClick={() => {
          onComplete("/tmp/code-images", "image");
        }}
      >
        mock source
      </button>
      <button
        type="button"
        onClick={() => {
          onComplete("/tmp/other-images", "image");
        }}
      >
        mock other source
      </button>
      <button type="button" onClick={() => { onComplete("/tmp/pdf", "pdf"); }}>
        mock pdf
      </button>
    </>
  ),
}));

vi.mock("../../src/components/DirectoryPicker", () => ({
  DirectoryPicker: (): React.JSX.Element => <div>mock directory picker</div>,
}));

const listGpusMock = vi.mocked(listGpus);
const getOcrStatusMock = vi.mocked(getOcrStatus);
const warmupOcrEngineMock = vi.mocked(warmupOcrEngine);
const detectCropBoxesMock = vi.mocked(detectCropBoxes);

const DEVELOPMENT_OCR_STATUS: OcrStatusResponse = {
  current_model: "paddle-ocr/ppocr-v4",
  default_model: "paddle-ocr/ppocr-v4",
  available_providers: ["paddle-ocr", "deepseek"],
  current_gpu: "0",
  current_gpu_name: "",
  is_ready: false,
  is_switching: false,
  degraded_reason: "",
  paddle_pipeline: "vl",
  default_paddle_pipeline: "vl",
  paddle_use_doc_unwarping: false,
};

function getDocUnwarpingToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#paddle-doc-unwarping-toggle",
  );
  if (toggle === null) {
    throw new Error("找不到曲面书页畸变矫正开关");
  }
  return toggle;
}

function getDocContentCropToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#auto-crop-toggle",
  );
  if (toggle === null) throw new Error("找不到自动正文裁剪开关");
  return toggle;
}

function getManualCropToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#manual-crop-toggle",
  );
  if (toggle === null) throw new Error("找不到手动调整开关");
  return toggle;
}

function getPptRectifyToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#ppt-rectify-toggle",
  );
  if (toggle === null) throw new Error("找不到 PPT 自动透视矫正开关");
  return toggle;
}

function getSecondaryColumnOcrToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#secondary-column-ocr-toggle",
  );
  if (toggle === null) throw new Error("找不到代码分栏二次 OCR 开关");
  return toggle;
}

function getOcrEngineSelect(): HTMLSelectElement {
  const select = document.querySelector<HTMLSelectElement>("#ocr-engine");
  if (select === null) throw new Error("找不到 OCR 引擎选择框");
  return select;
}

describe("TaskForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listGpusMock.mockResolvedValue({ gpus: [], recommended: undefined });
    getOcrStatusMock.mockResolvedValue(DEVELOPMENT_OCR_STATUS);
    warmupOcrEngineMock.mockResolvedValue({ status: "ready", message: "" });
    detectCropBoxesMock.mockResolvedValue({ images: [] });
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
  });

  it("在任务设置中说明实体识别和插图脱敏的范围", async () => {
    const user = userEvent.setup();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );
    await user.click(screen.getByRole("button", { name: "mock source" }));
    expect(screen.getByText(/代码或公式中的人名和机构名可能未被识别/)).not.toBeNull();
    expect(screen.getByText(/插图像素不会脱敏/)).not.toBeNull();
  });

  it("文档模式区分默认开启的自动正文裁剪与手动调整", async () => {
    const user = userEvent.setup();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));

    expect(
      screen.getByText(
        "已裁剪的文档照片请关闭自动正文裁剪；带导航栏或大纲栏的完整屏摄照片可保持开启。",
      ),
    ).not.toBeNull();
    expect(screen.getByText("自动正文裁剪")).not.toBeNull();
    expect(getDocContentCropToggle().checked).toBe(true);
    expect(getManualCropToggle().checked).toBe(false);
    expect(getDocContentCropToggle().getAttribute("aria-labelledby")).toBe(
      "auto-crop-title",
    );
    expect(getManualCropToggle().getAttribute("aria-labelledby")).toBe(
      "manual-crop-title",
    );
  });

  it("关闭自动裁剪后仍可独立启用手动框，并显式提交 false", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const box = { x0: 100, y0: 20, x1: 900, y1: 780 };
    detectCropBoxesMock.mockResolvedValue({
      images: [
        { name: "page.jpg", width: 1000, height: 800, box },
      ],
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(getDocContentCropToggle());
    await user.click(getManualCropToggle());
    await waitFor(() => {
      expect(detectCropBoxesMock).toHaveBeenCalledWith(
        "/tmp/code-images",
        false,
      );
      expect(screen.getAllByText("page.jpg").length).toBeGreaterThan(0);
    });
    await user.click(screen.getByRole("button", { name: "手动框选裁剪" }));
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "paddle-ocr/ppocr-v4",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: false,
      enable_content_crop: false,
      exclude_images: undefined,
    });
    expect(onSubmit.mock.calls[0]?.[7]).toEqual({
      "page.jpg": { x0: 100, y0: 0, x1: 900, y1: 800 },
    });
  });

  it("代码模式锁定 Paddle basic，并从高级设置提交分栏二次 OCR", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    const toggle = document.querySelector<HTMLInputElement>("#mode-code");
    if (toggle === null) {
      throw new Error("找不到代码模式开关");
    }
    await user.click(toggle);
    const codeOcrSelect = getOcrEngineSelect();
    expect(codeOcrSelect.disabled).toBe(true);
    expect(codeOcrSelect.value).toBe("paddle-ocr/ppocr-v4");
    expect(
      screen.getByText(
        "代码模式固定使用 PaddleOCR basic，以获得行级文字与坐标；预加载和正式任务使用同一档位。",
      ),
    ).not.toBeNull();
    expect(document.querySelector("#auto-crop-toggle")).toBeNull();
    expect(document.querySelector("#ppt-rectify-toggle")).toBeNull();
    expect(getManualCropToggle().checked).toBe(false);
    await user.click(getManualCropToggle());
    await waitFor(() => {
      expect(detectCropBoxesMock).toHaveBeenCalledWith(
        "/tmp/code-images",
        false,
      );
    });
    await user.click(getManualCropToggle());
    expect(
      screen.queryByText(
        "已裁剪的文档照片请关闭自动正文裁剪；带导航栏或大纲栏的完整屏摄照片可保持开启。",
      ),
    ).toBeNull();
    expect(document.querySelector("#secondary-column-ocr-toggle")).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "▸ 代码识别高级设置" }),
    );
    expect(getSecondaryColumnOcrToggle().checked).toBe(false);
    await user.click(getSecondaryColumnOcrToggle());
    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      false,
      "basic",
    );
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit).toHaveBeenCalledWith(
      "/tmp/code-images",
      undefined,
      undefined,
      undefined,
      {
        model: "paddle-ocr/ppocr-v4",
        gpu_id: undefined,
        paddle_pipeline: "basic",
        paddle_use_doc_unwarping: false,
        exclude_images: undefined,
      },
      { enable: true, secondary_column_ocr: true },
      undefined,
      undefined,
    );
    expect(onSubmit.mock.calls[0]?.[4]).not.toHaveProperty(
      "enable_content_crop",
    );
  });

  it("PPT 模式锁定 Paddle VL，并独立提交透视矫正开关", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    const toggle = document.querySelector<HTMLInputElement>("#mode-ppt");
    if (toggle === null) throw new Error("找不到 PPT 模式开关");
    await user.click(toggle);
    const pptOcrSelect = getOcrEngineSelect();
    expect(pptOcrSelect.disabled).toBe(true);
    expect(pptOcrSelect.value).toBe("paddle-ocr/ppocr-v4");
    expect(
      screen.getByText(
        "PPT 模式固定使用 PaddleOCR VL，以保留公式、结构与阅读顺序；预加载和正式任务使用同一档位。",
      ),
    ).not.toBeNull();
    expect(document.querySelector("#auto-crop-toggle")).toBeNull();
    expect(getPptRectifyToggle().checked).toBe(true);
    expect(getManualCropToggle().checked).toBe(false);
    await user.click(getManualCropToggle());
    await waitFor(() => {
      expect(detectCropBoxesMock).toHaveBeenCalledWith(
        "/tmp/code-images",
        false,
      );
    });
    await user.click(getManualCropToggle());
    await user.click(getPptRectifyToggle());
    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      false,
      "vl",
    );
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "paddle-ocr/ppocr-v4",
      gpu_id: undefined,
      paddle_pipeline: "vl",
      paddle_use_doc_unwarping: false,
      exclude_images: undefined,
    });
    expect(onSubmit.mock.calls[0]?.[6]).toEqual({
      enable: true,
      rectify: false,
      rectify_top_extend_ratio: 0.2,
    });
  });

  it("PPT 自动透视矫正可与单页手动裁剪框同时提交", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    detectCropBoxesMock.mockResolvedValue({
      images: [
        {
          name: "slide.jpg",
          width: 1000,
          height: 800,
          // suggest=false 的轻量列图响应不带建议框。
          // eslint-disable-next-line unicorn/no-null
          box: null,
        },
      ],
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    const pptMode = document.querySelector<HTMLInputElement>("#mode-ppt");
    if (pptMode === null) throw new Error("找不到 PPT 模式开关");
    await user.click(pptMode);
    await user.click(getManualCropToggle());
    await user.click(
      await screen.findByRole("button", { name: "手动框选裁剪" }),
    );
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(detectCropBoxesMock).toHaveBeenCalledWith(
      "/tmp/code-images",
      false,
    );
    expect(onSubmit.mock.calls[0]?.[6]).toEqual({
      enable: true,
      rectify: true,
      rectify_top_extend_ratio: 0.2,
    });
    expect(onSubmit.mock.calls[0]?.[7]).toEqual({
      "slide.jpg": { x0: 100, y0: 0, x1: 900, y1: 800 },
    });
  });

  it("PPT 可关闭顶边上扩而保留透视矫正", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );
    await user.click(screen.getByRole("button", { name: "mock source" }));
    const pptMode = document.querySelector<HTMLInputElement>("#mode-ppt");
    if (pptMode === null) throw new Error("找不到 PPT 模式开关");
    await user.click(pptMode);
    const extend = screen.getByRole("checkbox", { name: "保留深色标题栏" });
    await user.click(extend);
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[6]).toEqual({
      enable: true, rectify: true, rectify_top_extend_ratio: 0,
    });
  });

  it("切换模式会清空手动框，且文档裁剪与 PPT 矫正开关各自保留", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const box = { x0: 100, y0: 20, x1: 900, y1: 780 };
    detectCropBoxesMock.mockResolvedValue({
      images: [{ name: "page.jpg", width: 1000, height: 800, box }],
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(getDocContentCropToggle());
    await user.click(getManualCropToggle());
    await user.click(await screen.findByRole("button", { name: "手动框选裁剪" }));
    await screen.findByRole("button", { name: "保持整图" });

    const pptMode = document.querySelector<HTMLInputElement>("#mode-ppt");
    if (pptMode === null) throw new Error("找不到 PPT 模式开关");
    await user.click(pptMode);
    expect(getManualCropToggle().checked).toBe(false);
    expect(getPptRectifyToggle().checked).toBe(true);
    await user.click(getPptRectifyToggle());

    const docMode = document.querySelector<HTMLInputElement>("#mode-doc");
    if (docMode === null) throw new Error("找不到文档模式开关");
    await user.click(docMode);
    expect(getDocContentCropToggle().checked).toBe(false);
    expect(getManualCropToggle().checked).toBe(false);
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[7]).toBeUndefined();

    await user.click(pptMode);
    expect(getPptRectifyToggle().checked).toBe(false);
  });

  it("切换图片来源会立即清空旧来源的手动框与开关", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const box = { x0: 100, y0: 20, x1: 900, y1: 780 };
    detectCropBoxesMock.mockResolvedValue({
      images: [{ name: "old.jpg", width: 1000, height: 800, box }],
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(getManualCropToggle());
    await user.click(await screen.findByRole("button", { name: "手动框选裁剪" }));
    await screen.findByRole("button", { name: "保持整图" });

    await user.click(
      screen.getByRole("button", { name: "mock other source" }),
    );
    expect(getManualCropToggle().checked).toBe(false);
    expect(screen.queryByText("old.jpg")).toBeNull();
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit.mock.calls[0]?.[0]).toBe("/tmp/other-images");
    expect(onSubmit.mock.calls[0]?.[7]).toBeUndefined();
  });

  it("新图片来源会恢复各模式预处理与代码增强的批次默认值", async () => {
    const user = userEvent.setup();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(getDocContentCropToggle());

    const pptMode = document.querySelector<HTMLInputElement>("#mode-ppt");
    const codeMode = document.querySelector<HTMLInputElement>("#mode-code");
    const docMode = document.querySelector<HTMLInputElement>("#mode-doc");
    if (pptMode === null || codeMode === null || docMode === null) {
      throw new Error("找不到处理模式开关");
    }
    await user.click(pptMode);
    await user.click(getPptRectifyToggle());
    await user.click(codeMode);
    await user.click(
      screen.getByRole("button", { name: "▸ 代码识别高级设置" }),
    );
    await user.click(getSecondaryColumnOcrToggle());

    await user.click(
      screen.getByRole("button", { name: "mock other source" }),
    );
    expect(
      screen.getByRole("button", { name: "▸ 代码识别高级设置" }),
    ).not.toBeNull();
    expect(document.querySelector("#secondary-column-ocr-toggle")).toBeNull();

    await user.click(docMode);
    expect(getDocContentCropToggle().checked).toBe(true);
    await user.click(pptMode);
    expect(getPptRectifyToggle().checked).toBe(true);
  });

  it("照片可选择 OCR，PDF 曲面矫正不会泄漏到照片", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    const unwarpingTitle = await screen.findByText("曲面书页畸变矫正");
    const unwarpingDesc = screen.getByText(
      "仅卷曲书页开启；屏幕/PDF/扫描/平整页请关闭，页边缺字时关闭重试。",
    );
    const unwarpingOption = unwarpingTitle.closest(
      ".source-unwarping-option",
    );
    expect(unwarpingOption).not.toBeNull();
    expect(unwarpingOption?.contains(unwarpingDesc)).toBe(true);
    expect(unwarpingOption?.querySelector(".toggle-slider")).not.toBeNull();
    const sourceLabel = screen.getByText("图片来源");
    const sourceGroup = sourceLabel.closest(".form-group");
    expect(sourceGroup).not.toBeNull();
    expect(
      sourceGroup?.querySelector("#paddle-doc-unwarping-toggle"),
    ).toBe(getDocUnwarpingToggle());
    expect(
      document.querySelector(
        ".ocr-engine-section #paddle-doc-unwarping-toggle",
      ),
    ).toBeNull();
    expect(getDocUnwarpingToggle().checked).toBe(false);
    expect(getDocUnwarpingToggle().getAttribute("aria-labelledby")).toBe(
      "paddle-doc-unwarping-title",
    );
    expect(getDocUnwarpingToggle().getAttribute("aria-describedby")).toBe(
      "paddle-doc-unwarping-desc",
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    expect(screen.queryByText("曲面书页畸变矫正")).toBeNull();
    expect(getOcrEngineSelect().disabled).toBe(false);
    await user.selectOptions(getOcrEngineSelect(), "deepseek/ocr-2");
    expect(screen.getByText("仍使用 PP 画布前置；当前引擎不支持 PP/VL 纠错和成稿核验。"))
      .not.toBeNull();
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "deepseek/ocr-2",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: false,
      enable_content_crop: true,
      exclude_images: undefined,
    });
  });

  it("开启曲面矫正后任务与预热都显式提交 true", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    await screen.findByText("曲面书页畸变矫正");
    await user.click(getDocUnwarpingToggle());
    expect(getDocUnwarpingToggle().checked).toBe(true);

    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      true,
      "vl",
    );

    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "paddle-ocr/ppocr-v4",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: true,
      enable_content_crop: true,
      exclude_images: undefined,
    });
  });

  it("文档默认 pipeline 为 basic 时禁用曲面矫正并提示可用档位", async () => {
    const user = userEvent.setup();
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
      default_model: "paddle-ocr/ppocr-v4",
      available_providers: ["paddle-ocr", "deepseek"],
      current_gpu: "0",
      current_gpu_name: "",
      is_ready: false,
      is_switching: false,
      degraded_reason: "",
      paddle_pipeline: "basic",
      default_paddle_pipeline: "basic",
      paddle_use_doc_unwarping: false,
    });

    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    await waitFor(() => {
      expect(getDocUnwarpingToggle().disabled).toBe(true);
    });
    expect(
      screen.getByText(
        "当前 OCR 档位不支持曲面矫正，请使用 GPU VL 或 cpu_structure。",
      ),
    ).not.toBeNull();
  });

  it("预热沿用状态中的 structure pipeline，不退回服务端其它默认值", async () => {
    const user = userEvent.setup();
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
      default_model: "paddle-ocr/ppocr-v4",
      available_providers: ["paddle-ocr", "deepseek"],
      current_gpu: "0",
      current_gpu_name: "",
      is_ready: false,
      is_switching: false,
      degraded_reason: "",
      paddle_pipeline: "structure",
      default_paddle_pipeline: "structure",
      paddle_use_doc_unwarping: false,
    });

    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );
    await waitFor(() => {
      expect(getOcrStatusMock).toHaveBeenCalled();
    });
    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    await user.click(getDocUnwarpingToggle());
    await user.click(screen.getByRole("button", { name: "预加载引擎" }));

    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      true,
      "structure",
    );
  });

  it("上一笔代码任务为 basic 时仍按文档默认 structure 提供曲面矫正", async () => {
    const user = userEvent.setup();
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
      default_model: "paddle-ocr/ppocr-v4",
      available_providers: ["paddle-ocr", "deepseek"],
      current_gpu: "0",
      current_gpu_name: "",
      is_ready: true,
      is_switching: false,
      degraded_reason: "",
      paddle_pipeline: "basic",
      default_paddle_pipeline: "structure",
      paddle_use_doc_unwarping: false,
    });

    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    await waitFor(() => {
      expect(getDocUnwarpingToggle().disabled).toBe(false);
    });
    expect(
      screen.queryByText(
        "当前 OCR 档位不支持曲面矫正，请使用 GPU VL 或 cpu_structure。",
      ),
    ).toBeNull();
  });

  it("production 只展示后端 canonical Paddle model", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const canonicalModel = "paddle-ocr/docrestore-paddle-suite";
    getOcrStatusMock.mockResolvedValue({
      current_model: canonicalModel,
      default_model: canonicalModel,
      available_providers: ["paddle-ocr"],
      current_gpu: "0",
      current_gpu_name: "",
      is_ready: false,
      is_switching: false,
      degraded_reason: "",
      paddle_pipeline: "vl",
      default_paddle_pipeline: "vl",
      paddle_use_doc_unwarping: false,
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    const ocrSelect = getOcrEngineSelect();
    await waitFor(() => {
      expect(ocrSelect.value).toBe(canonicalModel);
    });
    expect(Array.from(ocrSelect.options, (option) => option.value)).toEqual([
      canonicalModel,
    ]);
    expect(screen.queryByText("DeepSeek-OCR-2")).toBeNull();

    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      canonicalModel,
      "",
      false,
      "vl",
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toMatchObject({
      model: canonicalModel,
    });
  });

  it("文档选择 DeepSeek 后，代码/PPT 仍以锁定的 Paddle 档位预热和提交", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    const ocrSelect = getOcrEngineSelect();
    await user.selectOptions(ocrSelect, "deepseek/ocr-2");

    const codeMode = document.querySelector<HTMLInputElement>("#mode-code");
    const pptMode = document.querySelector<HTMLInputElement>("#mode-ppt");
    const docMode = document.querySelector<HTMLInputElement>("#mode-doc");
    if (codeMode === null || pptMode === null || docMode === null) {
      throw new Error("找不到处理模式开关");
    }

    await user.click(codeMode);
    expect(ocrSelect.disabled).toBe(true);
    expect(ocrSelect.value).toBe("paddle-ocr/ppocr-v4");
    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenLastCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      false,
      "basic",
    );
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toMatchObject({
      model: "paddle-ocr/ppocr-v4",
      paddle_pipeline: "basic",
    });

    await user.click(pptMode);
    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenLastCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      false,
      "vl",
    );
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[1]?.[4]).toMatchObject({
      model: "paddle-ocr/ppocr-v4",
      paddle_pipeline: "vl",
    });

    await user.click(docMode);
    expect(ocrSelect.disabled).toBe(false);
    expect(ocrSelect.value).toBe("deepseek/ocr-2");
  });

  it("后端默认 UVDoc 开启时切 DeepSeek 仍显式提交 false", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
      default_model: "paddle-ocr/ppocr-v4",
      available_providers: ["paddle-ocr", "deepseek"],
      current_gpu: "0",
      current_gpu_name: "",
      is_ready: true,
      is_switching: false,
      degraded_reason: "",
      paddle_pipeline: "structure",
      default_paddle_pipeline: "structure",
      paddle_use_doc_unwarping: true,
    });
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await waitFor(() => {
      expect(getOcrStatusMock).toHaveBeenCalled();
    });
    await user.click(screen.getByRole("button", { name: "mock pdf" }));
    await user.click(getDocUnwarpingToggle());
    await user.selectOptions(
      screen.getByLabelText("OCR 引擎"),
      "deepseek/ocr-2",
    );
    expect(screen.queryByText("曲面书页畸变矫正")).toBeNull();

    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "deepseek/ocr-2",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: false,
      enable_content_crop: true,
      exclude_images: undefined,
    });
  });
});
