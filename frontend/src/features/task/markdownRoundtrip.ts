/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * Markdown ⇄ HTML 双向转换（供 Tiptap WYSIWYG 编辑器用）。
 *
 * - md → html：marked + GFM；HTML 注释 ``<!-- page: X -->`` 转成自定义
 *   ``<div data-page-anchor data-page="X">`` 块保留位置信息
 * - html → md：turndown + GFM；自定义 page-anchor 块还原为 HTML 注释
 *
 * 设计要点：
 *   - 拼好跨页内容再交给调用方映射图片，编辑器提交时还原原始路径
 *   - HTML 注释里 ``--`` 序列非法，所以 page 名称中的连字符用单个 ``-``
 */
import { marked, Renderer, type Tokens } from "marked";
import TurndownService from "turndown";
import { gfm } from "turndown-plugin-gfm";

import {
  MATH_DISPLAY_DATA,
  MATH_INLINE_DATA,
  MATH_LATEX_DATA,
} from "./mathNodes";
import { prepareMarkdownBlocks, renderMath, replacePageAnchors } from "./protectedRegions";

/** HTML 属性值转义（latex 进 data-latex 时；turndown 读出时 DOM 自动反转义）。 */
function escapeHtmlAttr(s: string): string {
  return escapeHtmlText(s).replaceAll('"', "&quot;");
}

/** 占位在 marked 解析前必须保持单行，公式内的空行会提前结束 HTML 块。 */
function escapeHtmlText(s: string): string {
  return s
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll("\r", "&#13;")
    .replaceAll("\n", "&#10;");
}

/**
 * 按与预览相同的语法保护 LaTeX。代码、链接、页标等 HTML 属性里的美元符号仍是字面量。
 * 占位元素用固定可见字符，避免 Turndown 丢弃空节点或 marked 把原文再解析成图片。
 * Tiptap 和 Turndown 只从 data-latex 读原文。
 */
function mathToPlaceholders(markdown: string): string {
  return renderMath(markdown, (source, display) => {
    const match = /^(\${1,2})(?!\$)([\s\S]+)\1[ \t]*$/u.exec(source);
    if (!match?.[1] || !match[2]) return;
    const body = display ? match[2].trim() : match[2];
    const latex = escapeHtmlAttr(body);
    // 块级令牌已经独占逻辑行。前面再补换行会把占位符移到引用或列表之外。
    return display
      ? `<div ${MATH_DISPLAY_DATA} data-latex="${latex}">∑</div>\n`
      : `<span ${MATH_INLINE_DATA}="${match[1]}" data-latex="${latex}">∑</span>`;
  });
}

/** Tiptap 的列表项要求首个节点是段落，否则首块会被移出整个列表。 */
class EditorRenderer extends Renderer {
  override listitem(item: Tokens.ListItem): string {
    return super.listitem(item).replace(
      /^<li>(?=\s*<(?:table|pre|blockquote|ul|ol|hr|h[1-4]|div)\b)/iu, "<li><p></p>",
    );
  }
}

/**
 * 把 markdown 转为可塞进 Tiptap 的 HTML。
 *
 * - GFM 语法（表格 / 删除线 / 任务列表）开启
 * - 同步模式（``async: false``）便于直接返回 string
 * - page anchor 注释转成自定义 div，让 Tiptap 当作 atom block 保留
 */
export function markdownToHtml(
  markdown: string, pageNames?: readonly string[], mapImages?: (md: string) => string,
): string {
  const withAnchorBlocks = replacePageAnchors(
    prepareMarkdownBlocks(markdown, pageNames),
    (name) => {
      const safe = escapeHtmlAttr(name);
      // div 必须含可见内容，否则 turndown 的 blank-detection 会把整个块
      // 当成空白丢掉，page-anchor rule 永远进不来。
      return `<div data-page-anchor data-page="${safe}">📄 ${safe}</div>\n`;
    },
    pageNames,
  );
  // 公式 → 占位元素（latex 进 data-latex），放在 marked 前，避免 marked 把
  // 公式里的 `_` `*` `\` 当 markdown 解析破坏 LaTeX。
  const withMath = mathToPlaceholders(mapImages?.(withAnchorBlocks) ?? withAnchorBlocks);
  return marked.parse(withMath, {
    gfm: true, breaks: false, async: false, renderer: new EditorRenderer(),
  });
}


/** 纯文本用默认代码块，真实图片和链接还要保留节点及相对地址。 */
export function isMediaPre(node: HTMLElement): boolean {
  return node.nodeName === "PRE" && node.querySelector("a[href], img[src]") !== null;
}

const FORMULA = `span[${MATH_INLINE_DATA}], div[${MATH_DISPLAY_DATA}]`;

function formulaText(node: HTMLElement): string {
  const source = node.getAttribute(MATH_LATEX_DATA) ?? "";
  // Turndown 为列表续行添加缩进时只识别 LF。
  const latex = node.closest("li") ? source.replaceAll(/\r(?!\n)/gu, "\n") : source;
  if (node.hasAttribute(MATH_DISPLAY_DATA)) return `\n$$\n${latex}\n$$\n`;
  const delimiter = node.getAttribute(MATH_INLINE_DATA) === "$$" ? "$$" : "$";
  return delimiter + latex + delimiter;
}

/** GFM 原样保留无表头的表格，会跳过内部节点的替换结果。只向副本写入文字。 */
function preservedBlock(node: HTMLElement): string {
  const block = node.cloneNode(true) as HTMLElement;
  for (const formula of block.querySelectorAll<HTMLElement>(FORMULA)) {
    formula.replaceWith(formulaText(formula));
  }
  return "\n\n" + block.outerHTML + "\n\n";
}

/** turndown 单例（带 GFM + 自定义 page-anchor 还原规则）。 */
let _turndown: TurndownService | undefined;

function getTurndown(): TurndownService {
  if (_turndown) return _turndown;
  const td = new TurndownService({
    headingStyle: "atx",          // # H1 风格（不是 setext）
    bulletListMarker: "-",
    codeBlockStyle: "fenced",
    fence: "```",
    emDelimiter: "*",
    strongDelimiter: "**",
    linkStyle: "inlined",
    keepReplacement: (_content, node) => preservedBlock(node),
  });
  td.use(gfm);
  td.addRule("blockquote", {
    filter: "blockquote",
    replacement: (content) => {
      // 只去掉 Turndown 包裹段落的换行。JS 的多行锚点还会切开 CRLF 和行内分隔符。
      let end = content.length;
      while (end > 0 && content[end - 1] === "\n") end--;
      const body = content.slice(0, end).replace(/^\n+/u, "");
      return "\n\n> " + body.replaceAll(/\r\n?|\n/gu, (eol) => eol + "> ") + "\n\n";
    },
  });
  td.addRule("mediaPre", {
    filter: isMediaPre,
    replacement: (_content, node) => preservedBlock(node),
  });

  // 自定义规则：page-anchor div → HTML 注释
  td.addRule("pageAnchor", {
    filter: (node: HTMLElement): boolean =>
      node.nodeName === "DIV"
      && node.dataset["pageAnchor"] !== undefined,
    replacement: (_content: string, node: Node): string => {
      const el = node as HTMLElement;
      const page = el.dataset["page"] ?? "";
      return `\n<!-- page: ${page} -->\n`;
    },
  });

  // 防止 turndown 把行内 HTML 注释（来自 OCR 的 source_pages 注释等）丢掉
  td.addRule("htmlComment", {
    filter: (node: Node): boolean => node.nodeType === Node.COMMENT_NODE,
    replacement: (_content: string, node: Node): string => {
      const text = (node as Comment).data;
      return `\n<!--${text}-->\n`;
    },
  });

  // 数学公式节点 → 还原 `$...$` / `$$...$$`：只读 data-latex 原文，
  // 不 turndown 其内部（避免 KaTeX/源码文本被转义破坏 LaTeX）。
  td.addRule("math", {
    filter: (node) => node.matches(FORMULA),
    replacement: (_content, node) => formulaText(node),
  });

  _turndown = td;
  return td;
}

/**
 * 把 Tiptap 输出的 HTML 转回 markdown。
 *
 * - GFM 表格 / 删除线
 * - 自定义 page-anchor div 还原为 ``<!-- page: X -->`` 注释
 * - 输出末尾保证有单个换行
 */
export function htmlToMarkdown(html: string): string {
  const md = getTurndown().turndown(html);
  return md.endsWith("\n") ? md : `${md}\n`;
}
