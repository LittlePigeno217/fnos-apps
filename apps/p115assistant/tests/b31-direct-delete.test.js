"use strict";

/**
 * 新契约：开关（自动删除档）打开 → .strm 消失就直接删网盘媒体 + 「只属于它」的刮削件。
 * 不再走五条证据、不转待确认；保留：程序自删跳过、身份不一致跳过记日志、重传中跳过。
 * 目录级共用文件（tvshow.nfo / poster.* / fanart.* / backdrop.* / season*.nfo）不删。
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

function build(opts) {
  opts = opts || {};
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-direct-"));
  DIRS.push(dir);
  const out = path.join(dir, "Strm");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    enabled: true,
    strm_reverse_delete: true,
    strm_auto_delete: opts.notify === true ? false : true,
    strm_auto_delete_migrated: true,
    strm_mappings: [{ id: "m1", name: "库", enabled: true, source_cid: "100", source_path: "/媒体库", target_dir: out }],
  });
  const server = new Server(store);
  SERVERS.push(server);
  return { dir, out, store, server };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

const MEDIA = "剧/S01E01.mkv";
function mediaName() { return path.basename(MEDIA); }

/** 目标目录里的文件：媒体 + 各类附属，用于验证「删哪些、不删哪些」。 */
function cloudItems(mediaPc) {
  return [
    { n: "S01E01.mkv", pc: mediaPc, fid: "M1", fc: "1", s: 100 },
    // 目录里还有第二集：用来验证「单媒体删除不动目录级共用文件」
    { n: "S01E02.mkv", pc: "MC2", fid: "M2", fc: "1", s: 100 },
    { n: "S01E01.srt", pc: "SUB", fid: "S1", fc: "1", s: 10 },
    { n: "S01E01.nfo", pc: "NFO", fid: "N1", fc: "1", s: 10 },
    { n: "S01E01.mkv.nfo", pc: "NFO2", fid: "N2", fc: "1", s: 10 },
    { n: "S01E01-poster.jpg", pc: "POS", fid: "P1", fc: "1", s: 10 },
    // 下面这些是目录级共用，绝不能删
    { n: "tvshow.nfo", pc: "TV", fid: "T1", fc: "1", s: 10 },
    { n: "poster.jpg", pc: "POSTER", fid: "P2", fc: "1", s: 10 },
    { n: "fanart.jpg", pc: "FAN", fid: "F1", fc: "1", s: 10 },
    { n: "backdrop.jpg", pc: "BK", fid: "B1", fc: "1", s: 10 },
    { n: "season1.nfo", pc: "SEA", fid: "SE1", fc: "1", s: 10 },
  ];
}

function entry(extra) {
  return Object.assign({
    path: "/Strm/剧/S01E01.strm",
    name: "S01E01.mkv",
    pickcode: "MC",
    size: 100,
    cloud_dir: "/媒体库/剧",
    mapping_id: "m1",
    rel: "剧/S01E01.mkv",
  }, extra || {});
}

test("直接删：媒体 + 同名词幕/同名刮削/全名前缀/后缀式，目录级共用文件一个都不动", async () => {
  const { server } = build();
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) {
      return String(cid) === "100"
        ? [{ n: "剧", fid: "D1", fc: "0", pc: "D1" }]
        : cloudItems("MC");
    },
    async deleteFile(ids) { deleted.push(...ids.map(String)); return true; },
  });
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "deleted");
  assert.ok(deleted.includes("M1"), "要删媒体");
  for (const id of ["S1", "N1", "N2", "P1"]) {
    assert.ok(deleted.includes(id), "应连带删除：" + id);
  }
  for (const id of ["T1", "P2", "F1", "B1", "SE1"]) {
    assert.equal(deleted.includes(id), false, "目录级共用文件不许删：" + id);
  }
});

test("不再要五条证据：大小/名字都对不上，只要身份（pickcode）一致就删", async () => {
  const { server } = build();
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) {
      return String(cid) === "100" ? [{ n: "剧", fid: "D1", fc: "0" }] : [{ n: "完全不同的名字.mkv", pc: "MC", fid: "M1", fc: "1", s: 999 }];
    },
    async deleteFile(ids) { deleted.push(...ids); return true; },
  });
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "deleted", "身份对上就直删");
  assert.ok(deleted.map(String).includes("M1"), "要删媒体");
  // 目录清空后可能顺手删空目录（D1），那是既有行为，不算误删媒体
  assert.equal(deleted.map(String).includes("S1"), false, "不该有别的媒体/附属");
});

test("身份不一致：跳过并记日志，不删网盘", async () => {
  const { server } = build();
  const logs = [];
  server.recordLog = (m, l) => logs.push(l + " " + m);
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) { return String(cid) === "100" ? [{ n: "剧", fid: "D1", fc: "0" }] : cloudItems("NEW-PC"); },
    async deleteFile(ids) { deleted.push(...ids); return true; },
  });
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "identity_mismatch");
  assert.equal(deleted.length, 0, "不许删");
  assert.ok(logs.some((x) => x.includes("身份不一致")), "要记日志说明原因");
});

test("正在重传：跳过并记日志，不删网盘", async () => {
  const { server } = build();
  const logs = [];
  server.recordLog = (m, l) => logs.push(l + " " + m);
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) {
      return String(cid) === "100"
        ? [{ n: "剧", fid: "D1", fc: "0", pc: "D1" }]
        : cloudItems("MC");
    },
    async deleteFile(ids) { deleted.push(...ids); return true; },
  });
  server._markRetransferBusy("/Strm/剧/S01E01.strm");
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "deferred");
  assert.equal(deleted.length, 0);
  assert.ok(logs.some((x) => x.includes("正在重传")), "要记日志");
  server._clearRetransferBusy("/Strm/剧/S01E01.strm");
});

test("旧配置（自动删除未启用）：不建待删除项、不删网盘，只记日志", async () => {
  const { out, server } = build({ notify: true });
  let deleted = 0;
  server._getClient = () => ({
    async getDirList(cid) {
      return String(cid) === "100"
        ? [{ n: "剧", fid: "D1", fc: "0", pc: "D1" }]
        : cloudItems("MC");
    },
    async deleteFile() { deleted += 1; return true; },
  });
  const logs = [];
  server.recordLog = (m, l) => logs.push(l + " " + m);
  const file = path.join(out, "剧", "S01E01.strm");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, "x");
  const watcher = server._strmDeleteWatcher;
  const records = server._getStrmRecords();
  records["k:" + file] = entry({ path: file });
  server._saveStrmRecords(records);
  fs.unlinkSync(file);
  watcher._handleSettledPath(file);
  assert.equal(watcher.tombstoneFor(file), null, "只提醒不建墓碑");
  assert.equal(deleted, 0, "只提醒不删网盘");
  assert.ok(logs.some((x) => x.includes("自动删除未启用")), "要记一条说明（自动删除未启用，只记日志）");
});


test("目录级共用文件：目录里还有别的媒体 → 一个都不删", async () => {
  const { server } = build();
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) {
      if (String(cid) === "100") return [{ n: "剧", fid: "D1", fc: "0" }];
      return [
        { n: "S01E01.mkv", pc: "MC", fid: "M1", fc: "1", s: 100 },
        { n: "S01E02.mkv", pc: "MC2", fid: "M2", fc: "1", s: 100 },
        { n: "tvshow.nfo", pc: "TV", fid: "T1", fc: "1", s: 10 },
        { n: "poster.jpg", pc: "POSTER", fid: "P2", fc: "1", s: 10 },
      ];
    },
    async deleteFile(ids) { deleted.push(...ids.map(String)); return true; },
  });
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "deleted");
  assert.ok(deleted.includes("M1"));
  assert.equal(deleted.includes("T1"), false, "还有别的媒体时 tvshow.nfo 不能删");
  assert.equal(deleted.includes("P2"), false, "还有别的媒体时 poster.jpg 不能删");
});

test("目录级共用文件：目录里媒体数归零 → 一起删掉，然后删目录", async () => {
  const { server } = build();
  const deleted = [];
  server._getClient = () => ({
    async getDirList(cid) {
      if (String(cid) === "100") return [{ n: "剧", fid: "D1", fc: "0" }];
      return [
        { n: "S01E01.mkv", pc: "MC", fid: "M1", fc: "1", s: 100 },
        { n: "tvshow.nfo", pc: "TV", fid: "T1", fc: "1", s: 10 },
        { n: "poster.jpg", pc: "POSTER", fid: "P2", fc: "1", s: 10 },
        { n: "fanart.jpg", pc: "FAN", fid: "F1", fc: "1", s: 10 },
        { n: "backdrop.jpg", pc: "BK", fid: "B1", fc: "1", s: 10 },
        { n: "season1.nfo", pc: "SEA", fid: "SE1", fc: "1", s: 10 },
      ];
    },
    async deleteFile(ids) { deleted.push(...ids.map(String)); return true; },
  });
  const res = await server._strmDeleteWatcher._deleteTrackedEntry("/Strm/剧/S01E01.strm", entry(), server.store.getConfig(), {});
  assert.equal(res, "deleted");
  for (const id of ["T1", "P2", "F1", "B1", "SE1"]) {
    assert.ok(deleted.includes(id), "媒体归零后目录共用文件要一起删：" + id);
  }
  assert.ok(deleted.includes("D1"), "清完文件后目录本身也要删");
});
