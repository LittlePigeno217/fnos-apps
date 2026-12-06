"use strict";

/**
 * 1.6.6 · P0（空 cid 落根 + 失败路径缓存）与 P3（浏览缓存 TTL）的回归断言。
 *
 *   A. diskMkdir 空/缺失 cid → 必须失败，且绝不能调用 createChildDir（更不能落到根 cid "0"）
 *   B. diskMkdir / diskRename / diskDelete **失败路径**必须调用 _invalidateBrowseCache
 *   C. 上传映射：缺 target_cid 时保存被拒、扫描跳过、上传拒绝（不再默认到根）
 *   D. _browseCache：TTL 内命中不重复请求；过期后必须重查
 *
 * 运行：node --test tests/p0-cid-cache.test.js
 * 约束：不连 115、不读凭据、不启动服务；云端交互全部由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const quiet = () => {};
const realLog = console.log;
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

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p0-"));
}

/** 构造一个 Server：可选是否让 createChildDir / renameItem / deleteFile 抛错。 */
function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir();
  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = dir;   // 让 _authorizedLocalPath 放行临时目录
  const store = new Store(dir);
  store.updateConfig({ upload_mappings: [], strm_mappings: [] });
  const server = new Server(store);
  const calls = { mkdir: [], rename: [], delete: [], list: 0 };
  const fake = {
    async getDirList() {
      calls.list += 1;
      return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1" }];
    },
    async createChildDir(cid, name) {
      calls.mkdir.push([cid, name]);
      if (o.mkdirThrows) throw new Error("很抱歉，该目录名称已存在。");
      return { fileid: "new" };
    },
    async renameItem(fileId, name) {
      calls.rename.push([fileId, name]);
      if (o.renameThrows) throw new Error("改名失败（模拟）");
      return true;
    },
    async deleteFile(ids) {
      calls.delete.push(ids);
      if (o.deleteThrows) throw new Error("删除失败（模拟）");
      return true;
    },
  };
  server._getClient = () => fake;
  LIVE.push(server);
  return { dir, srcDir, store, server, calls };
}

// ── A. 空 cid 落根 ─────────────────────────────────────────────────

test("A1 diskMkdir：cid 缺失/空 → 失败，且不调用 createChildDir（不落根）", async () => {
  const { server, calls } = makeServer();
  for (const payload of [{ name: "deepA" }, { name: "deepA", cid: "" }, { name: "deepA", cid: "   " }]) {
    const res = await server.diskMkdir(payload);
    assert.equal(res.success, false, `cid=${JSON.stringify(payload.cid)} 必须失败`);
    assert.match(res.message, /请先选定要新建目录的位置/);
  }
  assert.equal(calls.mkdir.length, 0, "绝不能调用 createChildDir");
});

test("A2 diskMkdir：正常 cid 不受影响（显式 0 仍可用）", async () => {
  const { server, calls } = makeServer();
  const res = await server.diskMkdir({ cid: "3515773356727076347", name: "deepA" });
  assert.equal(res.success, true);
  assert.deepEqual(calls.mkdir[0], ["3515773356727076347", "deepA"]);

  const root = await server.diskMkdir({ cid: "0", name: "explicit-root" });
  assert.equal(root.success, true, "显式 cid=0 仍允许（语义不变）");
  assert.deepEqual(calls.mkdir[1], ["0", "explicit-root"]);
});

// ── B. 失败路径必须刷缓存 ──────────────────────────────────────────

test("B1 diskMkdir 失败 → 浏览缓存被清空", async () => {
  const { server } = makeServer({ mkdirThrows: true });
  await server.diskList("777");                       // 填充缓存
  assert.equal(server._browseCache.size, 1);
  const res = await server.diskMkdir({ cid: "888", name: "x" });
  assert.equal(res.success, false);
  assert.equal(server._browseCache.size, 0, "失败路径必须 _invalidateBrowseCache");
});

test("B2 diskRename 失败 → 浏览缓存被清空", async () => {
  const { server } = makeServer({ renameThrows: true });
  await server.diskList("777");
  assert.equal(server._browseCache.size, 1);
  const res = await server.diskRename({ file_id: "1", name: "y" });
  assert.equal(res.success, false);
  assert.equal(server._browseCache.size, 0);
});

test("B3 diskDelete 失败 → 浏览缓存被清空", async () => {
  const { server } = makeServer({ deleteThrows: true });
  await server.diskList("777");
  assert.equal(server._browseCache.size, 1);
  const res = await server.diskDelete({ file_ids: ["1"] });
  assert.equal(res.success, false);
  assert.equal(server._browseCache.size, 0);
});

// ── C. 上传映射缺 target_cid ──────────────────────────────────────

test("C1 saveUploadMapping：target_cid 为空 → 拒绝保存（不再静默写 0）", async () => {
  const { server, srcDir } = makeServer();
  const res = await server.saveUploadMapping({ name: "m", source: srcDir });
  assert.equal(res.success, false);
  assert.match(res.message, /115 目标目录/);
  assert.equal((server.store.getConfig().upload_mappings || []).length, 0);
});

test("C2 _runUploadMapping：缺 target_cid → 直接拒绝，不尝试上传到根", async () => {
  const { server, srcDir } = makeServer();
  const msg = await server._runUploadMapping(
    { id: "m1", name: "m1", source: srcDir, target_cid: "" },
    server.store.getConfig()
  );
  assert.equal(typeof msg, "string");
  assert.match(msg, /缺少 115 目标目录/);
});

test("C3 _scanMapping：缺 target_cid → 整条映射跳过（不建快照、不排队上传）", async () => {
  const { server, srcDir } = makeServer();
  fs.writeFileSync(path.join(srcDir, "a.mkv"), "x");
  const fw = server._fileWatcher;
  const before = fw._snapshots.size;
  await fw._scanMapping(
    { id: "m1", name: "m1", source: srcDir, target_cid: "", enabled: true },
    server.store.getConfig()
  );
  assert.equal(fw._snapshots.size, before, "缺 target_cid 不应建立快照");
});

// ── D. 浏览缓存 TTL ────────────────────────────────────────────────

test("D1 TTL 内命中：连续两次 diskList 只打一次 115", async () => {
  const { server, calls } = makeServer();
  const a = await server.diskList("999");
  const b = await server.diskList("999");
  assert.equal(a.success, true);
  assert.equal(b.success, true);
  assert.equal(calls.list, 1, "TTL 内必须复用缓存");
  assert.deepEqual(a.data.items, b.data.items);
});

test("D2 超过 90s：必须重查 115（模拟 at 变旧）", async () => {
  const { server, calls } = makeServer();
  await server.diskList("999");
  assert.equal(calls.list, 1);
  const hit = server._browseCache.get("999");
  hit.at = Date.now() - 91 * 1000;                    // 让它过期
  await server.diskList("999");
  assert.equal(calls.list, 2, "过期后必须重新请求");
});

test("D3 不同 cid 各自缓存，互不影响", async () => {
  const { server, calls } = makeServer();
  await server.diskList("111");
  await server.diskList("222");
  assert.equal(calls.list, 2);
  await server.diskList("111");
  assert.equal(calls.list, 2, "两个 cid 都命中");
});

test.after(() => { console.log = realLog; });
