/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, logUnexpectedError } from "../../src/api/client";

/* #25 回归：404-aware 错误留痕。DocCodePreview/CodeViewer 的空 catch 曾把
   500/网络/鉴权真实失败静默吞成空态（源图栏空、版面高亮/放大镜失效、F12 无线索）。
   修复统一走 logUnexpectedError：预期 404 静默、真实失败 console.error 留痕。 */

describe("logUnexpectedError", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("404（ApiError httpStatus=404）预期态：不 console.error", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {
      /* 静音测试期 console.error 输出 */
    });
    const err404 = new ApiError("not found", {
      kind: "http",
      httpStatus: 404,
      code: "TASK_NOT_FOUND",
    });
    logUnexpectedError("加载源图失败", err404);
    expect(spy).not.toHaveBeenCalled();
  });

  it("500 真实失败：console.error 留痕（不静默吞成空态）", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {
      /* 静音测试期 console.error 输出 */
    });
    const err500 = new ApiError("server error", {
      kind: "http",
      httpStatus: 500,
    });
    logUnexpectedError("加载源图失败", err500);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy).toHaveBeenCalledWith("加载源图失败", err500);
  });

  it("网络/鉴权类失败（非 404 ApiError）：console.error 留痕", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {
      /* 静音测试期 console.error 输出 */
    });
    const netErr = new ApiError("network down", { kind: "network" });
    logUnexpectedError("加载文档版面 sidecar 失败", netErr);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("非 ApiError 的普通错误：console.error 留痕（不误判为 404）", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {
      /* 静音测试期 console.error 输出 */
    });
    logUnexpectedError("加载代码版面 sidecar 失败", new Error("boom"));
    expect(spy).toHaveBeenCalledTimes(1);
  });
});
