/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 编辑器数学公式 round-trip 保真测试（阶段 1）。
 *
 * 核心断言：md → html →（Tiptap）→ html → md 全链路，公式 LaTeX 逐字符不变，
 * marked / turndown 都不碰 `_` `\` `\\` 等（latex 只在 data-latex 属性里）。
 */

import { Editor } from "@tiptap/core";
import { StarterKit } from "@tiptap/starter-kit";
import { describe, expect, it } from "vitest";

import {
  htmlToMarkdown,
  markdownToHtml,
} from "../../../src/features/task/markdownRoundtrip";
import { MathBlock, MathInline } from "../../../src/features/task/mathNodes";

/** 串接两侧（不经 Tiptap）：验证 marked/turndown 两端口径一致。 */
function stringRoundtrip(md: string): string {
  return htmlToMarkdown(markdownToHtml(md));
}

/** 全链路（经 Tiptap parse → render）：验证节点保住 data-latex。 */
function editorRoundtrip(md: string): string {
  const editor = new Editor({
    extensions: [StarterKit, MathInline, MathBlock],
    content: markdownToHtml(md),
  });
  try {
    return htmlToMarkdown(editor.getHTML());
  } finally {
    editor.destroy();
  }
}

describe("markdownToHtml 公式抽取", () => {
  it.each(["![例](images/latent.jpg)", "![例](p_OCR/images/latent.jpg)", "[链接](example.txt)"])(
    "行内公式中的示例不会在编辑器加载时生成真实节点 %s", (example) => {
      const text = String.raw`一式 $\text{${example}}+1$`;
      const doc = new DOMParser().parseFromString(markdownToHtml(text), "text/html");
      expect(doc.querySelectorAll("img,a")).toHaveLength(0);
      expect(editorRoundtrip(text).trim()).toBe(text);
    },
  );

  it("行内 $...$ → data-math-inline + data-latex（下标不被当强调破坏）", () => {
    const html = markdownToHtml("前 $a_b$ 后");
    expect(html).toContain("data-math-inline");
    expect(html).toContain('data-latex="a_b"');
  });

  it("块级 $$...$$ → data-math-display；不被行内规则拆成两个 $", () => {
    const html = markdownToHtml("$$x^2$$");
    expect(html).toContain("data-math-display");
    expect(html).not.toContain("data-math-inline");
  });

  it("反斜杠命令进 data-latex 不被 marked 转义吞掉", () => {
    const html = markdownToHtml(String.raw`公式 $\alpha$ 收尾`);
    expect(html).toContain(String.raw`data-latex="\alpha"`);
  });
});

describe("htmlToMarkdown 公式还原", () => {
  it.each([
    "x<y", "z>1", "a\u00A0b", String.raw`\text{A & B}`,
    "<img src='images/sample.png'>", "<!-- page: other.png -->",
  ])("反复打开无表头表格只解码一层公式文本 %s", (latex) => {
    const cell = document.createElement("td");
    cell.textContent = "甲\n$$\n" + latex + "\n$$\n乙";
    let md = "<table><tr>" + cell.outerHTML + "</tr></table>\n\n正文 $a&amp;b$";
    for (let i = 0; i < 3; i++) {
      const html = markdownToHtml(md, ["other.png"]);
      const doc = new DOMParser().parseFromString(html, "text/html");
      expect(doc.querySelector("img,[data-page]")).toBeNull();
      expect([...doc.querySelectorAll<HTMLElement>("[data-latex]")].map((el) => el.dataset["latex"]))
        .toEqual([latex, "a&amp;b"]);
      md = htmlToMarkdown(html);
      expect(md).not.toContain("data-latex");
    }
  });

  it("无表头表格保留公式原文，公式里的标签不能生成真实资源", () => {
    const latex = 'a<b & c + <img src="images/fake.png">';
    const table = document.createElement("table");
    const cell = table.insertRow().insertCell();
    cell.innerHTML = '<span data-math-inline data-latex="x_1">∑</span>'
      + '<div data-math-display>∑</div>';
    cell.lastElementChild?.setAttribute("data-latex", latex);
    const md = htmlToMarkdown(table.outerHTML);
    expect(md).not.toContain("data-latex");
    const doc = new DOMParser().parseFromString(md, "text/html");
    expect(doc.querySelector("img")).toBeNull();
    expect(doc.querySelector("td")?.textContent).toBe("$x_1$\n$$\n" + latex + "\n$$\n");
  });

  it("data-math-inline → $...$（只读 data-latex）", () => {
    const md = htmlToMarkdown(
      '<p><span data-math-inline data-latex="a_b">x</span></p>',
    );
    expect(md).toContain("$a_b$");
  });

  it("data-math-display → $$...$$", () => {
    const md = htmlToMarkdown(
      '<div data-math-display data-latex="E=mc^2">x</div>',
    );
    expect(md).toContain("$$");
    expect(md).toContain("E=mc^2");
  });
});

describe("round-trip 保真（string 两端）", () => {
  it("行内含下标 + 反斜杠命令逐字保留", () => {
    const md = String.raw`行内 $\alpha_i$ 收尾`;
    const out = stringRoundtrip(md);
    expect(out).toContain(String.raw`$\alpha_i$`);
    // 二次 round-trip 稳定（幂等）
    expect(stringRoundtrip(out).trim()).toBe(out.trim());
  });

  it("块级矩阵换行符逐字保留", () => {
    const md = "$$\n" + String.raw`\begin{matrix}a&b\\c&d\end{matrix}` + "\n$$";
    const out = stringRoundtrip(md);
    expect(out).toContain(String.raw`\begin{matrix}a&b\\c&d\end{matrix}`);
  });
});

describe("round-trip 保真（经 Tiptap 全链路）", () => {
  it.each([
    ["> ", "> ", "blockquote"], ["- ", "  ", "ul li"], ["> 1. ", ">    ", "blockquote ol li"],
  ])("多次编辑保留 %s 中的层级，公式不含引用和列表前缀", (start, more, selector) => {
    for (const formula of ["式 $a\n+b\n+c$ 尾", "$$\na\n+b\n+c\n$$", "式 $$a\n+b\n+c$$ 尾"]) {
      let md = start + formula.replaceAll("\n", "\n" + more) + "\n\n后文 $x$";
      for (let i = 0; i < 3; i++) {
        const doc = new DOMParser().parseFromString(markdownToHtml(md), "text/html");
        const kind = formula.startsWith("$$") ? "[data-math-display]" : "[data-math-inline]";
        expect(doc.querySelector<HTMLElement>(selector + " " + kind)?.dataset["latex"], md)
          .toBe("a\n+b\n+c");
        expect(doc.querySelectorAll("[data-latex]")).toHaveLength(2);
        md = editorRoundtrip(md);
      }
    }
  });

  it("双美元行内公式仍能容纳单个美元，保留两侧正文和紧邻的数字", () => {
    const md = "价格 $$a + b$$2 与 $$c$d$$ 结束";
    expect(editorRoundtrip(md).trim()).toBe(md);
  });

  it.each(["\r\n", "\r", "\n"])("物理换行 %j 在列表和引用中只算一行", (eol) => {
    for (const [start, continuation, selector] of [
      ["> ", "> ", "blockquote"], ["- ", "  ", "li"], ["> 1. ", ">    ", "blockquote li"],
    ] as const) {
      for (const formula of ["式 $a\n+b\n+c$ 尾", "$$\na\n+b\n+c\n$$"]) {
        const md = start + formula.replaceAll("\n", eol + continuation);
        for (const saved of [stringRoundtrip(md), editorRoundtrip(md)]) {
          const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
          const latex = doc.querySelector<HTMLElement>(selector + " [data-latex]")?.dataset["latex"];
          expect(latex?.replaceAll(/\r\n?/gu, "\n"), saved).toBe("a\n+b\n+c");
        }
      }
    }
  });

  it.each(["\u2028", "\u2029"])("行内分隔符 %j 不追加引用前缀", (separator) => {
    const md = "> 公式 $a" + separator + "+b$ 尾";
    expect(editorRoundtrip(md).trim()).toBe(md);
  });

  it("含空行的块级公式逐字保留，后续文字不被当作公式内容", () => {
    const latex = "a_{i}<b\n\n+c & d";
    const out = editorRoundtrip("$$\n" + latex + "\n$$\n\n第二段");
    expect(out).toContain("$$\n" + latex + "\n$$");
    expect(out.indexOf("第二段")).toBeGreaterThan(out.lastIndexOf("$$"));
  });

  it("行内公式过编辑器后 LaTeX 不变", () => {
    const md = String.raw`设 $f(x)=x^2_0$ 为函数`;
    const out = editorRoundtrip(md);
    expect(out).toContain(String.raw`$f(x)=x^2_0$`);
  });

  it("块级公式过编辑器后 LaTeX 不变（含换行与下标）", () => {
    const md = "$$\n" + String.raw`M=\mathbf{1}_{m\times m}\\N=0` + "\n$$";
    const out = editorRoundtrip(md);
    expect(out).toContain(String.raw`\mathbf{1}_{m\times m}\\N=0`);
  });

  it("行内公式、块级公式与正文共存，互不干扰", () => {
    const md = "正文 $x_1$ 文字\n\n$$y=k$$";
    const out = editorRoundtrip(md);
    expect(out).toContain("$x_1$"); // 行内保留
    expect(out).toContain("正文"); // 正文保留
    expect(out).toContain("y=k"); // 块级保留
    expect(out).toContain("$$"); // 块级仍是 $$ 形态
  });
});

describe("代码块保护（#22）：代码区内成对 $ 不被当公式替换", () => {
  it("围栏代码块含成对 $（shell）编辑往返后内容逐字保留", () => {
    // OCR 还原的 shell 代码块，同一行两个 $；派生断言：从输入取关键行
    const codeLine = 'if [ "$a" = "$b" ]';
    const md = "```bash\n" + codeLine + "\n```\n";
    const out = stringRoundtrip(md);
    // 代码内容逐字保留，且绝不出现公式占位污染
    expect(out).toContain(codeLine);
    expect(out).not.toContain("data-math");
    expect(out).not.toContain("<span");
  });

  it("行内代码含成对 $ 编辑往返后逐字保留", () => {
    const inlineCode = "echo $HOME$USER";
    const md = "命令 `" + inlineCode + "` 结尾\n";
    const out = stringRoundtrip(md);
    expect(out).toContain("`" + inlineCode + "`");
    expect(out).not.toContain("data-math");
  });

  it("经 Tiptap 全链路：代码块内 $ 不被破坏", () => {
    const codeLine = 'awk "{print $1 $2}"';
    const md = "```sh\n" + codeLine + "\n```\n";
    const out = editorRoundtrip(md);
    expect(out).toContain(codeLine);
    expect(out).not.toContain("data-math");
  });

  it("回归：代码块外的真公式仍正常抽取并往返", () => {
    // 代码块内 $ 保字面，代码块外 $x_1$ 仍是公式——两者互不干扰
    const md = "正文 $x_1$ 见\n\n```py\ncost = $5\n```\n";
    const html = markdownToHtml(md);
    expect(html).toContain("data-math-inline"); // 代码块外的真公式被抽取
    const out = stringRoundtrip(md);
    expect(out).toContain("$x_1$"); // 正文公式往返保留
    expect(out).toContain("cost = $5"); // 代码块内 $ 字面保留
  });
});
