"use strict";

/**
 * STRM 生成顺序：封面/刮削/字幕必须先全部落盘，最后才写 .strm。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-order-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("附件全部落盘后才写 .strm", async () => {
  const root = tmp();
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(root);
  store.updateConfig({
    upload_media_extensions: ".mkv",
    strm_copy_sidecar: true,
    strm_add_subtitles: true,
    upload_sidecar_extensions: ".srt,.nfo,.jpg",
  });
  const server = new Server(store);
  server.recordLog = () => {};

  const order = [];
  const client = {
    async getDirList() {
      return [
        { fid: "F1", fc: "1", fn: "剧.mkv", pc: "PC-M", size: 100, uet: 10 },
        { fid: "F2", fc: "1", fn: "剧.srt", pc: "PC-S", size: 10, uet: 10 },
        { fid: "F3", fc: "1", fn: "剧.nfo", pc: "PC-N", size: 20, uet: 10 },
        { fid: "F4", fc: "1", fn: "poster.jpg", pc: "PC-J", size: 30, uet: 10 },
      ];
    },
    async downloadFile(pc, outPath) {
      order.push("sidecar:" + path.basename(outPath));
      fs.writeFileSync(outPath, "x");
    },
  };
  server._getClient = () => client;

  // 监视 .strm 的落盘（走 fs.promises.rename）
  const realRename = fs.promises.rename;
  fs.promises.rename = async (from, to) => {
    if (String(to).toLowerCase().endsWith(".strm")) order.push("strm:" + path.basename(String(to)));
    return realRename(from, to);
  };
  try {
    const mapping = { id: "m1", name: "t", source_cid: "root", source_path: "/媒体库", target_dir: out };
    await server._runStrmMapping(client, mapping, "root", out, "http://127.0.0.1:3667", false, new Set([".mkv"]), null, { mode: "full" });
  } finally {
    fs.promises.rename = realRename;
  };

  const strmAt = order.findIndex((x) => x.startsWith("strm:"));
  const sidecarIndexes = order.map((x, i) => (x.startsWith("sidecar:") ? i : -1)).filter((i) => i >= 0);
  assert.ok(strmAt > 0, "应当写了一个 .strm");
  assert.equal(sidecarIndexes.length, 3, "字幕 + nfo + 海报都要落盘");
  assert.ok(sidecarIndexes.every((i) => i < strmAt), "所有附件必须排在 .strm 之前，实际顺序：" + order.join(" → "));
  const files = fs.readdirSync(out).sort();
  assert.deepEqual(files, ["poster.jpg", "剧.nfo", "剧.srt", "剧.strm"].sort());
});

