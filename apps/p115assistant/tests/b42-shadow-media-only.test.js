"use strict";

/**
 * 同步检查口径（2026-12-12）：
 * - 只统计媒体文件，sidecar（nfo/jpg/png/srt/ass…）不进统计；
 * - 媒体是否落地按「目标目录里有同名 .strm」判定，而不是按当前配对路径拼出来判。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { deriveShadowItems, STATES } = require("../fnos/app/server/shadow");

function tmp() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b42-"));
}

test("sidecar 不进统计：nfo/jpg/srt 都不算「云端有本地缺」", () => {
  const { items, stats } = deriveShadowItems({
    uploadRecords: {
      "/in/a.mkv": { name: "a.mkv", pickcode: "pcA" },
      "/in/a.nfo": { name: "a.nfo", pickcode: "pcN" },
      "/in/a.jpg": { name: "a.jpg", pickcode: "pcJ" },
      "/in/a.srt": { name: "a.srt", pickcode: "pcS" },
    },
    mediaExtensions: ".mkv,.mp4",
    strmRoots: [],
  });
  const names = Array.from(items.values()).map((i) => i.name);
  assert.deepEqual(names, ["a.mkv"], "只留媒体");
  assert.equal(stats.sidecars_skipped, 3, "三个 sidecar 被跳过");
});

test("媒体按同名 .strm 判定：路径漂移也算已落地", () => {
  const dir = tmp();
  const out = path.join(dir, "Strm");
  fs.mkdirSync(path.join(out, "新结构", "IPX-750"), { recursive: true });
  fs.writeFileSync(path.join(out, "新结构", "IPX-750", "IPX-750.strm"), "x");

  const { items } = deriveShadowItems({
    uploadRecords: { "/in/IPX-750.mp4": { name: "IPX-750.mp4", pickcode: "pc1" } },
    mediaExtensions: ".mp4",
    strmRoots: [out],
  });
  const item = Array.from(items.values())[0];
  assert.equal(item.state, STATES.SYNCED, "有同名 .strm 就不能报「本地缺」");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("真没有同名 .strm 的媒体仍然报 CLOUD_ONLY", () => {
  const dir = tmp();
  const out = path.join(dir, "Strm");
  fs.mkdirSync(path.join(out, "别的"), { recursive: true });
  fs.writeFileSync(path.join(out, "别的", "other.strm"), "x");

  const { items } = deriveShadowItems({
    uploadRecords: { "/in/missing.mp4": { name: "missing.mp4", pickcode: "pc2" } },
    mediaExtensions: ".mp4",
    strmRoots: [out],
  });
  const item = Array.from(items.values())[0];
  assert.equal(item.state, STATES.CLOUD_ONLY);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("账本里的旧路径记录也会被同名 .strm 兜住", () => {
  const dir = tmp();
  const out = path.join(dir, "Strm");
  fs.mkdirSync(path.join(out, "x"), { recursive: true });
  fs.writeFileSync(path.join(out, "x", "OLD.strm"), "x");
  const { items } = deriveShadowItems({
    strmRecords: {
      "m1:成人库/202612/OLD.strm": {
        mapping_id: "m1", name: "OLD.mp4", pickcode: "pc3",
        path: "/nonexistent/202612/OLD.strm", cloud_path: "/cloud/202612/OLD.mp4",
      },
    },
    mediaExtensions: ".mp4",
    strmRoots: [out],
  });
  const item = Array.from(items.values())[0];
  assert.equal(item.state, STATES.SYNCED, "旧路径找不到，但同名 .strm 存在 → 算已落地");
  fs.rmSync(dir, { recursive: true, force: true });
});
