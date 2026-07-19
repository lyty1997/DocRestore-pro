import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getOcrStatus,
  listGpus,
  warmupOcrEngine,
} from "../../src/api/client";
import { TaskForm } from "../../src/components/TaskForm";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", () => ({
  getOcrStatus: vi.fn(),
  listGpus: vi.fn(),
  warmupOcrEngine: vi.fn(),
  getNerStatus: vi.fn(),
  startNerSetup: vi.fn(),
  getNerSetupStatus: vi.fn(),
}));

vi.mock("../../src/components/SourcePicker", () => ({
  SourcePicker: ({
    onComplete,
  }: {
    readonly onComplete: (imageDir: string) => void;
  }): React.JSX.Element => (
    <button
      type="button"
      onClick={() => {
        onComplete("/tmp/code-images");
      }}
    >
      mock source
    </button>
  ),
}));

vi.mock("../../src/components/DirectoryPicker", () => ({
  DirectoryPicker: (): React.JSX.Element => <div>mock directory picker</div>,
}));

const listGpusMock = vi.mocked(listGpus);
const getOcrStatusMock = vi.mocked(getOcrStatus);
const warmupOcrEngineMock = vi.mocked(warmupOcrEngine);

function getDocUnwarpingToggle(): HTMLInputElement {
  const toggle = document.querySelector<HTMLInputElement>(
    "#paddle-doc-unwarping-toggle",
  );
  if (toggle === null) {
    throw new Error("找不到曲面书页畸变矫正开关");
  }
  return toggle;
}

describe("TaskForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listGpusMock.mockResolvedValue({ gpus: [], recommended: undefined });
    getOcrStatusMock.mockRejectedValue(new Error("offline"));
    warmupOcrEngineMock.mockResolvedValue({ status: "ready", message: "" });
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
  });

  it("正文裁剪区域展示输入预处理建议", async () => {
    const user = userEvent.setup();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={vi.fn()} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));

    expect(
      screen.getByText(
        "拍摄的文档照片强烈建议手动裁剪至正文区域；规范的 PDF 等电子文档无需裁剪。",
      ),
    ).not.toBeNull();
  });

  it("代码模式默认 PaddleOCR 时提交 basic pipeline", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(getDocUnwarpingToggle());
    const toggle = document.querySelector<HTMLInputElement>("#mode-code");
    if (toggle === null) {
      throw new Error("找不到代码模式开关");
    }
    await user.click(toggle);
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
      },
      { enable: true },
      undefined,
      undefined,
    );
  });

  it("文档 PaddleOCR 默认关闭曲面矫正并显式提交 false", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <LanguageProvider>
        <TaskForm onSubmit={onSubmit} disabled={false} />
      </LanguageProvider>,
    );

    const unwarpingTitle = screen.getByText("曲面书页畸变矫正");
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
    await user.click(screen.getByRole("button", { name: "开始处理" }));

    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "paddle-ocr/ppocr-v4",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: false,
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

    await user.click(getDocUnwarpingToggle());
    expect(getDocUnwarpingToggle().checked).toBe(true);

    await user.click(screen.getByRole("button", { name: "预加载引擎" }));
    expect(warmupOcrEngineMock).toHaveBeenCalledWith(
      "paddle-ocr/ppocr-v4",
      "",
      true,
      "",
    );

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "paddle-ocr/ppocr-v4",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: true,
      exclude_images: undefined,
    });
  });

  it("文档默认 pipeline 为 basic 时禁用曲面矫正并提示可用档位", async () => {
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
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
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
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

    await waitFor(() => {
      expect(getDocUnwarpingToggle().disabled).toBe(false);
    });
    expect(
      screen.queryByText(
        "当前 OCR 档位不支持曲面矫正，请使用 GPU VL 或 cpu_structure。",
      ),
    ).toBeNull();
  });

  it("后端默认 UVDoc 开启时切 DeepSeek 仍显式提交 false", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    getOcrStatusMock.mockResolvedValue({
      current_model: "paddle-ocr/ppocr-v4",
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
    await user.click(getDocUnwarpingToggle());
    await user.selectOptions(
      screen.getByLabelText("OCR 引擎"),
      "deepseek/ocr-2",
    );
    expect(screen.queryByText("曲面书页畸变矫正")).toBeNull();

    await user.click(screen.getByRole("button", { name: "mock source" }));
    await user.click(screen.getByRole("button", { name: "开始处理" }));
    expect(onSubmit.mock.calls[0]?.[4]).toEqual({
      model: "deepseek/ocr-2",
      gpu_id: undefined,
      paddle_pipeline: undefined,
      paddle_use_doc_unwarping: false,
      exclude_images: undefined,
    });
  });
});
