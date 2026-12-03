"use strict";

/**
 * 批 2：停用 _inferType / recordLog 增加 event·source 形参 / console hook 补齐 debug·info /
 *       SHADOW 归位，并补掉批 1 审查遗留的三条待办。
 *
 *   B1  21 个无模板 event：不抛异常，回退中性文案并置 renderFallback=true
 *   B2  UPLOAD_SCAN_STARTED 空 paths 不带尾随冒号；durationMs=0 不产生耗时噪声
 *   B3  非法 level 仍被拒写并计数；invalidCount/lastInvalid 可从状态与 logTail 读取
 *   B4  sink 写盘故障注入：业务调用正常返回、失败计数 +1、无未捕获异常
 *   B5  本批接入的真实事件（SHADOW_REPORT / SYSTEM_CONSOLE）产出合法 18 字段记录且 toLegacy 兼容
 *   B6  console hook 补齐 info/debug：内存环记 INFO/DEBUG，DEBUG 不落 run-log
 *   C1  旧面板分类不退化：缺省 source 时 y 仍按旧关键词推断（RISK/STRM/UPLOAD），筛选维度有数据
 *   C2  显式 source 优先：不被文案关键词覆盖；旧 type 别名（STRM→SYNC）显式映射正确
 *   C3  归一而非拒写：非法 source/event 改写 SYSTEM/SYSTEM_CONSOLE 后落盘，原值可检索
 *
 * 运行：node --test tests/records-batch2.test.js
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

// 用例内的 Server 会写运行日志；静默全部 console 通道，避免干扰测试报告。
const quiet = () => {};
console.log = quiet;
console.info = quiet;
console.debug = quiet;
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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-records-b2-" + tag + "-"));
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
    status: "unknown",
    taskId: null,
    mappingId: null,
    counts: zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: "测试记录",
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

function readRecords(dir) {
  const file = path.join(dir, "records.ndjson");
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, "utf8").trimEnd().split("\n").filter(Boolean).map((ln) => JSON.parse(ln));
}

test("B1 无模板 event 回退中性文案且不抛异常", () => {
  const untemplated = model.EVENTS.filter((e) => model.TEMPLATES[e] === undefined);
  assert.equal(untemplated.length, 21, "29 个事件中 8 个有模板，其余 21 个必须回退");
  for (const event of untemplated) {
    let info = null;
    assert.doesNotThrow(() => {
      info = model.renderMessageInfo(baseRecord({ event, message: "" }));
    }, event + " 无模板时必须回退而不是抛异常");
    assert.equal(info.renderFallback, true, event + " 应标记 renderFallback");
    assert.equal(info.text, model.EVENT_TITLES[event], event + " 回退应使用中性标题");
    assert.doesNotMatch(info.text, /[⚠✗]/, event + " 回退文案不得含装饰前缀");
    assert.equal(model.renderMessage(baseRecord({ event, message: "" })), info.text);
  }
  // 连旧标题都没有的未知 event：兜底固定中性文案。
  const unknown = model.renderMessageInfo(baseRecord({ event: "NOT_AN_EVENT", message: "" }));
  assert.equal(unknown.renderFallback, true);
  assert.equal(unknown.text, "未分类事件");
  // 无标题但记录自带 message 时，展示自带内容。
  const custom = model.renderMessageInfo(baseRecord({ event: "NOT_AN_EVENT", message: "自定义内容" }));
  assert.equal(custom.text, "自定义内容");
});

test("B2 空 paths 无尾随冒号；durationMs=0 无耗时噪声", () => {
  const empty = model.renderMessageInfo(baseRecord({ event: "UPLOAD_SCAN_STARTED", paths: [] }));
  assert.equal(empty.text, "开始上传扫描");
  assert.doesNotMatch(empty.text, /：$/, "空 paths 不得留下尾随冒号");
  const named = model.renderMessageInfo(baseRecord({ event: "UPLOAD_SCAN_STARTED", paths: ["映射A"] }));
  assert.equal(named.text, "开始上传扫描：映射A");

  const zeroDuration = baseRecord({ event: "SYNC_DONE", counts: zeroCounts(), durationMs: 0 });
  assert.equal(model.renderMessage(zeroDuration), "STRM 同步完成");
  assert.doesNotMatch(model.renderMessage(zeroDuration), /耗时|新增/, "durationMs=0 且计数全零不得产生后缀噪声");

  const nullDuration = baseRecord({ event: "SYNC_DONE", durationMs: null });
  assert.equal(model.renderMessage(nullDuration), "STRM 同步完成");

  const real = baseRecord({ event: "SYNC_DONE", counts: zeroCounts({ added: 2 }), durationMs: 5 });
  assert.match(model.renderMessage(real), /新增 2/);
  assert.match(model.renderMessage(real), /耗时 5 ms/);
});

test("B3 非法 level 仍被拒写且计数/状态可读", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("invalid-level");
    const server = makeServer(dir);
    assert.ok(server._recordsSink);

    // source/event 走归一（C3 覆盖）；这里验证不可归一的 level 仍按拒写处理、可观测。
    assert.doesNotThrow(() => server.recordLog("非法级别记录", "TRACE", "SYSTEM"));
    assert.equal(server._recordsSinkInvalid, 1);
    assert.equal(server._recordsSinkLastError.code, "INVALID_LEVEL");
    assert.equal(server._recordsSinkLastError.field, "level");
    assert.equal(server._recordsSinkLastError.value, "TRACE");

    // 记录被拒写：新 sink 不落盘；旧内存日志照常保留（可见、不丢），level 归一为 INFO。
    assert.deepEqual(readRecords(dir), []);
    assert.equal(server._logTail.length, 1);
    assert.equal(server._logTail[0].l, "INFO");
    assert.equal(server._logTail[0].y, "SYSTEM");

    assert.deepEqual(server.recordsSinkStatus(), {
      enabled: true,
      invalidCount: 1,
      lastInvalid: { code: "INVALID_LEVEL", field: "level", value: "TRACE" },
      writeErrors: 0,
      persistErr: false,
      error: false,
    });

    // 状态经 logTail 响应对外可读，且旧面板字段不变。
    const resp = server.logTail(0, 10);
    assert.equal(resp.success, true);
    assert.equal(resp.data.records_sink.invalidCount, 1);
    assert.equal(resp.data.records_sink.lastInvalid.code, "INVALID_LEVEL");
    assert.equal(resp.data.lines.length, 1);
    assert.equal(resp.data.lines[0].x, "非法级别记录");
    assert.equal(resp.data.lines[0].l, "INFO");
  });
});

test("B4 sink 写盘故障：业务正常、失败计数、无未捕获异常", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("fault");
    const server = makeServer(dir);

    // 故障一：sink.record 直接抛异常（覆盖 _recordSinkWrite 外层 try/catch）。
    server._recordsSink.record = () => { throw new Error("模拟 sink 记录异常"); };
    assert.doesNotThrow(() => server.recordLog("故障注入：record 抛错", "INFO", "UPLOAD"));
    assert.equal(server._recordsSinkWriteErrors, 1);
    assert.equal(server._recordsSinkErr, true);
    assert.equal(server._logTail.length, 1, "业务日志不受影响");
    assert.equal(server._logTail[0].l, "INFO");

    // 故障二：底层文件系统 append 失败（sink 内部转 io_error）。
    server._recordsSink.record = model.RecordsSink.prototype.record.bind(server._recordsSink);
    server._recordsSink.fs = {
      existsSync() { throw new Error("模拟磁盘异常"); },
      readFileSync() { throw new Error("模拟磁盘异常"); },
      appendFileSync() { throw new Error("模拟磁盘异常"); },
      writeFileSync() { throw new Error("模拟磁盘异常"); },
      renameSync() { throw new Error("模拟磁盘异常"); },
    };
    assert.doesNotThrow(() => server.recordLog("故障注入：写盘抛错", "WARN", "STRM"));
    assert.equal(server._recordsSinkWriteErrors, 2);
    assert.equal(server._recordsSinkErr, true);
    assert.equal(server._recordsSink.persistErr, true);
    assert.equal(server._logTail.length, 2);
    assert.equal(server._logTail[1].l, "WARN");

    const status = server.recordsSinkStatus();
    assert.equal(status.writeErrors, 2);
    assert.equal(status.error, true);
  });
});

test("B5 本批接入事件产出合法记录且 toLegacy 兼容", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("integrated");
    const server = makeServer(dir);

    // 真实接入点一：影子账本报告（server.js 传 event=SHADOW_REPORT）。
    const shadowLine = "影子账本：2 条（SYNCED 1 / CLOUD_ONLY 1 / LOCAL_ONLY 0 / CONFLICT 0），弱锚 0（0%）";
    server.recordLog(shadowLine, "INFO", "SYSTEM", "SHADOW_REPORT");
    // 真实接入点二：console hook（无 event → SYSTEM_CONSOLE + legacy:true）。
    server.recordLog("批量接线校验", "INFO", "SYSTEM");

    const records = readRecords(dir);
    assert.equal(records.length, 2);
    for (const rec of records) {
      assert.equal(Object.keys(rec).length, 18, "每条记录必须是 18 字段");
      assert.equal(model.validateRecord(rec).valid, true);
    }

    const shadow = records[0];
    assert.equal(shadow.event, "SHADOW_REPORT");
    assert.equal(shadow.source, "SYSTEM");
    assert.equal(shadow.legacy, false);
    assert.equal(shadow.message, shadowLine);
    assert.equal(shadow.status, "unknown");
    const old = model.toLegacy(shadow);
    assert.equal(old.detail, shadowLine);
    assert.equal(old.title, "影子账本报告");
    assert.equal(old.type, "other");
    assert.equal(old.y, "SYSTEM");
    assert.equal(old.ok, false, "status=unknown 时旧面板按未成功处理");

    const consoleRec = records[1];
    assert.equal(consoleRec.event, "SYSTEM_CONSOLE");
    assert.equal(consoleRec.legacy, true);
    assert.equal(consoleRec.message, "批量接线校验");
  });
});

test("B6 console hook 补齐 info/debug：DEBUG 进内存不落盘", () => {
  withEnv("P115_RECORDS_SINK", undefined, () => {
    const dir = tempDir("console-hook");
    const server = makeServer(dir);
    const before = server._logTail.length;

    console.info("批 2 console.info");
    console.debug("批 2 console.debug");
    console.warn("批 2 console.warn");
    console.error("批 2 console.error");

    const lines = server._logTail.slice(before);
    assert.deepEqual(lines.map((e) => e.l), ["INFO", "DEBUG", "WARN", "ERROR"]);
    assert.equal(lines[0].x, "批 2 console.info");
    assert.equal(lines[1].x, "批 2 console.debug");
    assert.equal(lines[2].x, "⚠ 批 2 console.warn", "旧面板 x 保留装饰前缀");
    assert.equal(lines[3].x, "✗ 批 2 console.error", "旧面板 x 保留装饰前缀");

    const runLog = fs.readFileSync(path.join(dir, "run-log.ndjson"), "utf8")
      .trimEnd().split("\n").filter(Boolean).map((ln) => JSON.parse(ln));
    const texts = runLog.map((e) => e.x);
    assert.equal(texts.includes("批 2 console.debug"), false, "DEBUG 不落 run-log");
    assert.equal(texts.includes("批 2 console.info"), true);
    assert.equal(texts.includes("⚠ 批 2 console.warn"), true);
  });
});

test("C1 旧面板分类不退化：缺省 source 仍按旧关键词推断", () => {
  withEnv("P115_RECORDS_SINK", undefined, () => {
    const dir = tempDir("legacy-classify");
    const server = makeServer(dir);
    assert.equal(server._recordsSink, null, "C1 走旧路径：sink 关闭");

    server.recordLog("【风控】冷却中，暂停后续任务", "WARN");
    server.recordLog("[STRM] 写入失败：示例.strm", "WARN");
    server.recordLog("[UPLOAD] 上传完成：示例.mkv", "INFO");

    const ys = server._logTail.map((e) => e.y);
    assert.deepEqual(ys, ["RISK", "STRM", "UPLOAD"], "缺省 source 时 y 必须与 HEAD 旧推断一致");

    // 旧日志页 8 个分类筛选按钮仍应有数据可筛（至少 3 个维度非空）。
    const dims = ["UPLOAD", "STRM", "WATCH", "CHECKIN", "RISK", "CONFIG", "LINK", "SYSTEM"];
    const nonEmpty = dims.filter((d) => server._logTail.some((e) => e.y === d));
    assert.ok(nonEmpty.length >= 3, "8 个筛选维度至少有 3 个能筛出数据，实际：" + nonEmpty.join(","));
    for (const d of ["RISK", "STRM", "UPLOAD"]) assert.ok(nonEmpty.includes(d), d + " 维度不能为空");
  });
});

test("C2 显式 source 优先，不被文案关键词覆盖", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("explicit-source");
    const server = makeServer(dir);

    // 文案含 [STRM] 字样，但显式声明是风控：y 与 sink.source 都必须尊重显式值。
    server.recordLog("[STRM] 文案含 STRM，但实际是风控", "WARN", "RISK");
    // 旧 type 别名：STRM 显式传入 → sink 归一为 SYNC，旧面板 y 映射回 STRM。
    server.recordLog("别名映射", "INFO", "STRM");

    assert.equal(server._logTail[0].y, "RISK", "显式 source 不得被 _inferType 的 STRM 关键词覆盖");
    assert.equal(server._logTail[1].y, "STRM", "别名 STRM 在旧面板仍显示 STRM");

    const records = readRecords(dir);
    assert.equal(records.length, 2);
    assert.equal(records[0].source, "RISK");
    assert.equal(records[0].event, "SYSTEM_CONSOLE");
    assert.equal(records[1].source, "SYNC", "旧别名 STRM 应归一为 SYNC");
    assert.equal(records[1].event, "SYSTEM_CONSOLE");
  });
});

test("C3 归一而非拒写：非法 source/event 落盘且原值可检索", () => {
  withEnv("P115_RECORDS_SINK", "1", () => {
    const dir = tempDir("normalize");
    const server = makeServer(dir);

    server.recordLog("归一：非法来源", "INFO", "SHADOW");
    server.recordLog("归一：双重非法", "INFO", "SHADOW", "NOT_AN_EVENT");

    // 不拒写、不计数：两条都落盘。
    assert.equal(server._recordsSinkInvalid, 0);
    const records = readRecords(dir);
    assert.equal(records.length, 2, "非法 source/event 必须归一后写入，不得丢记录");

    const [one, two] = records;
    assert.equal(one.source, "SYSTEM");
    assert.equal(one.event, "SYSTEM_CONSOLE");
    assert.equal(one.legacy, true);
    assert.equal(one.error.name, "NORMALIZED");
    assert.match(one.error.message, /source=SHADOW/, "原始 source 值必须可在记录内检索");
    assert.equal(model.validateRecord(one).valid, true);

    assert.equal(two.source, "SYSTEM");
    assert.equal(two.event, "SYSTEM_CONSOLE");
    assert.equal(two.legacy, true);
    assert.equal(two.error.name, "NORMALIZED");
    assert.match(two.error.message, /source=SHADOW/);
    assert.match(two.error.message, /event=NOT_AN_EVENT/, "原始 event 值必须可在记录内检索");
    assert.equal(model.validateRecord(two).valid, true);

    // 旧面板不受影响：照常可见两条，非法 source 显式传入时 y 落 SYSTEM。
    assert.equal(server._logTail.length, 2);
    assert.equal(server._logTail[0].y, "SYSTEM");
    assert.equal(server._logTail[1].y, "SYSTEM");
  });
});
