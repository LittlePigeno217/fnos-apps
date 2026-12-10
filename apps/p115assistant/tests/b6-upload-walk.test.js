"use strict";

/**
 * 上传监听器的目录遍历：异步版（_scanDirAsync）必须与同步版（_scanDir）结果一致。
 * 对比：回调到的相对路径集合、每个文件的大小、跳过隐藏项的行为。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function mkTree() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-upload-walk-"));
  DIRS.push(root);
  fs.mkdirSync(path.join(root, "a", "b", "c"), { recursive: true });
  fs.mkdirSync(path.join(root, ".hidden"));
  fs.writeFileSync(path.join(root, "one.mkv"), Buffer.alloc(11));
  fs.writeFileSync(path.join(root, "a", "two.mp4"), Buffer.alloc(22));
  fs.writeFileSync(path.join(root, "a", "b", "three.srt"), Buffer.alloc(33));
  fs.writeFileSync(path.join(root, "a", "b", "c", "four.nfo"), Buffer.alloc(44));
  fs.writeFileSync(path.join(root, ".hidden", "skip.mkv"), Buffer.alloc(55));
  fs.writeFileSync(path.join(root, ".dotfile.mkv"), Buffer.alloc(66));
  return root;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("异步遍历与同步遍历结果完全一致（路径 + 大小 + 跳过隐藏项）", async () => {
  const root = mkTree();
  const store = new Store(root);
  const server = new Server(store);
  const sync = new Map();
  server._fileWatcher._scanDir(root, root, (rel, stat) => sync.set(rel, stat.size));
  const asyncMap = new Map();
  await server._fileWatcher._scanDirAsync(root, root, (rel, stat) => asyncMap.set(rel, stat.size));

  assert.deepEqual([...asyncMap.keys()].sort(), [...sync.keys()].sort(), "回调路径集合一致");
  for (const [rel, size] of sync) {
    assert.equal(asyncMap.get(rel), size, "大小一致：" + rel);
  }
  for (const rel of ["one.mkv", "a/two.mp4", "a/b/three.srt", "a/b/c/four.nfo"]) {
    assert.ok(sync.has(rel), "应遍历到 " + rel);
  }
  assert.equal([...sync.keys()].some((k) => k.includes(".hidden") || path.basename(k).startsWith(".")), false, "隐藏目录与点文件都跳过");
  assert.equal(sync.has(path.join(".hidden", "skip.mkv")), false, "隐藏目录被跳过");
});

