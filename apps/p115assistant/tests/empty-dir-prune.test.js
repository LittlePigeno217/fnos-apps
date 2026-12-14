"use strict";

/** 反向删除后本地空目录清理：8 条验证清单。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pruneEmptyDirs } = require("../fnos/app/server/empty-dir-prune");

function mk() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "prune-root-"));
  const logs = [], led = [];
  const opts = (extra = {}) => Object.assign({
    root, delayMs: 0,
    logger: (l, m) => logs.push([l, m]),
    ledger: (d) => led.push(d),
  }, extra);
  return { root, logs, led, opts };
}

test("1 单层：目录空了被删", async () => {
  const { root, led, opts } = mk();
  const d = path.join(root, "电影A"); fs.mkdirSync(d);
  const file = path.join(d, "电影.strm"); fs.writeFileSync(file, "x"); fs.unlinkSync(file);
  const r = await pruneEmptyDirs(file, opts());
  assert.deepEqual(r, [d]);
  assert.equal(fs.existsSync(d), false);
  assert.deepEqual(led, [d]);
});

test("2 多级：只删空的季目录，非空剧集目录保留", async () => {
  const { root, opts } = mk();
  const show = path.join(root, "剧集"); const s1 = path.join(show, "Season 1");
  fs.mkdirSync(s1, { recursive: true }); fs.writeFileSync(path.join(show, "tvshow.nfo"), "x");
  const file = path.join(s1, "ep.strm"); fs.writeFileSync(file, "x"); fs.unlinkSync(file);
  const r = await pruneEmptyDirs(file, opts());
  assert.deepEqual(r, [s1]);
  assert.equal(fs.existsSync(s1), false);
  assert.equal(fs.existsSync(show), true, "还有别的文件不删");
});

test("3 根保护：输出根本身空也不删", async () => {
  const { root, opts } = mk();
  const file = path.join(root, "a.strm"); fs.writeFileSync(file, "x"); fs.unlinkSync(file);
  const r = await pruneEmptyDirs(file, opts());
  assert.deepEqual(r, []);
  assert.equal(fs.existsSync(root), true, "根永不删");
});

test("4 非空不删：还有隐藏文件就不动", async () => {
  const { root, opts } = mk();
  const d = path.join(root, "dir"); fs.mkdirSync(d);
  fs.writeFileSync(path.join(d, ".hidden"), "x");
  const r = await pruneEmptyDirs(path.join(d, "a.strm"), opts());
  assert.deepEqual(r, []);
  assert.equal(fs.existsSync(d), true);
});

test("5 符号链接目录跳过", async () => {
  const { root, opts } = mk();
  const real = fs.mkdtempSync(path.join(os.tmpdir(), "prune-real-"));
  const link = path.join(root, "link"); fs.symlinkSync(real, link);
  const r = await pruneEmptyDirs(path.join(link, "a.strm"), opts());
  assert.deepEqual(r, []);
  assert.equal(fs.existsSync(real), true);
  fs.rmSync(real, { recursive: true, force: true });
});

test("6 无权限：只记 WARN 不抛出", async () => {
  const { root, logs, opts } = mk();
  const parent = path.join(root, "locked"); fs.mkdirSync(parent);
  const d = path.join(parent, "sub"); fs.mkdirSync(d);
  fs.chmodSync(parent, 0o000);
  let threw = false;
  let r;
  try { r = await pruneEmptyDirs(path.join(d, "a.strm"), opts()); } catch { threw = true; }
  fs.chmodSync(parent, 0o755);
  assert.equal(threw, false, "不抛错");
  assert.ok(Array.isArray(r));
  assert.equal(logs.some(([l]) => l === "WARN"), true, "失败记 WARN");
});

test("7 云端删除失败不清理（钩子只在 deleted 分支）", () => {
  const src = fs.readFileSync(path.join(__dirname, "../fnos/app/server/server.js"), "utf8");
  const i = src.indexOf('if (result === "deleted") {');
  assert.ok(i > 0);
  const block = src.slice(i, i + 400);
  assert.match(block, /_scheduleEmptyDirPrune/);
  const before = src.slice(Math.max(0, i - 400), i);
  assert.doesNotMatch(before, /_scheduleEmptyDirPrune/, "失败/跳过分支不调用");
});

test("8 深度限制：连续 4 层都空只删 3 层", async () => {
  const { root, opts } = mk();
  const a = path.join(root, "a"), b = path.join(a, "b"), c = path.join(b, "c"), d = path.join(c, "d");
  fs.mkdirSync(d, { recursive: true });
  const file = path.join(d, "x.strm"); fs.writeFileSync(file, "x"); fs.unlinkSync(file);
  const r = await pruneEmptyDirs(file, opts());
  assert.equal(r.length, 3, "最多 3 层");
  assert.equal(fs.existsSync(d), false);
  assert.equal(fs.existsSync(c), false);
  assert.equal(fs.existsSync(b), false);
  assert.equal(fs.existsSync(a), true, "第 4 层 a 保留");
});
