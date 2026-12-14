"use strict";

/**
 * 批 1：统一记录模型（schema 校验 / renderMessage / toLegacy / 并行 sink）。
 *
 *   S1  合法记录通过；16 个必填字段逐个缺省都必须被拒
 *   S2  非法 level/source/event 不被静默改写（校验报错、源对象不变、sink 拒写）
 *   S3  8 条文案模板逐条渲染；模板不含数字/路径；数字只来自 counts/durationMs
 *   S4  toLegacy 映射旧字段（ok/detail/title/ts/type、t/l/y/x）
 *   S5  开关关闭：recordLog 不产生 records.ndjson/额外文件
 *   S6  开关开启：recordLog 恰好追加一行，JSON 可解析、18 字段完整；环形上限生效
 *
 * 运行：node --test tests/records-schema.test.js
 * 约束：不联网、不连 NAS；数据只落临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const model = require("../fnos/app/server/record-model");
const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

// 用例内的 Server 会写运行日志；静默输出，避免干扰测试报告。
const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-records-" + tag + "-"));
}

function zeroCounts(overrides = {}) {
  return Object.assign(model.zeroCounts(), overrides);
}

function baseRecord(overrides = {}) {
  const rec = {
    id: "1764812345678-1",
    seq: 1,
    ver: 1,
    ts: "2026-12-04T03:38:20.123Z",
    tz: "+08:00",
    level: "INFO",
    source: "SYNC",
    event: "SYNC_DONE",
    status: "ok",
    taskId: null,
    mappingId: null,
    counts: zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: "STRM 同步完成",
    originId: null,
    legacy: false,
  };
  for (const [k, v] of Object.entries(overrides)) {
    if (k === "counts") rec.counts = zeroCounts(v);
    else rec[k] = v;
  }
  return rec;
}

function makeServer(dir) {
  const store = new Store(dir);
  const server = new Server(store);
  LIVE.push(server);
  return server;
}

function withEnv(name, value, fn) {
  const old = process.env[name];
  if (value === undefined) delete process.env[name];
  else process.env[name] = value;
  try {
    return fn();
  } finally {
    if (old === undefined) delete process.env[name];
    else process.env[name] = old;
  }
}

test("S1 合法记录通过；16 个必填字段逐个缺省都被拒", () => {
  assert.equal(model.FIELDS.length, 18);
  assert.equal(model.REQUIRED_FIELDS.length, 16);
  assert.equal(model.validateRecord(baseRecord()).valid, true);

  for (const field of model.REQUIRED_FIELDS) {
    const bad = baseRecord();
    delete bad[field];
    const res = model.validateRecord(bad);
    assert.equal(res.valid, false, "缺少 " + field + " 必须被拒");
    assert.ok(
      res.errors.some((e) => e.code === "MISSING_FIELD" && e.field === field),
      "缺少 " + field + " 应给出 MISSING_FIELD"
    );
  }
});

test("S2 非法 level/source/event 不被静默改写", () => {
  const cases = [
    ["level", "TRACE", "INVALID_LEVEL"],
    ["source", "SHADOW", "INVALID_SOURCE"],
    ["event", "NOT_AN_EVENT", "INVALID_EVENT"],
  ];
  for (const [field, value, code] of cases) {
    const rec = baseRecord({ [field]: value });
    const snapshot = JSON.parse(JSON.stringify(rec));
    const res = model.validateRecord(rec);
    assert.equal(res.valid, false, field + " 非法必须被拒");
    assert.ok(res.errors.some((e) => e.code === code && e.field === field), code);
    assert.deepEqual(rec, snapshot, field + " 的非法值不得被改写");
  }
});

test("S2b sink 拒写非法记录并留标记（不产生文件）", () => {
  const dir = tempDir("invalid");
  const sink = new model.RecordsSink({ dir, max: 2000 });
  const res = sink.record(baseRecord({ level: "TRACE" }));
  assert.equal(res.written, false);
  assert.equal(res.reason, "invalid");
  assert.ok(res.errors.some((e) => e.code === "INVALID_LEVEL"));
  assert.equal(sink.invalidCount, 1);
  assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), false);
});

test("S3 8 条模板逐条渲染，模板本身不含数字/路径", () => {
  const cases = [
    ["UPLOAD_SCAN_STARTED", { paths: ["演示映射"] }, "开始上传扫描：演示映射"],
    ["UPLOAD_SCAN_DONE", {}, "上传扫描完成"],
    ["UPLOAD_SCAN_ABORTED", {}, "上传扫描中止（本轮未完成）"],
    ["UPLOAD_SCAN_CANCELLED", {}, "上传扫描已按请求停止"],
    ["SYNC_DONE", {}, "STRM 同步完成"],
    ["SYNC_ABORTED", {}, "STRM 同步中止（未完成）"],
    ["SYNC_WRITE_FAILED", {}, "写入失败"],
    ["RISK_TRIGGERED", {}, "上游限流，暂停后续任务"],
  ];
  for (const [event, extra, expected] of cases) {
    const rec = baseRecord(Object.assign({ event }, extra));
    const msg = model.renderMessage(rec);
    assert.equal(msg, expected);
    assert.doesNotMatch(msg, /\d/, event + " 的无计数文案不得含数字");
    assert.doesNotMatch(msg, /\//, event + " 的无计数文案不得含路径分隔符");
  }
  assert.equal(Object.keys(model.TEMPLATES).length, 8);
  for (const event of Object.keys(model.TEMPLATES)) {
    assert.doesNotMatch(model.TEMPLATES[event], /\d/, event + " 模板不得写死数字");
    assert.doesNotMatch(model.TEMPLATES[event], /\//, event + " 模板不得写死路径");
  }
});

test("S3b 计数/耗时后缀只来自字段", () => {
  const rec = baseRecord({
    event: "SYNC_DONE",
    counts: zeroCounts({ added: 3, updated: 2, removed: 1, skipped: 4, errors: 5 }),
    durationMs: 1234,
  });
  assert.equal(
    model.renderMessage(rec),
    "STRM 同步完成（新增 3，更新 2，删除 1，跳过 4，错误 5；耗时 1234 ms）"
  );
  rec.counts.added = 7;
  rec.durationMs = 9;
  assert.match(model.renderMessage(rec), /新增 7/);
  assert.match(model.renderMessage(rec), /耗时 9 ms/);
});

test("S4 toLegacy 产出旧 UI 字段", () => {
  const rec = baseRecord({ level: "WARN", status: "ok" });
  const old = model.toLegacy(rec);
  assert.deepEqual(old, {
    ok: true,
    detail: "STRM 同步完成",
    title: "同步完成",
    ts: Date.parse("2026-12-04T03:38:20.123Z"),
    type: "strm",
    t: "11:38:20",
    l: "WARN",
    y: "STRM",
    x: "STRM 同步完成",
  });
  assert.equal(typeof old.ts, "number");
  assert.equal(model.toLegacy(baseRecord({ status: "failed" })).ok, false);
  assert.equal(model.toLegacy(baseRecord({ tz: "+00:00" })).t, "03:38:20");
});

test("S5 开关关闭：recordLog 不产生 records.ndjson/额外文件", () => {
  withEnv("P115_RECORDS_SINK", undefined, () => {
    const dir = tempDir("off");
    const server = makeServer(dir);
    assert.equal(server._recordsSink, null);
    const before = new Set(fs.readdirSync(dir));
    server.recordLog("关开关写一条", "INFO", "UPLOAD");
    const after = fs.readdirSync(dir).sort();
    assert.equal(after.includes("records.ndjson"), false);
    assert.equal(after.includes("records.ndjson.tmp"), false);
    const added = after.filter((name) => !before.has(name));
    assert.deepEqual(added, [], "顶层不再新增文件；统一日志写在 logs/ 子目录");
    assert.ok(fs.existsSync(path.join(dir, "logs", "app.log")), "logs/app.log 在写");
    assert.equal(server._logTail.length, 1, "旧内存日志仍正常工作");
  });
});

test("S6 开关开启：recordLog 恰好追加一行且 18 字段完整", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("on");
    const server = makeServer(dir);
    assert.ok(server._recordsSink);
    assert.equal(server._recordsSink.max, 2000, "环形上限沿用 _logMax=2000");
    const file = path.join(dir, "records.ndjson");
    assert.equal(fs.existsSync(file), false, "首条写入前不得建文件");

    server.recordLog("开开关第一条", "INFO", "UPLOAD");
    let lines = fs.readFileSync(file, "utf8").trimEnd().split("\n");
    assert.equal(lines.length, 1);
    const rec = JSON.parse(lines[0]);
    assert.equal(Object.keys(rec).length, 18);
    assert.equal(rec.ver, 1);
    assert.equal(rec.event, "SYSTEM_CONSOLE");
    assert.equal(rec.source, "UPLOAD");
    assert.equal(rec.status, "unknown");
    assert.equal(rec.legacy, true);
    assert.equal(rec.message, "开开关第一条");
    assert.deepEqual(Object.keys(rec.counts).sort(), model.COUNT_KEYS.slice().sort());
    assert.equal(model.validateRecord(rec).valid, true);

    server.recordLog("开开关第二条", "WARN", "STRM");
    lines = fs.readFileSync(file, "utf8").trimEnd().split("\n");
    assert.equal(lines.length, 2);
    assert.equal(JSON.parse(lines[1]).source, "SYNC");
    assert.equal(JSON.parse(lines[1]).level, "WARN");
  });
});

test("S6b 环形上限生效（max=3，压实后只留最后 3 条）", () => {
  const dir = tempDir("ring");
  const sink = new model.RecordsSink({ dir, max: 3 });
  for (let i = 1; i <= 6; i += 1) {
    const res = sink.record(baseRecord({ id: "x-" + i, seq: i }));
    assert.equal(res.written, true);
  }
  const lines = fs.readFileSync(path.join(dir, "records.ndjson"), "utf8").trimEnd().split("\n");
  assert.equal(lines.length, 3);
  assert.deepEqual(lines.map((ln) => JSON.parse(ln).seq), [4, 5, 6]);
});
