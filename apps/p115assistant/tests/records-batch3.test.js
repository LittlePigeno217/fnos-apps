"use strict";

/**
 * 批 3 · S1 修复回归（迁移守卫 / 冻结写新表与回退 / 清空保签到）。
 *
 *   T0 旧历史文件非空但迁出 0 条 → 不切读路径（不白屏），且不留中毒 marker
 *   T1 迁移幂等：同一批旧数据迁移两次，新表条数不变、不重复
 *   T2 冻结写新表：迁移后写一条 → 新表 +1、旧历史文件不增长
 *   T2b 新表写入失败（written:false）→ 回退旧表 + recordsWriteFallback +1，记录不丢
 *   T3 清空保签到：清空任务记录后，当日签到成功记录仍在（对齐 store.js:437-453 语义）
 *
 * 运行：node --test tests/records-batch3.test.js
 * 约束：不联网、不连 NAS；开关走 P115_RECORDS_SINK，全部落在临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-rec3-" + tag + "-"));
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

function makeServer(dir) {
  const store = new Store(dir);
  const server = new Server(store);
  LIVE.push(server);
  return { store, server };
}

const LEGACY_HISTORY = [
  { ts: Date.now() - 60000, type: "strm", title: "STRM 生成", detail: "新增 2，更新 0，删除 0，跳过 0，错误 0", ok: true },
  { ts: Date.now() - 120000, type: "upload", title: "上传扫描：m1", detail: "新增 1，秒传 0，失败 0，冲突 0，未变更 3", ok: true },
];
const LEGACY_RUNLOG = [
  { t: "10:00:00", l: "INFO", y: "UPLOAD", x: "开始上传扫描：m1" },
  { t: "10:00:05", l: "WARN", y: "STRM", x: "写入失败 a.strm" },
];

// 写入旧表：用 store 的真实文件名（HISTORY_KEY），顺便验证 ① 的路径来源。
function seedLegacy(dir) {
  const store = new Store(dir);
  fs.writeFileSync(store.historyFilePath(), JSON.stringify(LEGACY_HISTORY));
  fs.writeFileSync(path.join(dir, "run-log.ndjson"), LEGACY_RUNLOG.map((x) => JSON.stringify(x)).join("\n") + "\n");
  return store.historyFilePath();
}

function readAll(dir) {
  return recordModel.readRecords({ dir });
}

// ── T0：`[ ]` 字节非空但数组为空 → 冻结必须生效（M1） ──────────
test("T0 空数组历史 [ ]：冻结生效且不反复重迁", () => {
  withEnv("1", () => {
    const dir = tempDir("empty-array");
    const { store } = makeServer(dir);
    // 字节数 > 2，但解析后是空数组：M1 的判据必须据此判空、不得拦住冻结
    fs.writeFileSync(store.historyFilePath(), "[ ]\n");

    const first = new Server(store);
    LIVE.push(first);
    assert.equal(first._ensureRecordsMigrated(), true, "空数组不应拦住冻结");
    assert.equal(fs.existsSync(recordModel.recordsMarkerPath(dir)), true, "marker 必须保留，避免每次启动重迁");

    const status = first.recordsMigrationStatus();
    assert.equal(status.frozen, true);
    assert.equal(status.migratedCount, 0);

    // 第二次启动：marker 在 → skipped，仍冻结、且不新增记录
    const countAfterFirst = readAll(dir).length;
    const second = new Server(store);
    LIVE.push(second);
    assert.equal(second._ensureRecordsMigrated(), true);
    assert.equal(second.recordsMigrationStatus().skipped, true, "第二次应 skipped 而非重迁");
    assert.equal(readAll(dir).length, countAfterFirst, "skipped 时不得新增记录（含不得重复写迁移日志）");
  });
});

// ── T0b：坏 JSON（解析失败）→ 保守不冻结、删中毒 marker ─────────
test("T0b 坏 JSON 历史：不切读路径，且不留中毒 marker", () => {
  withEnv("1", () => {
    const dir = tempDir("guard");
    const { store } = makeServer(dir);
    fs.writeFileSync(store.historyFilePath(), "{ not-json-at-all");

    const server = new Server(store);
    LIVE.push(server);
    const frozen = server._ensureRecordsMigrated();

    assert.equal(frozen, false, "解析失败时不得切读路径");
    assert.equal(server.recordsMigrationStatus().migration.reason, "history_not_found");
    assert.equal(fs.existsSync(recordModel.recordsMarkerPath(dir)), false, "必须删掉中毒 marker 以便下次重试");
    const res = server.history();
    assert.equal(res.success, true);
    assert.equal(Array.isArray(res.data.items), true);
  });
});

// ── T1：迁移幂等 ───────────────────────────────────────────────
test("T1 迁移幂等：迁移两次新表条数不变、不重复", () => {
  withEnv("1", () => {
    const dir = tempDir("idem");
    seedLegacy(dir);
    const first = makeServer(dir).server;
    const frozen1 = first._ensureRecordsMigrated();
    assert.equal(frozen1, true, "正常迁移应切读路径");
    const after1 = readAll(dir);
    const migrated1 = after1.filter((r) => r.originId).length;
    // 迁移记录 4 条；另允许首迁的「耗时日志」1 条（无 originId）
    assert.equal(migrated1, LEGACY_HISTORY.length + LEGACY_RUNLOG.length);

    // 模拟重启：全新实例，marker 已存在 → skipped，条数不变
    const second = makeServer(dir).server;
    second._ensureRecordsMigrated();
    const after2 = readAll(dir);
    assert.equal(after2.length, after1.length, "第二次迁移不得新增记录");
    const ids = after2.filter((r) => r.originId).map((r) => r.originId);
    assert.equal(new Set(ids).size, ids.length, "originId 不得重复");
  });
});

// ── T2：冻结写新表 ─────────────────────────────────────────────
test("T2 冻结写新表：新表 +1、旧历史文件不增长", () => {
  withEnv("1", () => {
    const dir = tempDir("frozen");
    const historyPath = seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    const before = readAll(dir).length;
    const oldSize = fs.statSync(historyPath).size;
    // 迁移痕迹只走 stdout + recordsMigrationStatus()，绝不写入新表：
    // 否则 log_tail 会比旧版多一行，违反「出参与旧版逐字段一致」。
    const mig = server.recordsMigrationStatus();
    assert.equal(mig.migratedCount, LEGACY_HISTORY.length + LEGACY_RUNLOG.length);
    assert.equal(mig.frozen, true);
    assert.ok(mig.ms >= 0);
    assert.equal(
      readAll(dir).some((r) => /记录迁移完成/.test(String(r.message || ""))),
      false,
      "迁移诊断不得落新表"
    );
    server._appendHistory({ ts: Date.now(), type: "strm", title: "STRM 生成", detail: "新增 9", ok: true });

    assert.equal(readAll(dir).length, before + 1, "冻结后应写入新表");
    assert.equal(fs.statSync(historyPath).size, oldSize, "旧历史文件不得增长");
    assert.equal(server.recordsMigrationStatus().writeFallback, 0);
  });
});

// ── T2b：新表写入失败 → 回退旧表 ───────────────────────────────
test("T2b 新表写入失败时回退旧表，记录不丢", () => {
  withEnv("1", () => {
    const dir = tempDir("fallback");
    const historyPath = seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    server._recordsSink.record = () => ({ written: false, reason: "io_error" });
    const oldSize = fs.statSync(historyPath).size;
    server._appendHistory({ ts: Date.now(), type: "strm", title: "回退用例", detail: "d", ok: true });

    assert.equal(server.recordsMigrationStatus().writeFallback, 1, "必须累计回退计数");
    assert.ok(fs.statSync(historyPath).size > oldSize, "旧表必须收到这条记录");
  });
});

// ── T3：清空保签到 ─────────────────────────────────────────────
test("T3 清空任务记录后，当日签到成功记录仍在", () => {
  withEnv("1", () => {
    const dir = tempDir("clear");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    server._appendHistory({ ts: Date.now(), type: "checkin", title: "签到", detail: "签到成功", ok: true });
    server._appendHistory({ ts: Date.now(), type: "strm", title: "STRM 生成", detail: "新增 1", ok: true });

    const before = readAll(dir);
    const checkinBefore = before.filter((r) => r.event === "CHECKIN_DONE").length;
    assert.ok(checkinBefore >= 1, "应有签到记录");

    const res = server.clearHistory();
    assert.equal(res.success, true);
    const after = readAll(dir);
    assert.ok(res.data.removed > 0, "应清掉任务记录");
    const keptCheckin = after.filter((r) => r.source === "CHECKIN" && r.status === "ok");
    assert.equal(keptCheckin.length, checkinBefore, "当日签到成功记录必须全部保留");
    assert.equal(after.filter((r) => r.event === "SYNC_DONE").length, 0, "STRM 任务记录应被清掉");
    assert.equal(after.filter((r) => r.event === "UPLOAD_SCAN_DONE").length, 0, "上传任务记录应被清掉");
  });
});

// ── T3 负例 A：非当日签到应被清 ────────────────────────────────
test("T3a 非当日签到记录应被清掉（只保当日）", () => {
  withEnv("1", () => {
    const dir = tempDir("clear-old-checkin");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    const threeDaysAgo = Date.now() - 3 * 24 * 3600 * 1000;
    server._appendHistory({ ts: threeDaysAgo, type: "checkin", title: "签到", detail: "签到成功", ok: true });
    assert.equal(readAll(dir).filter((r) => r.event === "CHECKIN_DONE").length, 1, "应有一条非当日签到");

    server.clearHistory();
    const after = readAll(dir);
    assert.equal(after.filter((r) => r.event === "CHECKIN_DONE").length, 0, "非当日签到必须被清掉");
  });
});

// ── T3 负例 B：日志型记录不应被清 ──────────────────────────────
test("T3b 清空任务记录不得删掉日志型记录", () => {
  withEnv("1", () => {
    const dir = tempDir("clear-keep-log");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    // seedLegacy 的 run-log 两条迁入后即日志型（SYSTEM_CONSOLE，非 TASK_EVENTS）
    const before = readAll(dir);
    const logBefore = before.filter((r) => !recordModel.isTaskEvent(r.event)).length;
    assert.ok(logBefore >= 2, "应至少有两条日志型记录，实际：" + logBefore);

    server.clearHistory();
    const logAfter = readAll(dir).filter((r) => !recordModel.isTaskEvent(r.event)).length;
    assert.equal(logAfter, logBefore, "日志型记录一条都不能少");
  });
});

// ── T4：history 出参对齐旧面板 ──────────────────────────────────
test("T4 history 走新表后出参与旧版字段一致", () => {
  withEnv("1", () => {
    const dir = tempDir("history-parity");
    seedLegacy(dir);
    const { store, server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    const res = server.history();
    assert.equal(res.success, true);
    assert.equal(res.data.source, "records");
    const items = res.data.items;
    assert.equal(items.length, LEGACY_HISTORY.length);
    for (const it of items) {
      for (const key of ["ok", "detail", "title", "ts", "type", "t", "l", "y", "x"]) {
        assert.ok(key in it, "旧面板字段缺失：" + key);
      }
      assert.equal(typeof it.ts, "number");
      assert.match(it.t, /^\d{2}:\d{2}:\d{2}$/);
    }
    // 降序：更新的一条在前（对齐 TaskHistory.unshift）
    assert.equal(items[0].type, "strm");
    assert.equal(items[0].title, recordModel.EVENT_TITLES.SYNC_DONE);
    assert.equal(items[0].detail, LEGACY_HISTORY[0].detail);
    assert.equal(items[0].ts, LEGACY_HISTORY[0].ts);
    assert.equal(items[0].ok, true);
    assert.equal(items[0].y, "STRM");
    assert.equal(items[1].type, "upload");
    assert.equal(items[1].title, recordModel.EVENT_TITLES.UPLOAD_SCAN_DONE);
    assert.equal(items[1].detail, LEGACY_HISTORY[1].detail);
    assert.equal(items[1].ts, LEGACY_HISTORY[1].ts);
    assert.equal(items[1].y, "UPLOAD");
    // 旧表仍原样保留（冻结）
    assert.deepEqual(store.getHistory(), LEGACY_HISTORY);
  });
});

// ── T5：log_tail 出参与 offset/limit ───────────────────────────
test("T5 log_tail 出参与旧版一致，offset/limit 语义不变", () => {
  withEnv("1", () => {
    const dir = tempDir("log-parity");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);

    const res = server.logTail(0, 10);
    assert.equal(res.success, true);
    const lines = res.data.lines;
    assert.equal(lines.length, LEGACY_RUNLOG.length, "迁移诊断不得出现在日志区");
    assert.deepEqual(
      lines.map((x) => [x.x, x.l, x.y, x.t]),
      LEGACY_RUNLOG.map((x) => [x.x, x.l, x.y, x.t])
    );
    for (const line of lines) {
      for (const key of ["ok", "detail", "title", "ts", "type", "t", "l", "y", "x"]) {
        assert.ok(key in line, "旧日志面板字段缺失：" + key);
      }
    }
    assert.deepEqual(server.logTail(1, 10).data.lines, [lines[1]], "offset 语义不变");
    assert.deepEqual(server.logTail(0, 1).data.lines, [lines[1]], "limit 取末尾不变");
    const mig = res.data.records_migration;
    assert.equal(mig.frozen, true);
    assert.equal(mig.fromHistory, LEGACY_HISTORY.length);
    assert.equal(mig.fromLog, LEGACY_RUNLOG.length);
  });
});

// ── T6：回滚演练（旧表字节不变 / 关闭开关自动回落）─────────────
test("T6 迁移后旧表字节不变；开关关闭时读路径回落且零新增文件", () => {
  withEnv("1", () => {
    const dir = tempDir("rollback");
    const historyPath = seedLegacy(dir);
    const runLogPath = path.join(dir, "run-log.ndjson");
    const historyBytes = fs.readFileSync(historyPath);
    const runLogBytes = fs.readFileSync(runLogPath);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);
    assert.deepEqual(fs.readFileSync(historyPath), historyBytes, "旧历史文件必须字节不变");
    assert.deepEqual(fs.readFileSync(runLogPath), runLogBytes, "旧运行日志必须字节不变");
  });

  // 回滚演练：关闭开关 = 完全旧行为，不建新表/marker，读旧表
  withEnv(undefined, () => {
    const dir = tempDir("rollback-off");
    const historyPath = seedLegacy(dir);
    const historyBytes = fs.readFileSync(historyPath);
    const { server } = makeServer(dir);
    assert.equal(server._recordsSink, null);
    assert.equal(server._ensureRecordsMigrated(), false);
    assert.equal(fs.existsSync(recordModel.recordsMarkerPath(dir)), false, "关闭态不得写 marker");
    assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), false, "关闭态不得建新表");
    const res = server.history();
    assert.equal(res.success, true);
    assert.deepEqual(res.data.items, LEGACY_HISTORY, "读路径必须回落旧表");
    assert.deepEqual(fs.readFileSync(historyPath), historyBytes);
    assert.equal(server.recordsMigrationStatus().frozen, false);
  });
});

// ── T7：迁移后签到判据读新表（重启不重复签到）─────────────────
test("T7 迁移后签到判据读新表：重启不重复签到", () => {
  withEnv("1", () => {
    const dir = tempDir("checkin");
    seedLegacy(dir);
    const { store, server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);
    assert.equal(server._checkinDoneToday(), false, "迁移数据无签到 → false");

    server._appendHistory({ ts: Date.now(), type: "checkin", title: "签到", detail: "签到成功", ok: true });
    assert.equal(server._checkinDoneToday(), true, "写入新表后当日签到应可见");

    // 模拟重启：新实例（同目录、同开关）仍应看到当日签到
    const restarted = new Server(store);
    LIVE.push(restarted);
    assert.equal(restarted._ensureRecordsMigrated(), true);
    assert.equal(restarted._checkinDoneToday(), true, "重启后不得重复签到");
  });

  // 非当日签到不算
  withEnv("1", () => {
    const dir = tempDir("checkin-old");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);
    server._appendHistory({
      ts: Date.now() - 3 * 24 * 3600 * 1000,
      type: "checkin", title: "签到", detail: "签到成功", ok: true,
    });
    assert.equal(server._checkinDoneToday(), false, "非当日签到不得阻止今日签到");
  });
});

// ── T8：非法/缺参输入不抛异常 ──────────────────────────────────
test("T8 非法/缺参输入不抛异常，坏行跳过", () => {
  assert.doesNotThrow(() => recordModel.fromLegacyHistory(null));
  assert.doesNotThrow(() => recordModel.fromLegacyLog(""));
  assert.doesNotThrow(() => recordModel.fromLegacyLog(null));
  assert.deepEqual(recordModel.readRecords({}), []);
  assert.deepEqual(recordModel.readRecords({ dir: "/no/such/dir-for-p115" }), []);

  const dir = tempDir("bad-input");
  fs.writeFileSync(
    path.join(dir, "records.ndjson"),
    JSON.stringify({ event: "SYNC_DONE", ts: new Date().toISOString() }) + "\n" +
      "{bad json\n\n" +
      JSON.stringify({ event: "SYSTEM_CONSOLE", ts: new Date().toISOString() }) + "\n"
  );
  assert.equal(recordModel.readRecords({ dir }).length, 2, "坏行必须跳过");

  withEnv("1", () => {
    const bad = tempDir("bad-server");
    const { server } = makeServer(bad);
    assert.doesNotThrow(() => server.logTail(NaN, NaN));
    assert.doesNotThrow(() => server.logTail("abc", "xyz"));
    assert.doesNotThrow(() => server._appendHistory(null));
    assert.doesNotThrow(() => server.history());
    assert.doesNotThrow(() => server.clearHistory());
  });
});

// ── T9：清空后 sink 内存环与文件同步（已删记录不复活）─────────
test("T9 清空后新表文件与 sink 内存环一致，不复活已删记录", () => {
  withEnv("1", () => {
    const dir = tempDir("ring-sync");
    seedLegacy(dir);
    const { server } = makeServer(dir);
    assert.equal(server._ensureRecordsMigrated(), true);
    server._appendHistory({ ts: Date.now(), type: "strm", title: "STRM 生成", detail: "新增 3", ok: true });
    server._appendHistory({ ts: Date.now(), type: "upload", title: "上传扫描", detail: "新增 1", ok: true });

    const res = server.clearHistory();
    assert.equal(res.success, true);
    // 迁移 2 条 + 追加 2 条任务记录，全部清掉（无当日签到）
    assert.equal(res.data.removed, LEGACY_HISTORY.length + 2);

    const after = readAll(dir);
    assert.equal(after.filter((r) => recordModel.isTaskEvent(r.event)).length, 0);
    const ring = server._recordsSink.ring;
    assert.equal(ring.length, after.length, "内存环必须与文件同步");
    assert.deepEqual(ring.map((r) => r.id), after.map((r) => r.id));

    // 再写一条触发后续压实：已删任务记录绝不复活
    server._appendHistory({ ts: Date.now(), type: "strm", title: "STRM 生成", detail: "新增 1", ok: true });
    const final = readAll(dir);
    assert.equal(final.filter((r) => recordModel.isTaskEvent(r.event)).length, 1);
  });
});

// ── T10：开关关闭 = 完全旧行为，零新增文件 ─────────────────────
test("T10 开关关闭：完全旧行为，不建新文件", () => {
  withEnv(undefined, () => {
    const dir = tempDir("sink-off");
    const historyPath = seedLegacy(dir);
    const runLogPath = path.join(dir, "run-log.ndjson");
    const beforeSize = fs.statSync(runLogPath).size;
    const { server } = makeServer(dir);
    assert.equal(server._recordsSink, null);

    server.recordLog("[UPLOAD] 开关关闭仍走旧路径", "INFO");
    assert.equal(fs.existsSync(recordModel.recordsMarkerPath(dir)), false);
    assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), false);
    assert.equal(fs.statSync(runLogPath).size, beforeSize, "run-log 已停写");
    assert.ok(fs.existsSync(path.join(dir, "logs", "app.log")), "统一日志文件在写");

    const res = server.logTail(0, 10);
    const last = res.data.lines[res.data.lines.length - 1];
    assert.equal(last.x, "[UPLOAD] 开关关闭仍走旧路径");
    assert.equal(last.y, "UPLOAD", "缺省 source 仍按旧关键词推断");
    assert.equal(res.data.records_migration.frozen, false);
    assert.deepEqual(server.history().data.items, LEGACY_HISTORY);
    assert.deepEqual(JSON.parse(fs.readFileSync(historyPath, "utf8")), LEGACY_HISTORY);
  });
});

// ── T11：迁移窗口按设计截断（history 50 / run-log 500）────────
test("T11 迁移窗口按设计截断：history 取最新 50、run-log 取末尾 500", () => {
  withEnv("1", () => {
    const dir = tempDir("caps");
    const store = new Store(dir);
    const history = [];
    for (let i = 0; i < 60; i += 1) {
      history.push({ ts: Date.now() - i * 1000, type: "strm", title: "STRM 生成", detail: "新增 " + i, ok: true });
    }
    fs.writeFileSync(store.historyFilePath(), JSON.stringify(history));
    const logs = [];
    for (let i = 0; i < 520; i += 1) {
      logs.push({ t: "10:00:00", l: "INFO", y: "UPLOAD", x: "扫描 " + i });
    }
    fs.writeFileSync(path.join(dir, "run-log.ndjson"), logs.map((x) => JSON.stringify(x)).join("\n") + "\n");

    const server = makeServer(dir).server;
    assert.equal(server._ensureRecordsMigrated(), true);
    const st = server.recordsMigrationStatus();
    assert.equal(st.fromHistory, 50, "旧历史只迁最新 50 条");
    assert.equal(st.fromLog, 500, "旧日志只迁末尾 500 行");
    assert.equal(st.migratedCount, 550);

    const all = readAll(dir);
    assert.equal(all.length, 550);
    assert.ok(all.some((r) => r.message === "新增 0"), "最新一条历史必须在");
    assert.equal(all.some((r) => r.message === "新增 59"), false, "第 51 条之后的历史必须截断");
    assert.ok(all.some((r) => r.message === "扫描 519"), "最新一行日志必须在");
    assert.equal(all.some((r) => r.message === "扫描 19"), false, "更早的日志必须截断");
  });
});

test("D1 run-log originId 不随迁移时刻变化", () => {
  const line = { t: "10:00:05", l: "WARN", y: "UPLOAD", x: "同一条旧日志" };
  const a = recordModel.fromLegacyLog(line, { date: new Date("2026-12-04T12:00:00") });
  const b = recordModel.fromLegacyLog(line, { date: new Date("2026-12-05T12:00:00") });
  assert.equal(a.originId, b.originId);
  assert.equal(a.originId.includes("2026-12-04"), false);
  assert.equal(a.originId.includes("2026-12-05"), false);
});

test("D2 内容相同但原始时间不同的 run-log originId 不同", () => {
  const base = { l: "INFO", y: "SYSTEM", x: "重复内容" };
  const a = recordModel.fromLegacyLog(Object.assign({ t: "10:00:05" }, base), { date: new Date("2026-12-05") });
  const b = recordModel.fromLegacyLog(Object.assign({ t: "10:00:06" }, base), { date: new Date("2026-12-05") });
  assert.notEqual(a.originId, b.originId);
});
