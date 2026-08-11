/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

/**
 * `transformOutsideCode` 单测：验证"代码区内原样、代码区外才变换"的切分语义。
 * 这是 #22（公式占位跳过代码块）与 #27（标签转义跳过代码块）共用的底座。
 */

import { describe, expect, it } from "vitest";

import { transformOutsideCode } from "../../../src/features/task/protectedRegions";

/** 测试用变换：把小写 x 标记成 [X]，便于观察哪些片段被处理。 */
const mark = (s: string): string => s.replaceAll("x", "[X]");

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
    expect(transformOutsideCode("x " + code + " x", mark)).toBe(
      "[X] " + code + " [X]",
    );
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
