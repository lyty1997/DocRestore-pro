/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modifications made after 2026-07-03 are proprietary.
 */

/**
 * 源图预览列表的锚点数据模型。
 */

export type SourceFileKind = "image" | "pdf" | "pptx";

export interface SourceImageListItem {
  readonly name: string;
  readonly pageKey: string;
  readonly kind: SourceFileKind;
}

export function imageNameToPageKey(name: string): string {
  return name.split("/").pop() ?? name;
}

export function imageNameToListItem(name: string): SourceImageListItem {
  return {
    name,
    pageKey: imageNameToPageKey(name),
    kind: "image",
  };
}
