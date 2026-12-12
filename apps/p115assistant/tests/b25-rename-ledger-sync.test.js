"use strict";

/**
 * 网盘页改名必须同步台账：否则下次同步会把改名后的文件当新文件，旧 STRM 成孤儿。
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

function setup() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-rename-"));
  DIRS.push(d);
  const out = path.join(d, "Strm");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(d);
  store.updateConfig({
    enabled: true,
    strm_mappings: [{ id: "m1", name: "库", enabled: true, source_cid: "42", target_dir: out }],
  });
  const server = new Server(store);
  SERVERS.push(server);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  return { d, out, store, server };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher && s._strmDeleteWatcher.stop && s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._clearWatchRetry && s._clearWatchRetry(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

function seed({ out, store }, oldName) {
  const localOld = path.join(out, "剧", "S01E01 - 旧名.strm");
  fs.mkdirSync(path.dirname(localOld), { recursive: true });
  fs.writeFileSync(localOld,
    "http://127.0.0.1:3667/api/v1/plugin/P115LiteAssistant/redirect?" +
      "pickcode=pc1&file_name=" + encodeURIComponent(oldName) + "&expires=1&sign=abc\n");
  const records = store.getStrmRecords();
  records["m1:" + "剧/" + oldName] = {
    mapping_id: "m1", rel: "剧/" + oldName, path: localOld, name: oldName, size: 100,
    pickcode: "pc1", cloud_path: "/媒体库/剧/" + oldName, cloud_dir: "/媒体库/剧",
    source_cid: "42", target_dir: out, cloud_fileid: "9001",
  };
  store.saveStrmRecords(records);
  return localOld;
}

test("改名后台账记录整体改名：name / rel / cloud_path / path 都跟上", async () => {
  const { out, store, server } = setup();
  const oldName = "S01E01 - 旧名.mkv";
  const newName = "S01E01 - 新名.mkv";
  const localOld = seed({ out, store }, oldName);
  const r = await server._syncCloudRename("9001", newName);
  assert.equal(r.updated, 1, "要改到 1 条记录");
  const records = store.getStrmRecords();
  const keys = Object.keys(records);
  assert.equal(keys.length, 1);
  assert.equal(keys[0], "m1:" + "剧/" + newName, "记录 key 要跟着 rel 改");
  const rec = records[keys[0]];
  assert.equal(rec.name, newName);
  assert.equal(rec.rel, "剧/" + newName);
  assert.equal(rec.cloud_path, "/媒体库/剧/" + newName);
  assert.equal(path.basename(rec.path), "S01E01 - 新名.strm", "本地 STRM 也改名");
});

test("本地 STRM 跟着改名，内容里的 file_name 也重写", async () => {
  const { out, store, server } = setup();
  const oldName = "S01E01 - 旧名.mkv";
  const newName = "S01E01 - 新名.mkv";
  const localOld = seed({ out, store }, oldName);
  const r = await server._syncCloudRename("9001", newName);
  assert.equal(r.renamed, 1, "要实际改名 1 个文件");
  assert.equal(fs.existsSync(localOld), false, "旧 STRM 不应残留");
  const localNew = path.join(out, "剧", "S01E01 - 新名.strm");
  assert.equal(fs.existsSync(localNew), true, "新 STRM 要在");
  const text = fs.readFileSync(localNew, "utf8");
  assert.ok(text.includes("file_name=" + encodeURIComponent(newName)), "内容里的文件名要换成新的");
  assert.match(text, /pickcode=pc1/, "pickcode 不能变");
});

test("改名到已存在的同名 STRM：不覆盖、不丢记录", async () => {
  const { out, store, server } = setup();
  const oldName = "旧名.mkv";
  const newName = "新名.mkv";
  const localOld = seed({ out, store }, oldName);
  const localNew = path.join(out, "剧", "新名.strm");
  fs.writeFileSync(localNew, "existing");
  const r = await server._syncCloudRename("9001", newName);
  assert.equal(r.updated, 1, "台账仍要更新");
  assert.equal(fs.readFileSync(localNew, "utf8"), "existing", "已存在的文件不许被覆盖");
  assert.equal(fs.existsSync(localOld), true, "旧文件保留，交给后续同步对账");
});

test("名字没变 / 找不到记录：什么都不动", async () => {
  const { out, store, server } = setup();
  const oldName = "同名.mkv";
  seed({ out, store }, oldName);
  const same = await server._syncCloudRename("9001", oldName);
  assert.equal(same.updated, 0);
  const miss = await server._syncCloudRename("nope", "x.mkv");
  assert.equal(miss.updated, 0);
});

test("改名后下一轮同步不会把它当新文件（记录 key 已经对上）", async () => {
  const { out, store, server } = setup();
  const newName = "新名.mkv";
  seed({ out, store }, "旧名.mkv");
  await server._syncCloudRename("9001", newName);
  const records = store.getStrmRecords();
  const rec = Object.values(records)[0];
  assert.equal(rec.path, path.join(out, "剧", "新名.strm"), "台账路径要指向改名后的 STRM");
  assert.equal(fs.existsSync(rec.path), true, "台账指向的文件必须真实存在，否则会被当孤儿");
});

