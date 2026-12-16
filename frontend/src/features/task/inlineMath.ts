/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { asciiDigit, markdownLineEnding, markdownLineEndingOrSpace } from "micromark-util-character";
import { codes } from "micromark-util-symbol";
import type { Construct, Extension, State } from "micromark-util-types";

/** 仅接管单美元定界符，复用原扩展的公式节点。匹配失败时交回 Markdown 解析正文。 */
const singleDollar: Construct = {
  previous(code) {
    return code !== codes.dollarSign || this.events.at(-1)?.[1].type === "characterEscape";
  },
  tokenize(effects, ok, nok) {
    let escaped = false;
    let afterSpace = false;
    const startLine: State = (code) => {
      if (code === null || code === codes.dollarSign || markdownLineEnding(code)) return nok(code);
      effects.enter("mathTextData");
      return body(code);
    };
    const body: State = (code) => {
      if (code === null) return nok(code);
      // micromark 按行拼回引用和列表的子令牌，一个数据令牌不能吞掉多个换行。
      if (markdownLineEnding(code)) {
        effects.exit("mathTextData");
        effects.enter("lineEnding");
        effects.consume(code);
        effects.exit("lineEnding");
        escaped = false;
        return startLine;
      }
      if (code === codes.dollarSign && !escaped) {
        if (afterSpace) return nok(code);
        effects.exit("mathTextData");
        effects.enter("mathTextSequence");
        effects.consume(code);
        effects.exit("mathTextSequence");
        effects.exit("mathText");
        return (next) => asciiDigit(next) ? nok(next) : ok(next);
      }
      escaped = code === codes.backslash && !escaped;
      afterSpace = markdownLineEndingOrSpace(code);
      effects.consume(code);
      return body;
    };
    const first: State = (code) => markdownLineEndingOrSpace(code) ? nok(code) : startLine(code);
    return (code) => {
      effects.enter("mathText");
      effects.enter("mathTextSequence");
      effects.consume(code);
      effects.exit("mathTextSequence");
      return first;
    };
  },
};

export const inlineMath: Extension = { text: { [codes.dollarSign]: singleDollar } };
