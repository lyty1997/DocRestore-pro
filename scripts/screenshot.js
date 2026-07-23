#!/usr/bin/env node
// Copyright 2026 @lyty1997
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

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
