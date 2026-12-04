"use strict";

/**
 * 批 4b 第 1 步：共用行渲染器 recordLineHtml(rec, variant)。
 *
 *   B1 函数存在，接受 variant，且有 history/log 两个分支
 *   B2 历史区与日志区都调用同一函数，histItemHtml 只能做薄包装，logLineHtml 独立实现已移除
 *   B3 滚底只在 enterRecords 进入路径，pollLog 内不再强制滚底
 *   B4 ui-tokens 仍 6/6（外部执行确认颜色未动）
 *
 * 运行：node --test tests/p4b1-record-line.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const DIR = path.join(__dirname, "..");
const UI = path.join(DIR, "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function fnSource(name) {
  const start = html.indexOf("function " + name + "(");
  assert.ok(start >= 0, "缺少函数 " + name);
  const rest = html.slice(start);
  const next = rest.slice(1).search(/\n(?:async )?function |\n\/\* ----/);
  return next >= 0 ? rest.slice(0, next + 1) : rest;
}

test("B1 recordLineHtml 存在且按 variant 分支", () => {
  const src = fnSource("recordLineHtml");
  assert.match(src, /function recordLineHtml\(rec,\s*variant/);
  assert.ok(src.includes('variant === "log"'), "缺少 log 分支");
  assert.ok(src.includes('variant === "history"'), "缺少 history 分支");
});

test("B2 历史区与日志区共用 recordLineHtml，旧独立渲染器已移除", () => {
  const calls = (html.match(/recordLineHtml\(/g) || []).length - 1; // 去掉函数定义
  assert.ok(calls >= 2, "两区都必须调用同一渲染器，实际调用 " + calls);
  assert.ok(/recordLineHtml\([^)]*,\s*"log"/.test(html), "日志区必须调用 variant=log");
  assert.ok(/recordLineHtml\([^)]*,\s*"history"/.test(html), "历史区必须调用 variant=history");
  // histItemHtml 已删除（4b-2b 清理）或仅允许薄包装，不得保留独立渲染。
  if (html.includes("function histItemHtml")) {
    const hist = fnSource("histItemHtml");
    assert.ok(hist.includes("return recordLineHtml("), "histItemHtml 只能是薄包装");
    assert.equal(/histTypeTag\(|histBadge\(/.test(hist), false, "薄包装不得重复渲染逻辑");
  }
  assert.equal(html.includes("function logLineHtml"), false, "旧 logLineHtml 独立实现必须移除");
});

test("B3 自动滚底只在 enterRecords，不在 pollLog", () => {
  const enter = fnSource("enterRecords");
  const poll = fnSource("pollLog");
  assert.ok(/scrollTop\s*=\s*[^;]*scrollHeight/.test(enter), "进入记录页必须滚到底部");
  assert.ok(enter.includes("await pollLog()"), "必须先拉日志再滚底");
  assert.equal(/scrollTop\s*=/.test(poll), false, "轮询不得强制滚底");
});

test("B4 颜色令牌未动（ui-tokens 外部跑 6/6）", () => {
  // 只锁定 :root 的令牌集合（不改值就不会误报）；值仍由 ui-tokens 6/6 校验。
  const start = html.indexOf(":root");
  const end = html.indexOf("}", start) + 1;
  const rootBlock = html.slice(start, end);
  const names = Array.from(new Set(Array.from(rootBlock.matchAll(/(--[a-zA-Z0-9-]+)\s*:/g)).map((m) => m[1]))).sort();
  assert.deepEqual(names, [
    "--accent", "--accent-active", "--accent-deep", "--accent-soft", "--accent-strong", "--accent-text",
    "--bg", "--border", "--border-hover", "--border-strong", "--card", "--danger", "--err", "--focus",
    "--font-mono", "--font-ui", "--hover", "--ink", "--log-error", "--log-head", "--log-info", "--log-time",
    "--log-type", "--log-warn", "--mono", "--muted", "--ok", "--ok-border", "--ok-glow", "--ok-text",
    "--on-accent", "--pad-x", "--placeholder", "--radius", "--radius-sm", "--scroll-thumb",
    "--scroll-thumb-hover", "--shadow", "--shadow-inset", "--shadow-pop", "--sidebar", "--surface",
    "--surface-active", "--term-bg", "--term-border", "--term-ink", "--term-muted", "--toast-bg",
    "--track", "--warn", "--warn-text",
  ]);

  // 新渲染器只复用既有日志色令牌，不引入字面色值。
  const src = fnSource("recordLineHtml");
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(src), false, "渲染器不得新增 hex 色值");
  assert.equal(/rgba?\(/.test(src), false, "渲染器不得新增 rgb 色值");
  for (const token of ["--log-error", "--log-warn", "--log-info", "--log-time", "--log-type"]) {
    assert.ok(html.includes("var(" + token + ")"), "缺少既有令牌 " + token);
  }
});
