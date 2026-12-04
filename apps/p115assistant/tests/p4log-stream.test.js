"use strict";

/**
 * 纯运行日志流（小时聚合）。
 *
 *   L1 只渲染日志，无任务行
 *   L2 升序 + 底部吸附，上滚不拉回
 *   L3 同一小时 3 条 INFO SYSTEM_CONSOLE → 1 个 ×3 折叠桶
 *   L4 WARN / 业务事件不聚合
 *   L5 仅 WARN+ 过滤 INFO 与折叠行
 *   L6 级别/来源/关键字/时间筛选路径
 *   L7 legacy 记录不渲染，整页旧记录提示
 *   L8 ui-tokens 6/6（样式只用既有令牌）
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function fnSource(name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(html);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = html.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    else if (html[i] === "}") {
      depth -= 1;
      if (depth === 0) return html.slice(m.index, i + 1);
    }
  }
  throw new Error("函数花括号不闭合：" + name);
}

function rec(over) {
  return Object.assign({ id: "l", _ts: Date.parse("2026-12-05T10:00:00+08:00"), t: "10:00:00", l: "INFO", y: "SYSTEM", x: "msg", event: "SYSTEM_CONSOLE" }, over || {});
}

test("L1 只渲染日志，无任务行结构", () => {
  assert.ok(html.includes('id="recordsTimeline"'));
  assert.equal(html.includes("taskFlow"), false);
  assert.equal(html.includes("historyAll"), false);
  assert.equal(html.includes("records-history"), false);
  assert.ok(html.includes("records?scope=log"));
});

test("L2 升序 + 底部吸附，上滚不拉回", () => {
  const render = fnSource("renderLogStream");
  assert.match(render, /atBottom\s*=\s*\(box\.scrollHeight - box\.scrollTop - box\.clientHeight\) < 40/);
  assert.match(render, /box\.scrollTop = logScrollAfterAppend\(box, atBottom, prevT\)/);
  const poll = fnSource("pollLog");
  assert.match(poll, /const prevT = box \? box\.scrollTop : 0/);
  assert.match(poll, /box\.scrollTop = logScrollAfterAppend\(box, atBottom, prevT\)/);
  const enter = fnSource("enterRecords");
  assert.match(enter, /scrollTop = box\.scrollHeight/);
});

test("L3 同小时 3 条 INFO SYSTEM_CONSOLE 聚合成 ×3", () => {
  const build = new Function(
    fnSource("histDateKey") + "\n" + fnSource("histMd") + "\n" +
    fnSource("logHourKey") + "\n" + fnSource("logHourLabel") + "\n" +
    fnSource("buildLogUnits") + "\nreturn buildLogUnits;"
  )();
  const units = build([
    rec({ id: "a", _ts: Date.parse("2026-12-05T10:01:00+08:00"), x: "a" }),
    rec({ id: "b", _ts: Date.parse("2026-12-05T10:02:00+08:00"), x: "b" }),
    rec({ id: "c", _ts: Date.parse("2026-12-05T10:03:00+08:00"), x: "c" }),
  ]);
  const buckets = units.filter((u) => u.type === "bucket");
  assert.equal(buckets.length, 1);
  assert.equal(buckets[0].items.length, 3);
  assert.match(fnSource("logBucketText"), /系统输出 ×/);
});

test("L4 WARN 与业务事件不聚合", () => {
  const build = new Function(
    fnSource("histDateKey") + "\n" + fnSource("histMd") + "\n" +
    fnSource("logHourKey") + "\n" + fnSource("logHourLabel") + "\n" +
    fnSource("buildLogUnits") + "\nreturn buildLogUnits;"
  )();
  const units = build([
    rec({ id: "w", l: "WARN" }),
    rec({ id: "s", event: "SYNC_DONE", x: "同步完成" }),
  ]);
  assert.equal(units.filter((u) => u.type === "bucket").length, 0);
  assert.equal(units.filter((u) => u.type === "line").length, 2);
});

test("L3b 同小时被非聚合行打断仍只有一个桶", () => {
  const build = new Function(
    fnSource("histDateKey") + "\n" + fnSource("histMd") + "\n" +
    fnSource("logHourKey") + "\n" + fnSource("logHourLabel") + "\n" +
    fnSource("buildLogUnits") + "\nreturn buildLogUnits;"
  )();
  const units = build([
    rec({ id: "a", _ts: Date.parse("2026-12-05T10:01:00+08:00"), x: "a" }),
    rec({ id: "w", _ts: Date.parse("2026-12-05T10:02:00+08:00"), l: "WARN", x: "warn" }),
    rec({ id: "b", _ts: Date.parse("2026-12-05T10:03:00+08:00"), x: "b" }),
  ]);
  const buckets = units.filter((u) => u.type === "bucket");
  assert.equal(buckets.length, 1);
  assert.equal(buckets[0].items.length, 2);
});

test("L5 仅 WARN+ 过滤 INFO 与折叠行", () => {
  const pass = new Function("warnPlus", "el", fnSource("logLevelPass") + "\nreturn logLevelPass;")(true, () => null);
  assert.equal(pass(rec({ l: "INFO" })), false);
  assert.equal(pass(rec({ l: "WARN" })), true);
  assert.equal(pass(rec({ l: "ERROR" })), true);
});

test("L6 级别/来源/关键字/时间筛选路径", () => {
  assert.ok(html.includes('id="logLevelSel"'));
  assert.ok(html.includes('id="logSourceSel"'));
  assert.ok(html.includes('id="logRangeSel"'));
  assert.ok(html.includes('id="logKeyword"'));
  assert.ok(html.includes("仅搜索已加载"));
  assert.match(fnSource("pollLog"), /source=/);
  assert.match(fnSource("pollLog"), /since=/);
  const kw = new Function("logKeyword", fnSource("logKeywordPass") + "\nreturn logKeywordPass;")("abc");
  assert.equal(kw(rec({ x: "xx ABC yy" })), true);
  assert.equal(kw(rec({ x: "nope" })), false);
});

test("L7 legacy 记录不渲染，整页旧记录提示", () => {
  const legacy = new Function(fnSource("isLegacyRecord") + "\nreturn isLegacyRecord;")();
  assert.equal(legacy({ originId: "history:1", id: "1796394086487-m1" }), true);
  assert.equal(legacy({ originId: undefined, id: "1796394086487-m1" }), false);
  assert.match(fnSource("logStreamItems"), /filter\(x => x && !isLegacyRecord\(x\)\)/);
  assert.match(fnSource("loadEarlierLogs"), /logEarlierLegacyOnly/);
  assert.ok(html.includes("更早仅旧记录"));
});

test("L8 新样式只用既有令牌（ui-tokens 6/6）", () => {
  const start = html.indexOf(".ls-hour");
  const end = html.indexOf("@media (max-height: 820px)", start);
  const css = html.slice(start, end);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(css), false);
  assert.equal(/rgba?\(/.test(css), false);
  assert.ok(css.includes("var(--err)"));
  assert.ok(css.includes("var(--border)"));
});

test("L9 上滚追加不漂移，底部追加吸附", () => {
  const restore = new Function(fnSource("logScrollAfterAppend") + "\nreturn logScrollAfterAppend;")();
  const box = { scrollHeight: 1000 };
  assert.equal(restore(box, false, 200), 200, "中部阅读必须保持 scrollTop=200");
  assert.equal(restore(box, true, 200), 1000, "底部必须吸附");
  assert.match(fnSource("logUnitHtml"), /expandedBuckets\.has\(u\.key\) \|\| !!logKeyword/, "关键字自动展开桶");
});

test("C1 清空日志按钮带二次确认", () => {
  assert.ok(html.includes('id="clearLogsBtn"'));
  assert.ok(html.includes('onclick="clearLogs()"'));
  const fn = fnSource("clearLogs");
  assert.match(fn, /confirm\("确定清空运行日志/);
});

test("C2 清空调用 records_clear scope=log", () => {
  assert.match(fnSource("clearLogs"), /call\("records_clear", "POST", \{ scope: "log" \}\)/);
});

test("C3 清空日志后当日签到（task 区）仍可见", () => {
  const old = process.env.P115_RECORDS_SINK;
  process.env.P115_RECORDS_SINK = "1";
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p4log-c3-"));
  const oldLog = console.log;
  console.log = () => {};
  console.warn = () => {};
  console.error = () => {};
  try {
    const now = new Date();
    const checkin = {
      id: "c1", ver: recordModel.SCHEMA_VERSION,
      ts: new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 5).toISOString(),
      tz: "+08:00", level: "INFO", source: "CHECKIN", event: "CHECKIN_DONE", status: "ok",
      taskId: null, mappingId: null, counts: recordModel.zeroCounts(), durationMs: null,
      error: null, paths: [], message: "签到成功", originId: "checkin:1", legacy: false,
    };
    const logs = Array.from({ length: 3 }, (_, i) => ({
      id: "l" + i, ver: recordModel.SCHEMA_VERSION,
      ts: new Date(now.getFullYear(), now.getMonth(), now.getDate(), 1, 0, i).toISOString(),
      tz: "+08:00", level: "INFO", source: "SYSTEM", event: "SYSTEM_CONSOLE", status: "unknown",
      taskId: null, mappingId: null, counts: recordModel.zeroCounts(), durationMs: null,
      error: null, paths: [], message: "日志 " + i, originId: "log:" + i, legacy: false,
    }));
    fs.writeFileSync(path.join(dir, "records.ndjson"), [checkin].concat(logs).map((r) => JSON.stringify(r)).join("\n") + "\n");
    fs.writeFileSync(recordModel.recordsMarkerPath(dir), JSON.stringify({
      ver: recordModel.SCHEMA_VERSION, migrated_at: now.toISOString(), from_history: 0, from_log: 0, total: 4,
    }) + "\n");
    const server = new Server(new Store(dir));
    assert.equal(server._ensureRecordsMigrated(), true);
    const res = server.recordsClear({ scope: "log" });
    assert.equal(res.success, true);
    assert.equal(res.data.cleared, 3);
    assert.equal(server.records({ scope: "log" }).data.items.length, 0);
    const tasks = server.records({ scope: "task" }).data.items;
    assert.equal(tasks.some((x) => x.event === "CHECKIN_DONE"), true, "当日签到必须保留");
  } finally {
    console.log = oldLog;
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
    if (old === undefined) delete process.env.P115_RECORDS_SINK;
    else process.env.P115_RECORDS_SINK = old;
  }
});

test("G1 连续同级同来源省略级别/来源", () => {
  const line = rec({ id: "g1", l: "INFO", y: "SYSTEM", t: "10:00:00", x: "same" });
  const first = new Function("recordLineHtml", "rec", "return recordLineHtml(rec, 'log');")( (r, v, o) => {
    return `time=${r.t} level=${o && o.showLevel === false ? "" : r.l} src=${o && o.showSource === false ? "" : r.y}`;
  }, line);
  assert.match(first, /level=INFO/);
  assert.match(first, /src=SYSTEM/);
  const next = new Function("recordLineHtml", "rec", "return recordLineHtml(rec, 'log', {showLevel:false,showSource:false});")( (r, v, o) => {
    return `time=${r.t} level=${o && o.showLevel === false ? "" : r.l} src=${o && o.showSource === false ? "" : r.y}`;
  }, line);
  assert.equal(next.includes("level=INFO"), false);
  assert.equal(next.includes("src=SYSTEM"), false);
  const fn = fnSource("logLineHtml");
  assert.match(fn, /prev\.lv !== lv/);
  assert.match(fn, /prev\.src !== src/);
});

test("G2 WARN 琥珀条、ERROR 红条", () => {
  const fn = fnSource("logLineHtml");
  assert.match(fn, /ls-warn/);
  assert.match(fn, /ls-error/);
  assert.match(html, /\.ls-line\.ls-warn\s*\{[^}]*border-left-color:\s*var\(--warn\)/);
  assert.match(html, /\.ls-line\.ls-error\s*\{[^}]*border-left-color:\s*var\(--err\)/);
});

test("G3 分隔条含日期且 sticky", () => {
  const label = new Function(fnSource("logHourLabel") + "\nreturn logHourLabel;")()(Date.parse("2026-12-05T10:00:00+08:00"), true);
  assert.match(label, /^\d{4}-\d{2}-\d{2} 10:00–10:59$/);
  assert.match(fnSource("buildLogUnits"), /dateKey !== lastDate/);
  assert.match(html, /\.ls-hour\s*\{[^}]*position:\s*sticky/);
  assert.match(html, /\.ls-hour\s*\{[^}]*top:\s*0/);
});

test("G4 折叠桶含 ×N、起止时间、样例且转义", () => {
  const text = fnSource("logBucketText");
  assert.match(text, /系统输出 ×/);
  assert.match(text, /const range = histHm\(first\._ts\) \+ "–" \+ histHm\(last\._ts\)/);
  assert.match(text, /String\(first\.x \|\| ""\)\.slice\(0, 40\)/);
  const unit = fnSource("logUnitHtml");
  assert.match(unit, /esc\(logBucketText\(u\)\)/);
  const esc = new Function(fnSource("escapeHtml") + "\nreturn escapeHtml;")();
  assert.equal(esc("<img onerror=x>"), "&lt;img onerror=x&gt;");
});

test("G5 摘要计数不重复", () => {
  const chrome = fnSource("updateLogChrome");
  assert.match(chrome, /已加载 " \+ all\.length \+ " 条/);
  assert.match(chrome, /仅搜索已加载日志/);
  assert.equal(/仅搜索已加载 " \+ all\.length/.test(chrome), false);
});

test("H1 轮询新增只 append，不重置容器", () => {
  const apply = fnSource("applyLogIncremental");
  assert.match(apply, /insertAdjacentHTML\("beforeend"/);
  assert.equal(apply.includes('innerHTML = ""'), false);
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"line","key":"l:1"},{"type":"bucket","key":"b:h1","items":[1]}]');
  const next = JSON.parse('[{"type":"line","key":"l:1"},{"type":"bucket","key":"b:h1","items":[1]},{"type":"line","key":"l:2"}]');
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.from, 2);
});

test("H2 已展开桶在轮询后仍展开", () => {
  const apply = fnSource("applyLogIncremental");
  assert.match(apply, /ls-bucket-lines/);
  assert.equal(apply.includes("expandedBuckets.delete"), false);
  assert.equal(apply.includes("innerHTML"), false);
});

test("H3 新日志落入已有小时桶只更新计数", () => {
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"bucket","key":"b:h1","items":[{"id":"a"},{"id":"b"}]}]');
  const next = JSON.parse('[{"type":"bucket","key":"b:h1","items":[{"id":"a"},{"id":"b"},{"id":"c"}]}]');
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.bucketUpdate.key, "b:h1");
  assert.equal(plan.bucketUpdate.newItems.length, 1);
  assert.equal(plan.from, 1);
});

test("H4 跨新小时会追加分隔条与新桶", () => {
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"hour","key":"h:h1","label":"10"},{"type":"bucket","key":"b:h1","items":[1]}]');
  const next = prev.concat(JSON.parse('[{"type":"hour","key":"h:h2","label":"11"},{"type":"bucket","key":"b:h2","items":[2]}]'));
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.from, 2);
  assert.equal(next[plan.from].type, "hour");
  assert.equal(next[plan.from + 1].type, "bucket");
});

test("H5 满 2000 条后新日志提示仍出现", () => {
  const count = new Function(fnSource("countFreshLogs") + "\nreturn countFreshLogs;")();
  const items = Array.from({ length: 2000 }, function (_, i) { return { _ts: i, id: "l" + i }; });
  const fresh = JSON.parse('[{"_ts":2000,"id":"l2000"},{"_ts":2001,"id":"l2001"},{"_ts":2002,"id":"l2002"}]');
  assert.equal(count(items.concat(fresh), 1999, "l1999"), 3);
  const poll = fnSource("pollLog");
  assert.match(poll, /countFreshLogs\(/);
  assert.match(poll, /all\.filter\(r => logLevelPass\(r\) && logKeywordPass\(r\)\)/);
  assert.match(fnSource("scrollLogToBottom"), /pendingNewCount = 0/);
});

test("H6 窗口滑动 1 格仍走增量（锚点定位）", () => {
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = Array.from({ length: 120 }, function (_, i) { return { type: "line", key: "u" + (30 + i) }; });
  const next = Array.from({ length: 120 }, function (_, i) { return { type: "line", key: "u" + (31 + i) }; });
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.drop, 1, "只删除头部 1 个单元");
  assert.equal(plan.from, 119, "尾部追加 1 个新单元");
  assert.match(fnSource("applyLogIncremental"), /plan\.drop/);
  assert.match(fnSource("applyLogIncremental"), /removeChild/);
});

test("H7 仅 WARN+ 时 freshCount 不计 INFO", () => {
  const pass = new Function("warnPlus", "el", fnSource("logLevelPass") + "\nreturn logLevelPass;")(true, () => null);
  const all = JSON.parse('[{"_ts":1,"id":"i","l":"INFO"},{"_ts":2,"id":"w","l":"WARN"}]');
  const filtered = all.filter(r => pass(r));
  const count = new Function(fnSource("countFreshLogs") + "\nreturn countFreshLogs;")();
  assert.equal(count(filtered, 0, ""), 1);
  assert.match(fnSource("pollLog"), /all\.filter\(r => logLevelPass\(r\) && logKeywordPass\(r\)\)/);
});
