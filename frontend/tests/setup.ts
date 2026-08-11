/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modifications made after 2026-07-03 are proprietary.
 */

/**
 * vitest 全局 setup。
 *
 * jsdom 不实现 ResizeObserver，而 CodeViewer 等组件用它跟踪容器尺寸驱动
 * 行级虚拟化。这里提供一个 no-op 桩，使这些组件能在测试环境正常挂载。
 */

class ResizeObserverStub {
  // 测试桩：构造时不保存回调、不主动触发；observe/disconnect 均为 no-op。
  observe(_target: Element): void {
    // no-op
  }

  unobserve(_target: Element): void {
    // no-op
  }

  disconnect(): void {
    // no-op
  }
}

globalThis.ResizeObserver = ResizeObserverStub;

// jsdom 未实现 scrollIntoView；CropPanel 切图后把激活缩略图滚进视口会调用它。
if (typeof Element.prototype.scrollIntoView !== "function") {
  Element.prototype.scrollIntoView = function scrollIntoViewStub(): void {
    // no-op
  };
}
