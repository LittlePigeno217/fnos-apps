"use strict";

/**
 * 日志页：加载失败与「真没数据」必须区分，并提供临时自检行（请求地址/状态/条数）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("失败态与空态文案分离，且有重试按钮", () => {
  assert.ok(HTML.includes("日志加载失败"), "失败时必须有明确文案");
  assert.ok(HTML.includes("加载失败，详见上方提示"), "空态不能把失败说成没有日志");
  assert.ok(HTML.includes('id="logRetryBtn"'), "失败时要能重试");
  assert.ok(HTML.includes("logLoadFailed"), "需要有失败标记，避免空态误用「还没有日志」");
});

test("临时自检：展示请求地址、状态码、返回条数", () => {
  assert.ok(HTML.includes('id="logSelfCheck"'), "页面要有自检行");
  assert.ok(HTML.includes("自检：最近一次请求"), "自检行文案要在");
  assert.ok(HTML.includes("__net"), "call() 必须回传状态码与地址");
  assert.ok(HTML.includes("状态 "), "自检要显示状态码");
  assert.ok(HTML.includes("条 · 耗时"), "自检要显示返回条数与耗时");
});

