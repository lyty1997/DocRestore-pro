/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 预览渲染管线测试（#46 sanitize + 数学公式渲染）：
 * - 剥离不可信 HTML 的 XSS 载荷（事件处理器 / javascript: 协议）
 * - 保留页锚点 span 的 data-page（滚动同步依赖 [data-page]）与正常表格
 * - `$...$` / `$$...$$` 经 remark-math + rehype-katex 渲染为 KaTeX
 *
 * 直接复用生产的 PREVIEW_REMARK_PLUGINS / PREVIEW_REHYPE_PLUGINS，
 * 保证测试与 DocCodePreview 用的是同一条插件链（含顺序）。
 */

import { cleanup, render } from "@testing-library/react";
import Markdown from "react-markdown";
import { afterEach, describe, expect, it } from "vitest";

import { preprocessMarkdown } from "../../../src/features/task/markdown";
import {
  PREVIEW_REHYPE_PLUGINS,
  PREVIEW_REMARK_PLUGINS,
} from "../../../src/features/task/markdownSanitize";

afterEach(cleanup);

function renderMarkdown(md: string): HTMLElement {
  const { container } = render(
    <Markdown
      remarkPlugins={PREVIEW_REMARK_PLUGINS}
      rehypePlugins={PREVIEW_REHYPE_PLUGINS}
    >
      {md}
    </Markdown>,
  );
  return container;
}

describe("PREVIEW_SANITIZE_SCHEMA", () => {
  it.each(["<code>$sample$</code>", "<pre><code>甲\n$$sample$$\n乙</code></pre>"])(
    "HTML 代码中的公式保留为文字 %s", (example) => {
      const md = preprocessMarkdown(example + "\n\n正文 $real$", "t");
      const rendered = renderMarkdown(md);
      expect(rendered.querySelector("code")?.textContent).toBe(
        example.includes("甲") ? "甲\n$$sample$$\n乙" : "$sample$",
      );
      expect([...rendered.querySelectorAll(".katex annotation")].map((n) => n.textContent))
        .toEqual(["real"]);
    },
  );

  it.each([String.raw`a\$b`, String.raw`a\\`, "2+2", "t<z", String.raw`\text{\$20} + a`])(
    "行内公式只在未转义的结束符处收尾 %s", (body) => {
      const source = "一式 $" + body + "$ 及 $b$";
      const rendered = renderMarkdown(preprocessMarkdown(source, "t"));
      expect([...rendered.querySelectorAll(".katex annotation")].map((el) => el.textContent))
        .toEqual([body, "b"]);
    },
  );

  it.each([
    "价格 $20 IMG 和 $30。式 $x$",
    "价格 $20 IMG$30。式 $x$",
    "价格 $20 IMG。式 $x$",
    "图例 $ IMG$，后 $x$",
    "金额 $20 和 $30。IMG $x$",
    "IMG $x$",
  ])("金额和公式之间的实际图片会渲染 %s", (source) => {
    const text = source.replace("IMG", "![图](images/real.jpg)");
    const rendered = renderMarkdown(preprocessMarkdown(text, "t"));
    expect(rendered.querySelector("img")?.getAttribute("src")).toBe(
      "/api/v1/tasks/t/assets/images/real.jpg",
    );
    expect(rendered.querySelector(".katex annotation")?.textContent).toBe("x");
    if (source.includes("$20")) expect(rendered.textContent).toContain("$20");
  });

  it.each([
    '![图[1]](<images/p.jpg> "标题")',
    '![图][a]\n\n[a]: images/p.jpg "标题"',
    '<img src=images/p.jpg>', '<img src="images/p.jpg">',
    '<img src=" images/p.jpg ">', '<img src="images/p.jpg" SRC="images/ignored.jpg">',
    '<table><tr><td><img src=images/p.jpg></td></tr></table>',
  ])("成稿图片在预览渲染后仍有可定位的图片节点 %s", (text) => {
    const raw = "<!-- page: p.jpg -->\n\n" + text + "\n\n~~~\n" + text + "\n~~~";
    const rendered = renderMarkdown(preprocessMarkdown(raw, "task", "doc"));
    const images = rendered.querySelectorAll("img");
    expect(images).toHaveLength(1);
    expect(images[0]?.src).toBe(new URL("/api/v1/tasks/task/assets/doc/images/p.jpg", location.href).href);
    expect(rendered.querySelector("pre")?.textContent).toContain(text);
  });

  it("分册名也要能作为图片 URL 路径段", () => {
    const text = preprocessMarkdown("![图](images/p.jpg)", "task", "test #2");
    const el = renderMarkdown(text).querySelector("img");
    expect(el?.getAttribute("src")).toBe("/api/v1/tasks/task/assets/test%20%232/images/p.jpg");
  });

  it("保留页锚点 span 的 data-page（滚动同步依赖）", () => {
    const c = renderMarkdown(
      '<span class="page-anchor" data-page="a.jpg"></span>',
    );
    const anchor = c.querySelector<HTMLElement>("[data-page]");
    expect(anchor).not.toBeNull();
    expect(anchor?.dataset["page"]).toBe("a.jpg");
  });

  it("剥离 <img onerror> 事件处理器", () => {
    const c = renderMarkdown('<img src="x" onerror="alert(1)">');
    const img = c.querySelector("img");
    expect(img).not.toBeNull();
    expect(img?.getAttribute("onerror")).toBeNull();
  });

  it("中和 javascript: 链接协议", () => {
    const c = renderMarkdown('<a href="javascript:alert(1)">x</a>');
    const href = c.querySelector("a")?.getAttribute("href") ?? "";
    expect(href).not.toContain("javascript:");
  });

  it("正常表格 HTML 不回归", () => {
    const c = renderMarkdown("| a | b |\n|---|---|\n| 1 | 2 |");
    expect(c.querySelector("table")).not.toBeNull();
    expect(c.querySelectorAll("td")).toHaveLength(2);
  });

  it("编辑器写回的列宽和表尾标签不会变成可见正文", () => {
    const table = '<table><colgroup><col style="min-width: 25px;"></colgroup>'
      + "<tbody><tr><td>数值</td></tr></tbody><tfoot><tr><td>说明</td></tr></tfoot></table>";
    const c = renderMarkdown(preprocessMarkdown(table, "task"));
    expect(c.querySelectorAll("td")).toHaveLength(2);
    expect(c.textContent.trim()).toBe("数值说明");
  });
});

describe("数学公式渲染（KaTeX）", () => {
  it.each(["$", "$$"])("跨行公式的 HTML 示例只能出现在公式文本里 %s", (d) => {
    const content = "a\n&lt;table&gt;\n&lt;img src='images/fake.png'&gt;\nb";
    const table = "<table><tr><td>甲\n\n式 " + d + content + d + " 尾\n\n乙</td></tr></table>";
    const c = renderMarkdown(preprocessMarkdown(table + "\n\n正文 $x$", "task"));
    expect(c.querySelector("img,td table")).toBeNull();
    expect(c.querySelector("td annotation")?.textContent).toBe("a\n<table>\n<img src='images/fake.png'>\nb");
    expect(c.querySelectorAll("annotation")).toHaveLength(2);
  });

  it("普通行内公式和管道表格保留字面的实体写法", () => {
    const md = "正文 $a&lt;b$\n\n| 公式 |\n|---|\n| $a&lt;b$ |\n\n"
      + "<table><tr><td>甲\n$$\na&amp;lt;b\n$$\n乙</td></tr></table>";
    const c = renderMarkdown(preprocessMarkdown(md, "t"));
    expect([...c.querySelectorAll(".katex-error")].map((el) => el.textContent))
      .toEqual(["a&lt;b", "a&lt;b", "a&lt;b"]);
  });

  it("HTML 表格中的公式按原文渲染，不能把公式里的标签变成图片或页界", () => {
    const table = "<table><tr><td>甲\n$$\nx&lt;y\n$$\n乙\n$$\n"
      + "&lt;img src='images/fake.png'&gt;\n&lt;!-- page: example.png --&gt;\n$$\n丙</td></tr></table>";
    const c = renderMarkdown(preprocessMarkdown(table, "task", "", ["example.png"]));
    expect(c.querySelector("img,[data-page]")).toBeNull();
    expect(c.querySelector("td .katex annotation")?.textContent).toBe("x<y");
  });

  it("独占行 $$ 块级公式渲染为 KaTeX（含 display 容器与 TeX 注解）", () => {
    // 块级 display 需 $$ 独占成行
    const c = renderMarkdown("$$\nE = mc^2\n$$");
    expect(c.querySelector(".katex")).not.toBeNull();
    expect(c.querySelector(".katex-display")).not.toBeNull();
    // 不再以原始 $$ 文本残留
    expect(c.textContent).not.toContain("$$");
    // MathML 注解保留原始 TeX 源（断言从输入派生）
    const annotation = c.querySelector(
      'annotation[encoding="application/x-tex"]',
    );
    expect(annotation?.textContent).toContain("mc^2");
  });

  it("单行 $$...$$ 经 preprocessMarkdown 规范化后渲染为块级 display", () => {
    // OCR 常把块级公式压成一行；preprocessMarkdown 应拆成独占行后渲成 display
    const pre = preprocessMarkdown("$$ E = mc^2 $$", "task-1");
    const c = renderMarkdown(pre);
    expect(c.querySelector(".katex-display")).not.toBeNull();
  });

  it("$...$ 行内公式渲染为 KaTeX 且非 display", () => {
    const c = renderMarkdown("前 $a + b$ 后");
    expect(c.querySelector(".katex")).not.toBeNull();
    expect(c.querySelector(".katex-display")).toBeNull();
  });

  it("不规范 LaTeX 不抛错崩页（throwOnError=false 容错）", () => {
    // 模拟 OCR 产物：矩阵用 \ 当换行、缺下标——KaTeX 应容错而非抛异常
    const bad = String.raw`$$\left[\begin{matrix}{\mathbf{1}{m}}&{\mathbf{0}}\ \end{matrix}\right]$$`;
    expect(() => renderMarkdown(bad)).not.toThrow();
    const c = renderMarkdown(bad);
    // 容错后仍产出元素，且不残留原始 $$
    expect(c.textContent).not.toContain("$$");
  });

  it("KaTeX 渲染后 sanitize 仍生效（块级公式与脚本同存时剥离脚本）", () => {
    const c = renderMarkdown("$$x^2$$\n\n<script>alert(1)</script>");
    expect(c.querySelector(".katex")).not.toBeNull();
    expect(c.querySelector("script")).toBeNull();
  });
});
