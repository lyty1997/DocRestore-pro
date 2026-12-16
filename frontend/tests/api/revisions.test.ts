/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { newKey, operation, readStage, retryCleanup, type Preview } from "../../src/api/library";
import { admit, choose, compare, readPage, type Entry } from "../../src/api/revisions";

afterEach(() => { vi.unstubAllGlobals(); });

function preview(): Preview {
  return {
    name: "合成", format: "markdown", operation_id: newKey(), stage_id: newKey(),
    state: "pending", state_version: 1, snapshot: newKey().repeat(2), policy_hash: newKey().repeat(2),
    published_at: "", expires_at: "", expiring: false, remind_at: "", remaining_seconds: 40,
    units: [{ ordinal: 0, assets: [], text: "不应发回", missing: [] }],
    decision: {
      origin: "unknown", check: "unknown", signals: [], policy: { version: 4, local_only: true },
      private_task: false,
    },
  };
}

describe("固定版本录入", () => {
  it("暂存预览、轮询、清理回执都必须属于请求的标识", async () => {
    const stamp = "2026-07-04T00:00:00Z";
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({
      ...preview(), published_at: stamp, expires_at: stamp, remind_at: stamp,
    })).mockResolvedValueOnce(Response.json({ operation_id: newKey(), state: "pending" }))
      .mockResolvedValueOnce(Response.json({ operation_id: newKey(), state: "deleted" }));
    vi.stubGlobal("fetch", fetch);
    await expect(readStage(newKey())).rejects.toThrow();
    await expect(operation(newKey())).rejects.toThrow();
    await expect(retryCleanup(newKey())).rejects.toThrow();
  });

  it("比较与确认共用同一选择，显式空清单和审批同文，不回传预览正文", async () => {
    const item = preview();
    const prior: Entry = {
      source_id: newKey(), current_revision_id: newKey(), name: "来源",
      created_at: "", jobs: [], collections: [],
    };
    const choice = choose(newKey(), item, [], [{ id: newKey(), version: 2, name: "集合" }], prior);
    const hashes = [newKey().repeat(2)];
    const key = newKey();
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ reuse: false, changed: ["quality"], same_hashes: hashes }))
      .mockResolvedValueOnce(Response.json({
        state: "admitted", source_id: prior.source_id, revision_id: newKey(),
        operation_id: item.operation_id, reused: false,
      }));
    vi.stubGlobal("fetch", fetch);
    const result = await compare(item.stage_id, choice);
    await admit(item, choice, result.same_hashes, key);
    expect(choice.expected_revision_id).toBe(prior.current_revision_id);
    expect(choice.retained_ids).toEqual([]);
    expect(choice.policy_version).toBe(4);
    expect(JSON.stringify(choice)).not.toContain("不应发回");
    expect(fetch).toHaveBeenNthCalledWith(1, expect.stringContaining("/comparison"), expect.objectContaining({
      body: JSON.stringify(choice),
    }));
    expect(fetch).toHaveBeenNthCalledWith(2, expect.stringContaining("/library-import"), expect.objectContaining({
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      body: JSON.stringify({ ...choice, confirmed: true, acknowledged_hashes: hashes }),
    }));
  });

  it("拒收别的暂存回执或错版页面", async () => {
    const item = preview();
    const choice = choose(newKey(), item, [], []);
    const target = { source_id: newKey(), revision_id: newKey() };
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({
      state: "admitted", ...target, reused: false, operation_id: newKey(),
    })).mockResolvedValueOnce(Response.json({
      ...target, revision_id: newKey(), current: true, units: [], blocks: [], next_cursor: newKey(),
      metadata: { name: "资料", format: "txt", quality: {}, decision: item.decision },
    }));
    vi.stubGlobal("fetch", fetch);
    await expect(admit(item, choice, [], newKey())).rejects.toThrow("INVALID_RECEIPT");
    await expect(readPage(target)).rejects.toThrow("INVALID_REVISION");
    await expect(readPage({ ...target, source_id: "../a" })).rejects.toThrow();
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
