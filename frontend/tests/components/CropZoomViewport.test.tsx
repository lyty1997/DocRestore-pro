/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { CropZoomViewport } from "../../src/components/CropZoomViewport";

describe("CropZoomViewport", () => {
  afterEach(() => {
    cleanup();
  });

  it("把原图宽高比暴露给输入裁剪视口，供编辑态保持整图预览尺寸", () => {
    const { container } = render(
      <CropZoomViewport
        className="crop-panel-viewport"
        naturalWidth={1200}
        naturalHeight={1800}
        initialRegion={{ x0: 120, y0: 0, x1: 1080, y1: 1800 }}
      >
        <div />
      </CropZoomViewport>,
    );

    const viewport = container.querySelector<HTMLElement>(
      ".figure-crop-viewport.crop-panel-viewport",
    );
    if (viewport === null) throw new Error("未找到裁剪缩放视口");
    expect(
      viewport.style.getPropertyValue("--crop-image-aspect-ratio"),
    ).toBe("1200 / 1800");
  });
});
