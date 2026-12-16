/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `transformOutsideCode` 单测：验证"代码区内原样、代码区外才变换"的切分语义。
 * 这是 #22（公式占位跳过代码块）与 #27（标签转义跳过代码块）共用的底座。
 */

import { describe, expect, it } from "vitest";

import {
  markdownEvents, separateTableBlocks, transformOutsideCode,
} from "../../../src/features/task/protectedRegions";

/** 测试用变换：把小写 x 标记成 [X]，便于观察哪些片段被处理。 */
const mark = (s: string): string => s.replaceAll("x", "[X]");

it.each(["\n", "\r\n", "\r"])("行内公式的每个物理换行都有独立结束事件 %j", (eol) => {
  const formula = ["$a", "+b", "+c", "+d$"].join(eol);
  const text = "前 " + formula + " 后" + eol + "正文 $x$";
  const events = markdownEvents(text, { math: true });
  const slices = (kind: string) => events.flatMap(([op, token]) =>
    op === "enter" && token.type === kind ? [text.slice(token.start.offset, token.end.offset)] : []);
  expect(slices("mathText")).toEqual([formula, "$x$"]);
  expect(slices("lineEnding")).toEqual([eol, eol, eol, eol]);
});

describe("separateTableBlocks", () => {
  const table = "<table><tr><td>真表</td></tr></table>";
  const sample = "~~~html\n" + table + "\n代码\n~~~";
  it.each([
    table,
    '<table title="</table>"><tr><td>图</td></tr></table>',
    "<table>\n<!-- </table> -->\n<tr><td>图</td></tr>\n</table>",
    "<table>\n\n<tr><td>图</td></tr>\n</table>",
    "<table><tr><td>甲</td></tr>\n\n<tr><td>乙</td></tr></table>",
    "<table><tr><td>\n" + table + "\n</td></tr></table>",
  ])("只从外层闭合处恢复语法 %s", (first) => {
    const body = first + "\n" + sample + "\n" + table + "\n说明";
    const expected = first + "\n\n" + sample + "\n" + table + "\n\n说明";
    expect(separateTableBlocks(body)).toBe(expected);
    expect(separateTableBlocks(expected)).toBe(expected);
  });
  it.each([["- ", "  ", ""], ["> ", "> ", ">"], ["> 1. ", ">    ", ">"]])(
    "保持列表与引用前缀 %s", (start, more, blank) => {
      const raw = start + table + "\n" + more + "图注 $x$";
      expect(separateTableBlocks(raw)).toBe(start + table + "\n" + blank + "\n" + more + "图注 $x$");
    },
  );
  it.each([sample, "说明 " + table + "\n下一行", "<pre>\n" + table + "\n下一行\n</pre>"])(
    "保留示例与同行文字 %s", (raw) => {
      expect(separateTableBlocks(raw)).toBe(raw);
    },
  );
});

describe("transformOutsideCode", () => {
  it("无代码区时整段变换", () => {
    expect(transformOutsideCode("a x b x", mark)).toBe("a [X] b [X]");
  });

  it("行内代码内不变换、代码区外变换", () => {
    expect(transformOutsideCode("x `x` x", mark)).toBe("[X] `x` [X]");
  });

  it("围栏代码块内逐字保留（含成对 $）", () => {
    const code = '```sh\nif [ "$a" = "$b" ] x\n```';
    // 代码块内的 x 不被标记，块外的 x 被标记
    expect(transformOutsideCode("x\n" + code + "\nx", mark)).toBe(
      "[X]\n" + code + "\n[X]",
    );
  });

  it("正文末的三个反引号不开始围栏，下一处行首围栏才生效", () => {
    const sample = 'x ```sh\nif [ "$a" = "$b" ] x\n``` x';
    expect(transformOutsideCode(sample, mark)).toBe('[X] ```sh\nif [ "$a" = "$b" ] [X]\n``` x');
  });

  it("多个代码区交替，仅普通片段被变换", () => {
    const input = "x `a` x `b` x";
    expect(transformOutsideCode(input, mark)).toBe("[X] `a` [X] `b` [X]");
  });

  it("以代码区开头/结尾也正确切分", () => {
    expect(transformOutsideCode("`x`x", mark)).toBe("`x`[X]");
    expect(transformOutsideCode("x`x`", mark)).toBe("[X]`x`");
  });

  it("围栏优先于行内：``` 不被拆成三个反引号", () => {
    // 若行内规则先匹配，"```" 会被当成 ``+`，代码块内容就漏出来被变换
    const input = "```\nx x\n```";
    expect(transformOutsideCode(input, mark)).toBe(input);
  });

  it("空串与无变换命中时保持不变", () => {
    expect(transformOutsideCode("", mark)).toBe("");
    expect(transformOutsideCode("`x`", mark)).toBe("`x`");
  });

  it("变换函数只作用于非代码片段（调用次数可核验）", () => {
    const seen: string[] = [];
    const spy = (s: string): string => {
      seen.push(s);
      return s;
    };
    transformOutsideCode("A`code`B", spy);
    // 只有 "A" 和 "B" 两段普通文本进入变换，代码段 "`code`" 不进
    expect(seen).toEqual(["A", "B"]);
  });
});
