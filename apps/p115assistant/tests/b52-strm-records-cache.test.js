"use strict";

/**
 * 审查第 3 条：5.9MB 账本按 mtime+size 进程内缓存，避免每次调用全量解析。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b52-")); }

test("同一份文件重复读取命中缓存（不再解析）", () => {
  const dir = tmp();
  const file = path.join(dir, "p115assistant_strm_records.json");
  fs.writeFileSync(file, JSON.stringify({ a: { path: "/a.strm" } }));
  const store = new Store(dir);
  const one = store.getStrmRecords();
  const two = store.getStrmRecords();
  assert.deepEqual(one, two, "两次读取内容一致（命中缓存）");
  const stats = store.strmCacheStats();
  assert.equal(stats.hits, 1);
  assert.equal(stats.misses, 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("文件变化（mtime/size）后自动失效重读", () => {
  const dir = tmp();
  const file = path.join(dir, "p115assistant_strm_records.json");
  fs.writeFileSync(file, JSON.stringify({ a: 1 }));
  const store = new Store(dir);
  store.getStrmRecords();
  fs.writeFileSync(file, JSON.stringify({ a: 1, b: 2, c: 3 }));
  const again = store.getStrmRecords();
  assert.deepEqual(Object.keys(again).sort(), ["a", "b", "c"], "应读到新内容");
  assert.equal(store.strmCacheStats().misses, 2, "失效后重读一次");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("保存后写穿缓存，下一次读取不再解析", () => {
  const dir = tmp();
  const file = path.join(dir, "p115assistant_strm_records.json");
  fs.writeFileSync(file, JSON.stringify({ a: 1 }));
  const store = new Store(dir);
  store.saveStrmRecords({ x: { path: "/x" }, y: { path: "/y" } });
  const read = store.getStrmRecords();
  assert.deepEqual(Object.keys(read).sort(), ["x", "y"]);
  const stats = store.strmCacheStats();
  assert.equal(stats.misses, 0, "写穿后不应再有解析");
  assert.equal(stats.hits, 1);
  fs.rmSync(dir, { recursive: true, force: true });
});
