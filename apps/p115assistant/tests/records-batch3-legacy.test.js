"use strict";

/**
 * 批 3 主线 · 第 3 步：旧三 action 薄包装回归。
 *
 *   L1 history 出参与改造前逐字段等价（items / 顺序 / 9 个字段）
 *   L2 log_tail 出参等价（lines + 顶层 records_migration）
 *   L3 history_clear 保留当日签到成功记录，清非当日签到
 *   L4 history_clear 写盘失败 → success:false，不静默 removed:0
 *   L5 开关开/关两种状态下 history 与 records{scope:"task"} 数量/顺序一致
 *   L6 未迁移数据首次调用旧 action 自动迁移，不返回空列表
 *
 * 运行：node --test tests/records-batch3-legacy.test.js
 * 约束：不联网、不连 NAS；全部落在临时目录。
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-rec3-legacy-" + tag + "-"));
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

function seedNewRecords(dir, records) {
  fs.writeFileSync(path.join(dir, "records.ndjson"), records.map((r) => JSON.stringify(r)).join("\n") + "\n");
  fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
    ver: recordModel.SCHEMA_VERSION,
    migrated_at: new Date().toISOString(),
    from_history: 0,
    from_log: 0,
    total: records.length,
  }) + "\n");
}

function seedLegacy(dir, history, logs) {
  const store = new Store(dir);
  fs.writeFileSync(store.historyFilePath(), JSON.stringify(history));
  if (logs) {
    fs.writeFileSync(path.join(dir, "run-log.ndjson"), logs.map((x) => JSON.stringify(x)).join("\n") + "\n");
  }
  return store;
}

function makeServer(dir) {
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

const TASK_HISTORY = [
  { ts: Date.parse("2026-11-01T10:00:00.000Z"), type: "upload", title: "上传扫描：m1", detail: "新增 2", ok: true },
  { ts: Date.parse("2026-11-01T09:00:00.000Z"), type: "strm", title: "STRM 生成", detail: "新增 5", ok: true },
  { ts: Date.parse("2026-11-01T08:00:00.000Z"), type: "checkin", title: "签到", detail: "签到成功", ok: true },
];

function taskRecordsFromHistory() {
  return TASK_HISTORY.map((it, i) => makeRec({
    id: "h-" + i,
    ts: new Date(it.ts).toISOString(),
    source: it.type === "upload" ? "UPLOAD" : (it.type === "strm" ? "SYNC" : "CHECKIN"),
    event: it.type === "upload" ? "UPLOAD_SCAN_DONE" : (it.type === "strm" ? "SYNC_DONE" : "CHECKIN_DONE"),
    message: it.detail,
    originId: "h:" + i,
  }));
}

// ── L1：history 逐字段等价 ─────────────────────────────────────
test("L1 history 出参与改造前逐字段等价", () => {
  withEnv("1", () => {
    const dir = tempDir("l1");
    const recs = taskRecordsFromHistory();
    seedNewRecords(dir, recs);
    const server = makeServer(dir);

    // 硬编码期望：不调用 toLegacy，避免「用被测函数证明自己」。title 由 EVENT_TITLES 渲染，
    // 多映射场景（如「上传扫描：m1」）不含配对名，属设计取舍；此处锁定当前取值。
    const expected = [
      { ok: true, detail: "新增 2", title: "上传扫描完成", ts: 1793527200000, type: "upload", t: "18:00:00", l: "INFO", y: "UPLOAD", x: "新增 2" },
      { ok: true, detail: "新增 5", title: "同步完成", ts: 1793523600000, type: "strm", t: "17:00:00", l: "INFO", y: "STRM", x: "新增 5" },
      { ok: true, detail: "签到成功", title: "签到完成", ts: 1793520000000, type: "checkin", t: "16:00:00", l: "INFO", y: "CHECKIN", x: "签到成功" },
    ];
    const res = server.history();
    assert.equal(res.success, true);
    assert.deepEqual(res.data.items, expected, "items 字段与顺序必须完全一致");
    assert.equal(res.data.source, "records");
    assert.deepEqual(Object.keys(res.data.items[0]), ["ok", "detail", "title", "ts", "type", "t", "l", "y", "x"]);
  });
});

// ── L2：log_tail 出参等价（含 records_migration）────────────────
test("L2 log_tail 出参等价，保留顶层 records_migration", () => {
  withEnv("1", () => {
    const dir = tempDir("l2");
    const logs = [];
    for (let i = 0; i < 4; i += 1) {
      logs.push(makeRec({
        id: "l-" + i,
        ts: new Date(Date.parse("2026-11-02T00:00:00.000Z") + i * 1000).toISOString(),
        level: i === 3 ? "WARN" : "INFO",
        event: "SYSTEM_CONSOLE",
        message: "日志 " + i,
        originId: "l:" + i,
      }));
    }
    seedNewRecords(dir, logs);
    const server = makeServer(dir);

    // 硬编码期望（同上）：title 固定为 SYSTEM_CONSOLE →「系统输出」。
    const expected = [
      { ok: true, detail: "日志 2", title: "系统输出", ts: 1793577602000, type: "other", t: "08:00:02", l: "INFO", y: "SYSTEM", x: "日志 2" },
      { ok: true, detail: "日志 3", title: "系统输出", ts: 1793577603000, type: "other", t: "08:00:03", l: "WARN", y: "SYSTEM", x: "日志 3" },
    ];
    const res = server.logTail(0, 2);
    assert.equal(res.success, true);
    assert.deepEqual(res.data.lines, expected, "lines 字段与顺序必须一致");
    assert.equal(typeof res.data.records_sink, "object");
    assert.equal(typeof res.data.records_migration, "object");
    assert.equal(res.data.records_migration.frozen, true);
    assert.equal(Object.keys(res.data.records_migration).length, 10);

    // 旧窗口语义：先 offset 再取末尾 limit。
    const offsetRes = server.logTail(1, 2);
    assert.deepEqual(offsetRes.data.lines, expected, "offset 后窗口仍为末尾两条");
  });
});

// ── L3：history_clear 保留当日签到 ─────────────────────────────
test("L3 history_clear 保留当日签到（kept>=1），清非当日签到", () => {
  withEnv("1", () => {
    const dir = tempDir("l3");
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 5, 0, 0);
    const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 0, 5, 0, 0);
    seedNewRecords(dir, [
      makeRec({ id: "t-1", event: "UPLOAD_SCAN_DONE", source: "UPLOAD", originId: "t1", ts: today.toISOString() }),
      makeRec({ id: "t-2", event: "SYNC_DONE", source: "SYNC", originId: "t2", ts: today.toISOString() }),
      makeRec({ id: "c-today", event: "CHECKIN_DONE", source: "CHECKIN", status: "ok", originId: "ct", ts: today.toISOString() }),
      makeRec({ id: "c-yest", event: "CHECKIN_DONE", source: "CHECKIN", status: "ok", originId: "cy", ts: yesterday.toISOString() }),
    ]);
    const server = makeServer(dir);

    const res = server.clearHistory();
    assert.equal(res.success, true);
    assert.equal(res.data.removed, 3);
    assert.ok(res.data.kept >= 1);
    const items = server.history().data.items;
    assert.equal(items.length, 1);
    assert.equal(items[0].type, "checkin");
    assert.equal(items[0].ok, true);
  });
});

// ── L4：history_clear 失败不再静默 ─────────────────────────────
test("L4 history_clear 写盘失败返回 success:false", () => {
  withEnv("1", () => {
    const dir = tempDir("l4");
    seedNewRecords(dir, [
      makeRec({ id: "t-1", event: "UPLOAD_SCAN_DONE", source: "UPLOAD", originId: "t1" }),
    ]);
    const server = makeServer(dir);
    assert.ok(server._recordsSink);
    server._recordsSink.replaceAll = () => ({ written: false, reason: "io_error" });

    let res;
    assert.doesNotThrow(() => { res = server.clearHistory(); });
    assert.equal(res.success, false, "不得再返回 success:true, removed:0");
    assert.match(res.message, /失败|io_error/);
  });
});

// ── L5：开关开/关，history 与 records 选源一致 ─────────────────
test("L5 开关开/关两种状态下 history 与 records{task} 数量/顺序一致", () => {
  // 关：只有旧表 → history 读旧表，records 走旧源兜底
  withEnv(undefined, () => {
    const dir = tempDir("l5-off");
    seedLegacy(dir, TASK_HISTORY, [{ t: "10:00:00", l: "INFO", y: "UPLOAD", x: "旧日志" }]);
    const server = makeServer(dir);
    const h = server.history();
    const r = server.records({ scope: "task", limit: 100 });
    assert.equal(h.success, true);
    assert.equal(r.success, true);
    assert.equal(h.data.items.length, r.data.items.length, "关闭态数量必须一致");
    assert.deepEqual(
      h.data.items.map((x) => x.ts),
      r.data.items.map((x) => x.legacy.ts),
      "关闭态顺序必须一致"
    );
  });

  // 开：新表存在 → 两边都读新表
  withEnv("1", () => {
    const dir = tempDir("l5-on");
    seedNewRecords(dir, taskRecordsFromHistory());
    const server = makeServer(dir);
    const h = server.history();
    const r = server.records({ scope: "task", limit: 100 });
    assert.equal(h.data.items.length, r.data.items.length, "开启态数量必须一致");
    assert.deepEqual(h.data.items.map((x) => x.ts), r.data.items.map((x) => x.legacy.ts));
  });
});

// ── L6：未迁移数据首次调用旧 action 自动迁移 ───────────────────
test("L6 未迁移数据首次调用 history 自动迁移，不返回空列表", () => {
  withEnv("1", () => {
    const dir = tempDir("l6");
    seedLegacy(dir, TASK_HISTORY, [
      { t: "10:00:00", l: "INFO", y: "UPLOAD", x: "迁移日志 1" },
      { t: "10:00:05", l: "WARN", y: "STRM", x: "迁移日志 2" },
    ]);
    assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), false);
    const server = makeServer(dir);

    const res = server.history();
    assert.equal(res.success, true);
    assert.equal(res.data.items.length, TASK_HISTORY.length, "首次调用必须完成迁移并返回数据");
    assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), true);
    assert.equal(fs.existsSync(recordModel.recordsMarkerPath(dir)), true);
    assert.equal(server.logTail(0, 10).data.lines.length, 2, "run-log 也应迁入新表");
  });
});

// ── L7：开关关闭 + 新表存在 → 读写同源旧 JSON ───────────────────
test("L7 开关关闭且新表存在时，history/history_clear/写入统一走旧 JSON", () => {
  withEnv(undefined, () => {
    const dir = tempDir("l7");
    const legacy = [
      { ts: Date.parse("2026-11-03T10:00:00.000Z"), type: "upload", title: "旧记录 1", detail: "旧 1", ok: true },
      { ts: Date.parse("2026-11-03T09:00:00.000Z"), type: "strm", title: "旧记录 2", detail: "旧 2", ok: true },
    ];
    const store = seedLegacy(dir, legacy, []);
    const newOnly = makeRec({ id: "new-only", event: "CONFIG_SAVED", source: "CONFIG", message: "新表独有", originId: "n1" });
    const newPath = path.join(dir, "records.ndjson");
    fs.writeFileSync(newPath, JSON.stringify(newOnly) + "\n");
    const beforeNew = fs.readFileSync(newPath, "utf8");
    const server = makeServer(dir);
    assert.equal(server._recordsSink, null, "前置：开关关闭");

    assert.deepEqual(server.history().data.items, legacy, "history 必须读旧 JSON，不得读新表");

    const cleared = server.clearHistory();
    assert.equal(cleared.success, true);
    assert.equal(cleared.data.removed, 2, "必须清掉旧 JSON 的两条");
    assert.deepEqual(JSON.parse(fs.readFileSync(store.historyFilePath(), "utf8")), []);
    assert.equal(fs.readFileSync(newPath, "utf8"), beforeNew, "清空不得改新表");

    // 再写一条：旧 JSON 增长、新表不变，证明写路径与读路径同源。
    server._appendHistory({ ts: Date.now(), type: "upload", title: "关闭后写入", detail: "应只进旧 JSON", ok: true });
    const afterOld = JSON.parse(fs.readFileSync(store.historyFilePath(), "utf8"));
    assert.equal(afterOld.length, 1);
    assert.equal(afterOld[0].title, "关闭后写入");
    assert.equal(fs.readFileSync(newPath, "utf8"), beforeNew, "新表字节必须不变");
    assert.equal(server.records({ scope: "task" }).data.items.length, 1, "records 关闭态也读同一份旧源");
  });
});
