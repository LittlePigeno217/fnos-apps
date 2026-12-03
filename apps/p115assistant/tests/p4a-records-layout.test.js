"use strict";

/**
 * 批 4a：记录页上下分区布局（源码 + 结构断言）。
 *
 *   A1 #tab-records 内不再有子页签元素/切换属性
 *   A2 #records-history 与 #records-log 同时存在，且无互斥隐藏
 *   A3 DOM 顺序：历史在前、日志在后
 *   A4 两区各自有独立滚动样式
 *
 * 运行：node --test tests/p4a-records-layout.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function recordsSection() {
  const start = html.indexOf('<section id="tab-records"');
  assert.ok(start >= 0, "必须存在 #tab-records");
  const end = html.indexOf("</section>", start);
  assert.ok(end > start, "#tab-records 必须有闭合标签");
  return html.slice(start, end);
}

test("A1 #tab-records 内不再存在子页签切换元素", () => {
  const section = recordsSection();
  assert.equal(section.includes('class="subtab'), false, "不得保留 subtab 按钮");
  assert.equal(section.includes("data-subtab"), false, "不得保留 data-subtab 切换属性");
  assert.equal(section.includes('role="tablist"'), false, "不得保留 tablist");
  assert.equal(section.includes('id="recordsHint"'), false, "子页签提示条应移除");
});

test("A2 历史区与日志区同时存在，且无互斥隐藏", () => {
  const section = recordsSection();
  assert.ok(section.includes('id="records-history"'), "缺少 #records-history");
  assert.ok(section.includes('id="records-log"'), "缺少 #records-log");
  assert.equal(/id="records-history"[^>]*\bhidden\b/.test(section), false, "历史区不得默认隐藏");
  assert.equal(/id="records-log"[^>]*\bhidden\b/.test(section), false, "日志区不得默认隐藏");

  // 旧的互斥切换逻辑必须消失：不再按 recordsTab 改 hidden，也不再调用 selectRecordsTab。
  assert.equal(html.includes("selectRecordsTab"), false, "不得保留子页签切换函数");
  assert.equal(/\.hidden\s*=\s*recordsTab/.test(html), false, "不得保留互斥 hidden 切换");
  assert.equal(html.includes("recordsTab"), false, "不得保留 recordsTab 状态");
});

test("A3 DOM 顺序为历史在前、日志在后", () => {
  const section = recordsSection();
  const history = section.indexOf('id="records-history"');
  const log = section.indexOf('id="records-log"');
  assert.ok(history >= 0 && log >= 0);
  assert.ok(history < log, "历史区必须位于日志区之前");
});

test("A4 两区各自拥有独立滚动样式", () => {
  assert.match(html, /#records-history\s*\{[^}]*overflow-y:\s*auto/, "历史区需自身滚动");
  assert.match(html, /#records-history\s*\{[^}]*max-height:/, "历史区需限制高度");
  assert.match(html, /\.term-body\s*\{[^}]*overflow:\s*auto/, "日志终端需自身滚动");
  assert.match(html, /#records-log\s*\{[^}]*min-height:\s*320px/, "日志区需占据剩余空间");
});
