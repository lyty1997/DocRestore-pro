/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { parse, postprocess, preprocess } from "micromark";
import { gfm } from "micromark-extension-gfm";
import { math } from "micromark-extension-math";

import { inlineMath } from "./inlineMath";

// HTML 片段里的注释和带引号的属性值可能含有同形标签，表格和插图都须整段消费。
export const HTML_TAG = /<!--[\s\S]*?-->|<\/?[a-z][\w:-]*(?:"[^"]*"|'[^']*'|[^<>"'])*>/giu;

export function markdownEvents(
  text: string, options: { math?: boolean | "inline" } = {},
): ReturnType<typeof postprocess> {
  const chunks = preprocess()(text, undefined, true);
  const extensions = [gfm()];
  if (options.math) {
    const display = math({ singleDollarTextMath: false });
    extensions.push(options.math === "inline" ? { text: display.text } : display, inlineMath);
  }
  return postprocess(parse({ extensions }).document().write(chunks));
}

const TABLE_START = /^[ \t]*<table(?=[\s>])/iu;

/** 从独立表格闭合后的下一行恢复 Markdown。只给渲染副本补空行，保留引用层级。 */
export function separateTableBlocks(text: string): string {
  if (!/<\/table\s*>/iu.test(text)) return text;
  const breaks: { at: number; insert: string; offset: number }[] = [];
  let added = 0;
  let depth = 0;
  let previous = 0;
  const literal: string[] = [];
  for (const [event, token] of markdownEvents(text, { math: true })) {
    if (event !== "enter" || token.type !== "htmlFlow") continue;
    const start = token.start.offset;
    const raw = text.slice(start, token.end.offset);
    // 只有相邻的 HTML 块能接续跨页表格。正文或围栏会打断先前未完成的表格。
    const opening = TABLE_START.test(raw);
    if (depth === 0 || opening || !/^[ \t>\r\n]*$/u.test(text.slice(previous, start))) {
      depth = 0;
      literal.length = 0;
      if (!opening) continue;
    }
    previous = token.end.offset;
    let line = start;
    while (line > 0 && text[line - 1] !== "\n" && text[line - 1] !== "\r") line--;
    const quote = text.slice(line, start).replaceAll(/[^\t >]/gu, " ").trimEnd();
    for (const tag of raw.matchAll(HTML_TAG)) {
      const protectedTag = /^<(\/?)(code|pre|textarea|template|title|script|style)\b/iu.exec(tag[0]);
      if (protectedTag?.[2]) {
        const name = protectedTag[2].toLowerCase();
        if (!protectedTag[1]) literal.push(name);
        else if (literal.at(-1) === name) literal.pop();
        continue;
      }
      if (literal.length > 0) continue;
      if (TABLE_START.test(tag[0])) depth++;
      if (depth === 0 || !/^<\/table\s*>$/iu.test(tag[0])) continue;
      depth--;
      if (depth > 0) continue;
      const end = tag.index + tag[0].length;
      const next = /^([ \t]*)(\r\n?|\n)/u.exec(raw.slice(end));
      if (!next?.[2]) continue;
      const at = start + end + (next[1]?.length ?? 0);
      const insert = next[2] + quote;
      breaks.push({ at, insert, offset: at + added });
      added += insert.length;
    }
  }
  if (breaks.length === 0) return text;
  function separated(ends?: Set<number>): string {
    const pieces: string[] = [];
    let from = 0;
    for (const { at, insert, offset } of breaks) {
      if (ends && !ends.has(offset)) continue;
      pieces.push(text.slice(from, at), insert);
      from = at;
    }
    return pieces.join("") + text.slice(from);
  }
  if (breaks.length === 1) return separated();
  // 前一个边界生效后，后面的同形表格可能落在围栏示例里。按切分后的块再核实。
  const probe = separated();
  const ends = new Set<number>();
  for (const [event, token] of markdownEvents(probe, { math: true })) {
    if (event === "enter" && token.type === "htmlFlow") {
      ends.add(token.end.offset);
    }
  }
  return separated(ends);
}

/** 以原文偏移保护代码和链接目标，按需同时保护已规范化的公式。 */
export function transformOutsideCode(
  text: string,
  transform: (plainSegment: string) => string,
  options: { math?: boolean; links?: boolean } = {},
): string {
  if (!(options.math && text.includes("$")) && !/[`~\t]| {4}/u.test(text)
    && (options.links === false || !/\]\(|\]:/u.test(text))) {
    return transform(text);
  }
  const parts: string[] = [];
  let cursor = 0;
  for (const [event, token] of markdownEvents(text, options)) {
    if (event !== "enter" || token.start.offset < cursor) continue;
    if (token.type === "codeText" || token.type === "codeFenced"
      || token.type === "codeIndented" || (options.links !== false
        && (token.type === "resourceDestination" || token.type === "definitionDestination"))
      || token.type === "mathFlow" || token.type === "mathText") {
      parts.push(transform(text.slice(cursor, token.start.offset)),
        text.slice(token.start.offset, token.end.offset));
      cursor = token.end.offset;
    }
  }
  return parts.join("") + transform(text.slice(cursor));
}

/** 先认出整块公式，其中的图片示例不能在目标地址处截断公式。 */
function transformDisplayMath(
  text: string, replace: (block: string, body: string) => string,
): string {
  if (!text.includes("$$")) return text;
  return transformOutsideCode(text, (plain) => plain.replaceAll(
    /(?<![^\r\n])[ \t]*\$\$[ \t]*([\s\S]*?)[ \t]*\$\$[ \t]*(?=[\r\n]|$)/gu, replace,
  ), { links: false });
}

/** 图片解析使用等长副本，保留换行和原文 UTF-16 偏移，避免改变编辑草稿。 */
export function maskDisplayMath(text: string): string {
  return transformDisplayMath(text, (block) =>
    block.replaceAll(/[^\r\n]+/gu, (line) => " ".repeat(line.length)));
}

/**
 * 把"整行就是一条 `$$...$$`"的块级公式拆成独占行的 display 形式。
 *
 * OCR/LLM 常把块级公式压成一行 `$$ ... $$`，而 micromark-extension-math 只在
 * `$$` 独占成行时才按 display（居中块级）渲染，单行 `$$...$$` 会退化成行内公式。
 * 这里规范化为：
 *   ```
 *   $$
 *   ...
 *   $$
 *   ```
 * 对已经是多行块级的公式幂等（无害地重排空行）；不动行内 `$...$`。
 */
export function normalizeDisplayMath(text: string): string {
  return transformDisplayMath(text, (_match, body) => `\n$$\n${body.trim()}\n$$\n`);
}

interface Range {
  start: number;
  end: number;
}

interface PageLine extends Range {
  name: string;
}

/** 仅在解析器确认的 HTML 节点内配对。注释、属性和围栏示例中的同形标签不参与。 */
function htmlPageRegions(text: string, events: ReturnType<typeof markdownEvents>) {
  const blocks: Range[] = [];
  const literals: Range[] = [];
  const tables: Range[] = [];
  const comments: PageLine[] = [];
  const openings = new Map<string, number[]>();
  for (const [event, token] of events) {
    if (event !== "enter" || (token.type !== "htmlFlow" && token.type !== "htmlText")) continue;
    const start = token.start.offset;
    const end = token.end.offset;
    const raw = text.slice(start, end);
    if (token.type === "htmlFlow" && token.start.column === 1) {
      const name = /^<!--[ \t]*page:[ \t]*([^\r\n]+?)[ \t]*-->[ \t]*$/u.exec(raw)?.[1];
      if (name !== undefined && !name.includes("-->")) comments.push({ name, start, end });
    }
    for (const tag of raw.matchAll(HTML_TAG)) {
      // 单元格里紧贴文字的注释和表格同属一个 HTML 事件，不能只看事件开头。
      if (openings.get("table")?.length && /^<!--[ \t]*page:/u.test(tag[0])) {
        const at = start + tag.index;
        literals.push({ start: at, end: at + tag[0].length });
      }
      const match = /^<(\/?)(pre|code|table)(?=[\s>])/iu.exec(tag[0]);
      if (!match?.[2]) continue;
      const key = match[2].toLowerCase();
      const stack = openings.get(key) ?? [];
      if (match[1]) {
        const left = stack.pop();
        if (left === undefined) continue;
        const block = { start: left, end: start + tag.index + tag[0].length };
        blocks.push(block);
        if (key === "table") tables.push(block);
        else literals.push(block);
      } else {
        stack.push(start + tag.index);
        openings.set(key, stack);
      }
    }
  }
  return { blocks, literals, tables, comments };
}

const HTML_OR_DOLLAR = new RegExp(HTML_TAG.source + String.raw`|\$`, "giu");

/** HTML 代码里的美元符号和示例页标由浏览器解码，不能触发公式变换或变成不可见注释。 */
function protectHtmlExamples(text: string, pageNames: readonly string[]): string {
  if (!(/<(?:code|pre)(?=[\s>])/iu.test(text) && /\$|<!--/u.test(text))
    && !(text.includes("<!--") && /<table(?=[\s>])/iu.test(text))) return text;
  const { literals } = htmlPageRegions(text, markdownEvents(text, { math: "inline" }));
  if (literals.length === 0) return text;
  const registered = new Set(pageNames);
  const parts: string[] = [];
  let cursor = 0;
  for (const { start, end } of literals.toSorted((a, b) => a.start - b.start)) {
    if (start < cursor) continue;
    parts.push(text.slice(cursor, start));
    const region = text.slice(start, end);
    parts.push(transformOutsideCode(region, (plain) => plain.replaceAll(HTML_OR_DOLLAR, (tag) => {
      if (tag === "$") return "&#36;";
      const name = /^<!--[ \t]*page:[ \t]?([^\r\n]+?)[ \t]*-->$/u.exec(tag)?.[1];
      return name !== undefined && !registered.has(name) ? escapeComment(tag) : tag;
    })));
    cursor = end;
  }
  return parts.join("") + text.slice(cursor);
}

function escapeComment(comment: string): string {
  return comment.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

/** 先分出表格和代码，再规范化公式及定位页界。仅用于渲染副本和对应的源图列表。 */
export function prepareMarkdownBlocks(text: string, pageNames: readonly string[] = []): string {
  return normalizeDisplayMath(protectHtmlExamples(separateTableBlocks(text), pageNames));
}

/** 按原文顺序扫描一遍嵌套区间，区间内的定位取最外层终点。 */
function* outerBoundaries<T extends Range>(items: T[], blocks: Range[]) {
  blocks.sort((a, b) => a.start - b.start);
  let index = 0;
  let blockEnd = 0;
  for (const item of items) {
    let block = blocks[index];
    while (block !== undefined && block.start < item.start) {
      blockEnd = Math.max(blockEnd, block.end);
      block = blocks[++index];
    }
    yield { item, after: Math.max(item.start, blockEnd) };
  }
}

/** 只反转 HTML 文本序列化产生的一层转义。结果只能用于公式节点，不能再按标签解析。 */
export function decodeTableMath(text: string): string {
  return text.replaceAll("&lt;", "<").replaceAll("&gt;", ">")
    .replaceAll("&nbsp;", "\u00A0").replaceAll("&amp;", "&");
}

/** 为编辑器替换页界和插图以外的实际公式，无法识别的定界符保留原文。 */
export function renderMath(
  text: string, render: (source: string, display: boolean) => string | undefined,
): string {
  if (!text.includes("$")) return text;
  const encoded = text.includes("&") && /<table(?=[\s>])/iu.test(text);
  const events = markdownEvents(text, { math: true });
  const tables = encoded ? htmlPageRegions(text, events).tables : [];
  const math: (Range & { source: string; display: boolean })[] = [];
  for (const [event, token, context] of events) {
    if (event === "enter" && (token.type === "mathText" || token.type === "mathFlow")) {
      // 替换用原文坐标，内容用去掉容器前缀后的逻辑行。否则每次编辑都会再加一层前缀。
      math.push({
        start: token.start.offset, end: token.end.offset,
        source: context.sliceSerialize(token), display: token.type === "mathFlow",
      });
    }
  }
  const parts: string[] = [];
  let cursor = 0;
  for (const { item: formula, after } of outerBoundaries(math, tables)) {
    const source = after >= formula.end ? decodeTableMath(formula.source) : formula.source;
    parts.push(text.slice(cursor, formula.start),
      render(source, formula.display) ?? text.slice(formula.start, formula.end));
    cursor = formula.end;
  }
  return parts.join("") + text.slice(cursor);
}

/** 未登记时只采信顶层独立注释，源图列表、正文定位与编辑器共用。 */
export function* pageAnchors(text: string): IterableIterator<PageLine> {
  if (!text.includes("<!--")) return;
  const { blocks, comments } = htmlPageRegions(text, markdownEvents(text, { math: true }));
  for (const { item, after } of outerBoundaries(comments, blocks)) {
    if (item.start === after) yield item;
  }
}

/** 只认本册核对过、在当前草稿中仍唯一的完整行，允许真正的页界处在代码块内。 */
export function registeredPageLines(text: string, pageNames: readonly string[]): PageLine[] {
  const registered = new Set(pageNames);
  const found = new Map<string, PageLine | undefined>();
  // JS 的多行锚点还认 U+2028 和 U+2029，它们在 Markdown 中属于正文。
  for (const match of text.matchAll(/(?<![^\r\n])<!--[ \t]*page:[ \t]?([^\r\n]+?)[ \t]*-->[ \t]*(?:\r\n?|\n|$)/gu)) {
    const name = match[1];
    if (name === undefined || name.includes("-->") || !registered.has(name)) continue;
    const start = match.index;
    found.set(name, found.has(name) ? undefined : { name, start, end: start + match[0].length });
  }
  return [...found.values()].filter((item): item is PageLine => item !== undefined);
}

// GFM 的 table 事件只在启用扩展时存在，基础解析器的类型声明未列出它。
const PAGE_BLOCKS = new Set<string>([
  "codeFenced", "codeIndented", "codeText", "mathFlow", "mathText", "table",
]);

/** 先移除内部页标再解析跨页内容，后续定位节点放在代码、公式或表格外。 */
function placeRegisteredPages(
  text: string, pageNames: readonly string[], render: (name: string) => string,
): string {
  const pages = registeredPageLines(text, pageNames);
  let clean = "";
  let cursor = 0;
  for (const page of pages) {
    clean += text.slice(cursor, page.start);
    cursor = page.end;
    page.start = clean.length;
  }
  clean += text.slice(cursor);
  const events = markdownEvents(clean, { math: true });
  const { blocks, comments } = htmlPageRegions(clean, events);
  let lastFence: string | undefined;
  let atEnd = false;
  for (const [event, token] of events) {
    if (event !== "enter") continue;
    const start = token.start.offset;
    const end = token.end.offset;
    if (PAGE_BLOCKS.has(token.type)) {
      blocks.push({ start, end });
    }
    if (token.type === "codeFenced" || token.type === "mathFlow") atEnd = end === clean.length;
    if (atEnd && (token.type === "codeFencedFenceSequence" || token.type === "mathFlowFenceSequence")) {
      // 首序列开启，第二个序列闭合。仅在文末未闭合且有后续页界时补显示用围栏。
      lastFence = lastFence === undefined ? clean.slice(start, end) : undefined;
    }
  }
  const edits: { start: number; end: number; html: string }[] = [];
  for (const { item: page, after: start } of outerBoundaries(pages, blocks)) {
    let before = start === page.start ? "" : "\n\n";
    if (start === clean.length && lastFence !== undefined) {
      before = (clean.endsWith("\n") ? "" : "\n") + lastFence + "\n\n";
      lastFence = undefined;
    }
    edits.push({ start, end: start, html: before + render(page.name) + "\n" });
  }
  // 剩余独立注释属于正文，转义后可在富文本编辑和保存之间保留字面量。
  for (const { start, end } of comments) {
    const html = escapeComment(clean.slice(start, end));
    edits.push({ start, end, html });
  }
  cursor = 0;
  const parts: string[] = [];
  for (const { start, end, html } of edits.toSorted((a, b) => a.start - b.start)) {
    parts.push(clean.slice(cursor, start), html);
    cursor = end;
  }
  return parts.join("") + clean.slice(cursor);
}

export function replacePageAnchors(
  text: string, render: (name: string) => string, pageNames?: readonly string[],
): string {
  if (pageNames !== undefined) return placeRegisteredPages(text, pageNames, render);
  let cursor = 0;
  const parts: string[] = [];
  for (const { name, start, end } of pageAnchors(text)) {
    parts.push(text.slice(cursor, start), render(name));
    cursor = end;
  }
  return parts.join("") + text.slice(cursor);
}
