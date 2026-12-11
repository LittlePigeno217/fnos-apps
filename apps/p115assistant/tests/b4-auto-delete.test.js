"use strict";

/**
 * B4 自动删除：五条证据各自缺失都不删、全中才删、开关关闭零删除
 *
 *   E1 映射不一致 / E2 云目录不一致 / E3 同名不唯一 / E4 大小不一致 / E5 身份被占用
 *   E6 五条全中 → 真正删除
 *   E7 开关关闭 → 一条都不删
 *
 * 运行：node --test tests/b4-auto-delete.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

const MAP = { id: "m1", name: "t", source_cid: "111", source_path: "/媒体库/t", target_dir: "/out", enabled: true };

function build(autoOn) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b4-"));
  DIRS.push(root);
  const store = new Store(root);
  store.updateConfig({
    strm_retransfer_journal: true,
    strm_reverse_delete: true,
    strm_auto_delete: true,
    strm_auto_delete_migrated: true,
    strm_auto_delete: autoOn === true,
    strm_mappings: [MAP],
  });
  const server = new Server(store);
  server.recordLog = () => {};
  return { root, store, server };
}

function entryOf(extra) {
  return Object.assign({
    mapping_id: "m1",
    name: "a.mkv",
    rel: "a.mkv",
    path: "/out/a.strm",
    cloud_dir: "/媒体库/t",
    source_cid: "111",
    source_path: "/媒体库/t",
    pickcode: "PC-1",
    size: 100,
  }, extra || {});
}

function itemsOf(extra) {
  return [Object.assign({ n: "a.mkv", fid: "F1", s: 100, pc: "PC-1" }, extra || {})];
}

test.after(() => {
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) {}
  }
});

test("E1 映射不一致：不自动删", () => {
  const t = build(true);
  const v = t.server._strmDeleteWatcher._autoDeleteVerdict(entryOf(), itemsOf(), {
    mappingId: "m1", mapping: null, filePath: "/out/a.strm", cloudDir: "/媒体库/t",
  });
  assert.equal(v.ok, false);
  assert.match(v.reason, /映射不一致/);
});

test("E2 云目录不一致：不自动删", () => {
  const t = build(true);
  const v = t.server._strmDeleteWatcher._autoDeleteVerdict(entryOf(), itemsOf(), {
    mappingId: "m1", mapping: MAP, filePath: "/out/a.strm", cloudDir: "/媒体库/other",
  });
  assert.equal(v.ok, false);
  assert.match(v.reason, /云目录不一致/);
});

test("E3 同名不唯一：不自动删", () => {
  const t = build(true);
  const items = [itemsOf()[0], { n: "a.mkv", fid: "F2", s: 100, pc: "PC-2" }];
  const v = t.server._strmDeleteWatcher._autoDeleteVerdict(entryOf(), items, {
    mappingId: "m1", mapping: MAP, filePath: "/out/a.strm", cloudDir: "/媒体库/t",
  });
  assert.equal(v.ok, false);
  assert.match(v.reason, /同名文件不唯一/);
});

test("E4 大小不一致：不自动删", () => {
  const t = build(true);
  const v = t.server._strmDeleteWatcher._autoDeleteVerdict(entryOf({ size: 100 }), itemsOf({ s: 200 }), {
    mappingId: "m1", mapping: MAP, filePath: "/out/a.strm", cloudDir: "/媒体库/t",
  });
  assert.equal(v.ok, false);
  assert.match(v.reason, /大小不一致/);
});

test("E5 身份被其它记录占用：不自动删", () => {
  const t = build(true);
  const records = t.server._getStrmRecords();
  records.other = { path: "/out/b.strm", pickcode: "PC-1", mapping_id: "m1" };
  t.server._saveStrmRecords(records);
  const v = t.server._strmDeleteWatcher._autoDeleteVerdict(entryOf(), itemsOf(), {
    mappingId: "m1", mapping: MAP, filePath: "/out/a.strm", cloudDir: "/媒体库/t",
  });
  assert.equal(v.ok, false);
  assert.match(v.reason, /身份被其它记录占用/);
});

test("E6 新契约：身份一致直接删（不再走五条证据）；身份不一致跳过", async () => {
  const t = build(true);
  const deleted = [];
  // 身份不同（模拟重传换过），但同名唯一 + 大小一致 + 五条全中
  const client = {
    async getDirList() { return itemsOf({ pc: "PC-NEW" }); },
    async deleteFile(ids) { deleted.push(...ids); },
  };
  t.server._getClient = () => client;
  // ① 身份一致（pickcode 相同）→ 直接删，不再需要五条证据
  const res = await t.server._strmDeleteWatcher._deleteTrackedEntry("/out/a.strm", entryOf({ pickcode: "PC-NEW" }), {
    strm_mappings: [MAP], upload_media_extensions: ".mkv",
  }, {});
  assert.equal(res, "deleted");
  assert.deepEqual(deleted, ["F1"]);

  // ② 身份不一致（同名但 pickcode 变了）→ 跳过并记日志
  const res2 = await t.server._strmDeleteWatcher._deleteTrackedEntry("/out/a.strm", entryOf(), {
    strm_mappings: [MAP], upload_media_extensions: ".mkv",
  }, {});
  assert.equal(res2, "identity_mismatch", "身份不一致要跳过");
  assert.deepEqual(deleted, ["F1"], "跳过时不得再删一次");
});

test("E7 开关关闭：一条都不删（零删除）", async () => {
  const t = build(false);
  let calls = 0;
  // 同样的数据，但开关关闭：身份对不上时不得按名字兜底删除
  const client = {
    async getDirList() { return itemsOf({ pc: "PC-NEW" }); },
    async deleteFile() { calls += 1; },
  };
  t.server._getClient = () => client;
  const res = await t.server._strmDeleteWatcher._deleteTrackedEntry("/out/a.strm", entryOf(), {
    strm_mappings: [MAP], upload_media_extensions: ".mkv",
  }, {});
  assert.notEqual(res, "deleted");
  assert.equal(calls, 0, "关闭态不得删除任何云端文件");
});

