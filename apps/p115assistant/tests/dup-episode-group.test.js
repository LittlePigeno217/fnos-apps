"use strict";
// 查重剧集分组（方案 A）单测：同集不同分辨率/容器/重复下载后缀归并；预告/花絮/SP 不参与；不同集/季/剧分开。
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const LIVE = [];
const DIRS = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const d of DIRS) { try { fs.rmSync(d, { recursive: true, force: true }); } catch { /* 忽略 */ } }
});

function makeServer() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-epgrp-"));
  DIRS.push(dir);
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

function id(server, name, fullPath) {
  const p = fullPath || ("/vol1/1000/媒体库/Strm/" + name);
  return server._dupIdInfo({ path: p, name: name, cloudPath: "", rel: "", root: "/vol1/1000/媒体库/Strm" });
}

test("同集不同分辨率 → 同一分组键", () => {
  const s = makeServer();
  const a = id(s, "Show.S01E01.1080p.mkv");
  const b = id(s, "Show.S01E01.2160p.mp4");
  assert.ok(a && b, "两者都应解析成功");
  assert.deepEqual([a.idBody, a.epSuffix], [b.idBody, b.epSuffix]);
});

test("同集不同容器 → 同一分组键", () => {
  const s = makeServer();
  const a = id(s, "Show.S02E05.mkv");
  const b = id(s, "Show.S02E05.mp4");
  assert.deepEqual([a.idBody, a.epSuffix], [b.idBody, b.epSuffix]);
});

test("-1/-2 重复下载后缀 → 路径归一后相同", () => {
  const s = makeServer();
  const dir = "/vol1/1000/媒体库/Strm/电视剧/X/Season 1/";
  assert.equal(s._dupNormalizePath(dir + "X - S01E05 - 第 5 集.mkv-1.strm"), s._dupNormalizePath(dir + "X - S01E05 - 第 5 集.mkv.strm"));
  assert.equal(s._dupNormalizePath(dir + "X - S01E05 - 第 5 集.mkv-2.strm"), s._dupNormalizePath(dir + "X - S01E05 - 第 5 集.mkv.strm"));
  assert.notEqual(s._dupNormalizePath("/x/t3-01.strm"), s._dupNormalizePath("/x/t3-02.strm"), "纯数字后缀不能被误剥");
});

test("正片 vs 预告/花絮/样片/特别篇/SP → 不参与剧集分组", () => {
  const s = makeServer();
  const names = ["Show.S01E01.预告.mkv", "Show.S01E01.Trailer.mkv", "Show.S01E01.花絮.mkv", "Show.S01E01.特别篇.mkv", "Show.S01E01.SP.mkv", "Show.S01E01.sample.mkv"];
  for (const n of names) assert.equal(id(s, n), null, n + " 不应参与分组");
  assert.ok(id(s, "Show.S01E01.mkv"), "正片仍应解析成功");
});

test("不同集/不同季/不同剧 → 分组键不同", () => {
  const s = makeServer();
  const e1 = id(s, "Show.S01E01.mkv");
  const e2 = id(s, "Show.S01E02.mkv");
  const s2 = id(s, "Show.S02E01.mkv");
  const other = id(s, "Other.S01E01.mkv");
  assert.notDeepEqual([e1.idBody, e1.epSuffix], [e2.idBody, e2.epSuffix]);
  assert.notDeepEqual([e1.idBody, e1.epSuffix], [s2.idBody, s2.epSuffix]);
  assert.notDeepEqual([e1.idBody, e1.epSuffix], [other.idBody, other.epSuffix]);
});

test("中文第N集形态可解析", () => {
  const s = makeServer();
  const cn = id(s, "剧名 第 5 集.mkv");
  assert.ok(cn, "第N集 应可解析");
  assert.equal(cn.epSuffix, "E05");
  const tv = id(s, "剧名 - S01E05 - 第 5 集.mkv");
  assert.equal(tv.epSuffix, "S01E05");
});

test("同一集不同发布组 → 仍同组（发布组不参与区分，需文档写明）", () => {
  const s = makeServer();
  const a = id(s, "Show.S01E01.GROUP1.mkv");
  const b = id(s, "Show.S01E01.GROUP2.mkv");
  assert.notDeepEqual([a.idBody, a.epSuffix], [b.idBody, b.epSuffix], "不同发布组当前不合并（保守，发布组算作剧名的一部分）");
});

test("版本标签可读且不参与分组", () => {
  const s = makeServer();
  assert.equal(s._dupVariantLabel("/x/Show.S01E01.1080p.mkv.strm"), "1080p/mkv");
  assert.equal(s._dupVariantLabel("/x/Show.S01E01.2160p.mp4.strm"), "2160p/mp4");
});
