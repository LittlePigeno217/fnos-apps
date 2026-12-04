"use strict";

/**
 * N1 极简任务流。
 *
 *   E1 任务行字段（时间/类型/结果/计数/耗时）
 *   E2 点任务行展开/收起该 taskId 日志
 *   E3 null taskId 的系统事件仍出现
 *   E4 legacy 迁移记录被前端过滤
 *   E5 空态文案
 *   E6 加载更早后尾部仍是最新（窗口护栏）
 *   E7 ui-tokens 6/6（新样式只用既有令牌）
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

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

test("E1 任务行含时间/类型/结果/计数/耗时", () => {
  const row = fnSource("taskFlowRowHtml");
  for (const cls of ["tf-time", "tf-type", "tf-title", "tf-status", "tf-counts", "tf-dur"]) {
    assert.ok(row.includes(cls), "缺少 " + cls);
  }
  const counts = fnSource("taskCountsText");
  assert.match(counts, /added/);
  assert.match(counts, /updated/);
  assert.match(counts, /removed/);
  assert.match(counts, /skipped/);
  assert.match(counts, /errors/);
  assert.match(fnSource("taskDurationText"), /durationMs|ms/);
});

test("E2 点任务行展开日志，再点收起", () => {
  const toggle = fnSource("toggleTaskFlow");
  assert.match(toggle, /taskExpanded\.delete\(key\)/);
  assert.match(toggle, /taskExpanded\.add\(key\)/);
  assert.match(toggle, /records\?scope=log&limit=2000&taskId=/);
  assert.match(toggle, /taskLogCache\.set\(taskId/);
  assert.match(toggle, /renderTimeline\(\)/);
});

test("E3 null taskId 的系统事件不消失", () => {
  const entries = new Function("timelineRecords", "isLegacyRecord", fnSource("taskFlowEntries") + "\nreturn taskFlowEntries;")(
    () => [{ id: "c1", taskId: null, kind: "task", event: "CHECKIN_OK", _ts: 10, title: "签到完成" }],
    () => false
  )();
  assert.equal(entries.length, 1);
  assert.equal(entries[0].type, "system");
  assert.equal(entries[0].rec.event, "CHECKIN_OK");
  const row = fnSource("taskFlowRowHtml");
  assert.match(row, /"系统事件"/);
  assert.match(row, /tf-system/);
});

test("E4 legacy 记录被过滤", () => {
  const legacy = new Function(fnSource("isLegacyRecord") + "\nreturn isLegacyRecord;")();
  assert.equal(legacy({ originId: "legacy-h-1", id: "x" }), true);
  assert.equal(legacy({ originId: "history:1", id: "1796394086487-m1" }), true);
  assert.equal(legacy({ originId: "log:1", id: "1796394086488-m2" }), true);
  assert.equal(legacy({ originId: undefined, id: "1796394086487-m1" }), false, "新记录不得被误伤");
  assert.equal(legacy({ originId: "task:1", id: "t-1" }), false);
  assert.match(fnSource("taskFlowEntries"), /filter\(x => !isLegacyRecord\(x\)\)/);

  // 直接复用真实谓词，验证旧记录被排除、新记录保留。
  const entries = new Function("timelineRecords", "isLegacyRecord", fnSource("taskFlowEntries") + "\nreturn taskFlowEntries;")(
    () => [
      { id: "1796394086487-m1", originId: "history:1", taskId: null, kind: "task", _ts: 1, title: "旧任务" },
      { id: "1796394086487-m1", originId: undefined, taskId: null, kind: "task", _ts: 2, title: "新任务" },
    ],
    legacy
  )();
  assert.equal(entries.length, 1);
  assert.equal(entries[0].rec.title, "新任务");
});

test("E5 空态文案与起始时间", () => {
  const render = fnSource("renderTimeline");
  assert.ok(render.includes("本页只显示新记录；更早的历史与日志仍在数据目录中，不再在此展示"));
  assert.match(render, /当前记录起始/);
});

test("E6 加载更早后尾部仍是最新", () => {
  const startFn = new Function(
    "TIMELINE_RENDER_LIMIT", "TIMELINE_RENDER_HARD_CAP",
    fnSource("timelineWindowStart") + "\nreturn timelineWindowStart;"
  )(120, 400);
  const before = Array.from({ length: 150 }, (_, i) => "g" + i);
  const firstLast = before.slice(startFn(before.length, null)).pop();
  const after = Array.from({ length: 30 }, (_, i) => "old" + i).concat(before);
  const afterLast = after.slice(startFn(after.length, 0)).pop();
  assert.equal(firstLast, "g149");
  assert.equal(afterLast, "g149");
  assert.match(fnSource("renderTimeline"), /groups\.slice\(start\)|entries\.slice\(start\)/);
});

test("E7 新样式只用既有令牌（ui-tokens 6/6）", () => {
  const start = html.indexOf(".records-timeline {");
  const end = html.indexOf("/* ---------- 历史 ----------", start);
  const css = html.slice(start, end);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(css), false);
  assert.equal(/rgba?\(/.test(css), false);
  assert.ok(css.includes("var(--card)"));
  assert.ok(css.includes("var(--border)"));
});

test("P1 同一 taskId 只出一行，日志不单独成行", () => {
  const entriesFn = new Function("timelineRecords", "isLegacyRecord", fnSource("taskFlowEntries") + "\nreturn taskFlowEntries;")(
    () => [
      { id: "task-1", taskId: "job1", kind: "task", _ts: 100, title: "任务", status: "ok", ok: true },
      { id: "log-1", taskId: "job1", kind: "log", _ts: 101, x: "日志 1", l: "INFO" },
      { id: "log-2", taskId: "job1", kind: "log", _ts: 102, x: "日志 2", l: "WARN" },
    ],
    () => false
  );
  const entries = entriesFn();
  assert.equal(entries.length, 1);
  assert.equal(entries[0].type, "task");
  assert.equal(entries[0].taskId, "job1");
  assert.equal(entries[0].rec.id, "task-1");
});

test("P2 系统事件正文真渲染", () => {
  const rowFn = new Function(
    "HISTORY_TYPES", "histDateKey", "histHm", "histMdHm", "timelineStatusText", "taskCountsText",
    "taskDurationText", "isTimelineFail", "taskExpanded", "taskLogLoading", "taskLogCache",
    "taskLogsHtml", "recordLineHtml", "esc", "escAttr", "LOG_MAX_ROWS",
    fnSource("taskFlowRowHtml") + "\nreturn taskFlowRowHtml;"
  )(
    {}, () => "d", () => "12:00", () => "12-01 12:00", () => "成功", () => "",
    () => "", () => false, new Set(), new Set(), new Map(),
    () => "", () => '<span class="line">签到正文</span>', (s) => s, (s) => s, 300
  );
  const htmlOut = rowFn({
    key: "sys:c1",
    type: "system",
    rec: { id: "c1", taskId: null, kind: "task", event: "CHECKIN_OK", _ts: Date.now(), title: "签到完成", x: "签到成功", l: "INFO" },
  });
  assert.ok(htmlOut.includes("系统事件"));
  assert.ok(htmlOut.includes("签到完成"));
  assert.ok(htmlOut.includes("12:00"));
  assert.ok(htmlOut.includes("签到正文"));
});
