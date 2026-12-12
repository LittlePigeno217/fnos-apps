"use strict";

/**
 * 日志渲染 bug 回归：接口返回有数据，但页面显示 0 条。
 * 三种会造成「2000 → 0」的数据，修完后都必须渲染出内容。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

// 抽出页面里的日志渲染区块（与线上跑的是同一段代码）
const start = HTML.indexOf("let logLoaded = [];");
const end = HTML.indexOf("async function clearLogs()", start);
assert.ok(start > 0 && end > start, "日志渲染区块没找到");
const REGION = HTML.slice(start, end);

function makeEnv(items) {
  const store = new Map();
  const el = (id) => {
    if (!store.has(id)) {
      store.set(id, {
        id, hidden: false, value: "", textContent: "", innerHTML: "",
        scrollTop: 0, scrollHeight: 0, clientHeight: 0, children: [], dataset: {},
        classList: { add() {}, remove() {} },
        style: {}, setAttribute() {},
        appendChild() {}, insertAdjacentHTML() {}, addEventListener() {},
        get firstElementChild() { return null; }, removeChild() {},
      });
    }
    return store.get(id);
  };
  el("logLevelSel").value = "ALL";
  el("logRangeSel").value = "all";
  el("logSourceSel").value = "";
  el("tab-records").hidden = false;
  const payload = { success: true, data: { items } };
  const factory = new Function("el", "call", "escapeHtml", "esc", "histDateKey", "logNow", "logFollowNext",
    REGION + "\nreturn { pollLog, loaded: () => logLoaded, stats: () => logLastStats, includeLegacy: () => logIncludeLegacy, hideLegacyForTest: () => { logIncludeLegacy = false; } };");
  const api = factory(
    el,
    async () => payload,
    (s) => String(s),
    (s) => String(s),
    (ts) => String(ts),
    () => Date.now(),
    (prev, gap) => (gap > 40 ? true : prev)
  );
  return { api, el, payload };
}

function record(id, ts, level, source, message, extra) {
  return Object.assign({
    id, ts, level, source, message,
    legacy: { t: "12:00:00", l: level, y: source, x: message },
  }, extra || {});
}

function baseItems() {
  return [
    record("1797000000000-1", "2026-12-11T00:00:00.000Z", "INFO", "STRM", "第一条"),
    record("1797000000000-2", "2026-12-11T00:01:00.000Z", "WARN", "UPLOAD", "第二条"),
    record("1797000000000-3", "2026-12-11T00:02:00.000Z", "ERROR", "SYSTEM", "第三条"),
  ];
}

test("正常数据：渲染出 3 条", async () => {
  const { api, el, payload } = makeEnv(baseItems());
  await api.pollLog();
  assert.equal(api.loaded().length, 3);
  assert.equal(el("logLoadedNote").textContent, "已加载 3 条");
});

test("条目缺 id：不再整批丢弃（这就是 2000 → 0 的成因之一）", async () => {
  const items = baseItems().map((it) => { const c = Object.assign({}, it); delete c.id; return c; });
  const { api } = makeEnv(items);
  await api.pollLog();
  assert.equal(api.loaded().length, 3, "缺 id 也要能显示");
  const ids = api.loaded().map((x) => x.id);
  assert.equal(new Set(ids).size, 3, "补出来的 id 要互不相同");
  assert.ok(ids.every((id) => /^auto-/.test(id)), "补的 id 用 auto- 前缀，便于识别");
});

test("全是升级导入的历史记录：兜底显示，不再显示成 0 条", async () => {
  const items = baseItems().map((it, i) => Object.assign({}, it, { originId: "history:" + i }));
  const { api, el } = makeEnv(items);
  await api.pollLog();
  assert.equal(api.includeLegacy(), true, "全是历史记录时要兜底显示");
  assert.equal(api.loaded().length, 3, "兜底后不能还是 0 条");
  assert.match(el("logLoadedNote").textContent, /含升级导入的历史记录/, "要说明这些是导入记录");
});

test("空状态：过滤后为 0 但原始不为 0 时说明是历史导入记录", async () => {
  // 全部是 INFO 的历史记录：筛 ERROR 后必然为 0
  const items = [
    record("1797000000000-1", "2026-12-11T00:00:00.000Z", "INFO", "STRM", "历史一", { originId: "history:1" }),
    record("1797000000000-2", "2026-12-11T00:01:00.000Z", "INFO", "UPLOAD", "历史二", { originId: "history:2" }),
  ];
  const { api, el } = makeEnv(items);
  el("logLevelSel").value = "ERROR";
  await api.pollLog();
  const empty = el("timelineEmpty");
  assert.equal(empty.hidden, false, "无数据可显示时空状态要露出来");
  assert.match(empty.textContent, /都是升级时导入的历史记录/, "不能再说「还没有日志」：" + empty.textContent);
});

test("历史记录仍被识别并过滤（自检行已删除）", async () => {
  const items = baseItems();
  items[0].originId = "history:1";
  const { api, el } = makeEnv(items);
  await api.pollLog();
  assert.equal(HTML.includes('id="logSelfCheck"'), false, "自检行已删除");
  const rows = el("recordsTimeline").innerHTML || "";
  assert.equal(/history:1/.test(rows), false, "历史导入记录不显示在运行日志里");
});

