"use strict";

/**
 * 数量问题 — 后端 B 档回归：
 *  B1 查重删除后报告快照同步摘除
 *  B2 网盘手动删除联动云媒体索引
 *  B3 删除/改上传配对清理无归属失败记录
 *  B4 写路径显式失效 _strmDeleteStatusCache / _confirmCloudCache / _cloudIndex
 * 全部走本地临时目录 + 假 client，不联网、不连 NAS。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
const SERVERS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-qab-"));
  DIRS.push(d);
  return d;
}
function makeServer(root, cfg) {
  const store = new Store(root);
  store.updateConfig(Object.assign({
    enabled: true,
    dup_enabled: true,
    strm_reverse_delete: true,
    strm_auto_delete: false,
    strm_auto_delete_migrated: true,
  }, cfg || {}));
  const server = new Server(store);
  SERVERS.push(server);
  return { server, store };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher && s._strmDeleteWatcher.stop && s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher && s._fileWatcher.stop && s._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) { try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {} }
});

test("B1：_dupApplyResultToReport 只摘已删项，空组移除，结构不变", () => {
  const root = tmp();
  const { server } = makeServer(root);
  // 先用空报告摸出当前 schemaVersion，保证测试报告能被 _dupReadReport 接受
  const probe = { schemaVersion: 0, scannedAt: "2026-01-01T00:00:00.000Z", scannedFiles: 3,
    orphanLedger: { count: 0, samples: [] }, orphanOther: { count: 0 }, groups: [] };
  const sv = (() => {
    // DUP_SCHEMA_VERSION 未导出：借 dupScan 写出的报告结构推断不可行，直接读常量声明
    const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
    const m = src.match(/const DUP_SCHEMA_VERSION = (\d+);/);
    return m ? Number(m[1]) : null;
  })();
  assert.ok(sv, "找不到 DUP_SCHEMA_VERSION");
  fs.writeFileSync(server._dupReportPath(), JSON.stringify(Object.assign(probe, {
    schemaVersion: sv,
    groups: [
      { groupKey: "g1", note: "x", totalBytes: 30, files: [{ path: "/a/x.strm", size: 10 }, { path: "/a/y.strm", size: 20 }] },
      { groupKey: "g2", note: "y", totalBytes: 5, files: [{ path: "/b/z.strm", size: 5 }] },
    ],
  })) + "\n");
  assert.ok(server._dupReadReport(), "测试报告需匹配当前 schemaVersion");

  const applied = server._dupApplyResultToReport([
    { path: "/a/x.strm", ok: true, local: "deleted" },
    { path: "/b/z.strm", ok: true, local: "deleted" },
    { path: "/a/y.strm", ok: false, local: "failed" },
  ]);
  assert.equal(applied, true);

  const rep = server._dupReadReport();
  assert.equal(rep.groups.length, 1);
  assert.equal(rep.groups[0].groupKey, "g1");
  assert.deepEqual(rep.groups[0].files.map(f => f.path), ["/a/y.strm"]);
  assert.equal(rep.groups[0].totalBytes, 20);
  assert.equal(rep.scannedAt, "2026-01-01T00:00:00.000Z", "其它字段原样保留");
});

test("B1：没有成功删除项时不写盘", () => {
  const root = tmp();
  const { server } = makeServer(root);
  const before = "RAW\n";
  fs.writeFileSync(server._dupReportPath(), before);
  assert.equal(server._dupApplyResultToReport([{ path: "/a/x.strm", ok: false, local: "failed" }]), false);
  assert.equal(fs.readFileSync(server._dupReportPath(), "utf8"), before);
});

test("B2：diskDelete 成功后按 pickcode 摘除云媒体索引（内存 + 落盘）", async () => {
  const root = tmp();
  const { server } = makeServer(root);
  server._cloudIndex = {
    complete: true,
    at: Date.now(),
    files: [{ pickcode: "pc1", path: "/x/a.mkv" }, { pickcode: "pc2", path: "/x/b.mkv" }],
    picks: new Set(["pc1", "pc2"]),
    paths: new Set(["/x/a.mkv", "/x/b.mkv"]),
  };
  const stateFile = path.join(server.store.dir, "cloud_index_state.json");
  fs.writeFileSync(stateFile, JSON.stringify({
    files: [{ pickcode: "pc1", path: "/x/a.mkv" }, { pickcode: "pc2", path: "/x/b.mkv" }],
    picks: ["pc1", "pc2"],
    paths: ["/x/a.mkv", "/x/b.mkv"],
    at: 1,
  }));
  let deleted = null;
  server._getClient = () => ({
    async getItemById(id) { return id === "1" ? { pickcode: "pc1" } : { pickcode: "pc2" }; },
    async deleteFile(ids) { deleted = ids; },
  });
  const res = await server.diskDelete({ file_ids: ["1"] });
  assert.equal(res && res.success, true, JSON.stringify(res));
  assert.deepEqual(deleted, ["1"]);
  assert.deepEqual(server._cloudIndex.files.map(f => f.pickcode), ["pc2"]);
  assert.equal(server._cloudIndex.picks.has("pc1"), false);
  assert.equal(server._cloudIndex.picks.has("pc2"), true);
  const disk = JSON.parse(fs.readFileSync(stateFile, "utf8"));
  assert.deepEqual(disk.files.map(f => f.pickcode), ["pc2"]);
  assert.deepEqual(disk.picks, ["pc2"]);
});

test("B2：删除失败分支不碰云媒体索引", async () => {
  const root = tmp();
  const { server } = makeServer(root);
  server._cloudIndex = { complete: true, at: Date.now(), files: [{ pickcode: "pc1", path: "/x/a.mkv" }] };
  server._getClient = () => ({
    async getItemById() { return { pickcode: "pc1" }; },
    async deleteFile() { throw new Error("boom"); },
  });
  const res = await server.diskDelete({ file_ids: ["1"] });
  assert.equal(res && res.success, false);
  assert.equal(server._cloudIndex.files.length, 1);
});

test("B3：删除配对后清理该源目录下的失败项，其它保留", () => {
  const root = tmp();
  const out = path.join(root, "srcA");
  const out2 = path.join(root, "srcB");
  fs.mkdirSync(out, { recursive: true });
  fs.mkdirSync(out2, { recursive: true });
  const { server, store } = makeServer(root, {
    upload_mappings: [
      { id: "m1", name: "A", source: out, target_cid: "1", enabled: true },
      { id: "m2", name: "B", source: out2, target_cid: "2", enabled: true },
    ],
  });
  store.saveUploadFailures({
    [path.join(out, "a.mkv")]: { name: "a.mkv", mapping: "A", error: "e", ts: 1 },
    [path.join(out2, "b.mkv")]: { name: "b.mkv", mapping: "B", error: "e", ts: 2 },
  });
  const res = server.deleteUploadMapping({ id: "m1" });
  assert.equal(res && res.success, true, JSON.stringify(res));
  assert.equal(res.data && res.data.pruned, 1);
  const left = store.getUploadFailures();
  assert.deepEqual(Object.keys(left), [path.join(out2, "b.mkv")]);
  assert.equal(server.uploadFailures().data.count, 1);
});

test("B3：改配对但源目录不变时失败项保留", () => {
  const root = tmp();
  const src = path.join(root, "srcA");
  fs.mkdirSync(src, { recursive: true });
  const { server, store } = makeServer(root, {
    upload_mappings: [{ id: "m1", name: "A", source: src, target_cid: "1", enabled: true }],
  });
  store.saveUploadFailures({
    [path.join(src, "a.mkv")]: { name: "a.mkv", mapping: "A", error: "e", ts: 1 },
  });
  const res = server.saveUploadMapping({ id: "m1", name: "A2", source: src, target_cid: "1" });
  assert.equal(res && res.success, true, JSON.stringify(res));
  assert.equal(Object.keys(store.getUploadFailures()).length, 1);
});

test("B4：strmReverseRetry / strmDeleteResolve 写后失效状态与网盘实况缓存", async () => {
  const root = tmp();
  const { server } = makeServer(root);
  server._strmDeleteStatusCache = { at: Date.now(), data: { stale: true } };
  server._confirmCloudCache.set("/p/x.strm", { at: Date.now(), value: { exists: true, size: 1 } });
  server._strmDeleteWatcher.retryPending = async () => ({ deleted: 1, skipped: 0, failed: 0 });
  const res = await server.strmReverseRetry();
  assert.equal(res && res.success, true, JSON.stringify(res));
  assert.equal(server._strmDeleteStatusCache, null);
  assert.equal(server._confirmCloudCache.size, 0);

  server._strmDeleteStatusCache = { at: Date.now(), data: { stale: true } };
  server._confirmCloudCache.set("/p/x.strm", { at: Date.now(), value: { exists: true, size: 1 } });
  const res2 = await server.strmDeleteResolve({ action: "dismiss", paths: ["/p/x.strm"] });
  assert.equal(res2 && res2.success, true, JSON.stringify(res2));
  assert.equal(server._strmDeleteStatusCache, null);
  assert.equal(server._confirmCloudCache.size, 0);
});

test("B4：退出登录清 _cloudIndex", () => {
  const root = tmp();
  const { server } = makeServer(root);
  server._cloudIndex = { complete: true, at: Date.now(), files: [] };
  server.logout();
  assert.equal(server._cloudIndex, null);
});
