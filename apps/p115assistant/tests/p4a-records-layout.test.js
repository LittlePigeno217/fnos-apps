"use strict";

/**
 * 方案 A：记录页时间线单流（替代原上下分区断言）。
 *
 *   A1 无子页签
 *   A2 只有单一时间线容器，不再有 history/log 两块
 *   A3 时间线独立滚动 + 矮屏断点
 *   A4 toolbar 在时间线之前
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function recordsSection() {
  const start = html.indexOf('<section id="tab-records"');
  assert.ok(start >= 0);
  return html.slice(start, html.indexOf("</section>", start));
}

test("A1 #tab-records 内无子页签", () => {
  const section = recordsSection();
  assert.equal(section.includes('class="subtab'), false);
  assert.equal(section.includes("data-subtab"), false);
  assert.equal(section.includes('role="tablist"'), false);
});

test("A2 只有单一时间线容器", () => {
  const section = recordsSection();
  assert.ok(section.includes('id="recordsTimeline"'));
  assert.equal(section.includes('id="records-history"'), false);
  assert.equal(section.includes('id="records-log"'), false);
});

test("A3 时间线独立滚动 + 矮屏断点", () => {
  assert.match(html, /\.records-timeline\s*\{[^}]*overflow-y:\s*auto/);
  assert.match(html, /\.records-timeline\s*\{[^}]*overflow-y:\s*auto/);
  assert.match(html, /\.log-list-wrap\s*\{[^}]*flex:\s*1 1 auto/);
  const mediaAt = html.indexOf("@media (max-height: 820px)");
  assert.ok(mediaAt >= 0);
  assert.ok(html.slice(mediaAt, mediaAt + 400).includes(".records-timeline"));
});

test("A4 toolbar 在时间线之前", () => {
  const section = recordsSection();
  assert.ok(section.indexOf("logLoadedNote") > 0);
  assert.ok(section.indexOf("logLoadedNote") < section.indexOf("recordsTimeline"));
});
