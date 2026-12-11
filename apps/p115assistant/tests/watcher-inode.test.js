"use strict";

/**
 * 1.6.7 · 缺陷 13 的两条修复（C 事件级 inode 校验 / E 自清理标记可重入）的回归断言。
 *
 *   C1 陈旧 watcher（目录被 mv 走、路径不存在）→ 事件必须被丢弃
 *   C2 目录被 mv 走 + 同名重建（新 inode）→ 事件必须被丢弃（旧路径不再代表它）
 *   C3 **反向断言（最关键）**：正常目录里删除 .strm 仍必须落 watch 意图 → E1 主链路不能被弄哑
 *   E1 同一路径的重复事件（双 watcher）必须都被豁免
 *   E2 TTL 到期后不再豁免（标记有寿命）
 *   E3 clearSelfUnlink 后立即失效（删失败撤销登记仍然有效）
 *
 * 运行：node --test tests/watcher-inode.test.js
 * 约束：不连 115、不读凭据、不启动服务；不依赖真实 fs.watch 事件（直接调事件入口）。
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
    try { if (s._strmDeleteWatcher._watchTimers) s._strmDeleteWatcher._watchTimers.clear(); } catch { /* 忽略 */ }
  }
});

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-wino-"));
}

/** 造一个 Server，输出目录 outDir；可选把映射登记好（用于"有记录/有坐标"场景） */
function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir();
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    strm_reverse_delete: o.reverse === true,
    strm_auto_delete: o.auto === true,
    strm_auto_delete_migrated: true,
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: outDir }],
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  server._getClient = () => ({ async deleteFile() { return true; }, async getDirList() { return []; } });
  const watcher = server._strmDeleteWatcher;
  LIVE.push(server);
  return { dir, outDir, store, server, watcher };
}

/** 在账本里登记一条"本应用生成过"的 .strm（含云端坐标）。 */
function seedRecord(server, filePath, pickcode) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: "m1",
    mapping_name: "m1",
    rel: path.basename(filePath),
    path: filePath,
    name: "a.mkv",
    size: 100,
    mtime: 1,
    pickcode: pickcode || "pc1",
    cloud_path: "/Media/a.mkv",
    cloud_dir: "/Media",
    source_cid: "1",
    target_dir: path.dirname(filePath),
    synced_at: 1,
  });
  server._saveStrmRecords(records);
}

function intentCount(server) {
  const ledger = server._intents();
  return Object.keys(ledger._load().entries).length;
}

// ── C：事件级 inode 校验 ──────────────────────────────────────────

test("C1 陈旧 watcher：目录已被 mv 走（路径不存在）→ 事件被丢弃", async () => {
  const { dir, outDir, watcher } = makeServer();
  const sub = path.join(outDir, "deepA");
  fs.mkdirSync(sub, { recursive: true });
  watcher._openWatcher(sub);
  const info = watcher._watchTargets.get(sub);
  assert.ok(info);

  fs.renameSync(sub, sub + ".old");     // 改名：旧路径不再存在
  watcher._onWatchEvent(sub, info, "rename", "a.strm");
  assert.equal(watcher._watchTimers.size, 0, "陈旧 watcher 的事件必须被丢弃");
});

test("C2 改名 + 同名重建（新 inode）→ 旧路径的 watcher 事件必须被丢弃", async () => {
  const { outDir, watcher } = makeServer();
  const sub = path.join(outDir, "deepB");
  fs.mkdirSync(sub, { recursive: true });
  watcher._openWatcher(sub);
  const info = watcher._watchTargets.get(sub);

  fs.renameSync(sub, sub + ".old");
  fs.mkdirSync(sub);                    // 同名重建：路径存在，但 inode 变了
  watcher._onWatchEvent(sub, info, "rename", "b.strm");
  assert.equal(watcher._watchTimers.size, 0, "inode 不符必须丢弃（旧路径不再代表它）");

  // 对照：对**新**目录重新打开 watcher 后，事件必须被接受
  watcher._closeWatcher(sub, info);
  watcher._openWatcher(sub);
  const info2 = watcher._watchTargets.get(sub);
  watcher._onWatchEvent(sub, info2, "rename", "b.strm");
  assert.equal(watcher._watchTimers.size, 1, "身份正确的 watcher 事件必须照常排队");
});

test("C3 反向断言：正常删除 .strm 仍必须落 watch 意图（E1 主链路不能被弄哑）", async () => {
  const { outDir, watcher } = makeServer({ reverse: false });
  const target = path.join(outDir, "a.strm");
  seedRecord(watcher._server, target);            // 有记录 → 能解析云端坐标
  watcher._openWatcher(outDir);
  const info = watcher._watchTargets.get(outDir);
  assert.equal(fs.existsSync(target), false);

  // 事件入口 → 排队 → 立即手动触发 settle（等价于 300ms 防抖后）
  watcher._onWatchEvent(outDir, info, "rename", "a.strm");
  assert.equal(watcher._watchTimers.size, 1, "正常删除必须排队");
  const key = path.resolve(target);

  // 直接跑 settle（避免等 300ms）
  watcher._handleSettledPath(key);
  assert.equal(intentCount(watcher._server), 1, "必须落一条删除意图（不能被 inode 校验拦掉）");
  const entry = watcher._server._intents().get(key);
  assert.ok(entry, "意图必须按路径登记");
  assert.equal(entry.source, "watch");
});

test("C4 反向断言（开关 ON）：正常删除仍必须建 armed 墓碑", async () => {
  const { outDir, watcher } = makeServer({ reverse: true, auto: true });
  const target = path.join(outDir, "b.strm");
  seedRecord(watcher._server, target);
  watcher._rememberRootIdentities([outDir]);   // 守卫的身份基线（否则会降级成待确认）
  watcher._openWatcher(outDir);
  const info = watcher._watchTargets.get(outDir);

  watcher._onWatchEvent(outDir, info, "rename", "b.strm");
  watcher._handleSettledPath(path.resolve(target));

  const tombstones = watcher._ensureTombstones();
  const tomb = tombstones[path.resolve(target)];
  assert.ok(tomb, "开关 ON 时必须建墓碑（E1 主链路不能哑）");
  assert.equal(tomb.origin, "watch");
  assert.equal(tomb.armed, true);
  // 清掉 drain 定时器，避免测试里真跑 tick
  for (const t of watcher._rootDrainTimers.values()) clearTimeout(t);
  watcher._rootDrainTimers.clear();
});

// ── E：自清理标记可重入 ─────────────────────────────────────────

test("E1 同一路径的重复事件（双 watcher）必须都被豁免", async () => {
  const { outDir, watcher } = makeServer({ reverse: true });
  const target = path.join(outDir, "c.strm");
  seedRecord(watcher._server, target);
  const key = path.resolve(target);

  watcher.noteSelfUnlink(target);                 // walkRemove 删前登记
  watcher._handleSettledPath(key);                // 事件 1（来自 .old watcher）
  watcher._handleSettledPath(key);                // 事件 2（来自陈旧 watcher）
  watcher._handleSettledPath(key);                // 事件 3（再补一个，验证 TTL 内一直有效）

  assert.equal(intentCount(watcher._server), 0, "同一路径的重试事件都不该落意图");
  assert.equal(Object.keys(watcher._ensureTombstones()).length, 0, "也不该建墓碑");
  assert.equal(watcher._selfUnlinks.has(key), true, "标记保留到 TTL（不再一次性消费）");
});

test("E2 TTL 到期后不再豁免", async () => {
  const { outDir, watcher } = makeServer({ reverse: false });
  const target = path.join(outDir, "d.strm");
  seedRecord(watcher._server, target);
  const key = path.resolve(target);

  watcher.noteSelfUnlink(target);
  assert.equal(watcher._consumeSelfUnlink(key), true);
  // 模拟 15s TTL 到期（定时器回调做的事）
  const timer = watcher._selfUnlinks.get(key);
  clearTimeout(timer);
  watcher._selfUnlinks.delete(key);
  assert.equal(watcher._consumeSelfUnlink(key), false, "过期后必须不再豁免");

  watcher._handleSettledPath(key);
  assert.equal(intentCount(watcher._server), 1, "过期后的删除必须照常落意图");
});

test("E3 clearSelfUnlink（删失败撤销登记）后立即不再豁免", async () => {
  const { outDir, watcher } = makeServer({ reverse: false });
  const target = path.join(outDir, "e.strm");
  seedRecord(watcher._server, target);
  const key = path.resolve(target);

  watcher.noteSelfUnlink(target);
  watcher.clearSelfUnlink(target);                 // walkRemove 的 catch 分支
  assert.equal(watcher._consumeSelfUnlink(key), false);
  watcher._handleSettledPath(key);
  assert.equal(intentCount(watcher._server), 1);
});
