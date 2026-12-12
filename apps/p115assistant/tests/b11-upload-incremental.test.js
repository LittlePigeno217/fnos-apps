"use strict";

/**
 * P1 上传增量：脏集合（落盘 + 断点续跑）与目录状态（未变目录跳过逐文件 stat）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ai = require("../fnos/app/server/upload-incremental");
const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
function tmp() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-upl-inc-"));
  DIRS.push(dir);
  return dir;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("脏集合：加/读/删/失败计数，重启后仍在", () => {
  const dir = tmp();
  const now = () => 1796900000000;
  const d1 = new ai.UploadDirty({ dataDir: dir, now });
  assert.equal(d1.add("/m/a.mkv", { size: 10, mappingId: "m1", targetCid: "111", reason: "watch" }), true);
  assert.equal(d1.add("/m/b.mkv", { size: 20, mappingId: "m2", targetCid: "222", reason: "watch" }), true);
  assert.equal(d1.flush(), true);
  // 模拟重启：新实例从同一目录读回
  const d2 = new ai.UploadDirty({ dataDir: dir, now });
  assert.equal(d2.list().length, 2, "重启后脏集合还在");
  assert.deepEqual(d2.mappingIds().sort(), ["m1", "m2"]);
  assert.equal(d2.list("m1").length, 1);
  assert.equal(d2.remove("/m/a.mkv"), true);
  assert.equal(d2.markAttempt("/m/b.mkv", "boom"), true);
  d2.flush();
  const d3 = new ai.UploadDirty({ dataDir: dir });
  const left = d3.list();
  assert.equal(left.length, 1);
  assert.equal(left[0].path, "/m/b.mkv");
  assert.equal(left[0].attempts, 1);
  assert.equal(left[0].lastError, "boom");
  assert.equal(d3.stats().withError, 1);
});

test("目录状态：mtime 与子项数不变才跳过；变了就重扫", () => {
  const dir = tmp();
  let clock = 1000000;
  const st = new ai.UploadDirState({ dataDir: dir, now: () => clock, wheelMs: 3600000 });
  st.remember("m1", "/m/out", { mtimeMs: 1234, count: 5 });
  assert.equal(st.canSkip("m1", "/m/out", { mtimeMs: 1234, childCount: 5 }), true);
  assert.equal(st.canSkip("m1", "/m/out", { mtimeMs: 1235, childCount: 5 }), false, "mtime 变了不能跳过");
  assert.equal(st.canSkip("m1", "/m/out", { mtimeMs: 1234, childCount: 6 }), false, "子项数变了不能跳过");
  assert.equal(st.canSkip("m2", "/m/out", { mtimeMs: 1234, childCount: 5 }), false, "别的映射没记录");
  clock += 3600001;
  assert.equal(st.canSkip("m1", "/m/out", { mtimeMs: 1234, childCount: 5 }), false, "到深扫周期必须重扫");
});

test("目录状态落盘后，新实例仍能跳过未变目录", () => {
  const dir = tmp();
  const s1 = new ai.UploadDirState({ dataDir: dir });
  s1.remember("m1", "/m/out", { mtimeMs: 42, count: 3 });
  s1.flush();
  const s2 = new ai.UploadDirState({ dataDir: dir });
  assert.equal(s2.canSkip("m1", "/m/out", { mtimeMs: 42, childCount: 3 }), true);
});

test("扫描集成：目录未变时第二轮不再逐文件 stat", async () => {
  const root = tmp();
  const src = path.join(root, "src");
  const out = path.join(root, "out");
  fs.mkdirSync(path.join(src, "sub"), { recursive: true });
  fs.writeFileSync(path.join(src, "a.mkv"), Buffer.alloc(10));
  fs.writeFileSync(path.join(src, "sub", "b.mkv"), Buffer.alloc(20));

  const store = new Store(root);
  const server = new Server(store);
  const watcher = server._fileWatcher;
  const mapping = { id: "m1", name: "t", source: src, target_cid: "111", enabled: true };

  const first = new Map();
  await watcher._scanDirAsync(src, src, (rel, st) => first.set(rel, st.size), { mappingId: "m1" });
  assert.equal(first.size, 2, "第一轮应扫到两个文件");
  server._uploadDirState.flush();

  const second = new Map();
  await watcher._scanDirAsync(src, src, (rel, st) => second.set(rel, st.size), { mappingId: "m1" });
  // 只有叶子目录能整段跳过：根目录有子目录必须继续下钻（否则深层新文件永远发现不了）
  assert.equal(second.has("sub/b.mkv"), false, "叶子目录未变，第二轮跳过它的逐文件 stat");
  assert.equal(second.has("a.mkv"), true, "有子目录的目录不整段跳过");

  // 目录里新增一个文件 → mtime 变 → 必须重新扫到
  fs.writeFileSync(path.join(src, "c.mkv"), Buffer.alloc(30));
  const third = new Map();
  await watcher._scanDirAsync(src, src, (rel, st) => third.set(rel, st.size), { mappingId: "m1" });
  assert.ok(third.size >= 1, "目录变了必须重新扫");
});


test("深层目录新增文件（父目录 mtime 不变）也必须被发现", async () => {
  const root = tmp();
  const src = path.join(root, "src");
  fs.mkdirSync(path.join(src, "show", "Season 1"), { recursive: true });
  fs.writeFileSync(path.join(src, "show", "Season 1", "e01.mkv"), Buffer.alloc(10));

  const store = new Store(root);
  const server = new Server(store);
  const watcher = server._fileWatcher;

  const first = new Map();
  await watcher._scanDirAsync(src, src, (rel, st) => first.set(rel, st.size), { mappingId: "m1" });
  assert.equal(first.size, 1, "第一轮扫到 1 个文件");
  server._uploadDirState.flush();

  // 父目录 mtime 不变，只在最深层新增
  fs.writeFileSync(path.join(src, "show", "Season 1", "e08.mkv"), Buffer.alloc(20));
  const second = new Map();
  await watcher._scanDirAsync(src, src, (rel, st) => second.set(rel, st.size), { mappingId: "m1" });
  assert.equal(second.has("show/Season 1/e08.mkv"), true, "深层新文件不能被父目录跳过吃掉");
});
