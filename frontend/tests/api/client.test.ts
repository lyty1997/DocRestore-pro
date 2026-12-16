/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 上传预览图 URL 构造（#47）：token 模式下必须带 ?token=，否则 <img> 请求全 401。
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { clearApiToken, saveApiToken } from "../../src/api/auth";
import {
  createTask,
  detectCropBoxes,
  getAuthInfo,
  getOcrStatus,
  getProcessedImageUrl,
  getTaskCodeLayout,
  getTaskLayout,
  getUploadFileUrl,
  updateResultMarkdown,
  warmupOcrEngine,
} from "../../src/api/client";

afterEach(() => {
  clearApiToken();
  vi.unstubAllGlobals();
});

describe("createTask", () => {
  it("把文档自动裁剪开关写入 OCR 请求体", async () => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        Response.json(
          { task_id: "task-1", status: "pending" },
          { status: 200 },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await createTask({
      image_dir: "/tmp/images",
      ocr: {
        model: "paddle-ocr/ppocr-v4",
        enable_content_crop: false,
      },
    });

    const requestInit = fetchMock.mock.calls[0]?.[1];
    expect(requestInit?.body).toBe(
      JSON.stringify({
        image_dir: "/tmp/images",
        ocr: {
          model: "paddle-ocr/ppocr-v4",
          enable_content_crop: false,
        },
      }),
    );
  });

  it("把代码分栏二次 OCR 开关写入代码配置", async () => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        Response.json(
          { task_id: "task-code", status: "pending" },
          { status: 200 },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await createTask({
      image_dir: "/tmp/code-images",
      code: { enable: true, secondary_column_ocr: false },
    });

    expect(fetchMock.mock.calls[0]?.[1]?.body).toBe(
      JSON.stringify({
        image_dir: "/tmp/code-images",
        code: { enable: true, secondary_column_ocr: false },
      }),
    );
  });

  it.each([undefined, 0, 0.2])("PPT 透视矫正和顶边扩展 %s 写入同一请求", async (ratio) => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        Response.json(
          { task_id: "task-ppt", status: "pending" },
          { status: 200 },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await createTask({
      image_dir: "/tmp/ppt-images",
      ppt: { enable: true, rectify: ratio !== undefined, rectify_top_extend_ratio: ratio },
    });

    expect(fetchMock.mock.calls[0]?.[1]?.body).toBe(
      JSON.stringify({
        image_dir: "/tmp/ppt-images",
        ppt: { enable: true, rectify: ratio !== undefined, rectify_top_extend_ratio: ratio },
      }),
    );
  });
});

it("保留服务端回写的成稿和本册页名", async () => {
  const receipt = { task_id: "task", markdown: "提示\n\n正文", page_names: ["page.png"] };
  vi.stubGlobal("fetch", vi.fn(() => Response.json(receipt)));
  expect(await updateResultMarkdown("task", 0, "正文")).toEqual(receipt);
});

describe("detectCropBoxes", () => {
  it("suggest=false 时请求服务端只列图片与尺寸", async () => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        Response.json({ images: [] }, { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await detectCropBoxes("/tmp/code-images", false);

    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/crop/detect");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        image_dir: "/tmp/code-images",
        suggest: false,
      }),
    });
  });
});

describe("getUploadFileUrl", () => {
  it("无 token 时返回纯路径（无鉴权模式不变）", () => {
    clearApiToken();
    expect(getUploadFileUrl("s1", "f1")).toBe(
      "/api/v1/uploads/s1/files/f1",
    );
  });

  it("有 token 时附加 ?token= 供 <img> 鉴权", () => {
    saveApiToken("tok123");
    expect(getUploadFileUrl("s1", "f1")).toBe(
      "/api/v1/uploads/s1/files/f1?token=tok123",
    );
  });
});

describe("getProcessedImageUrl", () => {
  it("按原图名构造 processed-image URL（无 token、无 docDir）", () => {
    clearApiToken();
    const url = getProcessedImageUrl("t1", "IMG_0001.jpg");
    expect(url).toContain("/api/v1/tasks/t1/processed-image?");
    expect(url).toContain("name=IMG_0001.jpg");
    expect(url).not.toContain("doc_dir");
  });

  it("带 docDir → 透传 doc_dir 查询参数", () => {
    clearApiToken();
    const url = getProcessedImageUrl("t1", "IMG_0001.jpg", "subA");
    expect(url).toContain("name=IMG_0001.jpg");
    expect(url).toContain("doc_dir=subA");
  });

  it("有 token → 附加 token 供 <img> 鉴权", () => {
    saveApiToken("tok123");
    expect(getProcessedImageUrl("t1", "IMG_0001.jpg")).toContain(
      "token=tok123",
    );
  });
});

describe("getTaskLayout", () => {
  it("404（无 sidecar）→ undefined，不抛错、不弹错误", async () => {
    const fetchMock = vi.fn(
      () => new Response("", { status: 404 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(getTaskLayout("t1")).resolves.toBeUndefined();
  });

  it("200 → zod 解析后的 LayoutPayload（bbox 四元、image_size 二元）", async () => {
    const payload = {
      pages: [
        {
          filename: "IMG_0001.jpg",
          image_size: [3024, 4032],
          blocks: [
            { bbox: [120, 88, 2900, 240], label: "text", index: 0, text: "第一章" },
          ],
        },
      ],
    };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await getTaskLayout("t1");
    expect(result?.pages[0]?.filename).toBe("IMG_0001.jpg");
    expect(result?.pages[0]?.image_size).toEqual([3024, 4032]);
    expect(result?.pages[0]?.blocks[0]?.bbox).toEqual([120, 88, 2900, 240]);
  });

  it("docDir 经 query 透传并 URL 编码", async () => {
    const fetchMock = vi.fn(
      (_url: string) => new Response("", { status: 404 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getTaskLayout("t1", "sub dir/a");
    const calledUrl = fetchMock.mock.calls[0]?.[0];
    expect(calledUrl).toContain("/tasks/t1/layout?doc_dir=sub%20dir%2Fa");
  });
});

describe("getTaskCodeLayout", () => {
  it("404（无 sidecar）→ undefined，不抛错、不弹错误", async () => {
    const fetchMock = vi.fn(() => new Response("", { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getTaskCodeLayout("t1")).resolves.toBeUndefined();
  });

  it("200 → zod 解析后的 CodeLayoutPayload（line_no/page/bbox 四元）", async () => {
    const payload = {
      files: [
        {
          path: "app/foo.py",
          lines: [
            { line_no: 1, page: "page0001.col0", bbox: [10, 20, 200, 40] },
          ],
        },
      ],
    };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await getTaskCodeLayout("t1");
    expect(result?.files[0]?.path).toBe("app/foo.py");
    expect(result?.files[0]?.lines[0]?.line_no).toBe(1);
    expect(result?.files[0]?.lines[0]?.page).toBe("page0001.col0");
    expect(result?.files[0]?.lines[0]?.bbox).toEqual([10, 20, 200, 40]);
  });

  it("docDir 经 query 透传并 URL 编码", async () => {
    const fetchMock = vi.fn(
      (_url: string) => new Response("", { status: 404 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getTaskCodeLayout("t1", "sub dir/a");
    const calledUrl = fetchMock.mock.calls[0]?.[0];
    expect(calledUrl).toContain("/tasks/t1/code-layout?doc_dir=sub%20dir%2Fa");
  });
});

describe("getAuthInfo", () => {
  it("200 → zod 解析后的 { auth_required, token_source }", async () => {
    const payload = { auth_required: true, token_source: "device_file" };
    const fetchMock = vi.fn(
      (_url: string) => Response.json(payload, { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await getAuthInfo();
    expect(result.auth_required).toBe(true);
    expect(result.token_source).toBe("device_file");
    // 打到免鉴权公共端点
    const calledUrl = fetchMock.mock.calls[0]?.[0];
    expect(calledUrl).toBe("/api/v1/auth/info");
  });

  it("insecure 模式 → auth_required=false", async () => {
    const payload = { auth_required: false, token_source: "insecure" };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await getAuthInfo();
    expect(result.auth_required).toBe(false);
    expect(result.token_source).toBe("insecure");
  });

  it("非法 token_source → zod 拒绝（运行时校验生效）", async () => {
    const payload = { auth_required: true, token_source: "bogus" };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getAuthInfo()).rejects.toThrow();
  });
});

describe("OCR engine APIs", () => {
  it("status 缺稳定 OCR 能力字段时拒绝解析", async () => {
    const payload = {
      current_model: "paddle-ocr/ppocr-v4",
      current_gpu: "0",
      is_ready: true,
      is_switching: false,
    };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getOcrStatus()).rejects.toThrow();
  });

  it("解析 production canonical 默认模型与 provider 能力", async () => {
    const payload = {
      current_model: "paddle-ocr/docrestore-paddle-suite",
      default_model: "paddle-ocr/docrestore-paddle-suite",
      available_providers: ["paddle-ocr"],
      current_gpu: "0",
      is_ready: true,
      is_switching: false,
    };
    const fetchMock = vi.fn(() => Response.json(payload, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await getOcrStatus();
    expect(result.default_model).toBe(
      "paddle-ocr/docrestore-paddle-suite",
    );
    expect(result.available_providers).toEqual(["paddle-ocr"]);
  });

  it("预热请求显式携带曲面矫正开关", async () => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        Response.json({ status: "ready", message: "" }, { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await warmupOcrEngine(
      "paddle-ocr/ppocr-v4",
      "1",
      true,
      "structure",
    );

    const requestInit = fetchMock.mock.calls[0]?.[1];
    expect(requestInit?.body).toBe(
      JSON.stringify({
        model: "paddle-ocr/ppocr-v4",
        paddle_use_doc_unwarping: true,
        gpu_id: "1",
        paddle_pipeline: "structure",
      }),
    );
  });
});
