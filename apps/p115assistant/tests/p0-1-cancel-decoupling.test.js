"use strict";

/**
 * P0-1 补丁 D（解除「取消上传」对 STRM 同步的连带中断）随附用例。
 *
 * 背景：扫描/对账/写回三处循环原先都是
 *     if (this._strmCancelled() || this._uploadWorker.cancelled()) break;
 * 于是「上传被取消」会把正在跑的 STRM 同步一起掐断 —— 云端一个文件都没扫到，
 * expectedByRel 为空，后面的失效清理把目录里所有旧 .strm 当成「云端已删」清掉。
 * 用户裁决：取消上传不应连带停同步。补丁只删掉 `|| this._uploadWorker.cancelled()`
 * 这一半，`_strmCancelled()`（STRM 自身取消）保持原样。
 *
 * 用例：
 *   D1 上传任务被取消时，STRM 扫描继续推进（会写出 .strm）—— 改前红 / 改后绿
 *   D2 STRM 自己被取消时，扫描仍然中断（不写文件）—— 回归护栏，改前改后皆绿
 *   D3 上传取消本身仍然生效（上传循环第一行就 break）—— 回归护栏，改前改后皆绿
 *   D4 上传取消不再让旧 .strm 进入清理候选 —— 改前红 / 改后绿
 *
 * 运行：node --test tests/p0-1-cancel-decoupling.test.js
 * 约束：不联网、不连 NAS；云端交互全部由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const quiet = function () {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(function () {
  for (const s of LIVE) {
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p01d-" + (tag || "x") + "-"));
}

// 云端目录树：cid -> 该目录下的原始项数组。媒体项形如
//   { fn: "a.mkv", pc: "pcA", size: 100, fc: "1" }
// fc !== "0" 即视为文件（U115Client._isDirectory）。
function fakeClient(tree, counters) {
  const c = counters || {};
  return {
    async getDirList(cid) {
      c.dirList = (c.dirList || 0) + 1;
      const items = tree[String(cid)];
      return Array.isArray(items) ? items.slice() : [];
    },
    async uploadFile() {
      c.upload = (c.upload || 0) + 1;
      return { success: true, reused: false };
    },
    async getItemById() {
      return { type: "dir", fileid: "1", path: "/Media" };
    },
    async ensureRemoteDir() { return "1"; },
  };
}

function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir("srv");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  const store = new Store(dir);
  const mapping = {
    id: "m1", name: "m1", enabled: true,
    source_cid: "1", source_name: "/Media",
    source: srcDir, target_cid: "1", target_dir: outDir,
  };
  store.updateConfig({
    strm_reverse_delete: false,
    strm_mappings: [mapping],
    strm_copy_sidecar: false,
    strm_cleanup_sidecars: false,
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  const counters = {};
  server._getClient = () => fakeClient(o.tree || {}, counters);
  LIVE.push(server);
  return { dir, outDir, srcDir, store, server, mapping, counters };
}

function writeFile(dir, rel, agoSec) {
  const full = path.join(dir, rel);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, "x");
  const t = new Date(Date.now() - (agoSec === undefined ? 3600 : agoSec) * 1000);
  fs.utimesSync(full, t, t);
  return full;
}

function seedRecord(server, mappingId, outDir, rel, mediaName) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: mappingId, mapping_name: mappingId, rel,
    path: path.join(outDir, rel), name: mediaName, size: 1, mtime: 1, pickcode: "pcA",
    cloud_path: "/Media/" + mediaName, cloud_dir: "/Media", source_cid: "1",
    target_dir: outDir, synced_at: 1,
  });
  server._saveStrmRecords(records);
}

function exists(dir, rel) {
  return fs.existsSync(path.join(dir, rel));
}

async function runStrm(server, mapping, outDir, incremental) {
  return server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667",
    incremental === undefined ? true : incremental,
    new Set([".mkv", ".mp4"]), null, {}
  );
}

// 两个媒体文件的云端目录树（根目录 cid "1"）。
const TREE_TWO = {
  "1": [
    { fn: "a.mkv", pc: "pcA", size: 100, fc: "1" },
    { fn: "b.mp4", pc: "pcB", size: 200, fc: "1" },
  ],
};

// ── D1 上传取消不再掐断 STRM 扫描 ─────────────────────────────
test("D1 上传任务被取消时，STRM 扫描继续推进（写出 .strm）", async function () {
  const c = makeServer({ tree: TREE_TWO });
  // 模拟「当前上传任务已被取消」：cancelled() 恒为 true。
  c.server._uploadWorker.cancelled = () => true;
  // STRM 本身未被取消。
  c.server._strmCancelFlag = false;

  const counts = await runStrm(c.server, c.mapping, c.outDir, true);

  assert.equal(counts.added, 2, "上传取消不应阻止 STRM 扫描写出两个 .strm");
  assert.equal(exists(c.outDir, "a.strm"), true, "a.strm 应被写出");
  assert.equal(exists(c.outDir, "b.strm"), true, "b.strm 应被写出");
  assert.ok(c.counters.dirList >= 1, "应至少扫描过一次云端目录");
});

// ── D2 STRM 自身取消仍然中断扫描（回归护栏）────────────────────
test("D2 STRM 自己被取消时，扫描仍然中断（不写文件）", async function () {
  const c = makeServer({ tree: TREE_TWO });
  // 上传没取消，只有 STRM 自身被取消。
  c.server._uploadWorker.cancelled = () => false;
  c.server._strmCancelFlag = true;

  const counts = await runStrm(c.server, c.mapping, c.outDir, true);

  assert.equal(counts.added, 0, "STRM 取消后不应写出任何 .strm");
  assert.equal(exists(c.outDir, "a.strm"), false);
  assert.equal(exists(c.outDir, "b.strm"), false);
});

// ── D3 上传自身的取消仍然生效（回归护栏）────────────────────────
test("D3 上传取消本身仍然生效（上传循环第一行就退出，不调用 uploadFile）", async function () {
  const c = makeServer({ tree: TREE_TWO });
  // 本地源目录放两个媒体文件，保证上传循环有东西可遍历。
  writeFile(c.srcDir, "a.mkv");
  writeFile(c.srcDir, "b.mp4");
  c.server._uploadWorker.cancelled = () => true;

  const summary = await c.server._runUploadMapping(c.mapping, c.store.getConfig());

  assert.equal(typeof summary, "string");
  assert.equal(c.counters.upload || 0, 0, "上传已取消，不应调用 uploadFile");
  assert.ok(summary.includes("已按请求停止"), "取消后摘要应标记已按请求停止，实际：" + summary);
});

// ── D4 上传取消不再让旧 .strm 进入清理候选 ─────────────────────
test("D4 上传取消时，旧 .strm 不再被当作失效文件清理", async function () {
  const c = makeServer({ tree: TREE_TWO });
  // 目标目录里已有与云端对应的两个旧 .strm（mtime 1 小时前，避开「本轮新增」宽限）。
  writeFile(c.outDir, "a.strm", 3600);
  writeFile(c.outDir, "b.strm", 3600);
  // 账本里也有这两条旧记录（synced_at 远古）。
  seedRecord(c.server, "m1", c.outDir, "a.strm", "a.mkv");
  seedRecord(c.server, "m1", c.outDir, "b.strm", "b.mp4");
  // 上传被取消 + STRM 未取消。
  c.server._uploadWorker.cancelled = () => true;
  c.server._strmCancelFlag = false;

  const counts = await runStrm(c.server, c.mapping, c.outDir, true);

  assert.equal(counts.removed, 0, "云端仍存在的 .strm 不应被清理");
  assert.equal(exists(c.outDir, "a.strm"), true, "a.strm 应保留");
  assert.equal(exists(c.outDir, "b.strm"), true, "b.strm 应保留");
});
