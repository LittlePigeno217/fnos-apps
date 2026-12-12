"use strict";

/**
 * 1.7.7：待重建标记（修「放弃并重建后仍会删网盘」的数据丢失风险）。
 * 覆盖：dismiss 打标记并持久化、标记期间自动删除被拦且重建不被拦、
 *       重建成功后标记消失、过期后行为恢复、显式确认仍可删网盘。
 * 约束：不连 115（fake client）、不启动监听。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;
const { RebuildPending } = require("../fnos/app/server/rebuild-pending");

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-rebuild-"));
}

function makeEnv() {
  const dir = tempDir();
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    enabled: true,
    strm_reverse_delete: true,
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: outDir }],
    strm_copy_sidecar: false,
    strm_base_url: "http://127.0.0.1:3667",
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
  server._authorizedLocalPath = () => [outDir, ""];
  LIVE.push(server);
  return { dir, outDir, store, server, calls };
}

const ENTRY = {
  name: "x.mkv", pickcode: "pc1", cloud_dir: "/Media/D1",
  cloud_path: "/Media/D1/x.mkv", source_cid: "1", mapping_id: "m1",
};

function seedIntent(server, outDir, rel) {
  const p = path.join(outDir, rel);
  assert.equal(server._recordDeleteIntent(p, ENTRY, "sync"), true);
  return p;
}

test("T1 待重建标记：持久化、列出、过期失效", () => {
  const dir = tempDir();
  let now = 1700000000000;
  const a = new RebuildPending({ dataDir: dir, now: () => now });
  assert.equal(a.add(["/x/a.strm"], "dismiss"), 1);
  assert.equal(a.has("/x/a.strm"), true);
  const b = new RebuildPending({ dataDir: dir, now: () => now });
  assert.equal(b.has("/x/a.strm"), true, "重启后仍在（落盘）");
  assert.equal(b.list().length, 1);
  now += 25 * 3600 * 1000;
  assert.equal(b.has("/x/a.strm"), false, "超过 24h 兜底过期");
  assert.equal(b.list().length, 0);
});

test("T2 dismiss 打标记：状态可见，且自动推断不再生成墓碑", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  const r = await env.server.strmDeleteResolve({ action: "dismiss", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.rebuild_pending, 1);
  assert.equal(env.server._isRebuildPending(p), true);
  const status = env.server._strmDeleteWatcher.status();
  assert.equal(status.rebuild_pending.length, 1);
  assert.equal(status.rebuild_pending[0].path, p);
  const auto = env.server._strmDeleteWatcher._addTombstone(p, ENTRY, { origin: "watch" });
  assert.equal(auto, null, "待重建中不得生成墓碑");
  const explicit = env.server._strmDeleteWatcher._addTombstone(p, ENTRY, { origin: "watch", explicit: true });
  assert.ok(explicit, "显式调用不受标记影响");
});

test("T3 待重建中允许重建：写回成功即清标记", async () => {
  const env = makeEnv();
  const p = path.join(env.outDir, "x.strm");   // strmOutName 会去掉媒体扩展名
  env.server._markRebuildPending([p], "dismiss");
  assert.equal(env.server._isRebuildPending(p), true);
  const res = await env.server.strmOnce({ source_cid: "2", source_name: "/Media/D1", target_dir: env.outDir });
  assert.equal(res.success, true);
  assert.equal(fs.existsSync(p), true, "标记期间不许拦重建");
  assert.equal(env.server._isRebuildPending(p), false, "重建成功后标记消失");
});

test("T4 执行闸：标记存在时已有墓碑也不许删网盘", async () => {
  const env = makeEnv();
  const p = path.join(env.outDir, "D1/y.mkv.strm");
  env.server._strmDeleteWatcher._addTombstone(p, ENTRY, { origin: "watch", explicit: true });
  env.server._markRebuildPending([p], "dismiss");
  const summary = await env.server._strmDeleteWatcher._drainTombstones(10, false);
  assert.equal(env.calls.deleteFile.length, 0, "零次 deleteFile");
  assert.equal(summary.deleted, 0);
  assert.equal(env.server._strmDeleteWatcher.tombstoneFor(p), null, "墓碑被撤销，避免反复排队");
  assert.equal(env.server._isRebuildPending(p), true, "跳过执行不等于清标记");
});

test("T5 显式确认删除网盘：清标记后照常执行", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  env.server._markRebuildPending([p], "dismiss");
  const r = await env.server.strmDeleteResolve({ action: "confirm", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.deleted, 1);
  assert.equal(env.calls.deleteFile.length >= 1, true, "用户显式确认才允许删");
  assert.equal(env.server._isRebuildPending(p), false, "显式确认解除标记");
});

test("T6 标记过期后自动推断恢复", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  env.server._markRebuildPending([p], "dismiss");
  // 直接把标记改成已过期
  const file = path.join(env.dir, "strm_rebuild_pending.json");
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  raw.entries[p].expires_at = Date.now() - 1000;
  fs.writeFileSync(file, JSON.stringify(raw));
  env.server._rebuildPendingStore = null;
  const again = new RebuildPending({ dataDir: env.dir });
  env.server._rebuildPendingStore = again;
  assert.equal(env.server._isRebuildPending(p), false);
  const tomb = env.server._strmDeleteWatcher._addTombstone(p, ENTRY, { origin: "watch" });
  assert.ok(tomb, "过期后恢复自动推断");
});

// ── 1.7.9：dismiss 顺带清掉同路径的查重抑制项 ─────────────────

test("T7 dismiss 会一并清除该路径的抑制项，其它路径不受影响", async () => {
  const env = makeEnv();
  const p = seedIntent(env.server, env.outDir, "D1/x.mkv.strm");
  const other = path.join(env.outDir, "D1/other.strm");
  env.server._dupSuppressAdd(p, "g1", { cloudDelete: "skipped", coords: null });
  env.server._dupSuppressAdd(other, "g2", { cloudDelete: "skipped", coords: null });
  assert.equal(env.server._dupSuppressCheck(p), true);
  assert.equal(env.server._dupSuppressCheck(other), true);

  const r = await env.server.strmDeleteResolve({ action: "dismiss", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.suppression_removed, 1, "返回里要体现清了几条");
  assert.match(r.message || "", /一并清除/, "文案要说清楚");
  assert.equal(env.server._dupSuppressCheck(p), false, "本路径抑制项必须消失");
  assert.equal(env.server._dupSuppressCheck(other), true, "别的路径一条都不能动");
  assert.equal(env.server._isRebuildPending(p), true, "待重建标记照旧");
});

test("T8 dismiss 后单次生成能直接重建（不需要手工清抑制项）", async () => {
  const env = makeEnv();
  const p = path.join(env.outDir, "x.strm");
  env.server._dupSuppressAdd(p, "g1", { cloudDelete: "skipped", coords: null });
  env.server._recordDeleteIntent(p, ENTRY, "dup");
  const r = await env.server.strmDeleteResolve({ action: "dismiss", paths: [p] });
  assert.equal(r.success, true);
  assert.equal(r.data.suppression_removed, 1);
  const res = await env.server.strmOnce({ source_cid: "2", source_name: "/Media/D1", target_dir: env.outDir });
  assert.equal(res.success, true);
  assert.equal(res.data.added, 1, "不得再出现「跳过 1」");
  assert.equal(fs.existsSync(p), true, "重建成功");
  assert.equal(env.server._isRebuildPending(p), false, "重建成功后标记清除");
});
