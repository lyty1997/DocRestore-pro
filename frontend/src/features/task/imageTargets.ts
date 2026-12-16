/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { normalizeIdentifier } from "micromark-util-normalize-identifier";

import { HTML_TAG, markdownEvents, maskDisplayMath } from "./protectedRegions";

interface Span { start: number; end: number }
interface Target extends Span { url: Span; unquoted?: boolean }
interface Frame {
  kind: "image" | "link" | "definition";
  label?: string;
  url?: Span;
}

// 按属性边界查找目标，跳过注释、data-src 以及引号中的同形文字。
const ATTR = /\s+([^\s"'/<>=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>]+)))?/gidu;

function* htmlTargets(fragment: string, offset: number, includeLinks: boolean): Generator<Target> {
  for (const tag of fragment.matchAll(HTML_TAG)) {
    const image = /^<img\s/iu.test(tag[0]);
    if (!image && !(includeLinks && /^<a\s/iu.test(tag[0]))) continue;
    const field = image ? "src" : "href";
    for (const attribute of tag[0].matchAll(ATTR)) {
      if (attribute[1]?.toLowerCase() !== field) continue;
      const indices = attribute.indices;
      const pos = indices?.[2] ?? indices?.[3] ?? indices?.[4];
      const start = offset + tag.index;
      if (pos) {
        // 只替换有效地址，编辑器往返仍保留原属性中的首尾空白。
        let [left, right] = pos;
        while (left < right && /[ \t\r\n\f]/u.test(tag[0].charAt(left))) left++;
        while (right > left && /[ \t\r\n\f]/u.test(tag[0].charAt(right - 1))) right--;
        yield {
          start, end: start + tag[0].length, url: { start: start + left, end: start + right },
          unquoted: attribute[4] !== undefined,
        };
      }
      break;
    }
  }
}

/** 解析器会剥去续行的引用符号和列表缩进。用等长空白占位，保留原文偏移。 */
function htmlAtSourceOffsets(raw: string, parsed: string): string {
  if (raw === parsed) return raw;
  const lines = parsed.split(/\r\n?|\n/u);
  return raw.split(/(\r\n?|\n)/u).map((part, i) => {
    if (i % 2) return part;
    const line = lines[i / 2];
    return line !== undefined && part.endsWith(line) ? line.padStart(part.length) : part;
  }).join("");
}

/** 位置来自语法令牌，引用式图片只选用首个生效的定义。 */
function imageTargets(text: string, includeLinks: boolean): Target[] {
  const targets: Target[] = [];
  const stack: Frame[] = [];
  const referenced = new Set<string>();
  const definitions = new Map<string, Target>();
  let protectedUntil = 0;
  for (const [event, token, context] of markdownEvents(text, { math: "inline" })) {
    const kind = token.type;
    const start = token.start.offset;
    const end = token.end.offset;
    // 图注内的行内代码已消费完毕时，外层图片仍要正常出栈。
    if (end <= protectedUntil) continue;
    if (kind === "image" || kind === "link" || kind === "definition") {
      if (event === "enter") {
        stack.push({ kind });
        continue;
      }
      const frame = stack.pop();
      // 嵌套在替代文字中的图片和链接只提供文本，没有独立展示目标。
      if (stack.some((parent) => parent.kind === "image")) continue;
      if (frame?.kind === "image" || (includeLinks && frame?.kind === "link")) {
        if (frame.url) targets.push({ start, end, url: frame.url });
        else if (frame.label) referenced.add(frame.label);
      } else if (frame?.kind === "definition" && frame.label && frame.url && !definitions.has(frame.label)) {
        definitions.set(frame.label, { start, end, url: frame.url });
      }
      continue;
    }
    if (event !== "enter") continue;
    const frame = stack.at(-1);
    if (kind === "codeText" || kind === "codeFenced" || kind === "codeIndented") {
      protectedUntil = end;
    } else if (frame && (kind === "resourceDestinationString" || kind === "definitionDestinationString")) {
      frame.url = { start, end };
    } else if (frame && (kind === "labelText" || kind === "referenceString" || kind === "definitionLabelString")) {
      frame.label = normalizeIdentifier(context.sliceSerialize(token));
    } else if (kind === "htmlText" || kind === "htmlFlow" || (kind === "data" && !frame)) {
      // 未加引号的相对路径含斜杠时，部分解析器把 img 归为普通数据。
      const raw = text.slice(start, end);
      if (/<(?:img|a)\s/iu.test(raw) && !stack.some((parent) => parent.kind === "image")) {
        const fragment = htmlAtSourceOffsets(raw, context.sliceSerialize(token));
        targets.push(...htmlTargets(fragment, start, includeLinks));
      }
    }
  }
  for (const label of referenced) {
    const definition = definitions.get(label);
    if (definition) targets.push(definition);
  }
  // 链接可以包裹图片，链接目标在图片目标之后。
  return targets.toSorted((a, b) => a.url.start - b.url.start);
}

/** 返回空值时移除无交付文件的 OCR 图片节点，保留其他节点的标题、图注和语法。 */
export function mapImageTargets(
  text: string, rewrite: (url: string, unquoted: boolean) => string | undefined,
  options: { includeLinks?: boolean } = {},
): string {
  if (!text.includes("images/")) return text;
  const parts: string[] = [];
  let cursor = 0;
  for (const { start, end, url, unquoted } of imageTargets(maskDisplayMath(text), options.includeLinks === true)) {
    if (url.start < cursor) continue;
    const src = text.slice(url.start, url.end);
    const dest = rewrite(src, unquoted === true);
    if (src === dest) continue;
    if (dest === undefined) {
      parts.push(text.slice(cursor, start));
      cursor = end;
    } else {
      parts.push(text.slice(cursor, url.start), dest);
      cursor = url.end;
    }
  }
  return parts.join("") + text.slice(cursor);
}
