"use strict";

/**
 * 反向删除监听器的目录扫描：异步化后结果必须与全量同步遍历完全一致（不漏判）。
 *
 * 参考实现（reference）照抄改造前的同步算法，逐项对比：
 *   - scannedDirs（本轮扫过哪些目录）
 *   - diskPaths（磁盘上有哪些 .strm）
 *   - snapshot 的键集合（含坐标解析）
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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-wscan-"));
  DIRS.push(root);
  const out = path.join(root, "out");
  fs.mkdirSync(path.join(out, "sub", "deep"), { recursive: true });
  fs.writeFileSync(path.join(out, "a.strm"), "#EXTM3U\n#EXTINF:-1,pc-a\nhttp://x/1.mkv\n");
  fs.writeFileSync(path.join(out, "sub", "b.strm"), "#EXTM3U\n#EXTINF:-1,pc-b\nhttp://x/2.mkv\n");
  fs.writeFileSync(path.join(out, "sub", "deep", "c.strm"), "http://192.168.1.2:3667/p115/play?pickcode=pc-c&file_name=c.mkv\n");
  fs.writeFileSync(path.join(out, "skip.tmp"), "x");
  fs.writeFileSync(path.join(out, "note.txt"), "x");
  fs.mkdirSync(path.join(out, ".hidden"));
  fs.writeFileSync(path.join(out, ".hidden", "h.strm"), "#EXTM3U\n");
  return { root, out };
}

// 改造前的同步算法（原样保留，作为对照）
function reference(root, recordsByPath, snapshot, diskPaths, scannedDirs) {
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch { continue; }
    scannedDirs.add(dir);
    for (const entry of entries) {
      if (!entry || !entry.name) continue;
      const fullPath = path.join(dir, entry.name);
      if (typeof entry.isSymbolicLink === "function" && entry.isSymbolicLink()) continue;
      if (typeof entry.isDirectory === "function" && entry.isDirectory()) { stack.push(fullPath); continue; }
      if (typeof entry.isFile !== "function" || !entry.isFile()) continue;
      const lower = entry.name.toLowerCase();
      if (!lower.endsWith(".strm") || lower.endsWith(".tmp")) continue;
      diskPaths.add(fullPath);
      const rec = recordsByPath.get(fullPath);
      snapshot[fullPath] = { path: fullPath, mapping_id: rec ? String(rec.mapping_id || "") : "" };
    }
  }
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("异步扫描与全量同步扫描结果一致（目录/文件/快照键）", async () => {
  const t = mkTree();
  const store = new Store(t.root);
  const server = new Server(store);
  server.recordLog = () => {};
  const mapping = { id: "m1", source_cid: "111", source_path: "/媒体库/t", target_dir: t.out, enabled: true };
  const recordsByPath = new Map();
  // 一个文件有台账记录，另外两个只有 .strm 内容（走内容解析）
  recordsByPath.set(path.join(t.out, "a.strm"), {
    mapping_id: "m1", pickcode: "pc-a", name: "a.mkv", cloud_dir: "/媒体库/t", cloud_path: "/媒体库/t/a.mkv", source_cid: "111",
  });

  const rootInfo = { dir: t.out, mapping: mapping, mappingId: "m1" };

  const asyncSnap = {};
  const asyncDisk = new Set();
  const asyncDirs = new Set();
  await server._strmDeleteWatcher._scanStrmRoot(rootInfo, recordsByPath, asyncSnap, asyncDisk, asyncDirs);

  const refSnap = {};
  const refDisk = new Set();
  const refDirs = new Set();
  reference(t.out, recordsByPath, refSnap, refDisk, refDirs);

  assert.deepEqual([...asyncDisk].sort(), [...refDisk].sort(), "磁盘 .strm 集合一致");
  assert.deepEqual([...asyncDirs].sort(), [...refDirs].sort(), "扫描目录集合一致");
  assert.deepEqual(Object.keys(asyncSnap).sort(), [...refDisk].sort(), "快照键集合与磁盘文件一致");
  assert.equal(Object.keys(asyncSnap).length, refDisk.size, "快照条目数 = 磁盘 .strm 数");
  assert.equal(Object.keys(asyncSnap).length, 4, "三个正常 .strm + 隐藏目录里 1 个（原实现不跳隐藏目录）");
  // 坐标：有记录的用记录坐标，没记录的按 .strm 内容解析出 pickcode
  const aRec = asyncSnap[path.join(t.out, "a.strm")];
  assert.equal(aRec.pickcode, "pc-a");
  const cRec = asyncSnap[path.join(t.out, "sub", "deep", "c.strm")];
  assert.equal(cRec.pickcode, "pc-c", "无台账记录时按内容解析");
  assert.equal(cRec.mapping_id, "m1");
});

test("空目录/不存在目录不进入扫描集合（不产生删除推断）", async () => {
  const t = mkTree();
  const store = new Store(t.root);
  const server = new Server(store);
  server.recordLog = () => {};
  const missing = path.join(t.root, "no-such-dir");
  const snap = {};
  const disk = new Set();
  const dirs = new Set();
  await server._strmDeleteWatcher._scanStrmRoot({ dir: missing, mapping: null, mappingId: "m1" }, new Map(), snap, disk, dirs);
  assert.equal(dirs.size, 0, "不可读目录不计入本轮扫描");
  assert.equal(disk.size, 0);
  assert.equal(Object.keys(snap).length, 0);
});

