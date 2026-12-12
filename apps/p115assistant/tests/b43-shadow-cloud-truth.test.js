"use strict";

/**
 * 影子检查口径（2026-12-12 第二版）：「网盘有」以网盘实况为准，陈旧记录自动排除。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { deriveShadowItems, STATES } = require("../fnos/app/server/shadow");
const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b43-")); }

test("网盘查不到的台账记录 → 判为陈旧，不计入总数", () => {
  const { items, stats } = deriveShadowItems({
    strmRecords: {
      "m1:a.strm": { mapping_id: "m1", name: "a.mp4", pickcode: "pcA", path: "/nope/a.strm", cloud_path: "/cloud/a.mp4" },
    },
    mediaExtensions: ".mp4",
    strmRoots: [],
    cloudIndex: { picks: new Set(), paths: new Set(), files: [], ready: true, complete: true },
  });
  assert.equal(items.length, 0, "陈旧记录要排除");
  assert.equal(stats.stale_excluded, 1);
});

test("网盘确实存在的台账记录 → 保留并按本地情况判状态", () => {
  const dir = tmp();
  const out = path.join(dir, "out");
  fs.mkdirSync(out, { recursive: true });
  const file = path.join(out, "a.strm");
  fs.writeFileSync(file, "x");
  const { items, stats } = deriveShadowItems({
    strmRecords: {
      "m1:a.strm": { mapping_id: "m1", name: "a.mp4", pickcode: "pcA", path: file, cloud_path: "/cloud/a.mp4" },
    },
    mediaExtensions: ".mp4",
    strmRoots: [out],
    cloudIndex: { picks: new Set(["pca"]), paths: new Set(), files: [], ready: true, complete: true },
  });
  assert.equal(stats.stale_excluded, 0);
  assert.equal(items[0].state, STATES.SYNCED);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("网盘有、台账没有的媒体 → 补成 CLOUD_ONLY（真正的本地缺）", () => {
  const { items, stats } = deriveShadowItems({
    uploadRecords: {},
    mediaExtensions: ".mkv",
    strmRoots: [],
    cloudIndex: {
      picks: new Set(["pcnew"]),
      paths: new Set(),
      files: [{ name: "new.mkv", path: "/cloud/new.mkv", pickcode: "pcnew", size: 10, mtime: 1 }],
      ready: true, complete: true,
    },
  });
  assert.equal(stats.cloud_only_from_scan, 1);
  assert.equal(items.length, 1);
  assert.equal(items[0].state, STATES.CLOUD_ONLY);
  assert.equal(items[0].sources.includes("cloud_scan"), true);
});

test("网盘索引有缓存：TTL 内不重扫，force 才刷新", async () => {
  const dir = tmp();
  const store = new Store(dir);
  store.updateConfig({ strm_mappings: [{ id: "m1", enabled: true, source_cid: "100", source_name: "/媒体库", target_dir: dir }] });
  const server = new Server(store);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  let calls = 0;
  server._getClient = () => ({
    async getDirList(cid) {
      calls += 1;
      if (String(cid) === "100") return [{ fid: "1", fc: "0", fn: "sub" }, { fid: "9", fc: "1", fn: "a.mkv", pc: "pca", fs: 10 }];
      return [{ fid: "8", fc: "1", fn: "b.mp4", pc: "pcb", fs: 20 }];
    },
  });
  const a = await server._cloudMediaIndex();
  const afterFirst = calls;
  const b = await server._cloudMediaIndex();
  assert.equal(calls, afterFirst, "TTL 内不能重扫");
  assert.equal(a, b, "返回同一个缓存对象");
  const c = await server._cloudMediaIndex(true);
  assert.equal(calls, afterFirst, "force 只跳过 TTL，不重头扫（用断点缓存）");
  assert.equal(c.files.length, 2, "媒体文件都收进来");
  assert.equal(c.complete, true);
  fs.rmSync(dir, { recursive: true, force: true });
});
