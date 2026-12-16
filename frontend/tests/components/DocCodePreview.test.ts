/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

import { describe, expect, it } from "vitest";

import { preprocessMarkdown } from "../../src/features/task/markdown";
import { markdownToHtml } from "../../src/features/task/markdownRoundtrip";
import {
  extractPageNamesFromMarkdown,
  filterImagesForDoc,
} from "../../src/features/task/sourceImages";

describe("DocCodePreview source image filtering", () => {
  it.each(["\n", "\r\n", "\r"])("旧任务表格后的页标与公式内示例共用同一判定 %j", (lf) => {
    const md = [
      "<table><tr><td>图</td></tr></table>", "<!-- page: p.png -->",
      "正文", "$$", "x", "<!-- page: demo.png -->", "y", "$$", "尾段",
    ].join(lf);
    const files = ["p.png", "demo.png", "unused.png"];
    expect(filterImagesForDoc(files, "", md)).toEqual(["p.png"]);
    for (const html of [preprocessMarkdown(md, "task"), markdownToHtml(md)]) {
      expect(html).toContain('data-page="p.png"');
      expect(html).not.toContain('data-page="demo.png"');
    }
  });

  it.each(["\n", "\r\n", "\r", "\u2028", "\u2029", "\u0085"])(
    "登记时仅以 Markdown 换行划分页标 %j", (separator) => {
      const fake = "<!-- page: p.png -->";
      const md = "正文" + separator + fake + separator + "示例\n" + fake + "\n尾段";
      const files = ["p.png"];
      const real = /[\r\n]/u.test(separator) ? [] : files;
      expect(filterImagesForDoc(files, "", md, files)).toEqual(real);
      for (const html of [preprocessMarkdown(md, "task", "", files), markdownToHtml(md, files)]) {
        expect(html.includes('data-page="p.png"')).toBe(real.length === 1);
      }
    },
  );

  it("有分册登记时不从父目录补领同名照片", () => {
    const input = ["1.png", "chapter/1.png", "other/1.png"];
    const page = "<!-- page: 1.png -->\n正文";
    expect(filterImagesForDoc(input, "chapter/leaf", page, ["1.png"])).toEqual([]);
    expect(filterImagesForDoc(input, "removed", page, ["1.png"])).toEqual([]);
    expect(filterImagesForDoc(input, "chapter", page, ["1.png"]))
      .toEqual(["chapter/1.png"]);
  });

  it("实际页界可跨过代码块，正文注释不能登记额外源图", () => {
    const images = ["p1.png", "p2.png", "demo.png", "comment.png"];
    const markdown = [
      "<!-- page: p1.png -->", "标题", "<!-- page: comment.png -->", "~~~md",
      "<!-- page: demo.png -->", "<!-- page: p2.png -->", "示例", "~~~", "第二页",
    ].join("\n");
    expect(filterImagesForDoc(images, "", markdown, ["p1.png", "p2.png"]))
      .toEqual(["p1.png", "p2.png"]);
    expect(filterImagesForDoc(images, "", markdown, [])).toEqual([]);
    expect(filterImagesForDoc(images, "", markdown))
      .toEqual(["p1.png", "comment.png"]);
  });

  it("源图列表与正文共用独立页标，忽略代码示例和行内伪标记", () => {
    const markdown = [
      "<!-- page: p1.png -->", "~~~html", "<!-- page: p2.png -->", "~~~",
      "", "    <!-- page: p3.png -->", "", "正文 <!-- page: p4.png -->",
    ].join("\n");
    expect(filterImagesForDoc(
      ["p1.png", "p2.png", "p3.png", "p4.png"], "", markdown,
    )).toEqual(["p1.png"]);
  });

  it("分册缺少预览时不显示别册的同名页或其他源图", () => {
    const images = ["a/p1.png", "b/p2.png"];
    expect(filterImagesForDoc(images, "a", "<!-- page: p2.png -->")).toEqual([]);
    expect(filterImagesForDoc(images, "empty")).toEqual([]);
  });

  it("按输入叶目录查找，同名嵌套图不重复命中", () => {
    const images = ["a/p1.png", "a/sub/p1.png", "b/p1.png"];
    expect(filterImagesForDoc(images, "a", "<!-- page: p1.png -->")).toEqual(["a/p1.png"]);
    expect(filterImagesForDoc(images, undefined, "<!-- page: b/p1.png -->"))
      .toEqual(["b/p1.png"]);
  });

  it("按 markdown page marker 过滤边界拆分出的扁平多文档源图", () => {
    const images = ["p1.jpg", "p2.jpg", "p3.jpg"];
    const markdown = [
      "<!-- page: p2.jpg -->",
      "第二篇正文",
      "<!-- page: p3.jpg -->",
    ].join("\n");

    expect(filterImagesForDoc(images, "报告B", markdown)).toEqual([
      "p2.jpg",
      "p3.jpg",
    ]);
  });

  it("子目录加边界拆分时剥掉输出标题目录后匹配源图前缀", () => {
    const images = [
      "section/p1.jpg",
      "section/p2.jpg",
      "other/p2.jpg",
      "other/p3.jpg",
    ];
    const markdown = [
      "<!-- page: p2.jpg -->",
      "section 下第二篇正文",
    ].join("\n");

    expect(filterImagesForDoc(images, "section/报告B", markdown)).toEqual([
      "section/p2.jpg",
    ]);
  });

  it("page marker 带相对路径时仍按同一 page key 匹配源图", () => {
    const images = [
      "section/p1.jpg",
      "section/p2.jpg",
      "other/p2.jpg",
    ];
    const markdown = [
      "<!-- page: section/p2.jpg -->",
      "section 下第二篇正文",
    ].join("\n");

    expect(filterImagesForDoc(images, "section/报告B", markdown)).toEqual([
      "section/p2.jpg",
    ]);
  });

  it("没有 page marker 时保留旧的 doc_dir 前缀过滤", () => {
    const images = ["a/p1.jpg", "a/p2.jpg", "b/p3.jpg"];

    expect(filterImagesForDoc(images, "a", "# 无页标记")).toEqual([
      "a/p1.jpg",
      "a/p2.jpg",
    ]);
  });

  it("提取 page marker 时保留顺序并去重", () => {
    const markdown = [
      "<!-- page: p1.jpg -->",
      "正文",
      "<!-- page: p2.jpg -->",
      "<!-- page: p1.jpg -->",
    ].join("\n");

    expect(extractPageNamesFromMarkdown(markdown)).toEqual([
      "p1.jpg",
      "p2.jpg",
    ]);
  });

  it("按 slide 渲染图 marker 过滤出当前 PPTX 子文档的每页幻灯片", () => {
    const images = [
      "alpha/alpha_slide_0001.png",
      "alpha/alpha_slide_0002.png",
      "beta/beta_slide_0001.png",
    ];
    const markdown = [
      "<!-- page: beta_slide_0001.png -->",
      "beta 第一页",
    ].join("\n");

    expect(filterImagesForDoc(images, "beta", markdown)).toEqual([
      "beta/beta_slide_0001.png",
    ]);
  });
});
