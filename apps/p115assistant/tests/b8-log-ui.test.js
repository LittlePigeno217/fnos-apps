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
  assert.ok(HTML.includes("日志加载失败，原因见上方提示"), "空态不能把失败说成没有日志");
  assert.ok(HTML.includes('id="logRetryBtn"'), "失败时要能重试");
  assert.ok(HTML.includes("logLoadFailed"), "需要有失败标记，避免空态误用「还没有日志」");
});

test("临时自检已移除：页面不再展示请求地址/状态码/条数", () => {
  assert.equal(HTML.includes('id="logSelfCheck"'), false, "自检行已删除");
  assert.equal(HTML.includes("自检：最近一次请求"), false, "自检文案已删除");
  assert.ok(HTML.includes("__net"), "call() 仍要回传状态码与地址（仅用于失败提示）");
});

