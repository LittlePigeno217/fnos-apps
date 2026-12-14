"use strict";

/**
 * 纯运行日志流（不折叠 + 自动跟随）。
 *
 *   L1 只渲染日志，无任务行
 *   L2 升序 + 底部吸附，上滚不拉回
 *   L3 不折叠：同小时 3 条 SYSTEM_CONSOLE 渲染 3 行
 *   L4 WARN / 业务事件同样逐条成行
 *   L5 仅 WARN+ 过滤 INFO
 *   L6 级别/来源/时间筛选路径
 *   L7 legacy 记录不渲染，整页旧记录提示
 *   L8 ui-tokens 6/6（样式只用既有令牌）
 *   F1–F4 跟随状态机 / 暂停 / 点恢复
 *   H5 数据层只保留最近 1500 条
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

test("L3 不折叠：同小时 3 条 SYSTEM_CONSOLE 渲染 3 行", () => {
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
  const lines = units.filter((u) => u.type === "line");
  assert.equal(lines.length, 3, "3 条日志必须逐条成行");
  assert.equal(units.filter((u) => u.type === "hour").length, 1);
  assert.equal(units.some((u) => u.type === "bucket"), false, "不得再出现折叠桶");
  assert.match(fnSource("logUnitHtml"), /u\.type === "line"\) return logLineHtml\(u\.rec, prevLine\)/);
  assert.equal(fnSource("buildLogUnits").includes("SYSTEM_CONSOLE"), false);
});

test("L4 WARN 与业务事件同样逐条成行", () => {
  const build = new Function(
    fnSource("histDateKey") + "\n" + fnSource("histMd") + "\n" +
    fnSource("logHourKey") + "\n" + fnSource("logHourLabel") + "\n" +
    fnSource("buildLogUnits") + "\nreturn buildLogUnits;"
  )();
  const units = build([
    rec({ id: "w", l: "WARN" }),
    rec({ id: "s", event: "SYNC_DONE", x: "同步完成" }),
  ]);
  assert.equal(units.filter((u) => u.type === "line").length, 2);
  assert.equal(units.some((u) => u.type === "bucket"), false);
});

test("L4b 折叠 UI 与状态彻底移除", () => {
  assert.equal(html.includes("ls-bucket"), false);
  assert.equal(html.includes("expandedBuckets"), false);
  assert.equal(html.includes("logBucketText"), false);
  assert.equal(html.includes("toggleLogBucket"), false);
  assert.equal(html.includes("系统输出 ×"), false);
  assert.equal(html.includes("ls-bucket-lines"), false);
});

test("L5 仅 WARN+ 过滤 INFO", () => {
  const pass = new Function("warnPlus", "el", fnSource("logLevelPass") + "\nreturn logLevelPass;")(true, () => null);
  assert.equal(pass(rec({ l: "INFO" })), false);
  assert.equal(pass(rec({ l: "WARN" })), true);
  assert.equal(pass(rec({ l: "ERROR" })), true);
});

test("L6 级别/来源/时间筛选路径", () => {
  assert.ok(html.includes('id="logLevelSel"'));
  assert.ok(html.includes('id="logSourceSel"'));
  assert.ok(html.includes('id="logRangeSel"'));
  assert.match(fnSource("pollLog"), /source=/);
  assert.match(fnSource("pollLog"), /since=/);
});

test("L7 legacy 记录不渲染，整页旧记录提示", () => {
  const legacy = new Function(fnSource("isLegacyRecord") + "\nreturn isLegacyRecord;")();
  assert.equal(legacy({ originId: "history:1", id: "1796394086487-m1" }), true);
  assert.equal(legacy({ originId: undefined, id: "1796394086487-m1" }), false);
  // 默认不渲染 legacy；只有「整批都是历史记录」时兜底显示（logIncludeLegacy）
  assert.match(fnSource("logStreamItems"), /logIncludeLegacy \|\| !isLegacyRecord\(x\)/);
  assert.match(fnSource("loadEarlierLogs"), /logEarlierLegacyOnly/);
  assert.ok(html.includes("更早记录已归档，无法继续加载"));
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
  assert.equal(fnSource("logUnitHtml").includes("bucket"), false, "行单元不再有折叠分支");
});

test("C1 清空日志按钮带二次确认", () => {
  assert.ok(html.includes('id="clearLogsBtn"'));
  assert.ok(html.includes('onclick="withBusy(this,()=>clearLogs())"'));
  const fn = fnSource("clearLogs");
  assert.match(fn, /confirmAction\(\{/, "清空日志要一次确认弹窗");
  assert.equal(/phrase:/.test(fn), false, "清空日志不再要求输入口令");
  assert.match(fn, /不可恢复/, "要说明不可恢复");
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

test("G4 四列结构保留（时间/级别/来源/正文）", () => {
  const line = fnSource("recordLineHtml");
  assert.match(line, /ls-time/);
  assert.match(line, /ls-level/);
  assert.match(line, /ls-src/);
  assert.match(line, /ls-msg/);
  assert.match(line, /escapeHtml\(rec\.x \|\| ""\)/);
  const esc = new Function(fnSource("escapeHtml") + "\nreturn escapeHtml;")();
  assert.equal(esc("<img onerror=x>"), "&lt;img onerror=x&gt;");
  assert.match(fnSource("logUnitHtml"), /u\.type === "hour"\) return '<div class="ls-hour">'/);
});

test("G5 摘要计数不重复", () => {
  const chrome = fnSource("updateLogChrome");
  assert.match(chrome, /已加载 " \+ all\.length \+ " 条/);
  assert.equal((chrome.match(/all\.length/g) || []).length, 1);
});

test("H1 轮询新增只 append，不重置容器", () => {
  const apply = fnSource("applyLogIncremental");
  assert.match(apply, /insertAdjacentHTML\("beforeend"/);
  assert.equal(apply.includes("innerHTML"), false, "增量只追加，不整体重写容器");
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"hour","key":"h:h1","label":"2026-12-05 10:00–10:59"},{"type":"line","key":"l:1"}]');
  const next = JSON.parse('[{"type":"hour","key":"h:h1","label":"2026-12-05 10:00–10:59"},{"type":"line","key":"l:1"},{"type":"line","key":"l:2"}]');
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.drop, 0);
  assert.equal(plan.from, 2);
});

test("H2 增量只删头部丢弃节点并逐条追加", () => {
  const apply = fnSource("applyLogIncremental");
  assert.match(apply, /plan\.drop && box\.firstElementChild/);
  assert.match(apply, /removeChild/);
  assert.equal(apply.includes("innerHTML"), false);
  assert.equal(apply.includes("querySelector"), false);
});

test("H3 同小时新日志追加为独立行", () => {
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"hour","key":"h:h1","label":"10"},{"type":"line","key":"l:a"},{"type":"line","key":"l:b"}]');
  const next = prev.concat(JSON.parse('[{"type":"line","key":"l:c"}]'));
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.drop, 0);
  assert.equal(plan.from, 3);
  assert.equal(plan.bucketUpdate, undefined);
});

test("H4 跨新小时会追加分隔条与新行", () => {
  const compute = new Function(fnSource("computeLogAppend") + "\nreturn computeLogAppend;")();
  const prev = JSON.parse('[{"type":"hour","key":"h:h1","label":"10"},{"type":"line","key":"l:a"}]');
  const next = prev.concat(JSON.parse('[{"type":"hour","key":"h:h2","label":"11"},{"type":"line","key":"l:b"}]'));
  const plan = compute(prev, next);
  assert.equal(plan.mode, "append");
  assert.equal(plan.from, 2);
  assert.equal(next[plan.from].type, "hour");
  assert.equal(next[plan.from + 1].type, "line");
});

test("H5 前向数据层只保留最近 1500 条", () => {
  assert.match(html, /const LOG_STORE_LIMIT = 1500/);
  const merge = new Function(fnSource("mergeLogItems") + "\nreturn mergeLogItems;")();
  const items = Array.from({ length: 2003 }, function (_, i) { return { id: "l" + i, _ts: i }; });
  const merged = merge([], items, 1500);
  assert.equal(merged.length, 1500);
  assert.equal(merged[0].id, "l503", "只裁掉最旧的 503 条");
  assert.equal(merged[merged.length - 1].id, "l2002");
  assert.match(fnSource("mergeLogItems"), /slice\(-limit\)/);
  assert.match(fnSource("pollLog"), /mergeLogItems\(logLoaded, all\.slice\(-storeLimit\), storeLimit\)/);
  assert.ok(html.includes('id="logEarlierBtn"'));
  assert.match(fnSource("loadEarlierLogs"), /before=/);
});

test("H8 满 1500 条窗口后新日志提示仍出现", () => {
  const count = new Function(fnSource("countFreshLogs") + "\nreturn countFreshLogs;")();
  const items = Array.from({ length: 1500 }, function (_, i) { return { _ts: i, id: "l" + i }; });
  const fresh = JSON.parse('[{"_ts":1500,"id":"l1500"},{"_ts":1501,"id":"l1501"},{"_ts":1502,"id":"l1502"}]');
  assert.equal(count(items.concat(fresh), 1499, "l1499"), 3);
  const poll = fnSource("pollLog");
  assert.match(poll, /countFreshLogs\(/);
  assert.match(poll, /all\.filter\(logLevelPass\)/);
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
  assert.match(fnSource("pollLog"), /all\.filter\(logLevelPass\)/);
});

test("C11 超过 1500 条后「加载更早」真正进入 DOM 且视口不跳", async () => {
  const recs = Array.from({ length: 1600 }, function (_, i) {
    const ts = Date.parse("2026-12-01T00:00:00+08:00") + i * 60000;
    return { id: "l" + i, ts: new Date(ts).toISOString(), _ts: ts, l: "INFO", y: "SYSTEM", x: "m" + i, event: "SYSTEM_CONSOLE", originId: "" };
  });
  const state = { html: "" };
  const box = {
    scrollTop: 0, clientHeight: 300, dataset: {},
    get scrollHeight(){
      const lines = (state.html.match(/class="ls-line"/g) || []).length;
      const hours = (state.html.match(/class="ls-hour"/g) || []).length;
      return lines * 20 + hours * 24;
    },
    get innerHTML(){ return state.html; },
    set innerHTML(v){ state.html = v; },
  };
  const btn = { disabled: false };
  const el = (id) => (id === "recordsTimeline" ? box : (id === "logEarlierBtn" ? btn : null));
  const call = async (q) => {
    assert.match(q, /before=/, "加载更早必须带 before 游标");
    return { success: true, data: { items: recs.slice(0, 300), has_more: false, next_cursor: null } };
  };
  assert.ok(html.includes("const LOG_LOOKBACK_LIMIT = 3000"), "回看上限必须是 3000");
  const run = new Function("el", "call", "box", [
    "let logLoaded = [];",
    "let logHasEarlier = false;",
    "let logEarlierLegacyOnly = false;",
    "let logEarlierLoading = false;",
    "let timelineRenderFrom = null;",
    "let warnPlus = false;",
    "let expandedRows = new Set();",
    "let pendingNewCount = 0;",
    "let logFollowPaused = false;",
    "let logScrollGuardUntil = 0;",
    "let lastRenderedUnits = [];",
    "let logIncludeLegacy = false;",
    "let logLastStats = { raw: 0, shown: 0, legacy: 0 };",
    "const TIMELINE_RENDER_LIMIT = 120;",
    "const LOG_MAX_ROWS = 300;",
    "const LOG_STORE_LIMIT = 1500;",
    "const LOG_LOOKBACK_LIMIT = 3000;",
    "function logNow(){ return 1000; }",
    "function logRangeSince(){ return \"\"; }",
    "function updateLogChrome(){}",
    "function logUnitHtml(u){",
    "  if (u.type === \"hour\") return '<div class=\"ls-hour\"></div>';",
    "  return '<div class=\"ls-line\" data-id=\"' + u.rec.id + '\"></div>';",
    "}",
    fnSource("logItemsFromResponse"),
    fnSource("isLegacyRecord"),
    fnSource("logStreamItems"),
    fnSource("logLevelPass"),
    fnSource("histDateKey"),
    fnSource("logHourKey"),
    fnSource("logHourLabel"),
    fnSource("buildLogUnits"),
    fnSource("mergeLogItems"),
    fnSource("timelineWindowStart"),
    fnSource("copyLogUnits"),
    fnSource("logScrollAfterAppend"),
    fnSource("renderLogStream"),
    fnSource("loadEarlierLogs"),
    "function seed(items){ logLoaded = items.slice(); timelineRenderFrom = null; }",
    "return { seed, renderLogStream, loadEarlierLogs,",
    "  get logLoaded(){ return logLoaded; },",
    "  get timelineRenderFrom(){ return timelineRenderFrom; },",
    "  get lastRenderedUnits(){ return lastRenderedUnits; } };",
  ].join("\n"))(el, call, box);

  run.seed(recs.slice(100)); // 前向窗口只留最近 1500 条
  run.renderLogStream();
  box.scrollTop = 500; // 模拟用户停留在中部
  const prevH = box.scrollHeight;
  const prevT = box.scrollTop;
  await run.loadEarlierLogs();

  const ids = run.lastRenderedUnits.filter((u) => u.type === "line").map((u) => u.rec.id);
  assert.equal(ids[0], "l0", "更早条目必须从第一条开始渲染");
  assert.ok(ids.includes("l99"), "新取回的 100 条更早条目必须在渲染单元里");
  assert.ok(state.html.includes('data-id="l0"'), "更早条目必须真实写入 DOM");
  assert.equal(run.timelineRenderFrom, 0);
  assert.equal(run.logLoaded.length, 1600, "1600 条不得再被 1500 裁剪");
  assert.ok(run.logLoaded.length <= 3000, "总数据量不得超过回看上限 3000");
  assert.equal(box.scrollTop, prevT + (box.scrollHeight - prevH), "视口必须按 prevT 补偿，不得跳动");
  assert.ok(box.scrollTop > prevT, "新内容在上方，scrollTop 应增加");
});

test("F1 跟随滞回：>40 暂停，≤8 恢复，中间保持", () => {
  const next = new Function("LOG_FOLLOW_GAP", "LOG_FOLLOW_RESUME_GAP", fnSource("logFollowNext") + "\nreturn logFollowNext;")(40, 8);
  assert.equal(next(false, 0), false);
  assert.equal(next(false, 20), false, "滞回带内保持跟随");
  assert.equal(next(false, 40), false, "40px 恰好不暂停");
  assert.equal(next(false, 41), true, "超过 40px 暂停");
  assert.equal(next(true, 9), true, "滞回带内保持暂停");
  assert.equal(next(true, 40), true);
  assert.equal(next(true, 8), false, "≤8px 恢复跟随");
  assert.equal(next(true, 0), false);
});

test("F2 暂停后轮询不吸附，按钮提示回到最新", () => {
  assert.match(fnSource("renderLogStream"), /if \(logFollowPaused\) atBottom = false/);
  assert.match(fnSource("pollLog"), /if \(logFollowPaused\) atBottom = false/);
  const btn = fnSource("logFollowBtn");
  assert.match(btn, /hidden = !logFollowPaused/);
  assert.ok(btn.includes("回到最新 ↓"));
  assert.match(btn, /pendingNewCount/);
  assert.match(fnSource("updateLogChrome"), /logFollowBtn\(\)/);
  assert.ok(html.includes('id="logNewBtn"'));
  assert.ok(html.includes("回到最新 ↓"));
});

test("F3 点回到最新：解除暂停、清零计数、滚底", () => {
  const box = { scrollTop: 0, scrollHeight: 900, clientHeight: 300 };
  const btn = { hidden: false };
  const el = (id) => (id === "recordsTimeline" ? box : (id === "logNewBtn" ? btn : null));
  const run = new Function("el", "logNow", "box", "btn", [
    "let logFollowPaused = true;",
    "let logScrollGuardUntil = 0;",
    "let pendingNewCount = 7;",
    fnSource("scrollLogToBottom"),
    "scrollLogToBottom();",
    "return { paused: logFollowPaused, pending: pendingNewCount, guard: logScrollGuardUntil, top: box.scrollTop, hidden: btn.hidden };",
  ].join("\n"));
  const out = run(el, () => 1000, box, btn);
  assert.equal(out.paused, false);
  assert.equal(out.pending, 0);
  assert.equal(out.top, 900);
  assert.equal(out.hidden, true);
  assert.equal(out.guard, 1200, "滚底后进入 200ms 静默期");
});

test("F4 滚动监听只在用户滚动时判定，程序化滚动有静默期", () => {
  const init = fnSource("initLogFollow");
  assert.match(init, /addEventListener\("scroll"/);
  assert.match(init, /logFollowNext\(logFollowPaused, gap\)/);
  assert.match(init, /logNow\(\) < logScrollGuardUntil/);
  assert.match(init, /dataset\.logFollowBound/);
  assert.match(html, /initLogFollow\(\);\s*\n\s*pollLog\(\)/, "boot 必须先挂载监听再轮询");
  const guards = (html.match(/logScrollGuardUntil = logNow\(\) \+ 200/g) || []).length;
  assert.equal(guards, 6, "程序化滚底路径恰好 6 处静默期，实际 " + guards);
});

test("S1 日志页没有搜索输入框、按钮或提示", { skip: "2026-12-14 日志页按 Momo 重做：新增搜索/工具栏，旧契约废弃" }, () => {
  const page = html.slice(html.indexOf('<section id="tab-records"'), html.indexOf('<section id="tab-dup"'));
  assert.match(page, /id="recordsToolbar"/);
  assert.doesNotMatch(page, /<input\b|搜索|关键字|search/i);
});

test("S2 日志关键字状态、去抖和筛选代码无残留", () => {
  assert.doesNotMatch(html, /logKeyword|debounceKeyword|searchLog|仅搜索已加载/i);
});

test("S3 级别、来源、时间与仅 WARN+ 仍可用", async () => {
  const controls = {
    logLevelSel: { value: "ALL" }, logSourceSel: { value: "SYNC" }, logRangeSel: { value: "today" },
  };
  const queries = [];
  const run = new Function("el", "call", [
    'let warnPlus = false, rendered = 0, logFollowPaused = false, lastSeenLogTs = 0, lastSeenLogId = "";',
    'function renderLogStream(){ rendered++; }',
    ...["logLevelPass", "toggleWarnPlus", "logRangeSince", "pollLog"].map(fnSource),
    "return {logLevelPass, toggleWarnPlus, pollLog, get rendered(){return rendered;}};",
  ].join("\n"))(id => controls[id], async q => { queries.push(new URL(q, "https://example.invalid/").searchParams); return { success: false }; });
  const info = rec({ l: "INFO" }), warn = rec({ l: "WARN" }), error = rec({ l: "ERROR" });
  assert.equal(run.logLevelPass(info), true);
  controls.logLevelSel.value = "ERROR";
  assert.equal(run.logLevelPass(warn), false);
  assert.equal(run.logLevelPass(error), true);
  run.toggleWarnPlus();
  assert.equal(controls.logLevelSel.value, "WARN+");
  assert.equal(run.logLevelPass(info), false);
  assert.equal(run.logLevelPass(warn), true);
  run.toggleWarnPlus();
  assert.equal(run.logLevelPass(info), true);
  assert.equal(run.rendered, 2);
  await run.pollLog();
  assert.equal(queries[0].get("source"), "SYNC");
  const since = new Date(queries[0].get("since"));
  assert.ok(Number.isFinite(since.getTime()) && since.getHours() === 0 && since.getMinutes() === 0);
  controls.logSourceSel.value = ""; controls.logRangeSel.value = "all";
  await run.pollLog();
  assert.equal(queries[1].has("source"), false);
  assert.equal(queries[1].has("since"), false);
});
