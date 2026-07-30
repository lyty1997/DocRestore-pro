/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

/**
 * 受保护区间工具：识别 markdown 里的"代码区"（围栏代码块 + 行内代码），
 * 只对这些区间**之外**的文本做变换，区间内部逐字节原样保留。
 *
 * 两处 round-trip 敏感的正文变换共用它，避免各写一份"代码区正则"导致漂移：
 * - `markdown.ts` / `escapeNonHtmlTags`：仅在代码区外转义非白名单 `<tag>`（#27）
 * - `markdownRoundtrip.ts` / `mathToPlaceholders`：仅在代码区外把 `$...$` 换成
 *   公式占位元素（#22）——否则 `if [ "$a" = "$b" ]` 这类含成对 `$` 的 shell
 *   代码会被注入占位 span，经 turndown 回写后不可逆污染代码内容。
 *
 * 为何本工具只切"代码 vs 非代码"、不把公式区也算进保护范围：两个场景对公式
 * 的处理恰好相反——转义场景要**保护**公式（LaTeX 里的 `<`/`>` 不能转义），
 * 占位场景要**变换**公式。公式差异留给各调用方在非代码片段里自行处理。
 */

/**
 * 围栏代码块（```...```，可跨行）与行内代码（`...`，不跨行）。
 *
 * - 围栏分支必须排在行内分支前，否则 ``` 会被行内规则拆成三个反引号。
 * - 用捕获组，使 `String.prototype.split` 把代码区本身保留在结果数组里。
 */
const CODE_REGION_RE = /(```[\s\S]*?```|`[^`\n]*`)/g;

/**
 * 按代码区切分文本，对**非代码**片段应用 `transform`，代码片段原样保留后拼回。
 *
 * `split` 带单个捕获组时结果数组交替为 [普通, 代码, 普通, 代码, ...]，
 * 故偶数下标是普通文本（需变换）、奇数下标是代码区（原样保留）。
 *
 * @param text 原始 markdown
 * @param transform 仅作用于非代码片段的纯函数变换
 * @returns 变换后重新拼接的字符串（代码区内容逐字节不变）
 */
export function transformOutsideCode(
  text: string,
  transform: (plainSegment: string) => string,
): string {
  return text
    .split(CODE_REGION_RE)
    .map((segment, index): string =>
      index % 2 === 1 ? segment : transform(segment),
    )
    .join("");
}
