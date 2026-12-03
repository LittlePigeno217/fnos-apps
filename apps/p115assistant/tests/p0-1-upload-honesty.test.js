"use strict";

/**
 * P0-1 补丁 A（上传侧诚实收尾）随附用例。
 * 应用 `p0-1-a-upload-honesty.patch` 后，把本文件复制为
 * `apps/p115assistant/tests/p0-1-a-upload-honesty.test.js` 再运行：
 *   node --test tests/p0-1-a-upload-honesty.test.js
 *
 * 约束：不联网、不连 NAS；仅用 fake client。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

test("A 风控冷却中止上传：历史 ok=false 且摘要含「未完成」", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p01a-"));
  const store = new Store(dir);
  store.updateConfig({ upload_media_extensions: ".mkv,.mp4" });
  const server = new Server(store);
  LIVE.push(server);

  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  fs.writeFileSync(path.join(srcDir, "a.mkv"), "x");

  server._getClient = () => ({
    async getItemById() { return { type: "dir", fileid: "1", path: "/Media" }; },
    async ensureRemoteDir() { return "1"; },
    async uploadFile() { return { success: true, reused: false }; },
  });

  server._riskState.limited = true;
  server._riskState.limitedAt = Date.now();
  server._riskState.limitedUntil = Date.now() + 60 * 1000;
  server._riskState.limitedMessage = "模拟：上游限流";

  const mapping = { id: "m1", name: "m1", source: srcDir, target_cid: "1" };
  const summary = await server._runUploadMapping(mapping, store.getConfig());

  assert.equal(typeof summary, "string");
  assert.ok(summary.includes("未完成"), "摘要应标记本轮未完成，实际：" + summary);

  const entry = store.getHistory()
    .slice()
    .reverse()
    .find((it) => it && it.type === "upload" && String(it.title || "").startsWith("上传扫描"));
  assert.ok(entry, "应写入一条上传扫描历史");
  assert.equal(entry.ok, false, "风控冷却中止不能被记为成功");
  assert.ok(String(entry.detail || "").includes("未完成"), "历史 detail 应含「未完成」");
});
