/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * CropPanel 手动裁剪按钮位置回归测试。
 *
 * 需求：开启手动输入裁剪后，没有建议框（box=null）的图不自动框选，
 * 手动裁剪按钮应出现在顶部导航行、紧邻"删除此图"（原来在下方 stage 提示
 * 里）。点击后播种裁剪框进入编辑态，导航按钮翻转为"保持整图"。普通框可
 * 转为全幅 sentinel；全幅 sentinel 可删除 key，恢复当前模式自动处理。
 */

import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { detectCropBoxes } from "../../src/api/client";
import { CropPanel } from "../../src/components/CropPanel";
import type { CropZoomViewportHandle } from "../../src/components/CropZoomViewport";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", () => ({
  detectCropBoxes: vi.fn(),
  getCropImageUrl: vi.fn((_dir: string, name: string) => `mock://${name}`),
}));

const { refitViewportMock } = vi.hoisted(() => ({
  refitViewportMock: vi.fn(),
}));

// stage 内缩放视口 / 拖拽编辑器依赖布局测量，测试聚焦按钮位置，桩掉即可。
vi.mock("../../src/components/CropZoomViewport", async () => {
  const React = await import("react");
  interface MockProps {
    readonly children?: React.ReactNode;
  }
  return {
    CropZoomViewport: React.forwardRef<CropZoomViewportHandle, MockProps>(
      function MockCropZoomViewport({ children }, ref): React.JSX.Element {
        React.useImperativeHandle(ref, () => ({
          refit: refitViewportMock,
        }));
        return <div data-testid="crop-zoom">{children}</div>;
      },
    ),
  };
});
vi.mock("../../src/components/CropEditor", () => ({
  CropEditor: (): React.JSX.Element => <div data-testid="crop-editor" />,
}));

const detectCropBoxesMock = vi.mocked(detectCropBoxes);

function renderPanel(
  onBoxesChange: (boxes: Record<string, {
    x0: number;
    y0: number;
    x1: number;
    y1: number;
  }>) => void = vi.fn(),
): void {
  render(
    <LanguageProvider>
      <CropPanel
        imageDir="/imgs"
        enabled
        onBoxesChange={onBoxesChange}
        onExcludeChange={vi.fn()}
      />
    </LanguageProvider>,
  );
}

describe("CropPanel 手动裁剪按钮位置", () => {
  beforeEach(() => {
    localStorage.clear();
    detectCropBoxesMock.mockReset();
    refitViewportMock.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("没有建议框时，手动裁剪按钮在顶部导航行且紧邻删除按钮", async () => {
    detectCropBoxesMock.mockResolvedValue({
      // box:null 表示没有建议框（API 契约 CropBox | null），本测试正针对该分支
      // eslint-disable-next-line unicorn/no-null
      images: [{ name: "a.jpg", width: 100, height: 200, box: null }],
    });
    renderPanel();

    const manual = await screen.findByRole("button", { name: "手动框选裁剪" });
    const nav = manual.closest<HTMLElement>(".crop-panel-nav");
    if (nav === null) throw new Error("未找到 .crop-panel-nav 导航行");
    // 手动裁剪按钮与"删除此图"同处顶部导航行
    expect(
      within(nav).getByRole("button", { name: /删除此图/ }),
    ).toBeTruthy();
    // stage 提示里的旧按钮已移除，全局只剩导航行这一个手动裁剪按钮
    expect(screen.getAllByRole("button", { name: "手动框选裁剪" })).toHaveLength(
      1,
    );
  });

  it("点击手动裁剪后进入编辑态，导航按钮翻转为保持整图", async () => {
    detectCropBoxesMock.mockResolvedValue({
      // box:null 表示没有建议框（API 契约 CropBox | null），本测试正针对该分支
      // eslint-disable-next-line unicorn/no-null
      images: [{ name: "a.jpg", width: 100, height: 200, box: null }],
    });
    const user = userEvent.setup();
    renderPanel();

    await user.click(
      await screen.findByRole("button", { name: "手动框选裁剪" }),
    );

    expect(
      await screen.findByRole("button", { name: "保持整图" }),
    ).toBeTruthy();
    expect(screen.getByTestId("crop-editor")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "手动框选裁剪" })).toBeNull();
  });

  it("用户建立普通框后，导航行可选择保持整图", async () => {
    const user = userEvent.setup();
    detectCropBoxesMock.mockResolvedValue({
      images: [
        {
          name: "b.jpg",
          width: 100,
          height: 200,
          box: { x0: 10, y0: 0, x1: 90, y1: 200 },
        },
      ],
    });
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "手动框选裁剪" }));
    expect(
      await screen.findByRole("button", { name: "保持整图" }),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "手动框选裁剪" })).toBeNull();
  });

  it("旧服务返回建议框时仍只采用用户自己的选择", async () => {
    const onBoxesChange = vi.fn();
    detectCropBoxesMock.mockResolvedValue({
      images: [
        {
          name: "code.jpg",
          width: 100,
          height: 200,
          box: { x0: 10, y0: 0, x1: 90, y1: 200 },
        },
      ],
    });
    renderPanel(onBoxesChange);

    expect(
      await screen.findByRole("button", { name: "手动框选裁剪" }),
    ).toBeTruthy();
    expect(detectCropBoxesMock).toHaveBeenCalledWith("/imgs", false);
    expect(screen.queryByRole("button", { name: "保持整图" })).toBeNull();
    await waitFor(() => {
      expect(onBoxesChange).toHaveBeenLastCalledWith({});
    });
  });

  it("保持整图立即以全幅框 refit 视口并提交 sentinel，恢复自动才删除 key", async () => {
    const user = userEvent.setup();
    const onBoxesChange = vi.fn();
    detectCropBoxesMock.mockResolvedValue({
      images: [
        {
          name: "page.jpg",
          width: 100,
          height: 200,
          box: { x0: 10, y0: 5, x1: 90, y1: 195 },
        },
      ],
    });
    renderPanel(onBoxesChange);
    await user.click(await screen.findByRole("button", { name: "手动框选裁剪" }));

    await user.click(
      await screen.findByRole("button", { name: "保持整图" }),
    );
    expect(refitViewportMock).toHaveBeenCalledTimes(1);
    expect(refitViewportMock).toHaveBeenCalledWith({
      x0: 0,
      y0: 0,
      x1: 100,
      y1: 200,
    });
    expect(
      await screen.findByRole("button", { name: "恢复自动处理" }),
    ).toBeTruthy();
    await waitFor(() => {
      expect(onBoxesChange).toHaveBeenLastCalledWith({
        "page.jpg": { x0: 0, y0: 0, x1: 100, y1: 200 },
      });
    });

    await user.click(
      screen.getByRole("button", { name: "恢复自动处理" }),
    );
    expect(
      await screen.findByRole("button", { name: "手动框选裁剪" }),
    ).toBeTruthy();
    await waitFor(() => {
      expect(onBoxesChange).toHaveBeenLastCalledWith({});
    });
  });
});
