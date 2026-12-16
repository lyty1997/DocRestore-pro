/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

/** 对比和确认发送同一清单。读回仅按固定版本及关联单元、材料标识寻址。 */
import { z } from "zod";

import { handleResponse } from "./client";
import {
  digestSchema, libraryKey as id, materialSchema, previewSchema, request, saveDownload,
  type Material, type Preview,
} from "./library";

const jobSchema = z.object({
  kind: z.enum(["fulltext", "suggestion", "vector"]),
  state: z.enum(["waiting", "claimed", "complete", "failed"]),
  attempt: z.number().int(), reason: z.string().nullable(),
});
const sourceSchema = z.object({
  source_id: id, current_revision_id: id, name: z.string(), created_at: z.iso.datetime(),
  jobs: z.array(jobSchema), collections: z.array(id),
});
const collectionSchema = z.object({ id, name: z.string(), version: z.number().int().positive() });
const entriesSchema = z.object({
  items: z.array(sourceSchema), collections: z.array(collectionSchema), next_cursor: id.nullable(),
});
export type Entry = z.infer<typeof sourceSchema>;
export type Entries = z.infer<typeof entriesSchema>;

const metadata = z.object({
  name: z.string(), format: z.string(),
  quality: previewSchema.shape.quality.unwrap(), decision: previewSchema.shape.decision,
});
const sourceDetails = sourceSchema.extend({
  metadata,
  revisions: z.array(z.object({ revision_id: id, created_at: z.iso.datetime(), parent: id.nullable() })).min(1),
});
export type SourceDetails = z.infer<typeof sourceDetails>;
const span = z.object({
  start: z.number().int().nonnegative(), end: z.number().int().nonnegative(),
  first_line: z.number().int().positive(), last_line: z.number().int().positive(),
});
const unitSchema = z.object({
  unit_id: id, ordinal: z.number().int(), name: z.string(), missing: z.array(z.string()),
  assets: z.array(materialSchema), evidence: z.object({ precision: z.string().optional() }),
});
const table = z.object({
  cells: z.array(z.object({
    number: z.number().int(), row: z.number().int(), column: z.number().int(),
    headers: z.array(z.number().int()), row_keys: z.array(z.number().int()),
  })),
});
const blockSchema = z.object({
  block_id: id, unit_id: id, parent_id: id.nullable(), text: z.string(), kind: z.string(),
  span, table: table.nullable(), reason: z.string().nullable(), position: z.number().int(),
  anchors: z.array(z.object({
    anchor_id: id, kind: z.enum(["text", "candidate", "line_box", "file_line",
      "cell", "formula", "footnote", "attachment"]), span,
    detail: z.object({
      page: z.string().optional(), number: z.number().int().optional(),
      bbox: z.array(z.number()).length(4).optional(), name: z.string().optional(),
    }),
  })),
});
const pageSchema = z.object({
  source_id: id, revision_id: id, current: z.boolean(), metadata,
  units: z.array(unitSchema), blocks: z.array(blockSchema), next_cursor: id.nullable(),
});
export type ReadingPage = z.infer<typeof pageSchema>;

const changes = z.object({
  reuse: z.boolean(), changed: z.array(z.enum([
    "format", "body", "materials", "missing", "quality", "evidence", "policy", "check",
  ])), same_hashes: z.array(digestSchema),
});
export type Comparison = z.infer<typeof changes>;
const receipt = z.object({
  state: z.literal("admitted"), source_id: id, revision_id: id, reused: z.boolean(), operation_id: id,
});
export type Receipt = z.infer<typeof receipt>;
export type Target = Pick<Receipt, "source_id" | "revision_id">;
export interface Admission {
  readonly item: Pick<Preview, "stage_id" | "operation_id">;
  readonly choice: Choice;
  readonly hashes: string[];
  readonly key: string;
}

export interface Choice {
  readonly library_id: string;
  readonly snapshot: string;
  readonly policy_hash: string;
  readonly policy_version: number;
  readonly state_version: number;
  readonly retained_ids: string[];
  readonly collections: { id: string; version: number }[];
  readonly intent: "new" | "append";
  readonly source_id?: string;
  readonly expected_revision_id?: string;
}

export function choose(
  library: string, item: Preview, retained: string[], collections: Entries["collections"],
  prior?: Entry,
): Choice {
  return {
    library_id: library, snapshot: item.snapshot, policy_hash: item.policy_hash,
    policy_version: item.decision.policy.version, state_version: item.state_version,
    retained_ids: retained, collections: collections.map(({ id, version }) => ({ id, version })),
    ...(prior ? {
      intent: "append", source_id: prior.source_id, expected_revision_id: prior.current_revision_id,
    } : { intent: "new" }),
  };
}

export async function compare(stage: string, choice: Choice): Promise<Comparison> {
  const path = "/staged-documents/" + id.parse(stage) + "/comparison";
  return handleResponse(await request(path, "POST", choice), changes);
}

export async function admit(
  item: Admission["item"], choice: Choice, hashes: string[], key: string,
): Promise<Receipt> {
  const path = "/staged-documents/" + id.parse(item.stage_id) + "/library-import";
  const granted = { ...choice, confirmed: true, acknowledged_hashes: hashes };
  const result = await handleResponse(await request(path, "POST", granted, key), receipt);
  if (result.operation_id !== item.operation_id ||
    (choice.intent === "append" && choice.source_id !== result.source_id)) {
    throw new Error("INVALID_RECEIPT");
  }
  return result;
}

export async function entries(library: string, cursor?: string): Promise<Entries> {
  const path = "/libraries/" + id.parse(library) + "/entries" + (cursor ? "?cursor=" + id.parse(cursor) : "");
  return handleResponse(await request(path), entriesSchema);
}

export async function sourceInfo(source: string): Promise<SourceDetails> {
  const result = await handleResponse(await request("/sources/" + id.parse(source)), sourceDetails);
  if (result.source_id !== source) throw new Error("INVALID_SOURCE");
  return result;
}

function base(target: Target): string {
  return "/sources/" + id.parse(target.source_id) + "/revisions/" + id.parse(target.revision_id);
}

export async function readPage(target: Target, cursor?: string): Promise<ReadingPage> {
  const path = base(target) + "/blocks" + (cursor ? "?cursor=" + id.parse(cursor) : "");
  const result = await handleResponse(await request(path), pageSchema);
  if (result.source_id !== target.source_id || result.revision_id !== target.revision_id ||
    result.blocks.some((b) => !result.units.some((unit) => unit.unit_id === b.unit_id))) {
    throw new Error("INVALID_REVISION");
  }
  return result;
}

export async function downloadMaterial(target: Target, asset: Material): Promise<void> {
  const path = base(target) + "/assets/" + id.parse(asset.ref.id) + "?role=" + asset.ref.role;
  await saveDownload(await request(path));
}

const removed = z.object({
  state: z.enum(["stopped", "cleaning", "deleted"]),
  source_id: id, operation_id: id, retryable: z.boolean(),
  visibility_version: z.number().int(), stopped_at: z.iso.datetime(),
  pending_objects: z.number().int(), shared_objects: z.number().int(), reason: z.string().nullable(),
});
export type Removal = z.infer<typeof removed>;

export async function deleteSource(target: Target, key: string): Promise<Removal> {
  const path = "/sources/" + id.parse(target.source_id) +
    "?expected_revision_id=" + id.parse(target.revision_id);
  const result = await handleResponse(await request(path, "DELETE", undefined, key), removed);
  if (result.source_id !== target.source_id) throw new Error("INVALID_RECEIPT");
  return result;
}

export async function pendingRemovals(library: string): Promise<Removal[]> {
  const path = "/libraries/" + id.parse(library) + "/removals";
  const response = await handleResponse(await request(path), z.object({ items: z.array(removed) }));
  return response.items;
}

export async function retryRemoval(operation: string): Promise<Removal> {
  const path = "/operations/" + id.parse(operation) + "/cleanup";
  const result = await handleResponse(await request(path, "POST"), removed);
  if (result.operation_id !== operation) throw new Error("INVALID_RECEIPT");
  return result;
}

export async function reindex(target: Target, key: string): Promise<void> {
  const path = "/sources/" + id.parse(target.source_id) + "/reindex";
  const response = await request(path, "POST", { expected_revision_id: id.parse(target.revision_id) }, key);
  await handleResponse(response, z.object({
    state: z.literal("waiting"), revision_id: z.literal(target.revision_id), generation: z.number().int(),
  }));
}

const backupSchema = z.object({
  backup_id: id, checkpoint: z.number().int().nonnegative(),
  sources: z.number().int().nonnegative(), revisions: z.number().int().nonnegative(),
  objects: z.number().int().nonnegative(),
});
export type Backup = z.infer<typeof backupSchema>;

export async function createBackup(library: string): Promise<Backup> {
  const path = "/libraries/" + id.parse(library) + "/backups";
  return handleResponse(await request(path, "POST", { formal_only: true }), backupSchema);
}
