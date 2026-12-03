"use strict";

/**
 * 批 4b 第 2 步（a）：records 关闭态选源 + 界面取数切换。
 *
 *   W1 开关关闭且新表存在：records{task} 与 history 条数/顺序一致（都回落旧源）
 *   W2 开关关闭：records_clear{task} 清旧 JSON，新表字节不变
 *   W3 界面不再调用 history/log_tail/history_clear，改为 records/records_clear
 *   W4 records 响应经 item.legacy 适配后喂给 recordLineHtml（history/log 两区）
 *   W5 颜色令牌块未动（ui-tokens 外部实跑 6/6）
 *
 * 运行：node --test tests/p4b2a-records-wiring.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p4b2a-" + tag + "-"));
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

const LEGACY = [
  { ts: Date.parse("2026-11-05T10:00:00.000Z"), type: "upload", title: "旧上传", detail: "旧 1", ok: true },
  { ts: Date.parse("2026-11-05T09:00:00.000Z"), type: "strm", title: "旧同步", detail: "旧 2", ok: true },
];

/** 升序日志：line 0 最旧、line N 最新，用于验证「末尾 300 = 最新窗口」。 */
function makeLog(i) {
  return {
    id: "log-" + i,
    ver: recordModel.SCHEMA_VERSION,
    ts: new Date(Date.parse("2026-11-07T00:00:00.000Z") + i * 1000).toISOString(),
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

function seedRecords(dir, records) {
  fs.writeFileSync(path.join(dir, "records.ndjson"), records.map((r) => JSON.stringify(r)).join("\n") + "\n");
  fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
    ver: recordModel.SCHEMA_VERSION,
    migrated_at: new Date().toISOString(),
    from_history: 0,
    from_log: records.length,
    total: records.length,
  }) + "\n");
}

function seed(dir, newTableRecord) {
  const store = new Store(dir);
  fs.writeFileSync(store.historyFilePath(), JSON.stringify(LEGACY));
  const newPath = path.join(dir, "records.ndjson");
  fs.writeFileSync(newPath, JSON.stringify(newTableRecord) + "\n");
  return { store, newPath };
}

function newTableOnly() {
  return {
    id: "new-only",
    ver: recordModel.SCHEMA_VERSION,
    ts: "2026-11-06T00:00:00.000Z",
    tz: "+08:00",
    level: "INFO",
    source: "CONFIG",
    event: "CONFIG_SAVED",
    status: "ok",
    taskId: null,
    mappingId: null,
    counts: recordModel.zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: "新表独有",
    originId: "new:1",
    legacy: true,
  };
}

function makeServer(dir) {
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

function sliceFunction(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = src.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数花括号不闭合：" + name);
}

test("W1 关闭态 records{task} 与 history 同源（条数/顺序）", () => {
  withEnv(undefined, () => {
    const dir = tempDir("w1");
    seed(dir, newTableOnly());
    const server = makeServer(dir);
    assert.equal(server._recordsSink, null);

    const h = server.history();
    const r = server.records({ scope: "task" });
    assert.equal(h.success, true);
    assert.equal(r.success, true);
    assert.equal(h.data.items.length, LEGACY.length);
    assert.equal(r.data.items.length, LEGACY.length, "不得读新表（新表只有 1 条）");
    assert.deepEqual(
      h.data.items.map((x) => x.ts),
      r.data.items.map((x) => x.legacy.ts),
      "关闭态两接口顺序必须一致"
    );
    assert.equal(r.data.items.some((x) => x.id === "new-only"), false, "不得混入新表记录");
  });
});

test("W2 关闭态 records_clear{task} 清旧 JSON，新表字节不变", () => {
  withEnv(undefined, () => {
    const dir = tempDir("w2");
    const { store, newPath } = seed(dir, newTableOnly());
    const beforeNew = fs.readFileSync(newPath, "utf8");
    const server = makeServer(dir);

    const res = server.recordsClear({ scope: "task" });
    assert.equal(res.success, true);
    assert.equal(res.data.cleared, LEGACY.length);
    assert.deepEqual(JSON.parse(fs.readFileSync(store.historyFilePath(), "utf8")), []);
    assert.equal(fs.readFileSync(newPath, "utf8"), beforeNew, "关闭态不得改写新表");
  });
});

test("W3 界面三处取数已切到 records / records_clear", () => {
  assert.equal(html.includes('call("history")'), false, "不得再调用 history");
  assert.equal(html.includes("log_tail"), false, "不得再出现 log_tail");
  assert.equal(html.includes('call("history_clear"'), false, "不得再调用 history_clear");
  assert.ok(html.includes('call("records?scope=task&limit=50")'), "历史应调 records task");
  assert.match(html, /call\("records\?scope=log&limit=2000"\s*\+\s*\(logTaskId\s*\?/,
    "日志应调 records log 全量上限（含 taskId 拼接）");
  assert.ok(html.includes('call("records_clear", "POST", { scope: "task" })'), "清空应调 records_clear");
});

test("W4 records 响应经 item.legacy 适配后喂给 recordLineHtml", () => {
  const refresh = sliceFunction(html, "refreshHistory");
  assert.match(refresh, /r\.data\.items/);
  assert.match(refresh, /it\.legacy/);
  const render = sliceFunction(html, "renderHistoryPage");
  assert.match(render, /recordLineHtml\(it, "history"/);

  const poll = sliceFunction(html, "pollLog");
  assert.match(poll, /logItemsFromResponse\(r\)/);
  const adapter = sliceFunction(html, "logItemsFromResponse");
  assert.match(adapter, /it\.legacy/);
  const logRender = sliceFunction(html, "renderLogWindow");
  assert.match(logRender, /recordLineHtml\([^)]*"log"/);

  // 适配后的对象必须保留历史/日志渲染所需的旧字段。
  assert.match(html, /function recordLineHtml\(rec, variant, inEarlier\)/);
  assert.ok(html.includes("rec.ok === true"));
  assert.ok(html.includes("rec.l") && html.includes("rec.y") && html.includes("rec.x"));
});

test("W5 颜色令牌未动（ui-tokens 外部实跑 6/6）", () => {
  const start = html.indexOf(":root");
  const end = html.indexOf("}", start) + 1;
  const sha = crypto.createHash("sha256").update(html.slice(start, end)).digest("hex");
  assert.equal(sha, "3dfa3699422554885f02341b7c747607e93316f656650a3a2a7edb9fb95251d3");
});

test("W6 400 条日志：界面窗口取最新 300 条（line 100…399）", () => {
  withEnv("1", () => {
    const dir = tempDir("w6");
    const recs = Array.from({ length: 400 }, (_, i) => makeLog(i));
    seedRecords(dir, recs);
    const server = makeServer(dir);

    // 旧实现（limit=300）拿到最旧 300：line 0…299。
    const old = server.records({ scope: "log", limit: 300 }).data.items.map((it) => it.legacy);
    assert.equal(old[0].x, "line 0");
    assert.equal(old[299].x, "line 299");

    // 新实现：limit=2000 全量 + 末尾 LOG_MAX_ROWS=300 窗口 → line 100…399。
    const all = server.records({ scope: "log", limit: 2000 }).data.items.map((it) => it.legacy);
    const win = all.slice(-300);
    assert.equal(win.length, 300);
    assert.equal(win[0].x, "line 100");
    assert.equal(win[299].x, "line 399");
    assert.deepEqual(win.map((x) => x.x), server.logTail(0, 300).data.lines.map((x) => x.x));

    // 结构护栏：请求上限与窗口截断必须同时在源码里。
    assert.match(html, /call\("records\?scope=log&limit=2000"\s*\+\s*\(logTaskId\s*\?/);
    assert.ok(html.includes(".slice(-LOG_MAX_ROWS)"));
  });
});

test("W7 日志 ≤300 条：窗口不截断，顺序与旧实现一致", () => {
  withEnv("1", () => {
    const dir = tempDir("w7");
    const recs = Array.from({ length: 50 }, (_, i) => makeLog(i));
    seedRecords(dir, recs);
    const server = makeServer(dir);

    const all = server.records({ scope: "log", limit: 2000 }).data.items.map((it) => it.legacy);
    const win = all.slice(-300);
    assert.equal(win.length, 50);
    assert.equal(win[0].x, "line 0");
    assert.equal(win[49].x, "line 49");
    assert.deepEqual(win.map((x) => x.x), server.logTail(0, 300).data.lines.map((x) => x.x));
  });
});
