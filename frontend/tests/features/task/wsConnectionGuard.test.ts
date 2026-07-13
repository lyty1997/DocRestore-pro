// Copyright 2026 @lyty1997
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/**
 * #26.4 回归：useTaskRunner 的 per-connection 存活判定。
 *
 * 修复前 WS 事件只靠组件级 isMounted 守卫（仅卸载时 false），reset/取消任务后
 * 旧连接的 message/close 仍会 setProgresses / 跑 REST 确认，把 UI 拉回旧任务的
 * "处理失败"弹框、或用旧进度污染新任务界面。修复后按连接身份（wsRef===本连接）
 * 与 close 后 wsRef===undefined 判定，旧连接一律作废。
 */

import { describe, expect, it } from "vitest";

import {
  isConnectionLive,
  isPostCloseConfirmLive,
} from "../../../src/features/task/useTaskRunner";

// 用不同对象身份模拟不同 WS 连接（测试 mock，identity 比较即可）。
const wsA = {} as unknown as WebSocket;
const wsB = {} as unknown as WebSocket;
// 显式的"无连接"态：wsRef 被清空 / 尚未接管（避免直接传字面量 undefined）。
const noWs: WebSocket | undefined = undefined;

describe("isConnectionLive（open/message/close 守卫）", () => {
  it("已挂载且 wsRef 仍指向本连接 → 存活，处理事件", () => {
    expect(isConnectionLive(true, wsA, wsA)).toBe(true);
  });

  it("组件已卸载 → 作废（不处理事件）", () => {
    expect(isConnectionLive(false, wsA, wsA)).toBe(false);
  });

  it("新连接已把 wsRef 换走（wsRef!==本连接）→ 作废，旧连接不污染新任务", () => {
    expect(isConnectionLive(true, wsB, wsA)).toBe(false);
  });

  it("reset/cleanup 已清 wsRef（undefined）→ 作废", () => {
    expect(isConnectionLive(true, noWs, wsA)).toBe(false);
  });
});

describe("isPostCloseConfirmLive（close 后 REST 终态确认守卫）", () => {
  it("已挂载且 wsRef 仍为 undefined（本次 close 清空后无人接管）→ 存活", () => {
    expect(isPostCloseConfirmLive(true, noWs)).toBe(true);
  });

  it("组件已卸载 → 放弃，不用旧任务终态覆盖界面", () => {
    expect(isPostCloseConfirmLive(false, noWs)).toBe(false);
  });

  it("新任务已 connectWs 让 wsRef 重新赋值 → 放弃，不覆盖新任务界面", () => {
    expect(isPostCloseConfirmLive(true, wsB)).toBe(false);
  });
});
