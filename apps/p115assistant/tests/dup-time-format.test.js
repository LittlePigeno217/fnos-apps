"use strict";

/**
 * 查重页时间口径：今天「14:32」、今年更早「MM-DD HH:MM」、跨年「YYYY-MM-DD HH:MM」。
 *
 * 运行：node --test tests/dup-time-format.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

/** 固定「当前时间」到 2026-12-09 15:00，避免测试随真实时间漂移 */
const NOW = new Date(2026, 11, 9, 15, 0, 0);

function loadFmt() {
  const start = html.indexOf("function fmtDupWhen(ms)");
  const end = html.indexOf("function fmtDupTime(ms)");
  assert.ok(start > 0 && end > start, "找不到 fmtDupWhen 源码");
  const src = html.slice(start, end);
  function FakeDate(a, b, c, d, e, f) {
    if (arguments.length === 0) return new Date(NOW.getTime());
    if (arguments.length === 1) return new Date(a);
    return new Date(a, b, c, d, e, f);
  }
  FakeDate.now = () => NOW.getTime();
  const sandbox ={  Date: FakeDate };
  vm.createContext(sandbox);
  vm.runInContext(src + "\nthis.fmtDupWhen = fmtDupWhen;", sandbox);
  return sandbox.fmtDupWhen;
}

const fmt = loadFmt();

test("T1 今天的记录只显示时分", () => {
  assert.equal(fmt(new Date(2026, 11, 9, 14, 32).getTime()), "14:32");
  assert.equal(fmt(new Date(2026, 11, 9, 0, 5).getTime()), "00:05");
});

test("T2 今年更早的显示 MM-DD HH:MM", () => {
  assert.equal(fmt(new Date(2026, 11, 8, 14, 32).getTime()), "12-08 14:32");
  assert.equal(fmt(new Date(2026, 0, 3, 9, 7).getTime()), "01-03 09:07");
});

test("T3 跨年带年份", () => {
  assert.equal(fmt(new Date(2025, 11, 31, 23, 59).getTime()), "2025-12-31 23:59");
  assert.equal(fmt(new Date(2024, 5, 1, 6, 0).getTime()), "2024-06-01 06:00");
});

test("T4 空值与非数字返回破折号", () => {
  assert.equal(fmt(0), "—");
  assert.equal(fmt(null), "—");
  assert.equal(fmt(NaN), "—");
});

test("T5 查重页所有时间显示都走同一口径", () => {
  assert.match(html, /function fmtDupTime\(ms\)\{\s*return fmtDupWhen\(ms\);\s*\}/, "fmtDupTime 应委托 fmtDupWhen");
  assert.doesNotMatch(html, /toLocaleTimeString\(\)/, "队列历史不应再用 toLocaleTimeString（只有时分）");
  const queueRow = html.slice(html.indexOf("function dupQueueRow("), html.indexOf("function renderDupQueue("));
  assert.match(queueRow, /fmtDupWhen\(Date\.parse\(it\.at\)\)/, "队列历史用统一格式");
});
