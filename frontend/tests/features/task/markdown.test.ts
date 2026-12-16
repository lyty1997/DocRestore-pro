/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * markdown 图片 URL 重写单元测试
 */

import { describe, expect, it } from "vitest";

import {
  editorAssetUrlsToImages,
  editorImagesToAssetUrls,
  escapeNonHtmlTags,
  injectPageAnchors,
  normalizeDisplayMath,
  preprocessMarkdown,
  rewriteImageUrls,
} from "../../../src/features/task/markdown";
import { htmlToMarkdown, markdownToHtml } from "../../../src/features/task/markdownRoundtrip";
import { extractPageNamesFromMarkdown } from "../../../src/features/task/sourceImages";

describe("独立表格后的 Markdown 正文", () => {
  it.each(["\n", "\n\n", "\r\n"])("围栏图片示例不进入正文，真实图片可展示 %j", (gap) => {
    const table = '<table title="</table>"><tr><td>图</td></tr></table>';
    const example = '<img src="images/example.jpg">';
    const raw = table + gap + "~~~html\n" + example + "\n~~~\n![图](images/real.jpg)";
    const rendered = preprocessMarkdown(raw, "t");
    expect(rendered).toContain(example);
    expect(rendered).toContain("assets/images/real.jpg");
    const html = markdownToHtml(raw, [], (text) => editorImagesToAssetUrls(text, "t"));
    const doc = new DOMParser().parseFromString(html, "text/html");
    expect(doc.querySelector("code")?.textContent.trim()).toBe(example);
    expect([...doc.images].map((i) => i.getAttribute("src"))).toEqual([
      "/api/v1/tasks/t/assets/images/real.jpg",
    ]);
  });
});

describe("已登记的跨页标记", () => {
  const names = ["p1.png", "p2.png"];
  it.each([
    ["<pre>", "</pre>"], ["<pre><code>", "</code></pre>"],
    ["示例 <code>", "</code>"], ['<code title="</code>">', "</code>"],
    ["<table><tr><td>", "</td></tr></table>"],
  ])("跨空行的 %s 中只按登记识别内部页界，并在块外定位", (start, end) => {
    const marker = "<!-- page: p2.png -->";
    const text = ["<!-- page: p1.png -->", "", start + "甲", "", marker,
      "", "乙" + end, "", "第二页"].join("\n");
    expect(extractPageNamesFromMarkdown(text)).toEqual(["p1.png"]);
    expect(preprocessMarkdown(text, "test")).not.toContain('data-page="p2.png"');
    const preview = preprocessMarkdown(text, "test", "", names);
    expect(preview.indexOf('data-page="p2.png"')).toBeGreaterThan(preview.lastIndexOf(end));
    const html = markdownToHtml(text, names);
    const doc = new DOMParser().parseFromString(html, "text/html");
    expect(doc.querySelector("pre [data-page], code [data-page], table [data-page]")).toBeNull();
    expect(htmlToMarkdown(html).match(/<!-- page: p2.png -->/gu)).toHaveLength(1);
  });
  it.each(["量程>20.png", " leading.png", "相册 (2) & %35.png", "$x$.png", "x$$y$$.png"])(
    "登记文件名不丢首字符或被 HTML 截断 %s", (name) => {
      const marker = "<!-- page: " + name + " -->";
      const text = marker + "\n正文";
      const root = document.createElement("div");
      root.innerHTML = preprocessMarkdown(text, "test", "", [name]);
      expect(root.querySelector<HTMLElement>("[data-page]")?.dataset["page"]).toBe(name);
      expect(htmlToMarkdown(markdownToHtml(text, [name]))).toContain(marker);
    },
  );
  it.each([
    ["~~~md\nA\n<!-- page: sample.png -->", "B\n~~~", "~~~"],
    ["<table>\n<tr><td>A</td></tr>", "<tr><td>B</td></tr>\n</table>", "</table>"],
    ["<table>\n<tr><td>A</td></tr>", "\n`x`\n\n<tr><td>B</td></tr>\n</table>", "</table>"],
    ["<table>\n<tr><td><table><tr><td>A</td></tr></table></td></tr>",
      "<tr><td>B</td></tr>\n</table>", "</table>"],
    ['<table title="</table>">\n<tr><td>A</td></tr>', "<tr><td>B</td></tr>\n</table>", "</table>"],
    ["<table>\n<!-- 暂不输出 </table> -->\n<tr><td>A</td></tr>",
      "<tr><td>B</td></tr>\n</table>", "</table>"],
    ["说明<table><tr><td>A</td></tr>", "<tr><td>B</td></tr>\n</table>", "</table>"],
    ["<table><tr><td>一</td></tr></table><table><tr><td>A</td></tr>",
      "<tr><td>B</td></tr>\n</table>", "</table>"],
    ["| A | B |\n| --- | --- |\n| 1 | 2 |", "| 3 | 4 |", "| 3 | 4 |"],
  ])("整块按起始页展示，后续正文对齐第二页 %s", (start, end, close) => {
    const text = [
      "<!-- page: p1.png -->", "标题", "", start, "<!-- page: p2.png -->",
      end, "", "第二页",
    ].join("\n");
    const preview = preprocessMarkdown(text, "test", "", names);
    expect(preview).toContain('data-page="p1.png"');
    expect(preview.indexOf('data-page="p2.png"')).toBeGreaterThan(preview.lastIndexOf(close));
    expect(preview.indexOf('data-page="p2.png"')).toBeLessThan(preview.indexOf("第二页"));
    expect(preview).not.toContain("<!-- page: p2.png -->");
    const html = markdownToHtml(text, names);
    const restored = htmlToMarkdown(html);
    expect(restored.match(/<!-- page: p2.png -->/gu)).toHaveLength(1);
    expect(restored.indexOf("p2.png")).toBeLessThan(restored.indexOf("第二页"));
    if (start.includes("~~~")) {
      expect(preview).toContain("<!-- page: sample.png -->");
      expect(restored).toContain("<!-- page: sample.png -->");
      expect(html.indexOf('data-page="p2.png"')).toBeGreaterThan(html.indexOf("</pre>"));
    } else {
      expect(html).toContain("</table>");
      expect(html.indexOf('data-page="p2.png"')).toBeGreaterThan(html.indexOf("</table>"));
    }
  });

  it("文末缺结束围栏时页标节点不会变成可见代码", () => {
    const text = "<!-- page: p1.png -->\n~~~md\nA\n<!-- page: p2.png -->\nB";
    const html = markdownToHtml(text, names);
    expect(html).toContain("A\nB");
    expect(html).not.toContain("&lt;div");
    expect(html.indexOf('data-page="p2.png"')).toBeGreaterThan(html.indexOf("</pre>"));
    expect(htmlToMarkdown(html).match(/<!-- page: p2.png -->/gu)).toHaveLength(1);
  });

  it.each([
    ["$$\na+b", "=c\n$$", "$$", "[data-math-display]"],
    ["$$a+b", "=c$$", "$$", "[data-math-display]"],
    ["$$\na+b", "=c$$", "$$", "[data-math-display]"],
    ["一式 $a_{n}", "+b=c$", "$", "[data-math-inline]"],
    ["一行 `a", "b`", "`", "code"],
  ])("定位标记不进入跨页的公式或行内代码 %s", (before, after, end, selector) => {
    const text = [
      "<!-- page: p1.png -->", "", before, "<!-- page: p2.png -->", after, "", "第二页",
    ].join("\n");
    const preview = preprocessMarkdown(text, "t", "", names);
    expect(preview.indexOf('data-page="p2.png"')).toBeGreaterThan(preview.lastIndexOf(end));
    expect(preview.indexOf('data-page="p2.png"')).toBeLessThan(preview.indexOf("第二页"));
    const html = markdownToHtml(text, names);
    const root = document.createElement("div");
    root.innerHTML = html;
    expect(root.querySelector(selector)).not.toBeNull();
    expect(root.querySelector(selector)?.textContent).not.toContain("data-page");
    expect(root.querySelectorAll("[data-page-anchor]")).toHaveLength(2);
    const restored = htmlToMarkdown(html);
    expect(restored).not.toContain("data-page");
    expect(restored.indexOf("<!-- page: p2.png -->")).toBeGreaterThan(restored.lastIndexOf(end));
    expect(restored.indexOf("p2.png")).toBeLessThan(restored.indexOf("第二页"));
  });

  it("未闭合的跨页公式在放置页界前结束", () => {
    const text = "<!-- page: p1.png -->\n$$\na\n<!-- page: p2.png -->\n=b";
    const preview = preprocessMarkdown(text, "t", "", names);
    expect(preview).toContain("$$\na\n=b\n$$");
    const restored = htmlToMarkdown(markdownToHtml(text, names));
    expect(restored).toContain("$$\na\n=b\n$$");
    expect(restored.indexOf("p2.png")).toBeGreaterThan(restored.lastIndexOf("$$"));
  });

  it.each(["", "\n", "  \n"])("归并保留的公式内部空行不能吞掉下一页 %j", (gap) => {
    const text = [
      "<!-- page: p1.png -->", "$$", "a+b", gap + "<!-- page: p2.png -->", "=c", "$$", "", "下一段",
    ].join("\n");
    const restored = htmlToMarkdown(markdownToHtml(text, names));
    expect(restored).toContain("$$\na+b\n" + gap + "=c\n$$");
    expect(restored).not.toContain("data-page");
    expect(restored.split("<!-- page: p2.png -->")).toHaveLength(2);
    expect(restored.indexOf("p2.png")).toBeLessThan(restored.indexOf("下一段"));
  });

  it("跨页行内不等式原样展示，公式外的标签仍按正文处理", () => {
    const text = "一式 $a<t\n<!-- page: p2.png -->\n+c>d$\n\n正文 <Unknown>";
    const preview = preprocessMarkdown(text, "t", "", names);
    expect(preview).toContain("$a<t\n+c>d$");
    expect(preview).toContain("&lt;Unknown&gt;");
    const restored = htmlToMarkdown(markdownToHtml(text, names));
    expect(restored).toContain("$a<t\n+c>d$");
  });

  it("先归并跨页公式再改写图片，富文本中只有实际插图", () => {
    const text = "一式 $\\text{![](images/p.jpg)}\n<!-- page: p2.png -->\n+1$\n\n![图](images/real.jpg)";
    const html = markdownToHtml(text, names, (md) => editorImagesToAssetUrls(md, "t"));
    const dom = new DOMParser().parseFromString(html, "text/html");
    expect([...dom.images].map((img) => img.getAttribute("src"))).toEqual([
      "/api/v1/tasks/t/assets/images/real.jpg",
    ]);
    expect(htmlToMarkdown(html)).toContain("$\\text{![](images/p.jpg)}\n+1$");
  });

  it("未登记的独立注释保留原文，不生成图像定位", () => {
    const text = "<!-- page: p1.png -->\n正文\n\n<!-- page: demo.png -->\n\n第二段";
    const preview = preprocessMarkdown(text, "test", "", names);
    expect(preview).not.toContain('data-page="demo.png"');
    const html = markdownToHtml(text, names);
    expect(html).not.toContain('data-page="demo.png"');
    expect(htmlToMarkdown(html)).toContain("<!-- page: demo.png -->");
  });
});

describe("转换交付、预览及编辑器的相同图片目标", () => {
  it.each([
    "$$\n\\text{![](images/p.jpg)}\n$$",
    "$$\n\\text{<img src='images/p.jpg'>}\n$$",
    "$$\\text{![](images/p.jpg)}\n+x$$",
    "$$\r\n\\text{📷}\r\n\r\n\\text{![](images/p.jpg)}\r\n$$",
    "$$x\n+1$$",
    String.raw`一式 $\text{![](images/p.jpg)}+1$`,
    "一式 $\\text{<img src='images/p.jpg'>}\n+1$",
    String.raw`一式 $$\text{![](images/p.jpg)}+1$$`,
  ])("公式的字面量不被改成资产地址，后文图片仍可加载 %s", (formula) => {
    const raw = formula + "\n\n![图](images/real.jpg)";
    const path = "/api/v1/tasks/t/assets/images/real.jpg";
    expect(preprocessMarkdown(raw, "t")).toContain(path);
    expect(preprocessMarkdown(raw, "t")).not.toContain("assets/images/p.jpg");
    const editor = editorImagesToAssetUrls(raw, "t");
    expect(editor).toBe(raw.replace("images/real.jpg", path));
    expect(editorAssetUrlsToImages(editor, "t")).toBe(raw);
  });

  it.each([
    "单价 $20 IMG 和 $30", "单价 $20 IMG$30", "前 $ IMG$，后 $z$",
    String.raw`前 \$IMG$，后 $z$`, "前 $x\n\nIMG+y$", "前 $xIMG 未闭合",
  ])("金额和残缺公式不能隐藏真实图片 %s", (template) => {
    const raw = template.replace("IMG", "![图](images/real.jpg)");
    expect(editorImagesToAssetUrls(raw, "t")).toContain("assets/images/real.jpg");
    expect(preprocessMarkdown(raw, "t")).toContain("assets/images/real.jpg");
    const doc = new DOMParser().parseFromString(
      markdownToHtml(raw, [], (text) => editorImagesToAssetUrls(text, "t")), "text/html",
    );
    expect(doc.images[0]?.getAttribute("src")).toBe("/api/v1/tasks/t/assets/images/real.jpg");
  });

  it.each([
    '![图[7]](images/p.jpg)', String.raw`![图\]7](images/p.jpg)`,
    '![图](<images/p.jpg> "图题")', '![图](images/p.jpg "图题")',
    '![图][link]\n\n[link]: images/p.jpg "标题"', '![link][]\n\n[link]: images/p.jpg',
    '![link]\n\n[link]: <images/p.jpg>',
    '> [a\n> b]: images/p.jpg\n\n![图][a b]',
    '> ![图][a\n> b]\n\n[a b]: images/p.jpg',
    '> > ![图][a\r\n> > b]\r\n\r\n[a b]: images/p.jpg',
    '> <img src="\n> images/p.jpg\n> ">',
    '> > <img\r\n> > src=\r\n> > "images/p.jpg">',
    '> 1. <img\n>    alt="图"\n>    src=" images/p.jpg ">',
    '![`x`](images/p.jpg)', '![`x`][a]\n\n[a]: images/p.jpg',
    '[`示例`](images/else.jpg) ![图](images/p.jpg)',
    '<img src="images/p.jpg" alt="图">', '<img src=images/p.jpg>',
    '<img src=" images/p.jpg ">', '<img src="images/p.jpg" SRC="images/ignored.jpg">',
    '<table><tr><td><IMG SRC="images/p.jpg"></td></tr></table>',
  ])("只重写图片目标并保留语法 %s", (source) => {
    const expected = source.replace("images/p.jpg", "/api/v1/tasks/t/assets/images/p.jpg");
    const result = editorImagesToAssetUrls(source, "t");
    expect(result).toBe(expected);
    expect(rewriteImageUrls(source, "t")).toBe(
      expected.replace(/src=(\/[^>]+)>/u, 'src="$1">'),
    );
    expect(editorAssetUrlsToImages(result, "t")).toBe(source);
  });

  it.each([
    "`![](images/p.jpg)`", "```md\n![](p_OCR/images/1.jpg)\n```",
    "~~~~md\n<!-- page: foo.jpg -->\n$$ a < b $$\n![](images/p.jpg)\n~~~~",
    "    <img src='images/p.jpg'>", "``<!-- page: foo.jpg --> ` <T>``",
    "````\n```\n<!-- page: a.jpg -->\n```\n````",
    "```md\n![](images/p.jpg)", String.raw`\![](images/p.jpg)`,
    "[普通链接](images/p.jpg)", "[普通链接][x]\n\n[x]: images/p.jpg",
  ])("保留图片、公式和页标的字面示例 %s", (sample) => {
    expect(editorImagesToAssetUrls(sample, "t")).toBe(sample);
    expect(preprocessMarkdown(sample, "t")).toBe(sample);
  });

  it.each(["![内](images/example.png)", '<img src="images/example.png">'])(
    "图片替代文字里的示例不单独改写，移除不可用图片也不留下半个标签 %s", (example) => {
      const raw = "图示 ![外 " + example + "](images/p.jpg) 尾文";
      const expected = raw.replace("images/p.jpg", "/api/v1/tasks/t/assets/images/p.jpg");
      expect(rewriteImageUrls(raw, "t")).toBe(expected);
      expect(editorImagesToAssetUrls(raw, "t")).toBe(expected);
      expect(rewriteImageUrls(raw.replace("images/p.jpg", "p_OCR/images/0.jpg"), "t")).toBe("图示  尾文");
    },
  );

  it("编辑器不把示例页锚点写成 HTML，仍保留真正的独立页标", () => {
    const source = "<!-- page: a.jpg -->\n\n~~~md\n<!-- page: b.jpg -->\n~~~\n";
    const html = markdownToHtml(source);
    expect(html).toContain('data-page="a.jpg"');
    const saved = htmlToMarkdown(html);
    expect(saved).toContain("<!-- page: b.jpg -->");
    expect(saved).not.toContain("data-page-anchor");
  });
});

describe("rewriteImageUrls", () => {
  const taskId = "abc-123";

  it("重写 images/ 开头的图片引用", () => {
    const input = "![alt](images/foo_1.jpg)";
    const result = rewriteImageUrls(input, taskId);
    expect(result).toBe(
      "![alt](/api/v1/tasks/abc-123/assets/images/foo_1.jpg)",
    );
  });

  it("重写多个图片引用", () => {
    const input = [
      "# 标题",
      "![](images/a_1.jpg)",
      "正文内容",
      "![图2](images/b_2.png)",
    ].join("\n");
    const result = rewriteImageUrls(input, taskId);
    expect(result).toContain("/api/v1/tasks/abc-123/assets/images/a_1.jpg");
    expect(result).toContain("/api/v1/tasks/abc-123/assets/images/b_2.png");
  });

  it("不修改已经是绝对路径的引用", () => {
    const input = "![alt](https://example.com/img.jpg)";
    const result = rewriteImageUrls(input, taskId);
    expect(result).toBe(input);
  });

  it("不修改非 images/ 开头的相对路径", () => {
    const input = "![alt](other/path.jpg)";
    const result = rewriteImageUrls(input, taskId);
    expect(result).toBe(input);
  });

  it("无图片引用时原样返回", () => {
    const input = "# 纯文本\n没有图片";
    const result = rewriteImageUrls(input, taskId);
    expect(result).toBe(input);
  });
});

describe("injectPageAnchors", () => {
  it("把单个 page 注释转成隐藏锚点 span", () => {
    const input = "段前\n<!-- page: page04696.jpg -->\n段后";
    const out = injectPageAnchors(input);
    expect(out).toContain(
      '<span class="page-anchor" data-page="page04696.jpg"></span>',
    );
    expect(out).not.toContain("<!--");
  });

  it("多个 page 标记都被替换", () => {
    const input = [
      "<!-- page: a.jpg -->",
      "# H1",
      "<!-- page: b.png -->",
      "text",
    ].join("\n");
    const out = injectPageAnchors(input);
    expect(out).toContain('data-page="a.jpg"');
    expect(out).toContain('data-page="b.png"');
    expect(out).not.toContain("<!-- page:");
  });

  it("兼容文件名含单个连字符", () => {
    const input = "<!-- page: page04696-2.jpg -->";
    const out = injectPageAnchors(input);
    expect(out).toContain('data-page="page04696-2.jpg"');
  });

  it("兼容文件名前后含空白", () => {
    const input = "<!--   page:   foo.jpg   -->";
    const out = injectPageAnchors(input);
    expect(out).toContain('data-page="foo.jpg"');
  });

  it("page 标记带相对路径时锚点归一化为裸文件名", () => {
    const input = "<!-- page: section/foo.jpg -->";
    const out = injectPageAnchors(input);
    expect(out).toContain('data-page="foo.jpg"');
    expect(out).not.toContain('data-page="section/foo.jpg"');
  });

  it("无 page 标记时原样返回", () => {
    const input = "# 标题\n正文无标记";
    expect(injectPageAnchors(input)).toBe(input);
  });

  it("不动其他 HTML 注释", () => {
    const input = "<!-- TODO: refactor -->\n<!-- page: x.jpg -->";
    const out = injectPageAnchors(input);
    expect(out).toContain("<!-- TODO: refactor -->");
    expect(out).toContain('data-page="x.jpg"');
  });

  it("data-page 内引号被转义（防 attr 注入）", () => {
    const input = '<!-- page: evil".jpg -->';
    const out = injectPageAnchors(input);
    expect(out).toContain('data-page="evil&quot;.jpg"');
  });
});

describe("preprocessMarkdown (集成：锚点 + 图片重写 + 标签转义)", () => {
  const taskId = "abc-123";

  it("同时注入锚点并重写图片", () => {
    const input = [
      "<!-- page: p1.jpg -->",
      "![](images/foo.jpg)",
    ].join("\n");
    const out = preprocessMarkdown(input, taskId);
    expect(out).toContain('data-page="p1.jpg"');
    expect(out).toContain("/api/v1/tasks/abc-123/assets/images/foo.jpg");
  });

  it("注释先转锚点 → 不会被标签白名单转义破坏", () => {
    const input = "<!-- page: a.jpg -->\n<Unknown>tag</Unknown>";
    const out = preprocessMarkdown(input, taskId);
    // 锚点保留
    expect(out).toContain('<span class="page-anchor" data-page="a.jpg">');
    // 非白名单 <Unknown> 被转义
    expect(out).toContain("&lt;Unknown&gt;");
  });
});

describe("normalizeDisplayMath", () => {
  it("在 HTML 代码中保留公式示例，在外部使用实际的公式节点", () => {
    const sample = "<code>$sample$</code>\n\n<pre><code>甲\n$$y$$\n乙</code></pre>";
    const content = sample + "\n\n正文 $answer$";
    const html = markdownToHtml(content);
    const doc = new DOMParser().parseFromString(html, "text/html");
    expect([...doc.querySelectorAll("code")].map((n) => n.textContent)).toEqual([
      "$sample$", "甲\n$$y$$\n乙",
    ]);
    expect([...doc.querySelectorAll<HTMLElement>("[data-latex]")].map((n) => n.dataset["latex"]))
      .toEqual(["answer"]);
  });

  it("单行 $$...$$ 拆成独占行的 display 形式", () => {
    const out = normalizeDisplayMath("$$ E = mc^2 $$");
    expect(out).toContain("$$\nE = mc^2\n$$");
  });

  it("已是多行块级时幂等（仍是独占行 $$，公式体不变）", () => {
    const body = "a + b";
    const out = normalizeDisplayMath(`$$\n${body}\n$$`);
    expect(out).toContain(`$$\n${body}\n$$`);
  });

  it("不动行内 $...$（保持行内）", () => {
    const input = "前 $a+b$ 后";
    expect(normalizeDisplayMath(input)).toBe(input);
  });
});

describe("escapeNonHtmlTags 跳过公式区", () => {
  it("公式内的 < > 不被转义（避免破坏 LaTeX）", () => {
    const input = "$a < b > c$";
    expect(escapeNonHtmlTags(input)).toBe(input);
  });

  it("公式外的非白名单标签仍被转义", () => {
    const out = escapeNonHtmlTags("$x<y$ 和 <Unknown>");
    expect(out).toContain("$x<y$");
    expect(out).toContain("&lt;Unknown&gt;");
  });
});

describe("escapeNonHtmlTags 跳过代码区（#27）", () => {
  it("围栏代码块内的 <...> 原样保留（C++ include 不被转义）", () => {
    const input = "```cpp\n#include <vector>\n```";
    // 整段代码块受保护，<vector> 不应变成 &lt;vector&gt;
    expect(escapeNonHtmlTags(input)).toBe(input);
  });

  it("行内代码内的 <...> 原样保留（Java 泛型不被转义）", () => {
    const input = "用 `List<String>` 存字符串";
    expect(escapeNonHtmlTags(input)).toBe(input);
  });

  it("代码区外的非白名单标签仍被转义（保护不外溢）", () => {
    const out = escapeNonHtmlTags("`List<String>` 之后 <Unknown> 标签");
    // 代码区内保真、代码区外照常转义
    expect(out).toContain("`List<String>`");
    expect(out).toContain("&lt;Unknown&gt;");
  });

  it("代码块与代码块之间的非白名单标签照常转义", () => {
    const input = "```\n<a>\n```\n中间 <Widget>\n```\n<b>\n```";
    const out = escapeNonHtmlTags(input);
    // 两个代码块内的 <a>/<b> 保真，块间的 <Widget> 被转义
    expect(out).toContain("```\n<a>\n```");
    expect(out).toContain("```\n<b>\n```");
    expect(out).toContain("&lt;Widget&gt;");
  });

  it("preprocessMarkdown 端到端：代码块内 <...> 往返不被转义", () => {
    const input = "```cpp\n#include <vector>\n```";
    const out = preprocessMarkdown(input, "task-1");
    expect(out).toContain("#include <vector>");
    expect(out).not.toContain("&lt;vector&gt;");
  });
});

describe("editor 图片 URL 正逆变换", () => {
  const taskId = "abc-123";

  it("forward：images/ → asset URL（markdown）", () => {
    const out = editorImagesToAssetUrls("![alt](images/foo_1.jpg)", taskId);
    expect(out).toContain("/api/v1/tasks/abc-123/assets/images/foo_1.jpg");
  });

  it("forward：多文档加 docDir 前缀", () => {
    const out = editorImagesToAssetUrls("![](images/x.jpg)", taskId, "doc-1");
    expect(out).toContain("/api/v1/tasks/abc-123/assets/doc-1/images/x.jpg");
  });

  it("forward 不剥离 _OCR/images 中间产物引用（与 rewriteImageUrls 不同）", () => {
    const input = "![](sub_OCR/images/3.jpg)";
    // 只匹配以 images/ 开头的引用，_OCR/images 原样保留
    expect(editorImagesToAssetUrls(input, taskId)).toBe(input);
  });

  it("round-trip：forward 后 reverse 还原回相对 images/（无 docDir）", () => {
    const input = "![alt](images/foo_1.jpg)";
    const fwd = editorImagesToAssetUrls(input, taskId);
    expect(editorAssetUrlsToImages(fwd, taskId)).toBe(input);
  });

  it("reverse 丢掉 docDir 前缀，回到稳定的相对 images/", () => {
    const input = "![](images/x.jpg)";
    const fwd = editorImagesToAssetUrls(input, taskId, "doc-1");
    // 逆变换不带 docDir：还原成相对 images/（下次加载再补前缀）
    expect(editorAssetUrlsToImages(fwd, taskId)).toBe(input);
  });

  it("reverse 不动指向其他任务 / 外链的 URL", () => {
    const other = "![](/api/v1/tasks/zzz/assets/images/y.jpg)";
    const ext = "![](https://example.com/a.png)";
    expect(editorAssetUrlsToImages(other, taskId)).toBe(other);
    expect(editorAssetUrlsToImages(ext, taskId)).toBe(ext);
  });

  it.each(["[![图][a]][a]", "![图][a] 和 [打开原图][a]", "![图][a] 和 [`原图`][a]"])(
    "编辑器展开共用定义时，链接和图片都保存相对地址 %s", (line) => {
      const raw = line + '\n\n[a]: images/x.jpg "标题"';
      const html = markdownToHtml(raw, [], (text) => editorImagesToAssetUrls(text, taskId, "doc"));
      const expanded = htmlToMarkdown(html);
      const saved = editorAssetUrlsToImages(expanded, taskId);
      expect(saved).not.toContain("/api/");
      expect(saved.match(/images\/x\.jpg/gu)).toHaveLength(2);
      expect(saved).toContain("标题");
    },
  );

  it("普通地址和行内代码保持原文，只还原本任务的图片目标", () => {
    const path = "/api/v1/tasks/abc-123/assets/doc/images/x.jpg";
    const other = path.replace("abc-123", "other");
    const raw = "[外链](https://example.com/a.jpg) [其他](" + other + ") `[示例](" + path + ")` " + path;
    expect(editorAssetUrlsToImages(raw, taskId)).toBe(raw);
  });

  it.each(["href", "HREF"])("编辑器将带图表格保存成 HTML 时也还原图片链接 %s", (attr) => {
    const path = "/api/v1/tasks/abc-123/assets/doc/images/x.jpg";
    const external = '<a href="https://example.com/x.jpg">外链</a>';
    const part = '<a title="原图" ' + attr + '="' + path + '">打开</a>';
    const raw = '<table><tr><td><img src="' + path + '"></td><td>' + part + external + "</td></tr></table>";
    expect(editorAssetUrlsToImages(raw, taskId)).toBe(raw.replaceAll(path, "images/x.jpg"));
    const literal = "`" + part + "`";
    expect(editorAssetUrlsToImages(literal, taskId)).toBe(literal);
    expect(editorImagesToAssetUrls(part.replace(path, "images/x.jpg"), taskId))
      .toBe(part.replace(path, "images/x.jpg"));
  });

  it("HTML <img> round-trip 同样还原", () => {
    const input = '<img src="images/manual_2.jpg" alt="">';
    const fwd = editorImagesToAssetUrls(input, taskId);
    expect(fwd).toContain("/api/v1/tasks/abc-123/assets/images/manual_2.jpg");
    expect(editorAssetUrlsToImages(fwd, taskId)).toBe(input);
  });

  it("taskId 缺失场景由调用方跳过；此处仅验证相对引用不被误伤", () => {
    // 已是相对路径、无 asset 前缀 → reverse 不应改动
    const input = "![](images/foo.jpg)";
    expect(editorAssetUrlsToImages(input, taskId)).toBe(input);
  });
});
