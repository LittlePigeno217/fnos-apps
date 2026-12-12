"use strict";

/**
 * 漏洞修复：查重「只清本地」删掉 .strm 时，反向删除不得当成用户删除去删网盘。
 * 做法：查重删除写抑制项时带 selfDeleted 标记；反向删除（事件与轮询两条路）看到就跳过。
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
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-dupmark-"));
  DIRS.push(d);
  return d;
}

function makeServer(root) {
  const store = new Store(root);
  store.updateConfig({
    enabled: true,
    dup_enabled: true,
    strm_reverse_delete: true,
    strm_auto_delete: false,
    strm_auto_delete_migrated: true,
    strm_mappings: [{ id: "m1", name: "t", enabled: true, source_cid: "1", target_dir: "/tmp/x" }],
  });
  const server = new Server(store);
  SERVERS.push(server);
  return { server, store };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher && s._strmDeleteWatcher.stop && s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher && s._fileWatcher.stop && s._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("查重「只清本地」删 .strm 会写 selfDeleted 标记，且不排网盘", async () => {
  const root = tmp();
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const { server } = makeServer(root);
  const file = path.join(out, "dup.strm");
  fs.writeFileSync(file, "http://127.0.0.1:3667/x?pickcode=pc1&file_name=a.mkv");
  const st = fs.lstatSync(file);
  let deleted = 0;
  server._getClient = () => ({ async deleteFile() { deleted += 1; } });
  const applied = server._dupExecuteApply({
    path: file,
    groupKey: "g1",
    coords: { pickcode: "pc1", source_cid: "1", cloud_dir: "/m" },
    diskId: server._dupDiskId(st),
    reverse: true,
    noCloud: true,   // 用户选的就是「仅本地」
  });
  assert.equal(applied.local, "deleted", "本地要删掉");
  assert.notEqual(applied.cloud, "pending", "不能排网盘删除");
  const entry = server._dupSuppressedEntry(file);
  assert.ok(entry, "应当留下抑制项");
  assert.equal(entry.selfDeleted, true, "必须带「查重自己删的」标记");
  assert.equal(entry.cloudDelete, "skipped");
  assert.equal(deleted, 0, "不得调用网盘删除");
});

test("反向删除看到 selfDeleted 标记就跳过：不建墓碑、不写意图、不调网盘", async () => {
  const root = tmp();
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const { server } = makeServer(root);
  const file = path.join(out, "gone.strm");
  fs.writeFileSync(file, "x");
  server._dupSuppressAdd(file, "g1", { cloudDelete: "skipped", coords: null, origin: "dup", selfDeleted: true });
  fs.unlinkSync(file);   // 模拟查重删本地
  let deleted = 0;
  server._getClient = () => ({ async deleteFile() { deleted += 1; } });
  const watcher = server._strmDeleteWatcher;
  const handled = watcher._handleSettledPath(file);
  assert.equal(handled, false, "不得进入网盘排队");
  assert.equal(watcher.tombstoneFor(file), null, "不应建墓碑");
  assert.equal(server._intents().get(file), null, "不应写删除意图");
  assert.equal(deleted, 0, "不得调用网盘删除");
});

test("对照：没有标记的普通消失仍按用户删除处理（保留原有能力）", async () => {
  const root = tmp();
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const { server } = makeServer(root);
  const file = path.join(out, "user.strm");
  fs.writeFileSync(file, "http://127.0.0.1:3667/x?pickcode=pc9&file_name=b.mkv");
  server._getStrmRecords()['k:' + file] = {
    mapping_id: "m1",
    path: file,
    name: "b.mkv",
    pickcode: "pc9",
    size: 10,
    cloud_dir: "/m",
  };
  fs.unlinkSync(file);
  const handled = server._strmDeleteWatcher._handleSettledPath(file);
  assert.notEqual(handled, null, "没有标记时应照旧进入判定");
  const intent = server._intents().get(file);
  assert.ok(intent, "普通消失仍要留下删除意图");
});

