/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, cleanup, render } from "@testing-library/react";
import type { TiptapEditorHTMLElement } from "@tiptap/core";
import { afterEach, expect, it } from "vitest";

import { blockAtCursor, MarkdownWysiwygEditor } from "../../src/components/MarkdownWysiwygEditor";
import { markdownToHtml } from "../../src/features/task/markdownRoundtrip";
import { LanguageProvider } from "../../src/i18n";

afterEach(cleanup);

function openEditor(value: string) {
  let saved = "";
  const { container } = render(
    <LanguageProvider>
      <MarkdownWysiwygEditor value={value} pageNames={["p.png", " p.png"]} taskId="local" docDir="one"
        onChange={(next) => { saved = next; }} />
    </LanguageProvider>,
  );
  const editor = container.querySelector<TiptapEditorHTMLElement>(".wysiwyg-prose")?.editor;
  if (!editor) throw new Error("编辑器未加载");
  return { editor, lastChange: () => saved };
}

function mount(body: string, first = "首页") {
  const value = "<!-- page: p.png -->\n\n" + first + "\n\n<!-- page:  p.png -->\n\n" + body + "\n\n尾段";
  const { editor, lastChange } = openEditor(value);
  const end = editor.state.doc.content.size - 1;
  act(() => { editor.chain().setTextSelection(end).insertContent("补记").run(); });
  return { editor, saved: lastChange() };
}

it.each(["", "# 标题", "$$a+b$$", "<!-- page:  p.png -->\n\n正文"])(
  "首次插入截图不会替换尚未主动选中的首页页标 %s", (body) => {
    const first = "<!-- page: p.png -->";
    const { editor, lastChange } = openEditor(first + "\n\n" + body);
    act(() => { editor.commands.setImage({ src: "images/manual.jpg" }); });
    expect(lastChange()).toContain(first);
    expect(lastChange()).toContain("images/manual.jpg");
    if (body.includes("p.png")) expect(lastChange()).toContain("<!-- page:  p.png -->");
    if (body.includes("a+b")) expect(lastChange()).toContain("a+b");
    // 页标仍可以显式整块选择和删除。
    act(() => { editor.chain().setNodeSelection(0).deleteSelection().run(); });
    expect(lastChange()).not.toContain(first);
  },
);

it("光标高亮和重截插图使用登记的原名，不能选中去空格后的同名图片", () => {
  const { editor, saved } = mount("第二页");
  expect(saved).toContain("<!-- page:  p.png -->");
  expect(blockAtCursor(editor)).toEqual({ page: " p.png", text: "尾段补记" });
});

it("编辑尾段不把跨页 HTML 代码里的登记页界改成源码", () => {
  const sample = "甲\n<!-- page: sample.png -->\n$$x$$";
  const { editor, saved } = mount("乙</code></pre>", "<pre><code>" + sample);
  expect(saved).toContain(sample);
  expect(saved).toContain("乙");
  expect(saved.match(/<!-- page: {2}p\.png -->/gu)).toHaveLength(1);
  expect(saved.indexOf("<!-- page:  p.png -->")).toBeGreaterThan(saved.indexOf("乙"));
  expect(blockAtCursor(editor)?.page).toBe(" p.png");
});

it.each(["[![图][a]][a]", "[![图][a]](https://example.com/note)"])(
  "编辑尾段后保留图片所在段落和可点击目标 %s", (link) => {
    const { saved } = mount('前文 ' + link + ' 后文\n\n[a]: images/x.jpg "图题"');
    expect(saved).not.toContain("/api/");
    const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
    const img = doc.querySelector("a > img");
    expect(img?.getAttribute("src")).toBe("images/x.jpg");
    expect(img?.getAttribute("title")).toBe("图题");
    expect(img?.closest("a")?.getAttribute("href")).toBe(
      link.includes("https:") ? "https://example.com/note" : "images/x.jpg",
    );
    expect(img?.closest("p")?.textContent).toBe("前文  后文");
  },
);

it("实际表格回写后图文链接均为相对地址", () => {
  const { saved } = mount("| 图 | 链接 |\n|---|---|\n| ![图][a] | [原图][a] |\n\n[a]: images/x.jpg");
  expect(saved).not.toContain("/api/");
  const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
  expect(doc.querySelector("table img")?.getAttribute("src")).toBe("images/x.jpg");
  expect(doc.querySelector("table a")?.getAttribute("href")).toBe("images/x.jpg");
});

it.each([
  "[原图](images/p.jpg)", '[原图][a]\n\n[a]: images/p.jpg',
  '<a href="images/p.jpg">原图</a>',
  '<table><tr><td><a href="images/p.jpg">原图</a></td></tr></table>',
])("编辑其他段落时保留独立的本地图片链接 %s", (body) => {
  const { saved } = mount(body);
  const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
  expect(doc.querySelector("a")?.getAttribute("href")).toBe("images/p.jpg");
});

it("跨页预排版文字中的图片与链接在编辑其他段落后仍可用", () => {
  const path = "images/$x$.jpg";
  const first = '<pre><code>甲\n  <a href="' + path + '">查看原图</a>';
  const { saved } = mount('<img src="' + path + '" alt="示意图">\n乙</code></pre>', first);
  expect(saved).not.toContain("/api/");
  const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
  expect(doc.querySelector("pre a")?.getAttribute("href"), saved).toBe(path);
  expect(doc.querySelector("pre img")?.getAttribute("src")).toBe(path);
  expect(doc.querySelector("pre")?.textContent).toContain("甲\n  查看原图");
  expect(saved.indexOf("<!-- page:  p.png -->")).toBeGreaterThan(saved.indexOf("乙"));
});

it("无表头的 HTML 表格不会把编辑器公式占位符写进成稿", () => {
  const { saved } = mount("<table><tr><td>起\n$$x_1$$\n止</td></tr></table>");
  expect(saved).not.toContain("data-latex");
  expect(saved).not.toContain("∑");
  expect(saved).toMatch(/\$\$\s*x_1\s*\$\$/u);
  const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
  expect(doc.querySelector("td")?.textContent).toContain("止");
});

it.each(["\n", "\n\n"])("编辑后仍可读取跨页表格的示例页标和公式 %j", (between) => {
  const example = "<!-- page: sample.png -->";
  const first = "<table><tr><td>甲" + between + example + between + "$$x<y$$";
  const { saved } = mount("乙</td></tr></table>", first);
  const html = markdownToHtml(saved, ["p.png", " p.png"]);
  const doc = new DOMParser().parseFromString(html, "text/html");
  expect(doc.querySelector("td")?.textContent).toContain(example);
  expect(doc.querySelector<HTMLElement>("td [data-latex]")?.dataset["latex"]).toBe("x<y");
  expect(doc.querySelectorAll("[data-page]")).toHaveLength(2);
  expect(doc.querySelector("td [data-page]")).toBeNull();
});

it.each([
  ["", "", "body"], ["> ", "> ", "blockquote"],
  ["- ", "  ", "ul li"], ["> 1. ", ">    ", "blockquote ol li"],
])("保存时保留 %s 中的表格、代码示例和插图", (prefix, more, container) => {
  const table = "<table><tr><td>Cell</td></tr></table>";
  const sample = '<img src="images/fake.png">';
  const tail = ["~~~html", sample, table, "~~~", "![图](images/real.png)"];
  const { saved } = mount(prefix + table + "\n" + tail.map((line) => more + line).join("\n"));
  expect(saved).not.toContain("/api/");
  const doc = new DOMParser().parseFromString(markdownToHtml(saved), "text/html");
  expect(doc.querySelectorAll("img")).toHaveLength(1);
  expect(doc.querySelectorAll("table")).toHaveLength(1);
  expect(doc.querySelector(container + " table")?.textContent).toContain("Cell");
  expect(doc.querySelector(container + " pre")?.textContent).toContain(sample + "\n" + table);
  expect(doc.querySelector(container + " img")?.getAttribute("src")).toBe("images/real.png");
});
