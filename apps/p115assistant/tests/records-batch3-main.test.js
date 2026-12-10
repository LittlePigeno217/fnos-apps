"use strict";

/**
 * 批 3 主线 · 第 1 步：`records` 读接口（scope=task|log）回归。
 *
 *   R1 scope=task 只返回任务类记录，与 scope=log 互补
 *   R2 scope=log 只返回日志类记录（含 level/event 过滤）
 *   R3 scope 缺失按 log 处理（兼容旧调用）；非法值仍 success:false，不抛异常
 *   R4 limit 默认值（task 50 / log 300）、自定义、超上限截断 2000
 *   R5 offset/cursor 分页：has_more 与 next_cursor 一致
 *   R6 item 同时含新字段与 toLegacy 兼容字段
 *
 * 运行：node --test tests/records-batch3-main.test.js
 * 约束：不联网、不连 NAS；直接构造 records.ndjson；新表读取需开关开启（关 = 旧源）。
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-rec3-main-" + tag + "-"));
  DIRS.push(dir);
  return dir;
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

const TASK_TOTAL = 2100;
const LOG_TOTAL = 320;
const BASE_MS = Date.parse("2026-01-01T00:00:00.000Z");
const TASK_EVENTS = ["UPLOAD_SCAN_DONE", "SYNC_DONE", "CHECKIN_DONE", "CONFIG_SAVED"];
const TASK_SOURCES = ["UPLOAD", "SYNC", "CHECKIN", "CONFIG"];

/** 一次性铺 2100 条任务记录 + 320 条日志记录，足以验证 2000 上限与两套默认 limit。 */
function seed(dir) {
  const lines = [];
  for (let i = 0; i < TASK_TOTAL; i += 1) {
    const k = i % TASK_EVENTS.length;
    lines.push(JSON.stringify(makeRec({
      id: "t-" + i,
      ts: new Date(BASE_MS + i * 1000).toISOString(),
      source: TASK_SOURCES[k],
      event: TASK_EVENTS[k],
      message: "任务 " + i,
      originId: "task:" + i,
    })));
  }
  for (let i = 0; i < LOG_TOTAL; i += 1) {
    lines.push(JSON.stringify(makeRec({
      id: "l-" + i,
      ts: new Date(BASE_MS + 5000000 + i * 1000).toISOString(),
      level: i % 5 === 0 ? "WARN" : "INFO",
      event: "SYSTEM_CONSOLE",
      message: "日志 " + i,
      originId: "log:" + i,
    })));
  }
  fs.writeFileSync(path.join(dir, "records.ndjson"), lines.join("\n") + "\n");
  // marker 先落：即使环境里开着 P115_RECORDS_SINK，也不会在首次读取时重迁并截断到 2000 条。
  fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
    ver: recordModel.SCHEMA_VERSION,
    migrated_at: "2026-01-01T00:00:00.000Z",
    from_history: 0,
    from_log: 0,
    total: TASK_TOTAL + LOG_TOTAL,
  }) + "\n");
}

function makeServer(tag) {
  const dir = tempDir(tag);
  seed(dir);
  // M1：开关关闭时读写统一回落旧源，因此新表读取用例必须显式开启 sink。
  const old = process.env.P115_RECORDS_SINK;
  process.env.P115_RECORDS_SINK = "1";
  let server;
  try {
    server = new Server(new Store(dir));
  } finally {
    if (old === undefined) delete process.env.P115_RECORDS_SINK;
    else process.env.P115_RECORDS_SINK = old;
  }
  LIVE.push(server);
  return server;
}

// ── R1：task 只返回任务类，与 log 互补 ──────────────────────────
test("R1 scope=task 只返回任务类记录，task/log 两集互斥", () => {
  const server = makeServer("r1");
  const task = server.records({ scope: "task" });
  assert.equal(task.success, true);
  assert.equal(task.data.total, TASK_TOTAL, "total 为过滤后的任务记录数");
  assert.ok(task.data.items.length > 0);
  for (const item of task.data.items) {
    assert.equal(recordModel.isTaskEvent(item.event), true, item.event + " 必须属于任务事件白名单");
    assert.equal(item.event === "SYSTEM_CONSOLE", false);
    assert.equal(String(item.id).startsWith("t-"), true);
  }

  const log = server.records({ scope: "log", limit: 2000 });
  assert.equal(log.success, true);
  for (const item of log.data.items) {
    assert.equal(recordModel.isTaskEvent(item.event), false, item.event + " 不得落入任务区");
    assert.equal(item.event === "SYSTEM_CONSOLE", true);
    assert.equal(String(item.id).startsWith("l-"), true);
  }
  assert.equal(log.data.total, undefined, "scope=log 不返回 total（设计 §6.2）");
});

// ── R2：log 只返回日志类，并支持 level/event/source 过滤 ─────────
test("R2 scope=log 只返回日志类记录，过滤参数生效", () => {
  const server = makeServer("r2");
  const log = server.records({ scope: "log", limit: 2000 });
  assert.equal(log.data.items.length, LOG_TOTAL);
  assert.equal(log.data.has_more, false);
  for (const item of log.data.items) {
    assert.equal(item.event, "SYSTEM_CONSOLE");
    assert.equal(item.source, "SYSTEM");
  }

  const warn = server.records({ scope: "log", level: "warn", limit: 2000 });
  assert.equal(warn.success, true);
  assert.equal(warn.data.items.length, LOG_TOTAL / 5, "level 应大小写不敏感且精确匹配");
  for (const item of warn.data.items) assert.equal(item.level, "WARN");

  const none = server.records({ scope: "log", event: "SYNC_DONE" });
  assert.equal(none.success, true);
  assert.equal(none.data.items.length, 0, "日志区不得出现任务事件");
});

// ── R3：scope 必填且校验不抛 ────────────────────────────────────
test("R3 scope 缺失按 log 处理，非法值仍报错且不抛异常", () => {
  const server = makeServer("r3");
  // 缺省（undefined / null / 空对象 / 空串）= 老调用，按运行日志处理
  const legacyCases = [undefined, null, {}, { scope: "" }];
  for (const params of legacyCases) {
    let res;
    assert.doesNotThrow(() => { res = server.records(params); });
    assert.equal(res.success, true, "缺省 scope 不应再报错");
    assert.ok(Array.isArray(res.data.items), "缺省时按 log 返回 items");
  }
  // 明确写了非法值仍报错，避免误用被静默吞掉
  const badCases = [{ scope: "all" }, { scope: "TASKS" }, { scope: "both" }];
  for (const params of badCases) {
    let res;
    assert.doesNotThrow(() => { res = server.records(params); });
    assert.equal(res.success, false);
    assert.equal(typeof res.message, "string");
    assert.match(res.message, /记录范围不合法/);
  }
});

// ── R4：limit 默认值 / 自定义 / 上限 2000 ───────────────────────
test("R4 limit 默认与上限生效", () => {
  const server = makeServer("r4");
  const taskDefault = server.records({ scope: "task" });
  assert.equal(taskDefault.data.items.length, 50, "task 默认 50");
  const logDefault = server.records({ scope: "log" });
  assert.equal(logDefault.data.items.length, 300, "log 默认 300");

  const custom = server.records({ scope: "task", limit: "7" });
  assert.equal(custom.data.items.length, 7);
  assert.equal(custom.data.total, TASK_TOTAL);

  const capped = server.records({ scope: "task", limit: 9999 });
  assert.equal(capped.data.items.length, 2000, "超上限必须截断到 2000");
  assert.ok(capped.data.total > 2000, "数据量需大于上限才能证明截断");
});

// ── R5：offset / cursor 分页 ────────────────────────────────────
test("R5 offset/cursor 分页一致，has_more 与 next_cursor 同步", () => {
  const server = makeServer("r5");
  const first = server.records({ scope: "task", limit: 25, offset: 0 });
  assert.equal(first.data.items.length, 25);
  assert.equal(first.data.has_more, true);
  assert.equal(first.data.next_cursor, first.data.items[24].id);

  const viaCursor = server.records({ scope: "task", limit: 25, cursor: first.data.next_cursor });
  const viaOffset = server.records({ scope: "task", limit: 25, offset: 25 });
  assert.deepEqual(viaCursor.data.items.map((x) => x.id), viaOffset.data.items.map((x) => x.id));
  assert.equal(viaCursor.data.next_cursor, viaCursor.data.items[24].id);

  const tail = server.records({ scope: "task", limit: 25, offset: TASK_TOTAL - 10 });
  assert.equal(tail.data.items.length, 10);
  assert.equal(tail.data.has_more, false);
  assert.equal(tail.data.next_cursor, null);

  const bad = server.records({ scope: "task", cursor: "does-not-exist" });
  assert.equal(bad.success, false, "无效 cursor 返回明确错误");
});

// ── R6：新字段 + toLegacy 兼容字段 ──────────────────────────────
test("R6 item 同时含新字段与 toLegacy 兼容字段", () => {
  const server = makeServer("r6");
  const task = server.records({ scope: "task", limit: 2 });
  const log = server.records({ scope: "log", limit: 2 });

  for (const item of [task.data.items[0], log.data.items[0]]) {
    for (const key of ["id", "ver", "ts", "tz", "level", "source", "event", "status", "message"]) {
      assert.equal(key in item, true, "缺少新字段 " + key);
    }
    assert.match(item.ts, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
    assert.equal(item.legacy_ts, Date.parse(item.ts));
    assert.equal(item.legacy.ts, Date.parse(item.ts));
    assert.equal(item.legacy.ok, item.status === "ok");
    assert.equal(item.ok, item.legacy.ok);
    assert.equal(item.legacy.detail, item.message);
    assert.equal(item.legacy.l, item.level);
    assert.equal(item.legacy.x, item.message);
    assert.equal(typeof item.title, "string");
    assert.ok(item.title.length > 0);
    assert.match(item.t, /^\d{2}:\d{2}:\d{2}$/);
  }
});
