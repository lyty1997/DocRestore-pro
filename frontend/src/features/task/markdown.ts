/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * Markdown 预处理：图片 URL 重写 + 非法 HTML 标签转义
 */

import { getAssetUrl } from "../../api/client";
import { mapImageTargets } from "./imageTargets";
import { prepareMarkdownBlocks, replacePageAnchors, transformOutsideCode } from "./protectedRegions";
import { imageNameToPageKey } from "./sourceImagePreview";

export { normalizeDisplayMath } from "./protectedRegions";

/**
 * OCR 输出中允许的 HTML 标签白名单。
 * 不在此列表中的 <xxx> 会被转义为 &lt;xxx&gt;，
 * 防止 rehype-raw 将 OCR 文本（如 <Select> <Exit>）解析为 HTML 元素导致渲染截断。
 */
const ALLOWED_TAG_RE =
  /^\/?\s*(?:div|img|table|colgroup|col|thead|tbody|tfoot|tr|td|th|br|hr|span|p|b|i|u|strong|em|sub|sup|ul|ol|li|a|code|pre|h[1-6]|blockquote)\b/i;

/**
 * 把后端 `PageDeduplicator.merge_all_pages` 插入的 `<!-- page: xxx.jpg -->`
 * 注释转成可定位的隐藏锚点，供左右同步滚动 hook 定位。
 *
 * - 注释本来在 rehype-raw 里会被丢弃，变成不可见节点
 * - 转成 `<span class="page-anchor" data-page="...">` 后既能被 querySelectorAll
 *   找到，也不会破坏视觉（CSS 里设零高度 / display:block）
 */
export function injectPageAnchors(text: string, pageNames?: readonly string[]): string {
  return replacePageAnchors(text, (name) => {
    const safe = imageNameToPageKey(name).replaceAll("&", "&amp;")
      .replaceAll('"', "&quot;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    return `<span class="page-anchor" data-page="${safe}"></span>`;
  }, pageNames);
}

/**
 * 转义非白名单 HTML 标签，保留合法的 OCR 产出标签。
 *
 * 跳过以下"受保护区间"，其中的 `<`、`>` 一律原样保留：
 * - 围栏代码块（```` ``` ````…```` ``` ````）与行内代码（`` `...` ``）：CommonMark 在代码
 *   上下文里按字面渲染、且**不解码** HTML 实体，若把 `#include <vector>` / `List<String>`
 *   转成 `&lt;...&gt;`，预览会显示字面 `&lt;vector&gt;`，与内容不符（#27）。由共享的
 *   `transformOutsideCode` 统一跳过代码区（与 #22 的公式占位复用同一份解析结果）。
 * - 数学公式区（`$$...$$` / `$...$`）：LaTeX 里的 `<`、`>`（如 `\langle`、不等式）
 *   不应被当成 HTML 标签转义。复用预览的公式解析器，保留跨行的行内不等式。
 *
 * 真正的 XSS 由后续 rehype-sanitize 兜底，本函数只负责渲染保真。
 */
export function escapeNonHtmlTags(text: string): string {
  return transformOutsideCode(text, (plain) => plain.replaceAll(
    /<([^>]*)>/gu,
    (match, inner: string) => ALLOWED_TAG_RE.test(inner) ? match : `&lt;${inner}&gt;`,
  ), { math: true });
}

/**
 * 先规范化块级公式再定位页界，避免紧贴正文的结束符被判为未闭合。
 * 其后处理图片引用及标签转义。
 */
export function preprocessMarkdown(
  markdown: string,
  taskId: string,
  docDir?: string,
  pageNames?: readonly string[],
): string {
  const withAnchors = injectPageAnchors(prepareMarkdownBlocks(markdown, pageNames), pageNames);
  const rewritten = rewriteImageUrls(withAnchors, taskId, docDir);
  return escapeNonHtmlTags(rewritten);
}

/** 改写已交付图片的地址，移除不可用的 OCR 中间产物。 */
export function rewriteImageUrls(
  markdown: string,
  taskId: string,
  docDir?: string,
): string {
  return imageUrls(markdown, taskId, docDir, true);
}

function imageUrls(
  markdown: string, taskId: string, docDir: string | undefined, preview: boolean,
): string {
  return mapImageTargets(markdown, (src, unquoted) => {
    if (preview && /^[^/]+_OCR\/images\//u.test(src)) return;
    if (!src.startsWith("images/")) return src;
    const url = getAssetUrl(taskId, src, docDir);
    return preview && unquoted ? `"${url}"` : url;
  });
}

/** 编辑器内保留未交付的中间图片标记，预览时才隐藏。 */
export function editorImagesToAssetUrls(
  markdown: string,
  taskId: string,
  docDir?: string,
): string {
  return imageUrls(markdown, taskId, docDir, false);
}

/** 保存前仅把本任务图片目标还原为相对路径，保留链接标题、普通文本和外链。 */
export function editorAssetUrlsToImages(
  markdown: string,
  taskId: string,
): string {
  const base = `/api/v1/tasks/${taskId}/assets/`;
  if (!markdown.includes(base)) return markdown;
  return mapImageTargets(markdown, (url) => {
    if (!url.startsWith(base)) return url;
    const path = url.split("?", 1)[0] ?? url;
    const index = path.lastIndexOf("/images/");
    return index === -1 ? url : path.slice(index + 1);
  }, { includeLinks: true });
}
