"use strict";

/**
 * B4：网盘页删了云端文件 → 台账按 pickcode 标记；之后 .strm 消失不再被当成「删本地」。
 * 背景：台账从来只存 pickcode，没有 cloud_fileid，旧实现按 file_id 匹配，永远命中 0 条。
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

function build() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b4-"));
  DIRS.push(dir);
  const out = path.join(dir, "Strm");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    enabled: true,
    strm_reverse_delete: true,
    strm_auto_delete: true,
    strm_auto_delete_migrated: true,
    strm_mappings: [{ id: "m1", name: "库", enabled: true, source_cid: "100", source_path: "/媒体库", target_dir: out }],
  });
  const server = new Server(store);
  SERVERS.push(server);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  return { dir, out, store, server, logs };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._clearWatchRetry && s._clearWatchRetry(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

function seed(server, store, file, pickcode) {
  const records = server._getStrmRecords();
  records["k:" + file] = {
    mapping_id: "m1", rel: path.basename(file), path: file, name: "a.mkv", pickcode: pickcode,
    size: 100, cloud_dir: "/媒体库/剧", source_cid: "100", source_path: "/媒体库",
  };
  server._saveStrmRecords(records);
}

test("删云端前先解析 pickcode，按 pickcode 标记（台账里没有 file_id）", async () => {
  const { server, store, out } = build();
  const file = path.join(out, "剧", "a.strm");
  seed(server, store, file, "PC-1");
  const seen = [];
  server._getClient = () => ({
    async getItemById(id) { seen.push(String(id)); return { pickcode: "PC-1" }; },
    async deleteFile() { return true; },
  });
  const r = await server.diskDelete({ file_ids: ["9001"] });
  assert.equal(r.success, true);
  assert.deepEqual(seen, ["9001"], "删除前要问一次 pickcode");
  const rec = server._getStrmRecords()["k:" + file];
  assert.equal(rec.cloud_deleted_by_user, true, "要标成「云端是用户删的」");
  assert.equal(rec.identity_stale, true, "兼容字段也要标");
  assert.ok(Number(rec.cloud_deleted_at) > 0);
});

test("解析不出 pickcode：照常删除，不崩、不乱标", async () => {
  const { server, store, out } = build();
  const file = path.join(out, "剧", "b.strm");
  seed(server, store, file, "PC-2");
  let deleted = 0;
  server._getClient = () => ({
    async getItemById() { throw new Error("查不到"); },
    async deleteFile() { deleted += 1; return true; },
  });
  const r = await server.diskDelete({ file_ids: ["9002"] });
  assert.equal(r.success, true, "删除不能因为解析失败而失败");
  assert.equal(deleted, 1);
  const rec = server._getStrmRecords()["k:" + file];
  assert.equal(rec.cloud_deleted_by_user, undefined, "没解析出来就不该乱标");
});

test("标记后 .strm 消失：不建墓碑、不排队，只清账本", async () => {
  const { server, store, out, logs } = build();
  const dir = path.join(out, "剧");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "c.strm");
  seed(server, store, file, "PC-3");
  server._getClient = () => ({
    async getItemById() { return { pickcode: "PC-3" }; },
    async deleteFile() { return true; },
  });
  await server.diskDelete({ file_ids: ["9003"] });
  const watcher = server._strmDeleteWatcher;
  let deletedCloud = 0;
  server._getClient = () => ({
    async getDirList(cid) { return String(cid) === "100" ? [{ n: "剧", fid: "D1", fc: "0" }] : []; },
    async deleteFile() { deletedCloud += 1; return true; },
  });
  watcher._rememberRootIdentities([out]);
  const handled = watcher._handleSettledPath(file);
  assert.equal(watcher.tombstoneFor(file), null, "不该建墓碑");
  assert.equal(deletedCloud, 0, "不该再调云端删除");
  assert.equal(server._getStrmRecords()["k:" + file], undefined, "账本条目要清掉");
  assert.ok(logs.some((x) => x.includes("云端文件是你在网盘页删的")), "要记一条说明");
  assert.ok(handled === false || handled === undefined);
});

