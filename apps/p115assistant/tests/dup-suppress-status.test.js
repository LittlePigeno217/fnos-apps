"use strict";

/** 抑制清单：测试残留清理 + 网盘删除结果回写（只改记录，不改删除行为）。 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function makeServer() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-suppress-status-"));
  DIRS.push(dir);
  const store = new Store(dir);
  store.updateConfig({ dup_enabled: true, strm_reverse_delete: false });
  const server = new Server(store);
  LIVE.push(server);
  return { dir, server };
}

function writeEntries(dir, entries) {
  fs.writeFileSync(
    path.join(dir, "strm_projection_suppress.json"),
    JSON.stringify({ entries }, null, 2) + "\n"
  );
}

function readEntries(dir) {
  const parsed = JSON.parse(fs.readFileSync(path.join(dir, "strm_projection_suppress.json"), "utf8"));
  return parsed.entries;
}

test("R1 只清测试残留，真实记录保持原样", () => {
  const { dir, server } = makeServer();
  writeEntries(dir, [
    { path: "/vol1/1000/媒体库/Strm/成人库/202612/ABF-125/ABF-125.strm", reason: "dup_execute_trash", cloudDelete: "pending" },
    { path: "/vol1/1000/媒体库/Strm/_selftest_20261206-080218/test-a.strm", reason: "dup_execute_trash", cloudDelete: "pending" },
    { path: "/vol1/1000/媒体库/Strm/_t3out/a.strm", reason: "dup_execute_trash", cloudDelete: "pending" },
    { path: "/vol1/1000/媒体库/Strm/电影库/test-movie.strm", reason: "dup_execute_trash", cloudDelete: "pending" },
  ]);
  const r = server.dupSuppressPruneTest({});
  assert.equal(r.success, true);
  assert.equal(r.data.removed, 3);
  const left = readEntries(dir);
  assert.equal(left.length, 1);
  assert.match(left[0].path, /ABF-125/);
});

test("R2 空清单清理不报错", () => {
  const { server } = makeServer();
  const r = server.dupSuppressPruneTest({});
  assert.equal(r.success, true);
  assert.equal(r.data.removed, 0);
});

test("R3 网盘结果回写：pending → deleted/absent，且不移除抑制项", () => {
  const { dir, server } = makeServer();
  const p1 = "/vol1/1000/媒体库/Strm/成人库/202612/ABF-125/ABF-125.strm";
  const p2 = "/vol1/1000/媒体库/Strm/成人库/202612/CAWB-040/CAWB-040.strm";
  writeEntries(dir, [
    { path: p1, reason: "dup_execute_trash", cloudDelete: "pending" },
    { path: p2, reason: "dup_execute_trash", cloudDelete: "pending" },
  ]);
  assert.equal(server._dupSuppressMarkCloud(p1, "deleted"), true);
  assert.equal(server._dupSuppressMarkCloud(p2, "absent"), true);
  const left = readEntries(dir);
  assert.equal(left.length, 2, "回写不得移除抑制项");
  assert.equal(left[0].cloudDelete, "deleted");
  assert.equal(left[1].cloudDelete, "absent");
  assert.ok(left[0].cloud_checked_at, "应记录核对时间");
  assert.equal(server._dupSuppressCheck(p1), true, "仍应阻止重建");
});

test("R4 回写不存在的路径返回 false，不改文件", () => {
  const { dir, server } = makeServer();
  writeEntries(dir, [{ path: "/vol1/1000/媒体库/Strm/a.strm", reason: "dup_execute_trash", cloudDelete: "pending" }]);
  const before = fs.readFileSync(path.join(dir, "strm_projection_suppress.json"), "utf8");
  assert.equal(server._dupSuppressMarkCloud("/vol1/1000/媒体库/Strm/none.strm", "deleted"), false);
  assert.equal(fs.readFileSync(path.join(dir, "strm_projection_suppress.json"), "utf8"), before);
});

test("R5 对账：网盘仍在→present，网盘已无→absent（假客户端）", async () => {
  const { dir, server } = makeServer();
  server.store.updateConfig({ strm_mappings: [{ id: "m1", source_cid: "100", source_name: "/媒体库/已整理" }] });
  const p1 = "/vol1/1000/媒体库/Strm/成人库/X/a.strm";
  const p2 = "/vol1/1000/媒体库/Strm/成人库/X/b.strm";
  writeEntries(dir, [
    { path: p1, reason: "dup_execute_trash", cloudDelete: "pending", coords: { pickcode: "pcA", source_cid: "100", mapping_id: "m1", cloud_dir: "/媒体库/已整理/成人库/X" } },
    { path: p2, reason: "dup_execute_trash", cloudDelete: "pending", coords: { pickcode: "pcB", source_cid: "100", mapping_id: "m1", cloud_dir: "/媒体库/已整理/成人库/X" } },
  ]);
  server._getClient = () => ({
    getDirList: async (cid) => {
      if (String(cid) === "100") return [{ cid: "2", n: "成人库" }];
      if (String(cid) === "2") return [{ cid: "3", n: "X" }];
      return [{ fid: "4", n: "a.mkv", pc: "pcA" }];
    },
  });
  const r = await server.dupSuppressReconcile({});
  assert.equal(r.success, true);
  assert.equal(r.data.checked, 2);
  assert.equal(r.data.present, 1);
  assert.equal(r.data.absent, 1);
  const left = readEntries(dir);
  assert.equal(left.find((e) => e.path === p1).cloudDelete, "present");
  assert.equal(left.find((e) => e.path === p2).cloudDelete, "absent");
});
