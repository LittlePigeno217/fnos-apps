"use strict";

/**
 * P0-2 U1 · 界面终态文案真实性（源码结构断言，不启动浏览器）
 *
 *   T1 done/其它状态分支优先展示 job.message；message 为空时保留原「生成完成：…」
 *   T2 renderStrmJob 兜底分支遇未知终态不再显示「完成/成功/已生成」，改为中性「任务结束：…」
 *   T3 error/cancelled 仍归入已知终态、未被未知态兜底吞掉（error 分支继续读 job.message）
 *
 * 运行：node --test tests/p0-2-ui-message.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function sliceFunction(name, nextMarker) {
  const start = html.indexOf("function " + name + "(");
  const end = html.indexOf(nextMarker, start);
  assert.ok(start >= 0 && end > start, "找不到函数 " + name);
  return html.slice(start, end);
}

const summaryFn = sliceFunction("strmJobSummary", "function renderStrmJob(");
const renderFn = sliceFunction("renderStrmJob", "async function pollStrmJob(");

function fallbackBranch(source) {
  const m = source.match(/\} else if \(job\)\{[\s\S]*?\n  \}/);
  assert.ok(m, "找不到 renderStrmJob 的兜底分支");
  return m[0];
}
const fallback = fallbackBranch(renderFn);

test("T1 done/其它状态分支优先展示 job.message，message 为空时保留原文案", function () {
  // 必须先判断 job.message，再回落到旧文案
  assert.match(summaryFn, /if \(job\.message\) return/, "应优先判断 job.message（不能继续丢弃它）");
  assert.match(
    summaryFn,
    /return `生成完成：\$\{parts\.join\(" \/ "\)\}`;/,
    "message 为空时必须保留原「生成完成：新增 N …」文案（成功渲染逐字不变）"
  );
});

test("T2 兜底分支遇未知终态不再显示「完成/成功/已生成」，改为中性「任务结束」", function () {
  for (const word of ["完成", "成功", "已生成"]) {
    assert.equal(fallback.includes(word), false, "兜底分支不应出现「" + word + "」");
  }
  assert.ok(fallback.includes("任务结束"), "兜底分支应使用中性的「任务结束：…」");
  assert.match(fallback, /job\.message/, "有 message 时应带上 message");
  assert.match(fallback, /job\.state/, "无 message 时应带上 state，不能只给一句空话");
});

test("T3 error/cancelled 仍归入已知终态，未被未知态兜底吞掉", function () {
  // error 分支继续读 job.message
  assert.match(
    summaryFn,
    /job\.state === "error"\) return job\.message \|\| "STRM 生成失败"/,
    "error 分支应继续优先展示 job.message"
  );
  // 兜底分支必须显式枚举 done/error/cancelled，交给 strmJobSummary，
  // 而不是把一切非 queued/running 的状态都当未知态。
  assert.match(
    fallback,
    /job\.state === "done" \|\| job\.state === "error" \|\| job\.state === "cancelled"/,
    "兜底分支应显式区分已知终态，避免 canc/error 落入未知态文案"
  );
});
