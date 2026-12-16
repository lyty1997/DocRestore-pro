/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

/** 资料库工作台只走认证请求。预览和文件不经查询串传递凭据。 */
import { z } from "zod";

import { getAuthHeaders } from "./auth";
import { ApiError, handleResponse } from "./client";

const base = "/api/v1";
const id = z.string().regex(/^[a-f0-9]{32}$/u);
const hash = z.string().regex(/^[a-f0-9]{64}$/u);
const stamp = z.iso.datetime({ offset: true });
const previewState = z.enum(["pending", "exported", "isolated"]);
const time = {
  published_at: stamp,
  expires_at: stamp,
  remind_at: stamp,
  remaining_seconds: z.number().nonnegative(),
  expiring: z.boolean(),
};

export const groups = ["pending", "exported", "preparing", "isolated", "cleanup"] as const;
export type Group = typeof groups[number];

export const recordSchema = z.object({
  operation_id: id,
  state: z.enum(["preparing", "pending", "exported", "isolated", "failed",
    "expired", "discarding", "deleted", "admitted", "dismissed"]),
  ordinal: z.number().optional(),
  reason: z.string().nullable().optional(),
  retryable: z.boolean().optional(),
  stage_id: id.optional(),
  name: z.string().optional(),
  can_preview: z.boolean().optional(),
  expires_at: stamp.optional(),
  expiring: z.boolean().optional(),
  remaining_seconds: z.number().optional(),
  state_version: z.number().optional(),
});
export type LibraryItem = z.infer<typeof recordSchema>;

const ref = z.object({
  id, role: z.enum(["body", "original", "attachment", "comparison", "preview"]),
  size: z.number().int().nonnegative(), sha256: hash,
});
const material = z.object({
  name: z.string(), media_type: z.string(), ref, retainable: z.boolean(),
  requires_original: id.nullable(), comparison_kind: z.string().nullable(),
});
export { id as libraryKey, hash as digestSchema, material as materialSchema };
export type Material = z.infer<typeof material>;
const unit = z.object({
  ordinal: z.number().int(), text: z.string(), name: z.string().optional(),
  body: ref.optional(), assets: z.array(material).default([]),
  missing: z.array(z.string()).default([]),
  evidence: z.object({ precision: z.string().optional() }).optional(),
});
export const previewSchema = z.object({
  stage_id: id, operation_id: id, state: previewState,
  state_version: z.number().int(), snapshot: hash, policy_hash: hash, ...time,
  format: z.string(), name: z.string().optional(),
  decision: z.object({
    origin: z.string(), check: z.string(), signals: z.array(z.string()), private_task: z.boolean(),
    policy: z.object({ version: z.number(), local_only: z.boolean() }),
  }),
  units: z.array(unit).min(1),
  quality: z.object({
    warnings: z.array(z.object({
      code: z.string(), params: z.record(z.string(), z.union([z.string(), z.number()])),
    })).default([]),
    issues: z.array(z.object({ code: z.string() })).nullish(),
    gaps: z.array(z.object({ after_image: z.string(), filled: z.boolean() })).nullish(),
  }).optional(),
});
export type Preview = z.infer<typeof previewSchema>;

const listing = z.object({ items: z.array(recordSchema), next_cursor: id.nullable() });
export type StagePage = z.infer<typeof listing>;

const libraries = z.object({ libraries: z.array(z.object({ library_id: id })).length(1) });
const submitted = z.object({ operation_id: id });
const uploaded = z.object({ upload_id: id, policy_hash: hash });

export function newKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),
    (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function request(
  path: string, method = "GET", data?: unknown, key?: string,
): Promise<Response> {
  const headers = getAuthHeaders();
  if (key !== undefined) headers["Idempotency-Key"] = key;
  const form = data instanceof FormData;
  if (data !== undefined && !form) headers["Content-Type"] = "application/json";
  return fetch(base + path, {
    headers, method, cache: "no-store",
    ...(data === undefined ? {} : { body: form ? data : JSON.stringify(data) }),
  });
}

export async function libraryId(): Promise<string | undefined> {
  const response = await request("/libraries");
  if (response.status === 404) return undefined;
  const data = await handleResponse(response, libraries);
  return data.libraries[0]?.library_id;
}

export async function listStages(group: Group, cursor?: string): Promise<StagePage> {
  const query = new URLSearchParams({ group });
  if (cursor !== undefined) query.set("cursor", cursor);
  return handleResponse(await request("/staged-documents?" + query.toString()), listing);
}

export async function readStage(stage: string): Promise<Preview> {
  return handleResponse(await request("/staged-documents/" + id.parse(stage)),
    previewSchema.extend({ stage_id: z.literal(stage) }));
}

export async function submitStage(data: unknown, key: string): Promise<string> {
  const response = await request("/staged-documents", "POST", data, key);
  const result = await handleResponse(response, submitted);
  return result.operation_id;
}

export async function submitFile(file: File, encoding: string): Promise<z.infer<typeof uploaded>> {
  const form = new FormData();
  form.set("file", file);
  form.set("origin", "unknown");
  form.set("processing_policy", JSON.stringify({ local_only: true }));
  if (encoding !== "") form.set("encoding", encoding);
  return handleResponse(await request("/staged-uploads", "POST", form), uploaded);
}

export async function operation(op: string): Promise<LibraryItem> {
  return handleResponse(await request("/operations/" + id.parse(op)),
    recordSchema.extend({ operation_id: z.literal(op) }));
}

export async function discard(stage: string, key = newKey()): Promise<LibraryItem> {
  const response = await request("/staged-documents/" + id.parse(stage), "DELETE",
    undefined, key);
  return handleResponse(response, recordSchema);
}

export async function retryCleanup(op: string): Promise<LibraryItem> {
  const response = await request("/operations/" + id.parse(op) + "/cleanup", "POST");
  return handleResponse(response, recordSchema.extend({ operation_id: z.literal(op) }));
}

export async function dismiss(op: string): Promise<void> {
  const response = await request("/operations/" + id.parse(op), "DELETE");
  if (!response.ok) await handleResponse(response, z.unknown());
}

export async function saveDownload(response: Response): Promise<void> {
  if (!response.ok) await handleResponse(response, z.never());
  const content = response.headers.get("content-disposition") ?? "";
  const file = /filename\*=UTF-8''([^;]+)/iu.exec(content)?.[1];
  if (file === undefined) throw new Error("INVALID_DOWNLOAD");
  const link = document.createElement("a");
  link.download = decodeURIComponent(file).replaceAll(/[/\\]/gu, "_");
  link.href = URL.createObjectURL(await response.blob());
  try {
    link.click();
  } finally {
    URL.revokeObjectURL(link.href);
  }
}

export async function exportStage(stage: string): Promise<void> {
  await saveDownload(await request("/staged-documents/" + id.parse(stage) + "/exports",
    "POST", undefined, newKey()));
}

export async function downloadAsset(stage: string, assetId: string): Promise<void> {
  const path = "/staged-documents/" + id.parse(stage) + "/assets/" + id.parse(assetId);
  await saveDownload(await request(path));
}

/** UI 只展示稳定错误码，不把请求或校验异常直接呈现给用户。 */
export function reason(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code) return error.code;
    if (error.httpStatus !== undefined) return "HTTP " + String(error.httpStatus);
    if (error.kind === "parse") return "INVALID_RESPONSE";
  }
  if (error instanceof z.ZodError) return "INVALID_RESPONSE";
  return "NETWORK_ERROR";
}

export function canRetrySubmission(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.httpStatus === undefined) return true;
  return error.httpStatus >= 500 || [408, 425, 429].includes(error.httpStatus);
}

/** 只在连接中断或临时网关错误时保留已读页面。服务明确拒读时立即撤下。 */
export function canKeepPage(error: unknown): boolean {
  return error instanceof TypeError || (error instanceof ApiError &&
    error.kind === "http" && !error.code && canRetrySubmission(error));
}
