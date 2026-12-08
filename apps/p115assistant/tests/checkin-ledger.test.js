"use strict";

/**
 * 签到账本（checkin_ledger.ndjson）
 *
 *   C1 迁移：只搬 source=CHECKIN 的记录
 *   C2 迁移幂等：重复执行不产生重复行
 *   C3 追加幂等：同一条签到写两次只留一份
 *   C4 读取按时间倒序
 *   C5 压实只保留最新 max 条
 *   C6 服务端读路径：高频记录挤满窗口后 type=checkin 仍取得到
 *   C7 前端签到页按类型取数
 *
 * 运行：node --test tests/checkin-ledger.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const{  Store } = require("../fnos/app/server/store");
const{  Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");
const{  CheckinLedger } = require("../fnos/app/server/checkin-ledger");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

const DIRS = [];
const LIVE = [];

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-ck-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function makeServer(dir) {
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

function ledgerFor(dir, max) {
  const o = {};
  o.dir = dir;
  if (max) o.max = max;
  return new CheckinLedger(o);
}

/** 统一记录对象：走 recordModel.fromLegacyHistory，保证 schema 与线上一致 */
function rec(ts, type, detail, id) {
  const item = {};
  item.ts = ts;
  item.type = type;
  item.title = "每日签到";
  item.detail = detail;
  item.ok = true;
  const opt = {};
  opt.id = id;
  return recordModel.fromLegacyHistory(item, opt);
}

function writeRecords(dir, recs) {
  const text = recs.map((r) => JSON.stringify(r)).join("\n") + "\n";
  fs.writeFileSync(path.join(dir, "records.ndjson"), text, "utf8");
}

test.after(() => {
  for (const s of LIVE) {
    try {
      s._strmDeleteWatcher.stop();
    } catch {
      /* 忽略 */
    }
    try {
      if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer);
    } catch {
      /* 忽略 */
    }
    try {
      s._fileWatcher.stop();
    } catch {
      /* 忽略 */
    }
  }
  for (const dir of DIRS) {
    try {
      fs.rmSync(dir,{  recursive: true, force: true });
    } catch {
      /* 忽略 */
    }
  }
});

test("C1 迁移只搬签到记录", () => {
  const dir = tempDir("c1");
  writeRecords(dir, [
    rec(1000, "checkin", "连续 1 天", "a1"),
    rec(2000, "upload", "上传完成", "b1"),
    rec(3000, "checkin", "连续 2 天", "a2"),
  ]);
  const led = ledgerFor(dir);
  const res = led.migrateFromRecords(path.join(dir, "records.ndjson"));
  assert.equal(res.seen, 2, "只认 2 条签到");
  assert.equal(res.migrated, 2);
  assert.equal(led.size(), 2);
  for (const r of led.readAll()) assert.equal(r.source, "CHECKIN");
});

test("C2 迁移幂等：重复跑不写重复行", () => {
  const dir = tempDir("c2");
  writeRecords(dir, [rec(1000, "checkin", "连续 1 天", "a1"), rec(2000, "checkin", "连续 2 天", "a2")]);
  const led = ledgerFor(dir);
  led.migrateFromRecords(path.join(dir, "records.ndjson"));
  const second = led.migrateFromRecords(path.join(dir, "records.ndjson"));
  assert.equal(second.migrated, 0, "第二次不应再迁入");
  assert.equal(ledgerFor(dir).size(), 2, "落盘后仍是 2 条");
});

test("C3 追加幂等：同一条写两次只留一份", () => {
  const dir = tempDir("c3");
  const led = ledgerFor(dir);
  const one = rec(5000, "checkin", "连续 3 天", "x1");
  assert.equal(led.append(one), true);
  assert.equal(led.append(one), false, "第二次应被去重");
  assert.equal(ledgerFor(dir).size(), 1);
});

test("C4 读取按时间倒序", () => {
  const dir = tempDir("c4");
  const led = ledgerFor(dir);
  led.append(rec(1000, "checkin", "第一天", "d1"));
  led.append(rec(3000, "checkin", "第三天", "d3"));
  led.append(rec(2000, "checkin", "第二天", "d2"));
  const items = led.items();
  assert.deepEqual(items.map((r) => Date.parse(r.ts)), [3000, 2000, 1000]);
});

test("C5 压实只保留最新 max 条", () => {
  const dir = tempDir("c5");
  const led = ledgerFor(dir, 3);
  for (let i = 1; i <= 6; i += 1) led.append(rec(i * 1000, "checkin", "第" + i + "天", "m" + i));
  const items = led.items();
  assert.equal(items.length, 3, "只留 3 条");
  assert.deepEqual(items.map((r) => Date.parse(r.ts)), [6000, 5000, 4000]);
});

test("C6 服务端读路径：高频记录挤满窗口后 type=checkin 仍取得到", () => {
  const dir = tempDir("c6");
  const recs = [];
  for (let i = 0; i < 60; i += 1) recs.push(rec(10000 + i, "upload", "上传 " + i, "u" + i));
  recs.push(rec(20000, "checkin", "连续 9 天，获得 9 点", "c1"));
  writeRecords(dir, recs);

  const server = makeServer(dir);
  const sink = {};
  const returnValue = {};
  returnValue.written = true;
  sink.record = () => returnValue;
  sink.replaceAll = () => {};
  server._recordsSink = sink;

  const q1 = {};
  q1.scope = "task";
  q1.limit = 20;
  q1.type = "checkin";
  const res = server.records(q1);
  assert.equal(res.success, true);
  assert.equal(res.data.items.length, 1, "签到记录必须出现");
  assert.equal(res.data.items[0].legacy.type, "checkin");
  assert.match(res.data.items[0].legacy.detail, /连续 9 天/);

  const q2 = {};
  q2.type = "checkin";
  q2.limit = 20;
  const his = server.history(q2);
  assert.equal(his.success, true);
  assert.equal(his.data.items.length, 1, "history 也应能取到");
});

test("C7 前端签到页按类型取数", () => {
  assert.match(html, /call\("history\?type=checkin&limit=\d+"\)/, "签到页应先按类型过滤再截断");
  assert.doesNotMatch(html, /call\("history\?limit=20"\)/, "不应再取全类型最新 20 条");
});
