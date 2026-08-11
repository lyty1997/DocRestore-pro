#!/usr/bin/env node
/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
 */

"use strict";

const { spawnSync } = require("node:child_process");
const { existsSync, mkdirSync } = require("node:fs");
const { dirname, resolve } = require("node:path");

const rawUrl = process.argv[2];
if (rawUrl === undefined) {
  throw new Error("用法: node scripts/screenshot.js <http-url> [output.png]");
}

const pageUrl = new URL(rawUrl);
if (pageUrl.protocol !== "http:" && pageUrl.protocol !== "https:") {
  throw new Error("截图地址只允许 http/https URL");
}

const outputPath = resolve(process.argv[3] ?? "screenshots/current.png");
mkdirSync(dirname(outputPath), { recursive: true });

const chromePath = [
  "/usr/bin/google-chrome",
  "/usr/bin/google-chrome-stable",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].find((candidate) => existsSync(candidate));
if (chromePath === undefined) {
  throw new Error("未找到可用的 Chrome/Chromium 可执行文件");
}

const result = spawnSync(
  chromePath,
  [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--hide-scrollbars",
    "--window-size=1440,1800",
    "--virtual-time-budget=3000",
    `--screenshot=${outputPath}`,
    pageUrl.toString(),
  ],
  { stdio: "inherit", timeout: 30_000 },
);
if (result.error !== undefined) {
  throw result.error;
}
if (result.status !== 0) {
  throw new Error(`Chrome 截图失败，退出码 ${String(result.status)}`);
}

process.stdout.write(`${outputPath}\n`);
