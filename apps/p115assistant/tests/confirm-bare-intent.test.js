"use strict";

/**
 * 1.7.6：确认队列断层修复 —— 裸意图（台账 pending、无墓碑）也能列出并处理。
 * 覆盖：队列合并与字段、云端实况、两个动作生效后不再 blocking、墓碑类行为不变。
 * 约束：不连 115（fake client）、不启动监听、不改真实数据。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-confirm-"));
}

function makeEnv(opts) {
  const o = opts || {};
  const dir = tempDir();
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  const mapping = {
    id: "m1", name: "m1", enabled: true,
    source_cid: "1", source_name: "/Media", target_dir: outDir,
  };
  store.updateConfig({
    strm_reverse_delete: o.reverseDelete === true,
    strm_auto_delete: o.reverseDelete === true,
    strm_auto_delete_migrated: true,
    strm_mappings: [mapping],
    strm_copy_sidecar: false,
  });
  const server = new Server(store);
  const calls = { deleteFile: [] };
  server._getClient = () => ({
    async getDirList(cid) {
      if (String(cid) === "1") return [{ cid: "2", n: "D1", fc: "0" }];
      if (String(cid) === "2") return [{ fid: "9", n: "x.mkv", pc: "pc1", fc: "1", size: "2048" }];
      return [];
    },
    async deleteFile(ids) { calls.deleteFile.push(ids); return true; },
  });
  LIVE.push(server);
  return { dir, outDir, store, server, calls };
}

function seedIntent(server, outDir, rel) {
  const p = path.join(outDir, rel);
  const rec = {
    name: path.basename(rel).replace(/\.strm$/, ""),
    pickcode: "pc1",
    cloud_dir: "/Media/D1",
    cloud_path: "/Media/D1/x.mkv",
    source_cid: "1",
    mapping_id: "m1",
    mapping_name: "m1",
    target_dir: outDir,
  };
  assert.equal(server._recordDeleteIntent(p, rec, "sync"), true);
  return p;
}

test("T1 裸意图进确认队列：kind=ledger，带云端路径/记录时间/来源/云端实况", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  const list = env.server._strmDeleteWatcher.pendingConfirmList(50);
  const hit = list.items.find((it) => it.path === p);
  assert.ok(hit, "裸意图必须出现在待确认队列里");
  assert.equal(hit.kind, "ledger");
  assert.equal(hit.cloud_path, "/Media/D1/x.mkv");
  assert.equal(hit.source, "sync");
  assert.ok(Number(hit.detected_at) > 0, "必须带记录时间");
  const res = await env.server.strmDeleteStatus();
  const item = res.data.confirm_queue.items.find((it) => it.path === p);
  assert.ok(item && item.cloud, "台账类条目必须补上云端实况");
  assert.equal(item.cloud.exists, true);
  assert.equal(item.cloud.size, 2048);
});

test("T2 放弃并重建：撤销台账意图，队列消失且不再拦重建", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  assert.equal(env.server._projectionBlocked(p), true, "处理前应拦住重建");
  const r = await env.server.strmDeleteResolve({ action: "dismiss", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.revoked, 1);
  assert.equal(env.server._intents().blocking(p), false);
  assert.equal(env.server._projectionBlocked(p), false, "放弃后必须能重建");
  const after = env.server._strmDeleteWatcher.pendingConfirmList(50);
  assert.equal(after.items.some((it) => it.path === p), false, "放弃后应离开队列");
});

test("T3 删除云端：裸意图先补墓碑再走既有执行器，成功后不再拦重建", async () => {
  const env = makeEnv({ reverseDelete: true });
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  const r = await env.server.strmDeleteResolve({ action: "confirm", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.promoted, 1, "应把裸意图补成待确认墓碑");
  assert.equal(r.data.deleted, 1, "云端删除应成功");
  const flat = env.calls.deleteFile.flat().map(String);
  assert.equal(flat.filter((id) => id === "9").length, 1, "媒体文件只删一次");
  assert.equal(env.server._intents().get(p).state, "deleted");
  assert.equal(env.server._projectionBlocked(p), false, "deleted 不再拦重建");
});

test("T4 墓碑类条目行为不变：kind=tombstone，放弃后同样撤销意图", async () => {
  const env = makeEnv();
  const p = path.join(env.outDir, "D1/y.mkv.strm");
  env.server._strmDeleteWatcher._addTombstone(p, {
    name: "y.mkv", pickcode: "pc1", cloud_dir: "/Media/D1",
    cloud_path: "/Media/D1/y.mkv", source_cid: "1", mapping_id: "m1",
  }, { origin: "snapshot", state: "pending_confirm" });
  env.server._recordDeleteIntent(p, {
    name: "y.mkv", pickcode: "pc1", cloud_dir: "/Media/D1",
    cloud_path: "/Media/D1/y.mkv", source_cid: "1", mapping_id: "m1",
  }, "tombstone");
  const list = env.server._strmDeleteWatcher.pendingConfirmList(50);
  const hit = list.items.find((it) => it.path === p);
  assert.ok(hit);
  assert.equal(hit.kind, "tombstone");
  const r = await env.server.strmDeleteResolve({ action: "dismiss", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.dismissed, 1);
  assert.equal(env.server._intents().blocking(p), false);
});

test("T5 队列为空时 confirm_queue 为空列表（前端据此整块隐藏）", async () => {
  const env = makeEnv();
  const res = await env.server.strmDeleteStatus();
  assert.equal(res.data.confirm_queue.total, 0);
  assert.deepEqual(res.data.confirm_queue.items, []);
});
