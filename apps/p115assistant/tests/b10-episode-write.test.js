"use strict";

/**
 * 写文件阶段的回归：剧集命名（含「第 N 集」、空格、括号）+ 字幕/刮削侧车，
 * 必须写出 .strm 且零错误（对应 869 个「name is not defined」失败的那批目录形状）。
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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-episode-"));
  DIRS.push(root);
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
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  return { root, out, server, logs };
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("剧集目录（第 N 集 + 字幕 + 刮削）能写出 .strm 且零错误", async () => {
  const t = build();
  const ep = "麻雀乐团 - S01E24 - 第 24 集";
  const client = {
    async getDirList() {
      return [
        { fid: "F1", n: ep + ".mkv", s: 123456, pc: "PC-MEDIA" },
        { fid: "F2", n: ep + ".nfo", s: 512, pc: "PC-NFO" },
        { fid: "F3", n: "poster.jpg", s: 2048, pc: "PC-JPG" },
        { fid: "F4", n: ep + ".srt", s: 128, pc: "PC-SRT" },
      ];
    },
    async downloadFile(pc, outPath) { fs.writeFileSync(outPath, "x"); },
  };
  t.server._getClient = () => client;
  const mapping = { id: "m1", name: "t", source_cid: "111", source_path: "/媒体库/t", target_dir: t.out };
  const counts = await t.server._runStrmMapping(client, mapping, "111", t.out, "http://127.0.0.1:3667", false, new Set([".mkv"]), null);

  assert.equal(counts.errors, 0, "写文件阶段不得报错：" + JSON.stringify(t.logs.filter((l) => l.includes("失败")).slice(0, 2)));
  assert.equal(counts.added, 1, "应当新写出一条 .strm");
  const file = path.join(t.out, ep + ".strm");
  assert.equal(fs.existsSync(file), true, "剧集 .strm 必须真的写出来");
  const text = fs.readFileSync(file, "utf8");
  assert.ok(text.includes("PC-MEDIA"), "内容要指向这集的云端身份");
  assert.ok(fs.existsSync(path.join(t.out, ep + ".srt")), "字幕要一并落盘");
  assert.ok(fs.existsSync(path.join(t.out, "poster.jpg")), "刮削图要一并落盘");
});

