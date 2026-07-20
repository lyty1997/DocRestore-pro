/**
 * CropPanel 手动裁剪按钮位置回归测试。
 *
 * 需求：开启正文裁剪后，未检测到正文框（box=null）的图没有自动框选，
 * 手动裁剪按钮应出现在顶部导航行、紧邻"删除此图"（原来在下方 stage 提示
 * 里）。点击后播种裁剪框进入编辑态，导航按钮翻转为"不裁剪此图"。已检测到
 * 框时导航行仍是"不裁剪此图"，不出现手动裁剪按钮。
 */

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { detectCropBoxes } from "../../src/api/client";
import { CropPanel } from "../../src/components/CropPanel";
import { LanguageProvider } from "../../src/i18n";

vi.mock("../../src/api/client", () => ({
  detectCropBoxes: vi.fn(),
  getCropImageUrl: vi.fn((_dir: string, name: string) => `mock://${name}`),
}));

// stage 内缩放视口 / 拖拽编辑器依赖布局测量，测试聚焦按钮位置，桩掉即可。
vi.mock("../../src/components/CropZoomViewport", () => ({
  CropZoomViewport: ({
    children,
  }: {
    readonly children?: React.ReactNode;
  }): React.JSX.Element => <div data-testid="crop-zoom">{children}</div>,
}));
vi.mock("../../src/components/CropEditor", () => ({
  CropEditor: (): React.JSX.Element => <div data-testid="crop-editor" />,
}));

const detectCropBoxesMock = vi.mocked(detectCropBoxes);

function renderPanel(): void {
  render(
    <LanguageProvider>
      <CropPanel
        imageDir="/imgs"
        enabled
        onBoxesChange={vi.fn()}
        onExcludeChange={vi.fn()}
      />
    </LanguageProvider>,
  );
}

describe("CropPanel 手动裁剪按钮位置", () => {
  beforeEach(() => {
    localStorage.clear();
    detectCropBoxesMock.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("未检测到正文框时，手动裁剪按钮在顶部导航行且紧邻删除按钮", async () => {
    detectCropBoxesMock.mockResolvedValue({
      // box:null 表示未检测到正文框（API 契约 CropBox | null），本测试正针对该分支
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

  it("点击手动裁剪后进入编辑态，导航按钮翻转为不裁剪此图", async () => {
    detectCropBoxesMock.mockResolvedValue({
      // box:null 表示未检测到正文框（API 契约 CropBox | null），本测试正针对该分支
      // eslint-disable-next-line unicorn/no-null
      images: [{ name: "a.jpg", width: 100, height: 200, box: null }],
    });
    const user = userEvent.setup();
    renderPanel();

    await user.click(
      await screen.findByRole("button", { name: "手动框选裁剪" }),
    );

    expect(
      await screen.findByRole("button", { name: "不裁剪此图" }),
    ).toBeTruthy();
    expect(screen.getByTestId("crop-editor")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "手动框选裁剪" })).toBeNull();
  });

  it("已检测到框时，导航行是不裁剪此图而非手动裁剪按钮", async () => {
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

    expect(
      await screen.findByRole("button", { name: "不裁剪此图" }),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "手动框选裁剪" })).toBeNull();
  });
});
