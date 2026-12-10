"use strict";

/**
 * 写文件阶段改异步 + 读超时：超时跳过该文件（下一轮再处理），不写坏文件、不堵事件循环。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function build() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-fstimeout-"));
  DIRS.push(root);
  const outDir = path.join(root, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(root);
  store.updateConfig({
    strm_copy_sidecar: false,
    strm_add_subtitles: false,
    upload_media_extensions: ".mkv",
    strm_fs_timeout_ms: 150,
  });
  const server = new Server(store);
  server.recordLog = () => {};
  return { root, outDir, server };
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("_fsOp：正常完成、超时抛 FS_TIMEOUT", async () => {
  const t = build();
  const ok = await t.server._fsOp(Promise.resolve("v"), "x");
  assert.equal(ok, "v");
  const hang = new Promise(() => {});
  await assert.rejects(() => t.server._fsOp(hang, "read"), (err) => err.code === "FS_TIMEOUT");
});

test("读取超时：跳过该文件、不写坏文件、本轮继续", async () => {
  const t = build();
  const strm = path.join(t.outDir, "剧.strm");
  fs.writeFileSync(strm, "old-content");
  const realReadFile = fs.promises.readFile;
  fs.promises.readFile = () => new Promise(() => {});  // 模拟存储卡住
  try {
    const mapping = { id: "m1", name: "t", source_cid: "111", source_path: "/媒体库/t", target_dir: t.outDir };
    const client = {
      async getDirList() {
        return [{ fid: "F1", n: "剧.mkv", s: 100, pc: "PC1", sha: "x" }];
      },
    };
    t.server._getClient = () => client;
    const counts = await t.server._runStrmMapping(client, mapping, "111", t.outDir, "http://127.0.0.1:3667", false, new Set([".mkv"]), null);
    assert.equal(counts.fs_timeout_skipped >= 1, true, "读取超时必须计入 fs_timeout_skipped");
    assert.equal(fs.readFileSync(strm, "utf8"), "old-content", "超时不得改写原文件");
  } finally {
    fs.promises.readFile = realReadFile;
  }
});

