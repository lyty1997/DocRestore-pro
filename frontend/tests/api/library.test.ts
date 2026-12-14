/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { clearApiToken, saveApiToken } from "../../src/api/auth";
import { createBackup } from "../../src/api/revisions";
import {
  discard, exportStage, libraryId, listStages, newKey, previewSchema, submitStage,
} from "../../src/api/library";

afterEach(() => {
  vi.unstubAllGlobals();
  clearApiToken();
});

describe("资料库工作台契约", () => {
  it("备份明确只含正式库，拒绝无效检查点", async () => {
    const id = newKey();
    const reply = { backup_id: newKey(), sources: 1, revisions: 2, objects: 3, checkpoint: 0 };
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(reply, { status: 201 }))
      .mockResolvedValueOnce(Response.json({ ...reply, checkpoint: -1 }));
    vi.stubGlobal("fetch", fetch);
    await expect(createBackup(id)).resolves.toEqual(reply);
    expect(fetch).toHaveBeenCalledWith("/api/v1/libraries/" + id + "/backups", {
      method: "POST", cache: "no-store", body: JSON.stringify({ formal_only: true }),
      headers: { "Content-Type": "application/json" },
    });
    await expect(createBackup(id)).rejects.toThrow();
  });

  it("按服务开关显示入口，服务错误不能伪装成模块关闭", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response("", { status: 404 }))
      .mockResolvedValueOnce(new Response("", { status: 503 }));
    vi.stubGlobal("fetch", fetch);
    await expect(libraryId()).resolves.toBeUndefined();
    await expect(libraryId()).rejects.toMatchObject({ httpStatus: 503 });
  });

  it("分页只携带组名和游标，使用认证头并禁止缓存", async () => {
    const value = newKey();
    saveApiToken(value);
    const fetch = vi.fn().mockResolvedValue(Response.json({ items: [], next_cursor: newKey() }));
    vi.stubGlobal("fetch", fetch);
    await listStages("isolated", "b &");
    expect(fetch).toHaveBeenCalledWith("/api/v1/staged-documents?group=isolated&cursor=b+%26", {
      method: "GET", cache: "no-store", headers: { Authorization: "Bearer " + value },
    });
  });

  it("提交带独立操作键，过期原件不可下载", async () => {
    const operation = newKey();
    const key = newKey();
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ operation_id: operation }, { status: 202 }))
      .mockResolvedValueOnce(Response.json({ code: "STAGE_EXPIRED" }, { status: 410 }));
    vi.stubGlobal("fetch", fetch);
    await expect(submitStage({ kind: "text" }, key)).resolves.toBe(operation);
    expect(fetch).toHaveBeenCalledWith("/api/v1/staged-documents", {
      method: "POST", cache: "no-store", body: JSON.stringify({ kind: "text" }),
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    });
    await expect(exportStage(newKey())).rejects.toMatchObject({ code: "STAGE_EXPIRED" });
  });

  it("拒绝无单元或版本的响应以及带目录的标识", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    await expect(discard("../" + newKey())).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled();
    expect(previewSchema.safeParse({ state: "pending" }).success).toBe(false);
  });
});
