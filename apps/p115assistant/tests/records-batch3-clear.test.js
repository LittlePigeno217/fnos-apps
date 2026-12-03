"use strict";

/**
 * 批 3 主线 · 第 2 步：`records_clear` 写接口回归。
 *
 *   C1 scope=task：任务清空、日志保留、当日签到保留
 *   C2 scope=log：日志清空、任务保留
 *   C3 scope=all：两区都清，当日签到成功记录保留（kept>=1）
 *   C4 scope 缺失/非法：success:false，不抛异常
 *   C5 清空同步 RecordsSink 内存环：后续压实不复活已删记录
 *   C6 判日按本地时区：本地今天 00:05 保留，本地昨天 23:59 清掉
 *
 * 运行：node --test tests/records-batch3-clear.test.js
 * 约束：不联网、不连 NAS；直接构造 records.ndjson，落在临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

console.log = () => {};
console.warn = () => {};
console.error = () => {};

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-rec3-clear-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function withEnv(value, fn) {
  const old = process.env.P115_RECORDS_SINK;
  if (value === undefined) delete process.env.P115_RECORDS_SINK;
  else process.env.P115_RECORDS_SINK = value;
  try {
    return fn();
  } finally {
    if (old === undefined) delete process.env.P115_RECORDS_SINK;
    else process.env.P115_RECORDS_SINK = old;
  }
}

function makeRec(over) {
  return Object.assign({
    id: "",
    ver: recordModel.SCHEMA_VERSION,
    ts: "2026-01-01T00:00:00.000Z",
    tz: "+08:00",
    level: "INFO",
    source: "SYSTEM",
    event: "SYSTEM_CONSOLE",
    status: "ok",
    taskId: null,
    mappingId: null,
    counts: recordModel.zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: "",
    originId: "",
    legacy: true,
  }, over || {});
}

/** 本地今天 00:05（正在 +08 时区时，其 UTC 日期是「昨天」，可用于识破 UTC 切日）。 */
function localToday005() {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 5, 0, 0);
}

/** 本地昨天 23:59（同上，UTC 日期也是「昨天」）。 */
function localYesterday2359() {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 23, 59, 0, 0);
}

function checkin(id, date, status) {
  return makeRec({
    id,
    ts: date.toISOString(),
    source: "CHECKIN",
    event: "CHECKIN_DONE",
    status: status || "ok",
    message: "签到 " + id,
    originId: "checkin:" + id,
  });
}

function makeServer(tag, records, sinkEnabled) {
  const dir = tempDir(tag);
  fs.writeFileSync(path.join(dir, "records.ndjson"), records.map((r) => JSON.stringify(r)).join("\n") + "\n");
  // marker 先落：即使开关打开，也不会在首次读取时重迁并改写测试数据。
  fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
    ver: recordModel.SCHEMA_VERSION,
    migrated_at: new Date().toISOString(),
    from_history: 0,
    from_log: 0,
    total: records.length,
  }) + "\n");
  return withEnv(sinkEnabled ? "1" : undefined, () => {
    const server = new Server(new Store(dir));
    LIVE.push(server);
    return server;
  });
}

function ids(server, scope) {
  return server.records({ scope, limit: 2000 }).data.items.map((x) => x.id);
}

function mixed() {
  return [
    makeRec({ id: "task-1", event: "UPLOAD_SCAN_DONE", source: "UPLOAD", message: "任务1", originId: "t1" }),
    makeRec({ id: "task-2", event: "SYNC_DONE", source: "SYNC", message: "任务2", originId: "t2" }),
    makeRec({ id: "log-1", event: "SYSTEM_CONSOLE", source: "SYSTEM", message: "日志1", originId: "l1" }),
    makeRec({ id: "log-2", event: "SYSTEM_CONSOLE", source: "SYSTEM", message: "日志2", originId: "l2" }),
    checkin("checkin-today", localToday005(), "ok"),
    checkin("checkin-yesterday", localYesterday2359(), "ok"),
  ];
}

// ── C1：task 清任务、留日志与今日签到 ───────────────────────────
test("C1 scope=task 清空任务记录，日志与当日签到保留", () => {
  const server = makeServer("c1", mixed(), false);
  const res = server.recordsClear({ scope: "task" });
  assert.equal(res.success, true);
  assert.equal(res.data.scope, "task");
  assert.equal(res.data.cleared, 3, "task-1/task-2/昨日签到应被清");
  assert.equal(res.data.kept, 1, "仅当日成功签到被豁免");
  assert.deepEqual(ids(server, "task").sort(), ["checkin-today"]);
  assert.deepEqual(ids(server, "log").sort(), ["log-1", "log-2"]);
});

// ── C2：log 清日志、任务全保留 ──────────────────────────────────
test("C2 scope=log 清空日志记录，任务记录全部保留", () => {
  const server = makeServer("c2", mixed(), false);
  const res = server.recordsClear({ scope: "log" });
  assert.equal(res.success, true);
  assert.equal(res.data.cleared, 2);
  assert.equal(res.data.kept, 0, "日志区无签到，无可豁免项");
  assert.deepEqual(ids(server, "log"), []);
  assert.deepEqual(ids(server, "task").sort(), ["checkin-today", "checkin-yesterday", "task-1", "task-2"]);
});

// ── C3：all 两区都清，今日签到保留 ──────────────────────────────
test("C3 scope=all 两区都清，但当日签到成功记录保留", () => {
  const server = makeServer("c3", mixed(), false);
  const res = server.recordsClear({ scope: "all" });
  assert.equal(res.success, true);
  assert.equal(res.data.cleared, 5);
  assert.ok(res.data.kept >= 1, "kept 必须 >= 1");
  assert.deepEqual(ids(server, "task"), ["checkin-today"]);
  assert.deepEqual(ids(server, "log"), []);
});

// ── C4：scope 校验不抛 ─────────────────────────────────────────
test("C4 scope 缺失/非法返回错误且不抛异常", () => {
  const server = makeServer("c4", mixed(), false);
  for (const params of [undefined, null, {}, { scope: "" }, { scope: "history" }, ["task"]]) {
    let res;
    assert.doesNotThrow(() => { res = server.recordsClear(params); });
    assert.equal(res.success, false);
    assert.match(res.message, /scope/);
  }
});

// ── C5：内存环同步，压实不复活 ─────────────────────────────────
test("C5 清空后 RecordsSink 内存环同步，后续压实不复活已删记录", () => {
  const server = makeServer("c5", [
    makeRec({ id: "task-1", event: "UPLOAD_SCAN_DONE", source: "UPLOAD", originId: "t1" }),
    makeRec({ id: "log-1", event: "SYSTEM_CONSOLE", source: "SYSTEM", originId: "l1" }),
  ], true);
  assert.ok(server._recordsSink, "开关打开时必须有 sink");

  const res = server.recordsClear({ scope: "all" });
  assert.equal(res.success, true);
  assert.equal(res.data.cleared, 2, "无签到可豁免");
  assert.equal(server._recordsSink.ring.length, 0, "清空后 ring 必须同步为空");

  const fresh = makeRec({ id: "task-new", event: "SYNC_DONE", source: "SYNC", originId: "tn" });
  const w = server._recordsSink.record(fresh);
  assert.equal(w.written, true);
  server._recordsSink._compact();

  assert.deepEqual(ids(server, "task"), ["task-new"], "压实后只应剩新记录，旧记录不得复活");
  assert.deepEqual(ids(server, "log"), []);
});

// ── C6：本地时区判日 ───────────────────────────────────────────
test("C6 判日按本地时区：今天 00:05 保留、昨天 23:59 清掉", () => {
  const today = checkin("boundary-today", localToday005(), "ok");
  const yesterday = checkin("boundary-yesterday", localYesterday2359(), "ok");
  const server = makeServer("c6", [today, yesterday], false);

  const res = server.recordsClear({ scope: "all" });
  assert.equal(res.success, true);
  assert.equal(res.data.cleared, 1);
  assert.equal(res.data.kept, 1);
  assert.deepEqual(ids(server, "task"), ["boundary-today"], "本地今天 00:05 必须保留");
});
