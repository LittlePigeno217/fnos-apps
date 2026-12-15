"use strict";

/**
 * 后端 A 档计数修复回归：
 *   A1 风控中止的上传摘要只计一次失败（5853 行已 failed += 1，摘要不得再 +1）
 *   A2 STRM 全量同步 + 关增量时，已存在但内容需重写的文件必须计入 updated，不能漏计
 *   A3 查重队列按去重后的条目数计 total；同一路径重复结算不重复累加 done
 *
 * 运行：node --test tests/quantity-audit-backend-a.test.js
 * 约束：不联网、不连 NAS；全部用 fake client。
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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-audit-a-" + (tag || "x") + "-"));
}

// ── A1：风控中止摘要只算一次失败 ──────────────────────────────
test("A1 上传风控中止：摘要失败数等于实际失败文件数（1 个）", async () => {
  const dir = tempDir("a1");
  const store = new Store(dir);
  store.updateConfig({ upload_media_extensions: ".mkv,.mp4" });
  const server = new Server(store);
  LIVE.push(server);

  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  fs.writeFileSync(path.join(srcDir, "a.mkv"), "x");

  server._getClient = () => ({
    async getItemById() { return { type: "dir", fileid: "1", path: "/Media" }; },
    async ensureRemoteDir() { return { type: "dir", fileid: "1", path: "/Media" }; },
    async uploadFile() { throw new U115AccessLimitError("115 触发访问频率限制（HTTP 429）"); },
  });

  const mapping = { id: "m1", name: "m1", source: srcDir, target_cid: "1" };
  const summary = await server._runUploadMapping(mapping, store.getConfig());

  assert.ok(summary.includes("风控中止"), "应走风控中止分支，实际：" + summary);
  assert.ok(summary.includes("失败 1"), "失败数应为 1（不得重复累加），实际：" + summary);
  assert.ok(!summary.includes("失败 2"), "不得出现失败 2，实际：" + summary);
});

// ── A2：全量 + 关增量，已存在文件重写必须计入 updated ──────────
test("A2 STRM 全量非增量重写已存在文件：计入 updated，added 不虚增", async () => {
  const root = tempDir("a2");
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(root);
  store.updateConfig({
    upload_media_extensions: ".mkv",
    strm_copy_sidecar: false,
    strm_add_subtitles: false,
  });
  const server = new Server(store);
  LIVE.push(server);
  server.recordLog = () => {};

  const mapping = { id: "m1", name: "m1", source_cid: "root", source_path: "/媒体库", target_dir: out };
  const client = {
    async getDirList(cid) {
      if (cid !== "root") return [];
      return [{ fid: "f1", fc: "1", fn: "电影A.mkv", pc: "pc-a", size: 300, uet: 100 }];
    },
  };

  // 预置同名 .strm，内容与将要生成的不同 → 必须重写
  fs.writeFileSync(path.join(out, "电影A.strm"), "stale-content\n");

  const counts = await server._runStrmMapping(
    client, mapping, "root", out, "http://127.0.0.1:3667",
    false /* incremental */, new Set([".mkv"]), null, { mode: "full" }
  );

  assert.equal(counts.updated, 1, "已存在文件重写应计 updated=1，实际：" + counts.updated);
  assert.equal(counts.added, 0, "不得误计为新增，实际：" + counts.added);
  assert.equal(counts.errors, 0, "不应有错误，实际：" + counts.errors);
  assert.equal(
    counts.added + counts.updated + counts.skipped + counts.errors,
    1,
    "计数总和必须覆盖实际处理的 1 个文件"
  );
});

// ── A3：查重队列去重计数 ────────────────────────────────────
test("A3 查重队列：重复路径不虚增 total，重复结算不重复累加 done", () => {
  const root = tempDir("a3");
  const store = new Store(root);
  const server = new Server(store);

  const items = [
    { path: "/media/a.strm", groupKey: "g1" },
    { path: "/media/a.strm", groupKey: "g1" },   // 重复提交
    { path: "/media/b.strm", groupKey: "g1" },
  ];
  server._dupQueueBegin(items);
  const job = server._dupQueueJob;
  assert.equal(job.total, 2, "total 必须按去重后的条目数计，实际：" + job.total);

  // 同一路径结算两次（正常结果 + 重复回调）
  server._dupQueueSettle({ path: "/media/a.strm", ok: true, cloud: "pending" });
  server._dupQueueSettle({ path: "/media/a.strm", ok: true, cloud: "pending" });
  server._dupQueueSettle({ path: "/media/b.strm", ok: false, reason: "boom" });

  assert.equal(job.done, 2, "done 必须等于去重后的条目数，实际：" + job.done);
  assert.ok(job.done <= job.items.size, "done 不得超过 items.size");

  server._dupQueueEnd();
  const terminal = [...job.items.values()].filter(
    (it) => ["done_local", "waiting_cloud", "failed"].includes(it.phase)
  );
  assert.equal(terminal.length, 2, "两个路径都应落到终态");
});
