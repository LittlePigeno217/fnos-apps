"use strict";

/**
 * 方案 A：记录页时间线单流。
 *
 *   T1 单一时间线容器（无上下两块）
 *   T2 同 taskId 聚合到一组，组头为任务事件
 *   T3 taskId=null 进入「未关联」组且不丢弃
 *   T4 组内日志默认折叠，可展开
 *   T5 加载更早/更多仍可追加（双侧游标）
 *   T6 ui-tokens 6/6（新样式只用既有令牌）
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

test("T1 单一时间线容器，无上下分区", () => {
  const start = html.indexOf('<section id="tab-records"');
  const section = html.slice(start, html.indexOf("</section>", start));
  assert.ok(section.includes('id="recordsTimeline"'));
  assert.equal(section.includes('id="records-history"'), false);
  assert.equal(section.includes('id="records-log"'), false);
  assert.equal(section.includes("子页签"), false);
});

test("T2 同 taskId 聚合，组头为任务事件", () => {
  const build = new Function(fnSource("buildTimelineGroups") + "\nreturn buildTimelineGroups;")();
  const items = [
    { id: "task-1", taskId: "job1", kind: "task", _ts: 100, ok: true, status: "ok", title: "上传扫描", type: "upload", counts: { added: 2, errors: 0 } },
    { id: "log-1", taskId: "job1", kind: "log", _ts: 101, x: "日志 1", l: "INFO" },
    { id: "log-2", taskId: "job1", kind: "log", _ts: 102, x: "日志 2", l: "WARN" },
  ];
  const groups = build(items);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].taskId, "job1");
  assert.equal(groups[0].items.length, 3);
  assert.equal(groups[0].header.id, "task-1");
  assert.equal(groups[0].fail, false);
});

test("T3 taskId=null 进入未关联组且不丢弃", () => {
  const build = new Function(fnSource("buildTimelineGroups") + "\nreturn buildTimelineGroups;")();
  const items = [
    { id: "u1", taskId: null, kind: "log", _ts: 10, x: "旧记录 1", l: "INFO" },
    { id: "u2", taskId: null, kind: "task", _ts: 11, ok: false, status: "failed", title: "旧任务", type: "strm" },
  ];
  const groups = build(items);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].key, "__unassigned__");
  assert.equal(groups[0].unassigned, true);
  assert.equal(groups[0].items.length, 2);
  assert.equal(groups[0].fail, true);
});

test("T4 组内日志默认折叠，可展开", () => {
  const group = fnSource("timelineGroupHtml");
  assert.match(group, /tl-logs"' \+ \(open \? '' : ' hidden'\)/);
  assert.match(group, /timelineExpanded\.has\(g\.key\)/);
  const toggle = fnSource("toggleTimelineGroup");
  assert.match(toggle, /timelineExpanded\.add\(key\)/);
  assert.match(toggle, /timelineExpanded\.delete\(key\)/);
});

test("T5 加载更早/更多仍走 before/cursor 并追加", () => {
  const earlier = fnSource("loadEarlierLogs");
  assert.match(earlier, /before="\s*\+\s*encodeURIComponent\(first\.id\)/);
  assert.match(earlier, /logLoaded\s*=\s*mergeLogItems\(older,\s*logLoaded\)/);
  assert.match(earlier, /renderTimeline\(\)/);

  const more = fnSource("loadMoreHistory");
  assert.match(more, /cursor="\s*\+\s*encodeURIComponent\(historyCursor\)/);
  assert.match(more, /historyAll\s*=\s*historyAll\.concat\(more\)/);
  assert.match(more, /renderTimeline\(\)/);
});

test("T6 新样式只用既有令牌（ui-tokens 6/6）", () => {
  const start = html.indexOf(".records-timeline {");
  const end = html.indexOf("/* ---------- 历史 ----------", start);
  const css = html.slice(start, end);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(css), false);
  assert.equal(/rgba?\(/.test(css), false);
  assert.ok(css.includes("var(--card)"));
  assert.ok(css.includes("var(--border)"));
});

test("T7 150 组首屏取最后 120 组（含最新）", () => {
  assert.match(fnSource("renderTimeline"), /groups\.slice\(start\)/);
  const build = new Function(fnSource("buildTimelineGroups") + "\nreturn buildTimelineGroups;")();
  const items = Array.from({ length: 150 }, (_, i) => ({
    id: "task-" + i, taskId: "t" + i, kind: "task", _ts: i, ok: true, status: "ok", title: "任务 " + i, type: "upload",
  }));
  const groups = build(items);
  const visible = groups.slice(-120);
  assert.equal(visible.length, 120);
  assert.equal(visible[0].taskId, "t30", "应丢弃最早 30 组");
  assert.equal(visible[119].taskId, "t149", "必须包含最新一组");
});

test("T8 null taskId 的任务事件不设组头且不被吞", () => {
  assert.match(fnSource("buildTimelineGroups"), /g\.header = g\.unassigned \? null/);
  const build = new Function(fnSource("buildTimelineGroups") + "\nreturn buildTimelineGroups;")();
  const items = [{ id: "u1", taskId: null, kind: "task", _ts: 1, ok: false, status: "failed", title: "旧任务", type: "strm" }];
  const groups = build(items);
  assert.equal(groups[0].header, null);
  assert.equal(groups[0].items.length, 1);
  assert.equal(groups[0].items[0].id, "u1");
  assert.match(fnSource("timelineGroupHtml"), /x\.kind === "task" \? "history" : "log"/);
});

test("T9 仅失败过滤口径", () => {
  const fail = new Function(fnSource("isTimelineFail") + "\nreturn isTimelineFail;")();
  assert.equal(fail({ kind: "task", status: "failed", ok: false }), true);
  assert.equal(fail({ kind: "task", status: "ok", ok: true }), false);
  assert.equal(fail({ kind: "log", status: "unknown", l: "INFO", x: "上游限流 429" }), true);
  assert.equal(fail({ kind: "log", status: "unknown", event: "RISK_TRIGGERED" }), true);
  assert.match(fnSource("toggleTimelineFailFilter"), /timelineFailedOnly = !timelineFailedOnly/);
  assert.ok(html.includes('id="timelineFailBtn"'));
});

test("T9b 日志 status=unknown 不算失败，ERROR 才算", () => {
  const fail = new Function(fnSource("isTimelineFail") + "\nreturn isTimelineFail;")();
  assert.equal(fail({ kind: "log", status: "unknown", l: "INFO" }), false);
  assert.equal(fail({ kind: "log", status: "unknown", l: "ERROR" }), true);
  assert.equal(fail({ kind: "task", status: "unknown", ok: true }), false);
});

test("T10 加载更早后窗口前移，含新增更早组", () => {
  const startFn = new Function(
    "TIMELINE_RENDER_LIMIT", "TIMELINE_RENDER_HARD_CAP",
    fnSource("timelineWindowStart") + "\nreturn timelineWindowStart;"
  )(120, 400);
  const before = Array.from({ length: 150 }, (_, i) => "g" + i);
  const initialStart = startFn(before.length, null);
  const initial = before.slice(initialStart);
  assert.equal(initial[0], "g30");
  assert.equal(initial[initial.length - 1], "g149");

  // 30 个更早组 old0…old29 前插，latest 仍是 g149。
  const afterKeys = Array.from({ length: 30 }, (_, i) => "old" + i).concat(before);
  const afterStart = startFn(afterKeys.length, Math.max(0, initialStart - 30));
  const visible = afterKeys.slice(afterStart);
  assert.ok(visible.includes("old0"), "新增更早组必须在 DOM 窗口内");
  assert.ok(visible.includes("g149"), "最新组必须仍在 DOM 窗口内");
  assert.ok(visible.length <= 400, "总渲染组数不超过硬顶");
});

test("T10b 加载更早前后最后一组 key 不变", () => {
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
  assert.equal(firstLast, afterLast);
});
