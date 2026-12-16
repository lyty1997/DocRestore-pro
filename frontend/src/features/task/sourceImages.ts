/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 任务源图与子文档的匹配逻辑。
 */

import { pageAnchors, prepareMarkdownBlocks, registeredPageLines } from "./protectedRegions";

export function extractPageNamesFromMarkdown(markdown: string): readonly string[] {
  const pages = new Set<string>();
  for (const { name } of pageAnchors(prepareMarkdownBlocks(markdown))) pages.add(name);
  return [...pages];
}

function getCandidateImagePrefixes(docDir: string | undefined): readonly string[] {
  if (docDir === undefined || docDir === "") return [""];
  const parts = docDir.split("/").filter((part) => part !== "");
  const prefixes: string[] = [];
  for (let i = parts.length; i > 0; i -= 1) {
    prefixes.push(`${parts.slice(0, i).join("/")}/`);
  }
  prefixes.push("");
  return prefixes;
}

/** 当前转换的分册目录就是输入目录。上级目录即使含同名照片也不属于本册。 */
export function registeredImagesForDoc(
  allImages: readonly string[],
  docDir: string | undefined,
  names: readonly string[],
): readonly string[] {
  const prefix = docDir ? docDir + "/" : "";
  const paths = new Set(names.filter((name) => !name.includes("/")).map((name) => prefix + name));
  return allImages.filter((image) => paths.has(image));
}

export function filterImagesForDoc(
  allImages: readonly string[],
  docDir: string | undefined,
  markdown = "",
  pageNames?: readonly string[],
): readonly string[] {
  if (pageNames !== undefined) {
    const names = registeredPageLines(markdown, pageNames).map((line) => line.name);
    return registeredImagesForDoc(allImages, docDir, names);
  }
  const pages = new Set(extractPageNamesFromMarkdown(markdown));
  // 历史输出可能多一层标题目录。按最近的直接含图目录确定输入，再匹配页名。
  for (const prefix of getCandidateImagePrefixes(docDir)) {
    const direct = allImages.filter(
      (image) => image.startsWith(prefix) && image.lastIndexOf("/") === prefix.length - 1,
    );
    if (direct.length > 0) {
      return pages.size === 0 ? direct : direct.filter(
        (image) => pages.has(image) || pages.has(image.slice(prefix.length)),
      );
    }
  }
  // 历史任务可以缺少分册字段，此时只按完整相对路径认领带标记的页。
  if (docDir !== undefined && docDir !== "") return [];
  return pages.size === 0 ? allImages : allImages.filter((image) => pages.has(image));
}
