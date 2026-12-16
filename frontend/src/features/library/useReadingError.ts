/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { createContext, useCallback, useContext, useEffect, useRef } from "react";

import { reason } from "../../api/library";

export type ReadingScope = "item" | "operation";

/** 单个后台操作不存在不能说明当前资料停读。实例核对失败则影响所有读取。 */
export function stopsReading(code: string, scope: ReadingScope = "item"): boolean {
  if (["STAGE_CLOSED", "STAGE_EXPIRED", "STAGE_RESTRICTED", "LIBRARY_NOT_FOUND"].includes(code)) {
    return scope === "item";
  }
  return [
    "LIBRARY_HEAD_UNCERTAIN", "LIBRARY_ID_MISMATCH", "LIBRARY_UNAVAILABLE",
    "LIBRARY_STORAGE_INVALID", "UNAUTHORIZED", "HTTP 401", "HTTP 403",
  ].includes(code);
}

export const StopReading = createContext<((code: string) => void) | undefined>(undefined);

/** 停读撤下整个在读面板，包括尚未完成的翻页。离开该项后不再影响新选择。 */
export function useReadingError(): (error: unknown, scope?: ReadingScope) => string {
  const stop = useContext(StopReading);
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  return useCallback((error: unknown, scope?: ReadingScope) => {
    const code = reason(error);
    if (active.current && stopsReading(code, scope)) stop?.(code);
    return code;
  }, [stop]);
}
