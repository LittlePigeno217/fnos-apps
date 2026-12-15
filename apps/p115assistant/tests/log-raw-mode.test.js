"use strict";

/**
 * 日志页回归「原始日志」：
 * D1 日志行无点展开详情入口；D2 日志页内无查重入口；D3 既有日志能力保持。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function sliceBetween(startToken, endToken){
  const start = html.indexOf(startToken);
  assert.notEqual(start, -1, "缺少起点：" + startToken);
  const end = html.indexOf(endToken, start);
  assert.notEqual(end, -1, "缺少终点：" + endToken);
  return html.slice(start, end);
}

test("D1 日志行无可点的详情入口", () => {
  assert.equal(html.includes("data-detail"), false, "不得存在 data-detail 详情入口");
  assert.equal(html.includes("toggleLogJson"), false, "不得存在详情切换函数");
  assert.equal(html.includes("expandedRows"), false, "不得保留展开状态");
  assert.equal(html.includes("ls-json"), false, "不得保留 JSON 详情面板样式");

  const fn = sliceBetween("function logLineHtml(rec, prev){", "function logScrollAfterAppend");
  assert.equal(fn.includes("onclick"), false, "日志行不得绑定点处理");
  assert.equal(fn.includes("data-id"), false, "日志行不得暴露详情定位属性");
  assert.equal(fn.includes("JSON.stringify"), false, "日志行不得渲染 JSON 详情");

  const css = sliceBetween(".ls-line {\n", "\n  }\n");
  assert.match(html, /\.ls-line\.expanded/, "允许展开全文（点按行切换），但不是详情入口");
  assert.match(html, /closest\("\.ls-line"\)/, "点击行为委托到行本身，不新增详情按钮");
  assert.equal(html.includes(".ls-line:hover"), false, "日志行不应保留 hover 交互反馈");
});

test("D2 日志页内不存在查重入口", () => {
  assert.equal(html.includes("gotoDupTab"), false, "不得存在 gotoDupTab 调用或定义");
  const records = sliceBetween('id="tab-records"', 'id="logLevelSel"');
  // 日志重设计后，来源筛选里有「查重」标签（data-v="DUP"），那是日志分类筛选，
  // 不是跳转到查重页 / 触发查重扫描的入口，应放行。这里只守「查重功能入口」。
  assert.equal(records.includes("查重扫描"), false, "日志页不得出现查重扫描按钮");
  assert.equal(records.includes('data-tab="dup"'), false, "日志页不得内嵌跳转查重页的按钮");
  assert.equal(records.includes("dupScanBtn"), false, "日志页不得触发查重扫描");
  assert.ok(html.includes('data-tab="dup"'), "顶部查重导航应保留");
  assert.ok(html.includes('id="tab-dup"'), "独立查重页应保留");
});

test("D3 跟随/刻度/筛选/清空等既有能力保持", () => {
  const markers = [
    "const LOG_STORE_LIMIT = 1500",
    "const LOG_LOOKBACK_LIMIT = 3000",
    "const LOG_FOLLOW_GAP = 40",
    "const LOG_FOLLOW_RESUME_GAP = 8",
    "function logFollowNext(paused, gap){",
    "function initLogFollow(){",
    "function toggleWarnPlus(){",
    "async function clearLogs(){",
    "async function loadEarlierLogs(){",
    "setInterval(pollLog, 4000)",
    'id="logLevelSel"',
    'id="logSourceSel"',
    'id="warnPlusBtn"',
    'id="clearLogsBtn"',
    'id="logEarlierBtn"',
    "grid-template-columns: var(--log-grid)",
    'class="ls-hour"',
  ];
  for (const m of markers){
    assert.ok(html.includes(m), "保留项缺失：" + m);
  }
  const row = sliceBetween("function recordLineHtml(rec, variant, opts){", "function escapeHtml");
  for (const cell of ["ls-time", "ls-level", "ls-src", "ls-msg"]){
    assert.ok(row.includes(cell), "四列单元格缺失：" + cell);
  }
});
