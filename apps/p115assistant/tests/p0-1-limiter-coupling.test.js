"use strict";

/**
 * P0-1「网盘限流连坐」——当前工作树只保留补丁 B（同步终态）的回归用例。
 *
 *   L2（位置 B）：STRM 同步撞限流只 break 时，任务必须落 error 且 errors+1，
 *                 不能再默认 done / 历史 ok:true；日志/摘要应如实表达中止（未完成）。
 *
 * 补丁 A / C 的用例随各自 patch 一起移出，见：
 *   generated/patches/tests/p0-1-a-upload-honesty.test.js
 *   generated/patches/tests/p0-1-c-sync-not-dropped.test.js
 *
 * 运行：node --test tests/p0-1-limiter-coupling.test.js
 * 约束：不联网、不连 NAS；限流由 fake client 抛 U115AccessLimitError 注入。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const { U115AccessLimitError } = require("../fnos/app/server/client");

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

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p01-" + (tag || "x") + "-"));
}

// ── L2：STRM 同步撞限流 = error，不是 done ──────────────────────
test("L2 STRM 限流中止：job.state=error、errors+1、历史 ok=false", async () => {
  const outBase = tempDir("strm");
  const outDir = path.join(outBase, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const dir = tempDir("srv");
  const store = new Store(dir);
  store.updateConfig({
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
    strm_mappings: [{
      id: "m1", name: "m1", enabled: true,
      source_cid: "1", source_path: "/Media", target_dir: outDir,
    }],
  });
  const server = new Server(store);
  LIVE.push(server);

  const limitMsg = "115 触发访问频率限制（HTTP 429）";
  server._getClient = () => ({
    async getDirList() { throw new U115AccessLimitError(limitMsg); },
  });

  const mappings = [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_path: "/Media", target_dir: outDir }];
  const job = server._strmCreateJob(mappings);
  const ctx = {
    mappings,
    baseUrl: "http://127.0.0.1:3667",
    incremental: true,
    mediaExts: new Set([".mkv", ".mp4"]),
    forceCleanup: false,
  };

  const totals = await server._strmExecuteJob(job, ctx);

  assert.equal(job.state, "error", "限流不是 done；实际 state=" + job.state);
  assert.ok(Number(job.errors) >= 1, "job.errors 应至少 +1，实际：" + job.errors);
  assert.ok(Number(totals.errors) >= 1, "totals.errors 应至少 +1，实际：" + totals.errors);
  assert.ok(String(job.message || "").includes("429"), "job.message 应保留 429 原文，实际：" + job.message);

  const history = store.getHistory();
  const entry = history
    .slice()
    .reverse()
    .find((it) => it && it.type === "strm");
  assert.ok(entry, "应写入一条 strm 历史");
  assert.equal(entry.ok, false, "限流中止的历史不能是 ok:true");
  assert.ok(String(entry.detail || "").includes("错误 1"), "detail 应计入 1 个错误，实际：" + entry.detail);
  assert.ok(String(entry.detail || "").includes("未完成"), "detail 应如实标记未完成，实际：" + entry.detail);

  const log = server._logTail
    .slice()
    .reverse()
    .find((l) => l && String(l.x || "").includes("STRM 同步"));
  assert.ok(log, "应写入一条 STRM 同步日志");
  assert.ok(String(log.x || "").includes("未完成"), "日志不应再谎称「完成」，实际：" + log.x);
});
