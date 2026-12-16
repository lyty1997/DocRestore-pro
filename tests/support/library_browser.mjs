/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

/** 分阶段在全新的 Chrome 会话中执行。测试身份只来自 Python 父进程的匿名管道。 */
import { strict as assert } from "node:assert";
import { execFile } from "node:child_process";
import { readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { promisify } from "node:util";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright-core");
const vite = await import(createRequire(new URL("../../frontend/package.json", import.meta.url)).resolve("vite"));
const parts = [];
for await (const chunk of process.stdin) parts.push(chunk);
const input = JSON.parse(Buffer.concat(parts).toString("utf8"));
assert.match(input.target, /^http:\/\/127\.0\.0\.1:\d+$/u);
const server = await vite.createServer({
  root: resolve("frontend"),
  envFile: false,
  server: { host: "127.0.0.1", port: 0, proxy: { "/api": { target: input.target, changeOrigin: true } } },
  logLevel: "error",
});
await server.listen();
const url = "http://127.0.0.1:" + String(server.httpServer.address().port) + "/#library";
const browser = await chromium.launch({
  executablePath: input.chrome, headless: true, args: ["--no-sandbox", "--disable-gpu"],
});
const context = await browser.newContext({
  locale: "zh-CN", viewport: { width: 1440, height: 980 }, acceptDownloads: true,
});
const page = await context.newPage();
page.setDefaultTimeout(14_000);
const failures = [];
page.on("pageerror", (error) => failures.push(error.name));
context.on("response", (response) => {
  // 切换或刷新页面也会重新查询引擎状态。记录状态码即可，不保留请求内容。
  if (response.status() >= 500) failures.push("HTTP " + response.status());
});
const button = (name) => page.getByRole("button", { name, exact: true });
const tab = (text) => page.locator(".lib-tabs button").filter({ hasText: text });
const item = (text) => page.locator(".lib-item").filter({ hasText: text });
const capture = async (name) => page.screenshot({ path: join(input.output, name + ".png"), fullPage: true });
const add = async () => button("添加资料").click();

async function login() {
  const initial = await context.storageState();
  assert.equal(initial.origins.length, 0);
  assert.equal(initial.cookies.length, 0);
  await page.goto(url);
  await page.locator(".missing-token-banner-btn").click();
  await page.locator(".token-input").fill(input.testIdentity);
  await page.locator(".token-save-btn").click();
  await page.locator(".modal-close-btn").click();
  await page.locator(".lib-tabs").waitFor();
}

async function paste(name, text) {
  await add();
  await page.getByLabel("资料名称").fill(name);
  await page.locator(".lib textarea").fill(text);
  await page.getByLabel("保留天数").fill("1");
  await button("生成暂存预览").click();
}

async function before() {
  await paste("导出记录", input.query);
  await item("导出记录").waitFor();
  await page.locator(".lib-detail .lib-soon").waitFor();
  const observer = await context.newPage();
  await observer.goto(url);
  await observer.locator(".lib-text").waitFor();
  assert.equal(await observer.locator(".lib-text").textContent(), input.query);
  const file = page.waitForEvent("download");
  await page.locator(".lib-actions").getByText("仅导出").click();
  const download = await file;
  assert.equal(await readFile(await download.path(), "utf8"), input.query);
  await tab("仅导出").and(page.locator('[aria-pressed="true"]')).waitFor();
  await observer.evaluate(() => globalThis.dispatchEvent(new Event("focus")));
  await observer.locator('.lib-tabs button[aria-pressed="true"]').filter({ hasText: "仅导出" }).waitFor();
  await observer.locator(".lib-text").waitFor();
  assert.equal(await observer.locator(".lib-text").textContent(), input.query);
  await observer.close();
  await paste("受限项", input.notice + "\n\n" + input.query);
  await page.locator(".lib-detail .lib-warning").waitFor();
  assert.equal(await page.locator(".lib-actions button").count(), 1);
  assert.equal((await page.locator(".lib-list").textContent()).includes("受限项"), false);
  await page.route("**/api/v1/staged-documents", async (route) => {
    const response = await route.fetch();
    assert.equal(response.status(), 202);
    const { operation_id } = await response.json();
    const path = input.target + "/api/v1/operations/" + operation_id;
    for (let attempt = 0; attempt < 100; attempt++) {
      const reply = await page.request.get(path, {
        headers: { Authorization: "Bearer " + input.testIdentity },
      });
      const body = await reply.json();
      if (body.state === "pending") {
        await route.abort("connectionreset");
        return;
      }
      await new Promise((done) => setTimeout(done, 50));
    }
    throw new Error("发布未完成");
  }, { times: 1 });
  await paste("待核对记录", input.body);
  await page.locator(".lib-add [role=alert]").waitFor();
  console.log("浏览器已核实实际下载、受限项和发布后断连");
}

async function after() {
  await item("待核对记录").waitFor();
  await page.locator(".lib-text").waitFor();
  assert.equal(await page.locator(".lib-text").textContent(), input.body);
  await capture("pending");
  await tab("准备中").click();
  await page.locator(".lib-list strong").getByText("准备中").waitFor();
  await writeFile(input.hold + ".resume", "");
  await item("other.md").waitFor();
  await tab("仅导出").click();
  await item("导出记录").waitFor();
  await tab("隔离核对").click();
  await page.locator(".lib-warning").waitFor();
  await capture("isolated");
  const discards = [];
  await page.route("**/api/v1/staged-documents/*", async (route) => {
    if (route.request().method() !== "DELETE") return route.continue();
    const response = await route.fetch();
    assert.equal(response.status(), 200);
    discards.push({
      url: route.request().url(), key: await route.request().headerValue("idempotency-key"),
      result: await response.json(),
    });
    if (discards.length === 1) await route.abort("connectionreset");
    else await route.fulfill({ response });
  });
  await button("丢弃").click();
  await page.locator(".lib-actions .lib-remove").click();
  await page.locator(".lib [role=alert]").first().waitFor();
  await tab("仅导出").click();
  await item("导出记录").waitFor();
  await tab("隔离核对").click();
  await page.locator(".lib-empty").waitFor();
  assert.equal(await page.locator(".lib-text").count(), 0);
  assert.equal(discards.length, 1);
  assert.equal(discards[0].result.state, "deleted");
  await button("确认").click();
  await page.locator(".lib-message").getByText("已丢弃暂存").waitFor();
  assert.equal(discards.length, 2);
  assert.ok(discards[0].key);
  assert.deepEqual(discards[0], discards[1]);
  await page.unroute("**/api/v1/staged-documents/*");
  await add();
  await button("任务结果").click();
  const choice = page.locator(".lib-add select").first();
  await choice.locator("option:not([disabled])").first().waitFor({ state: "attached" });
  await choice.selectOption({ index: 1 });
  await page.locator(".lib-options input").first().check();
  await capture("task");
  await button("生成暂存预览").click();
  await item("document").waitFor();
  await page.locator(".lib-text").waitFor();
  assert.equal(await page.locator(".lib-text").textContent(), input.body);
  await capture("delivered");
  await add();
  await button("上传文件").click();
  await page.locator(".lib-add input[type=file]").setInputFiles(input.manual);
  await button("生成暂存预览").click();
  await item("manual.md").waitFor();
  await page.locator(".lib-text").waitFor();
  assert.equal(await page.locator(".lib-text").textContent(), await readFile(input.manual, "utf8"));
  await capture("manual");
  await page.setViewportSize({ width: 980, height: 800 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture("narrow");
  console.log("新浏览器已重新认证，核实四组续办、丢弃和真实 A、B 预览");
}

async function revision(expected) {
  const blocks = page.locator(".lib-revision .lib-block pre");
  await blocks.first().waitFor();
  const content = (await blocks.allTextContents()).map((part) => part.trim()).join("\n\n");
  assert.equal(content, expected.trim());
  const id = await page.locator(".lib-revision select").inputValue();
  assert.match(id, /^[a-f0-9]{32}$/u);
  return id;
}

async function admission() {
  await item("document").click();
  await page.locator(".lib-detail h2").getByText("document").waitFor();
  await button("选择录入方式").click();
  await page.locator(".lib-admission").getByText("未分类").waitFor();
  await capture("admission");
  const results = [];
  const keys = [];
  const decisions = [];
  await page.route("**/api/v1/staged-documents/*/library-import", async (route) => {
    const response = await route.fetch();
    assert.equal(response.status(), 200);
    results.push(await response.json());
    keys.push(await route.request().headerValue("idempotency-key"));
    decisions.push(route.request().postData());
    if (results.length === 1) await route.abort("connectionreset");
    else await route.fulfill({ response });
  }, { times: 2 });
  await button("确认录入").click();
  await page.locator(".lib-admission [role=alert]").getByText("未收到回执", { exact: false }).waitFor();
  const view = page.waitForResponse("**/api/v1/operations/" + results[0].operation_id);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  assert.equal((await (await view).json()).state, "admitted");
  await page.locator(".lib-detail h2").getByText("document", { exact: true }).waitFor({ state: "hidden" });
  await page.locator(".lib-detail h2").waitFor();
  assert.equal(await page.getByText("内容或权限已变化", { exact: false }).count(), 0);
  await capture("admission-replay");
  await button("确认录入").click();
  const id = await revision(input.body);
  assert.equal(results.length, 2);
  assert.deepEqual(results[0], results[1]);
  assert.ok(keys[0] && keys[0] === keys[1]);
  assert.equal(decisions[0], decisions[1]);
  assert.equal(id, results[0].revision_id);
  await capture("admitted-a");
  await button("暂存").click();
  await item("manual.md").click();
  await page.locator(".lib-detail h2").getByText("manual.md").waitFor();
  await button("选择录入方式").click();
  const original = page.locator(".lib-admission input[type=checkbox]").first();
  await original.waitFor();
  assert.equal(await original.isChecked(), true);
  // 暂停回执，用户已改选另一项并调整保留范围。旧回执不能卸载新表单。
  let resume;
  const paused = new Promise((resolve) => { resume = resolve; });
  await page.route("**/api/v1/staged-documents/*/library-import", async (route) => {
    const response = await route.fetch();
    assert.equal(response.status(), 200);
    await paused;
    await route.fulfill({ response });
  }, { times: 1 });
  await button("确认录入").click();
  await tab("仅导出").click();
  await item("导出记录").waitFor();
  await button("选择录入方式").click();
  await button("取消全部原件").click();
  resume();
  await page.locator(".lib-message").getByText("先前操作", { exact: false }).waitFor();
  assert.equal(await button("全选原件").count(), 1);
  await button("已录入").click();
  await item("manual.md").click();
  await revision(await readFile(input.manual, "utf8"));
  await page.locator(".lib-revision .lib-block details").last().locator("summary").click();
  await capture("admitted-b");
  const event = page.waitForEvent("download");
  await page.locator(".lib-revision").getByText("下载", { exact: true }).click();
  assert.deepEqual(await readFile(await (await event).path()), await readFile(input.manual));
  await button("暂存").click();
  await tab("仅导出").click();
  await item("导出记录").waitFor();
  await button("选择录入方式").click();
  await button("取消全部原件").click();
  const shared = page.locator(".lib-admission .lib-warning input");
  await shared.waitFor();
  assert.equal(await button("确认录入").isDisabled(), true);
  await shared.check();
  await button("确认录入").click();
  await revision(input.query);
  assert.equal(await page.locator(".lib-revision .lib-asset").count(), 0);
  console.log("A 断连后同键重放，B 原件默认勾选并按字节下载，导出项取消同文原件后确认");
}

async function append() {
  await add();
  await button("任务结果").click();
  const choice = page.locator(".lib-add select").first();
  await choice.locator("option:not([disabled])").first().waitFor({ state: "attached" });
  await choice.selectOption({ index: 1 });
  await page.locator(".lib-options input").first().check();
  await button("生成暂存预览").click();
  await item("document").waitFor();
  await button("选择录入方式").click();
  const select = page.locator(".lib-admission select");
  const prior = await select.locator("option").filter({ hasText: "document" }).getAttribute("value");
  assert.ok(prior);
  await select.selectOption(prior);
  await page.locator(".lib-admission .lib-warning").getByText("质量与告警", { exact: false }).waitFor();
  await capture("warning-diff");
  await button("确认录入").click();
  const current = await revision(input.body);
  const versions = page.locator(".lib-revision select");
  assert.equal(await versions.locator("option").count(), 2);
  await versions.selectOption({ index: 1 });
  await page.locator(".lib-revision header small").getByText("历史版", { exact: false }).waitFor();
  assert.notEqual(current, await revision(input.body));
  await capture("historical");
  console.log("A 仅告警变化，追加后按新旧固定版本逐段回读");
}

async function removeSource() {
  await button("已录入").click();
  await button("备份正式库").click();
  await page.locator(".lib-backup").getByText("恢复后不会找回暂存", { exact: false }).waitFor();
  await button("确认备份").click();
  const status = page.locator(".lib-backup [role=status]");
  await status.getByText("已备份 3 个来源、4 个版本、3 份文件", { exact: false }).waitFor();
  const directory = await status.locator("code").textContent();
  assert.match(directory, /^backups\/[a-f0-9]{32}\/$/u);
  await capture("backup");
  await item("document").click();
  await page.locator(".lib-revision h2").getByText("document").waitFor();
  await revision(input.body);
  await button("删除来源").click();
  await page.locator(".lib-actions .lib-warning").getByText("全部 2 个版本", { exact: false }).waitFor();
  await capture("delete-confirm");
  await button("取消").click();
  await revision(input.body);
  await button("删除来源").click();
  // 在服务器收到删除前重取清单。追加版本也不能选回用户刚确认删除的来源。
  let resume;
  const held = new Promise((resolve) => { resume = resolve; });
  await page.route(/\/api\/v1\/sources\/[^/?]+\?expected_revision_id=/u, async (route) => {
    await held;
    await route.continue();
  }, { times: 1 });
  await page.locator(".lib-actions .lib-remove").click();
  await button("暂存").click();
  await item("other.md").click();
  await button("选择录入方式").click();
  const targets = page.locator(".lib-admission select option");
  await targets.filter({ hasText: "manual.md" }).waitFor({ state: "attached" });
  const before = await targets.filter({ hasText: "document" }).count();
  resume();
  await page.locator(".lib-message").getByText("已删除所有版本", { exact: false }).waitFor();
  assert.deepEqual([before, await targets.filter({ hasText: "document" }).count()], [0, 0]);
  assert.equal(await targets.filter({ hasText: "manual.md" }).count(), 1);
  await button("已录入").click();
  assert.equal(await item("document").count(), 0);
  await item("manual.md").click();
  await revision(await readFile(input.manual, "utf8"));
  assert.equal(await status.locator("code").textContent(), directory);
  await capture("survivor");
  console.log("取消后 A 仍在，随后删除两版 A，B 仍可回读");
}

try {
  if (input.phase === "after") {
    // 原生截图命令使用全新未登录实例，另保存上述真实登录界面。
    await promisify(execFile)(process.execPath, [
      "scripts/screenshot.js", url, join(input.output, "screenshots/current.png"),
    ], { timeout: 38_000 });
  }
  await login();
  if (input.phase === "before") await before();
  else if (input.phase === "after") await after();
  else if (input.phase === "admission") await admission();
  else if (input.phase === "append") await append();
  else await removeSource();
  assert.deepEqual(failures, []);
} catch (error) {
  await page.locator(".token-input").evaluateAll((fields) => {
    for (const field of fields) field.value = "";
  });
  await capture("error");
  console.error("浏览器验证失败", input.phase, error.name, error.stack?.split("\n")
    .filter((line) => line.includes("library_browser.mjs")));
  process.exitCode = 1;
} finally {
  await context.close();
  await browser.close();
  await server.close();
}
