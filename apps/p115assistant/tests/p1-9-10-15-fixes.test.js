"use strict";

/**
 * 第 2 批代码修复回归用例
 *
 *   P1-9  反向删除后云媒体索引真正移除（内存 Set + 落盘数组）
 *   P1-10 上传账本写盘失败 → saveUploadRecords 返回 false，上传成功也不删源
 *   P1-15 账本按路径清理时路径漂移（.. / 相对写法）仍能清掉
 *
 * 约束：不联网、不连 NAS，只用 fake client / 临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tmp(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p1-" + tag + "-"));
}

function quietServer(server) {
  server.recordLog = () => {};
  server._appendHistory = () => {};
  LIVE.push(server);
  return server;
}

// ---------- P1-9 ----------

test("P1-9 反向删除：内存 Set 与落盘数组里的 pickcode/path 都被真正移除", () => {
  const dir = tmp("p19");
  const store = new Store(dir);
  const server = quietServer(new Server(store));

  const pick = "pcDEADBEEF";
  const cloudPath = "/cloud/show/a.mkv";
  server._cloudIndex = {
    files: [
      { name: "a.mkv", path: cloudPath, pickcode: pick },
      { name: "b.mkv", path: "/cloud/show/b.mkv", pickcode: "pcKEEP" },
    ],
    picks: new Set([pick, "pcKEEP"]),
    paths: new Set([cloudPath, "/cloud/show/b.mkv"]),
    at: 0,
  };

  // 落盘 state 与真实结构一致：picks/paths 是数组
  const stateFile = path.join(store.dir, "cloud_index_state.json");
  fs.writeFileSync(stateFile, JSON.stringify({
    files: [
      { name: "a.mkv", path: cloudPath, pickcode: pick },
      { name: "b.mkv", path: "/cloud/show/b.mkv", pickcode: "pcKEEP" },
    ],
    picks: [pick, "pcKEEP"],
    paths: [cloudPath, "/cloud/show/b.mkv"],
    at: 0,
  }));

  server._noteReverseDeletedForIndex({ pickcode: pick, cloud_path: cloudPath });

  assert.equal(server._cloudIndex.picks.has(pick), false, "内存 Set picks 必须移除");
  assert.equal(server._cloudIndex.picks.has("pcKEEP"), true, "无关 pickcode 不能动");
  assert.equal(server._cloudIndex.paths.has(cloudPath), false, "内存 Set paths 必须移除");
  assert.equal(server._cloudIndex.paths.has("/cloud/show/b.mkv"), true, "无关路径不能动");
  assert.equal(server._cloudIndex.files.length, 1, "files 也要过滤");

  const st = JSON.parse(fs.readFileSync(stateFile, "utf8"));
  assert.deepEqual(st.picks, ["pcKEEP"], "落盘数组必须真正移除，不能留空洞");
  assert.deepEqual(st.paths, ["/cloud/show/b.mkv"], "落盘数组必须真正移除，不能留空洞");
  assert.equal(st.files.length, 1);
  assert.ok(st.at > 0, "更新时间要刷新");
  assert.ok(Array.isArray(st.picks) && st.picks.every((x) => x !== undefined), "数组里不能有 undefined 空洞");
});

// ---------- P1-10 ----------

test("P1-10 saveUploadRecords 透传 _writeJson 的布尔结果", () => {
  const dir = tmp("p110a");
  const store = new Store(dir);
  const records = store.getUploadRecords();
  assert.equal(store.saveUploadRecords(records), true, "正常写盘返回 true");

  // 模拟坏文件保护：_corrupt 命中时 _writeJson 返回 false
  store._corrupt.set("p115assistant_upload_records", { backup: "/tmp/x", error: "bad json" });
  assert.equal(store.saveUploadRecords(records), false, "坏文件保护时必须返回 false");
});

test("P1-10 上传成功但账本写盘失败：不删源文件，下一轮可重试", async () => {
  const dir = tmp("p110b");
  const store = new Store(dir);
  store.updateConfig({
    enabled: true,
    upload_media_extensions: ".mkv",
    upload_delete_source: true,
  });
  const server = quietServer(new Server(store));

  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  const file = path.join(srcDir, "a.mkv");
  fs.writeFileSync(file, "content");

  let uploads = 0;
  server._getClient = () => ({
    async getItemById() { return { type: "dir", fileid: "9", path: "/Media" }; },
    async ensureRemoteDir() { return { fileid: "9", path: "/Media" }; },
    async getDirList() { return []; },
    async uploadFile() { uploads += 1; return { success: true, reused: false, fileItem: { pickcode: "pcNEW" } }; },
    async deleteFile() { return true; },
  });
  // 风控间隔清零，避免测试等 6 秒
  server._riskSleep = async () => {};

  // 只让账本落盘失败（其余写盘照常）
  const realSave = store.saveUploadRecords.bind(store);
  store.saveUploadRecords = (records) => {
    if (records && records.toDict && Object.keys(records.toDict()).some((k) => k === file)) return false;
    return realSave(records);
  };

  const summary = await server._runUploadMapping(
    { id: "u1", name: "库", source: srcDir, target_cid: "9" }, store.getConfig()
  );

  assert.equal(uploads, 1, "上传本身发生了");
  assert.equal(fs.existsSync(file), true, "账本没落盘就不能删源文件");
  assert.match(String(summary), /失败 1/, "应计入失败，实际：" + summary);
});

// ---------- P1-15 ----------

test("P1-15 账本清理：带 .. 的路径也能清掉对应记录", () => {
  const dir = tmp("p115");
  const store = new Store(dir);
  const server = quietServer(new Server(store));

  const realPath = path.join(dir, "media", "show", "a.strm");
  const drifted = path.join(dir, "media", "show", "..", "show", "a.strm");
  const other = path.join(dir, "media", "show", "b.strm");

  store.saveStrmRecords({
    "m1:a.strm": { mapping_id: "m1", name: "a.mkv", path: realPath, pickcode: "pcA" },
    "m1:b.strm": { mapping_id: "m1", name: "b.mkv", path: other, pickcode: "pcB" },
  });

  server._strmDeleteWatcher._removeRecordByPath(drifted);

  const left = store.getStrmRecords();
  assert.equal(left["m1:a.strm"], undefined, "路径漂移的对应记录必须被清掉");
  assert.ok(left["m1:b.strm"], "无关记录不能误删");
});

test("P1-15 账本清理：相对路径写法也能清掉对应记录", () => {
  const dir = tmp("p115rel");
  const store = new Store(dir);
  const server = quietServer(new Server(store));

  const realPath = path.join(dir, "media", "a.strm");
  store.saveStrmRecords({
    "m1:a.strm": { mapping_id: "m1", name: "a.mkv", path: realPath, pickcode: "pcA" },
  });

  const rel = path.relative(process.cwd(), realPath);
  server._strmDeleteWatcher._removeRecordByPath(rel);

  const left = store.getStrmRecords();
  assert.equal(left["m1:a.strm"], undefined, "相对写法也应 resolve 后命中");
});

test("P1-15 账本清理：精确相同的路径仍按原语义命中", () => {
  const dir = tmp("p115same");
  const store = new Store(dir);
  const server = quietServer(new Server(store));

  const realPath = path.join(dir, "media", "a.strm");
  store.saveStrmRecords({
    "m1:a.strm": { mapping_id: "m1", name: "a.mkv", path: realPath },
  });
  server._strmDeleteWatcher._removeRecordByPath(realPath);
  assert.equal(store.getStrmRecords()["m1:a.strm"], undefined);
});
