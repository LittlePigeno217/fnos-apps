"use strict";

/**
 * 批 5 第 1 步：records before/prev_cursor + 日志 ring 读取。
 *
 *   P1 before=第 5 条 id + limit=3 → 第 2–4 条（严格更早）
 *   P2 before + cursor 并存 → cursor 优先（before 忽略）
 *   P3 非法 before → success:false 且不抛
 *   P4 prev_cursor 指向更早页锚点，可继续向前翻
 *   P5 ring 与文件读取逐字段等价；ring 为空时回落文件
 *
 * 运行：node --test tests/p5-records-backend.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

const DIRS = [];
const LIVE = [];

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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p5-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function makeLog(i) {
  return {
    id: "log-" + i,
    ver: recordModel.SCHEMA_VERSION,
    ts: new Date(Date.parse("2026-11-10T00:00:00.000Z") + i * 1000).toISOString(),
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
    message: "line " + i,
    originId: "log:" + i,
    legacy: true,
  };
}

function makeServer(tag, count) {
  const dir = tempDir(tag);
  const recs = Array.from({ length: count }, (_, i) => makeLog(i));
  fs.writeFileSync(path.join(dir, "records.ndjson"), recs.map((r) => JSON.stringify(r)).join("\n") + "\n");
  fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
    ver: recordModel.SCHEMA_VERSION,
    migrated_at: new Date().toISOString(),
    from_history: 0,
    from_log: count,
    total: count,
  }) + "\n");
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
  return { server, dir, recs };
}

function ids(res) {
  return res.data.items.map((x) => x.id);
}

test("P1 before=第 5 条 id + limit=3 返回第 2–4 条", () => {
  const { server } = makeServer("p1", 10);
  const res = server.records({ scope: "log", before: "log-4", limit: 3 });
  assert.equal(res.success, true);
  assert.deepEqual(ids(res), ["log-1", "log-2", "log-3"]);
  assert.equal(res.data.has_more, true);
});

test("P2 before 与 cursor 并存时 cursor 优先", () => {
  const { server } = makeServer("p2", 10);
  // cursor=log-6 → 从 log-7 开始；before=log-4 应被忽略。
  const res = server.records({ scope: "log", cursor: "log-6", before: "log-4", limit: 2 });
  assert.equal(res.success, true);
  assert.deepEqual(ids(res), ["log-7", "log-8"]);
});

test("P3 非法 before 返回 success:false 且不抛", () => {
  const { server } = makeServer("p3", 10);
  for (const before of ["missing-id", {}, 123.45]) {
    let res;
    assert.doesNotThrow(() => { res = server.records({ scope: "log", before }); });
    assert.equal(res.success, false, "before=" + String(before));
    assert.match(res.message, /这条记录已过期/);
  }
  // task scope 不支持 before
  const task = server.records({ scope: "task", before: "log-4" });
  assert.equal(task.success, false);
});

test("P4 prev_cursor 指向更早页锚点，可继续向前翻", () => {
  const { server } = makeServer("p4", 10);
  const first = server.records({ scope: "log", before: "log-5", limit: 2 });
  assert.deepEqual(ids(first), ["log-3", "log-4"]);
  assert.equal(first.data.prev_cursor, "log-3");

  const second = server.records({ scope: "log", before: first.data.prev_cursor, limit: 2 });
  assert.equal(second.success, true);
  assert.deepEqual(ids(second), ["log-1", "log-2"]);
});

test("P5 ring 与文件读取逐字段等价，ring 为空回落文件", () => {
  const { server, dir } = makeServer("p5", 10);
  const ring = server._logRecords();
  const file = recordModel
    .readRecords({ dir })
    .filter((rec) => !recordModel.isTaskEvent(rec && rec.event))
    .sort((a, b) => (Date.parse(a && a.ts) || 0) - (Date.parse(b && b.ts) || 0));
  assert.deepEqual(ring, file, "ring 与文件结果必须逐字段一致");

  const res = server.records({ scope: "log", limit: 2000 });
  assert.deepEqual(res.data.items.map((x) => x.id), file.map((x) => x.id));
  assert.deepEqual(res.data.items.map((x) => x.legacy), file.map((x) => recordModel.toLegacy(x)));

  // 强制空环：必须回落文件，而不是返回空。
  server._recordsSink.ring = [];
  server._recordsSink.loaded = true;
  assert.deepEqual(server._logRecords(), file);
});

test("P6 before=最早一条：空页且 has_more=false、prev_cursor=null", () => {
  const { server } = makeServer("p6", 10);
  const res = server.records({ scope: "log", before: "log-0", limit: 3 });
  assert.equal(res.success, true);
  assert.equal(res.data.items.length, 0);
  assert.equal(res.data.has_more, false);
  assert.equal(res.data.prev_cursor, null);

  // task 不支持 before，也不返回不可用的 prev_cursor。
  const task = server.records({ scope: "task", limit: 5 });
  assert.equal(task.success, true);
  assert.equal("prev_cursor" in task.data, false);
});
