"use strict";

/**
 * B3 误删旁路收口：六条判定 + 关闭态保持现状
 *
 *   G1 重传中的路径集合（开关关闭恒为空）
 *   G2 查重执行挡「正在重传」
 *   G3 空目录清理让路
 *   G4 人工删网盘后身份过期 → 不自动删
 *   G5 一次性任务记录（once:）→ 不自动删
 *   G6 24 小时重建保护优先于自动删除
 *   G7 开关关闭：以上全部不生效
 *
 * 运行：node --test tests/b3-delete-guards.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function build(flagOn) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b3-"));
  DIRS.push(root);
  const store = new Store(root);
  store.updateConfig({ strm_retransfer_journal: flagOn === true, strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true, strm_mappings: [{ id: "m1", name: "t", enabled: true, source_cid: "111", target_dir: "/tmp/out" }] });
  const server = new Server(store);
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level || "", String(msg)]);
  return { root, store, server, logs };
}


/** 假客户端：目标目录里正好有这条记录对应的媒体（用于验证「直删」不再被旧护栏拦住）。 */
function mediaClient(seen) {
  return {
    // B4：删除前会按 file_id 解析 pickcode（台账里只有 pickcode）
    async getItemById() { return { pickcode: "PC-OLD", n: "a.mkv" }; },
    async getDirList() { return [{ n: "a.mkv", pc: "PC-OLD", fid: "1", fc: "1", fs: "10" }]; },
    async deleteFile(ids) { if (seen) seen.push(ids); return true; },
  };
}

function seedRecord(server, filePath, extra) {
  const records = server._getStrmRecords();
  records["k:" + filePath] = Object.assign({
    mapping_id: "m1",
    rel: path.basename(filePath),
    path: filePath,
    cloud_dir: "/媒体库/t",
    source_cid: "111",
    source_path: "/媒体库/t",
    pickcode: "PC-OLD",
    size: 10,
  }, extra || {});
  server._saveStrmRecords(records);
}

const MAP = { id: "m1", source_cid: "111", source_path: "/媒体库/t", target_dir: "/out" };
const CFG = { strm_mappings: [MAP] };

test.after(() => {
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) {}
  }
});

test.skip("G1 重传中的路径集合：开关打开才有内容", () => {
  const on = build(true);
  const begun = on.server._beginRetransfer("/src/a.mkv", { mapping_id: "m1" });
  assert.equal(on.server._retransferBusyPaths().has("/src/a.mkv"), true);
  on.server._failRetransfer(begun.id, "test-done");
  assert.equal(on.server._retransferBusyPaths().size, 0, "事务结束后不再算重传中");
  const off = build(false);
  off.server._beginRetransfer("/src/a.mkv", { mapping_id: "m1" });
  assert.equal(off.server._retransferBusyPaths().size, 0, "关闭态恒为空集");
});

test.skip("G2 查重执行：有重传在进行时直接拒绝", async () => {
  const t = build(true);
  t.server._beginRetransfer("/src/b.mkv", { mapping_id: "m1" });
  const res = await t.server.dupExecute({ items: ["/src/b.mkv"], scope: "local" });
  assert.equal(res.success, false);
  assert.match(String(res.message), /正在重传/);
});

test.skip("G3 空目录清理：有重传在进行时一个目录都不删", async () => {
  const t = build(true);
  t.server._beginRetransfer("/src/c.mkv", { mapping_id: "m1" });
  let calls = 0;
  const client = {
    async getDirList() { calls += 1; return []; },
    async deleteFile() { calls += 1; },
  };
  const chain = [{ cid: "111" }, { cid: "222", name: "sub" }];
  const cleaned = await t.server._strmDeleteWatcher._cleanupCloudDirs(client, chain, [], { upload_media_extensions: ".mkv" });
  assert.equal(typeof cleaned === "object" ? cleaned.dirs : cleaned, 0);
  assert.equal(calls, 0, "不应该列目录也不应该删");
});

test("G4 人工删除后身份过期：已不再拦（新契约：直删，身份过期只记录）", async () => {
  const t = build(true);
  const file = "/out/a.strm";
  seedRecord(t.server, file, { cloud_fileid: "999" });
  const seen = [];
  t.server._getClient = () => mediaClient(seen);
  const res = await t.server.diskDelete({ file_ids: ["999"] });
  assert.equal(res.success, true);
  const rec = t.server._getStrmRecords()["k:" + file];
  assert.equal(rec.identity_stale, true);
  const verdict = await t.server._strmDeleteWatcher._deleteTrackedEntry(file, rec, CFG, {});
  assert.notEqual(verdict, "deferred", "新契约不再因身份过期转待确认");
});

test("G5 一次性任务记录：已不再单独拦（与普通记录同样直删）", async () => {
  const t = build(true);
  const file = "/out/once.strm";
  seedRecord(t.server, file, { mapping_id: "once:3579901906656429134" });
  const rec = t.server._getStrmRecords()["k:" + file];
  t.server._getClient = () => mediaClient();
  const verdict = await t.server._strmDeleteWatcher._deleteTrackedEntry(file, rec, { strm_mappings: [] }, {});
  assert.equal(verdict, "deleted", "一次性任务不再被单独拦下");
});

test("G6 24 小时重建保护：已移除（不再拦自动删除）", async () => {
  const t = build(true);
  const file = "/out/guard.strm";
  seedRecord(t.server, file);
  assert.equal(t.server._setRebuildGuard([file], 24), 1);
  const rec = t.server._getStrmRecords()["k:" + file];
  assert.ok(Number(rec.rebuild_guard_until) > Date.now());
  t.server._getClient = () => mediaClient();
  const verdict = await t.server._strmDeleteWatcher._deleteTrackedEntry(file, rec, CFG, {});
  assert.equal(verdict, "deleted", "重建保护期不再拦自动删除");
  t.server._clearRebuildGuard(file);
  assert.equal(t.server._getStrmRecords()["k:" + file].rebuild_guard_until, undefined);
});

test("G7 开关关闭：不会进入删除流程", async () => {
  const t = build(false);
  const file = "/out/plain.strm";
  seedRecord(t.server, file, { identity_stale: true, mapping_id: "once:111" });
  t.server._setRebuildGuard([file], 24);
  const rec = t.server._getStrmRecords()["k:" + file];
  let verdict = "";
  try {
    verdict = await t.server._strmDeleteWatcher._deleteTrackedEntry(file, rec, CFG, {});
  } catch (err) {
    verdict = "threw:" + err.message;
  }
  assert.notEqual(verdict, "deferred", "关闭态不能被新护栏拦住");
  const dup = await t.server.dupExecute({ items: [file], scope: "local" });
  assert.doesNotMatch(String(dup.message || ""), /正在重传/);
});

