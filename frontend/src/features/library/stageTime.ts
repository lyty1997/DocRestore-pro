/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { listStages, type Group, type LibraryItem, type StagePage } from "../../api/library";

export const DAY_MS = 86_400_000;

// 系统时间能反映设备休眠，单调时钟不受系统时间回拨影响。
export interface Instant {
  readonly wall: number;
  readonly monotonic: number;
}

export function now(): Instant {
  return { wall: Date.now(), monotonic: performance.now() };
}

export function until(start: Instant, ms: number): Instant {
  return { wall: start.wall + ms, monotonic: start.monotonic + ms };
}

export function remainingMs(end: Instant, current: Instant): number {
  return Math.min(end.wall - current.wall, end.monotonic - current.monotonic);
}

/** 先检查临期提醒，再检查到期。默认 30 天长于浏览器的单次计时上限。 */
export function nextCheck(ms: number): number {
  return Math.ceil(Math.min(ms > DAY_MS ? ms - DAY_MS : ms, 2_000_000_000));
}

export function onResume(check: () => void): () => void {
  const visible = (): void => { if (!document.hidden) check(); };
  globalThis.addEventListener("focus", check);
  document.addEventListener("visibilitychange", visible);
  return () => {
    globalThis.removeEventListener("focus", check);
    document.removeEventListener("visibilitychange", visible);
  };
}

export interface TimedPage extends StagePage {
  items: (LibraryItem & { deadline?: Instant })[];
}

/** 每页的剩余秒数来自各自的请求，合并分页不能共用接收时间。 */
export async function stagePage(group: Group, cursor?: string): Promise<TimedPage> {
  const start = now();
  const page = await listStages(group, cursor);
  return { ...page, items: page.items.map((row) => row.remaining_seconds === undefined
    ? row : { ...row, deadline: until(start, row.remaining_seconds * 1000) }) };
}

export function currentPage(page: TimedPage): TimedPage {
  const current = now();
  const items: TimedPage["items"] = [];
  for (const row of page.items) {
    if (!row.deadline) { items.push(row); continue; }
    const ms = remainingMs(row.deadline, current);
    if (ms > 0) items.push({
      ...row, deadline: until(current, ms), remaining_seconds: ms / 1000,
      expiring: ms <= DAY_MS || row.expiring === true,
    });
  }
  return { ...page, items };
}

/** 整份清单只设一个定时器，断网时也按分钟更新显示。 */
export function watchPage(page: TimedPage, check: () => void): (() => void) | undefined {
  const current = now();
  let delay = Infinity;
  for (const row of page.items) {
    if (row.deadline) delay = Math.min(delay, nextCheck(remainingMs(row.deadline, current)));
  }
  if (!Number.isFinite(delay)) return;
  const timer = globalThis.setTimeout(check, Math.min(delay, 60_000));
  const stop = onResume(check);
  return () => { globalThis.clearTimeout(timer); stop(); };
}
