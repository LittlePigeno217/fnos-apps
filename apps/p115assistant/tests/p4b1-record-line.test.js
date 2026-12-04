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
  assert.equal(src.includes('variant === "history"'), false, "N1 不再使用 history 分支");
});

test("B2 历史区与日志区共用 recordLineHtml，旧独立渲染器已移除", () => {
  const calls = (html.match(/recordLineHtml\(/g) || []).length - 1; // 去掉函数定义
  assert.ok(calls >= 1, "时间线日志必须调用同一渲染器，实际调用 " + calls);
  assert.ok(/recordLineHtml\([^)]*,\s*"log"/.test(html), "日志行必须复用同一渲染器");
  // histItemHtml 已删除（4b-2b 清理）或仅允许薄包装，不得保留独立渲染。
  if (html.includes("function histItemHtml")) {
    const hist = fnSource("histItemHtml");
    assert.ok(hist.includes("return recordLineHtml("), "histItemHtml 只能是薄包装");
    assert.equal(/histTypeTag\(|histBadge\(/.test(hist), false, "薄包装不得重复渲染逻辑");
  }
  const logLine = fnSource("logLineHtml");
  assert.ok(logLine.includes('recordLineHtml(rec, "log", { showLevel, showSource })'), "logLineHtml 只是行包装");
});

test("B3 进入页滚底；轮询仅在底部时吸附", () => {
  const enter = fnSource("enterRecords");
  const poll = fnSource("pollLog");
  assert.ok(/scrollTop\s*=\s*[^;]*scrollHeight/.test(enter), "进入记录页必须滚到底部");
  assert.ok(enter.includes("await pollLog()"), "必须先拉日志再滚底");
  assert.match(poll, /box\.scrollTop = logScrollAfterAppend\(box, atBottom, prevT\)/, "轮询只在底部吸附，否则保持 prevT");
  assert.equal(/box\.scrollTop\s*=\s*box\.scrollHeight/.test(poll), false, "轮询不得无条件滚底");
});

test("B4 颜色令牌未动（ui-tokens 外部跑 6/6）", () => {
  // 锁定 :root 的 {name: value} 映射：值变化必须变红。
  const start = html.indexOf(":root");
  const end = html.indexOf("}", start) + 1;
  const rootBlock = html.slice(start, end);
  const tokens = {};
  for (const m of rootBlock.matchAll(/(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);/g)) {
    tokens[m[1]] = m[2].replace(/\s+/g, " ").trim();
  }
  assert.deepEqual(tokens, {
    "--accent": "#1677FF",
    "--accent-active": "#0847B0",
    "--accent-deep": "#0958D9",
    "--accent-soft": "rgba(22, 119, 255, .10)",
    "--accent-strong": "#1268E8",
    "--accent-text": "#0958D9",
    "--bg": "#F2F2F2",
    "--border": "rgba(40, 40, 40, .08)",
    "--border-hover": "rgba(40, 40, 40, .12)",
    "--border-strong": "rgba(40, 40, 40, .12)",
    "--card": "#FFFFFF",
    "--danger": "#FF4D4F",
    "--err": "#CF1322",
    "--focus": "0 0 0 3px rgba(22, 119, 255, .20)",
    "--font-mono": "ui-monospace, \"SF Mono\", \"JetBrains Mono\", \"Cascadia Mono\", Consolas, monospace",
    "--font-ui": "system-ui, -apple-system, \"Segoe UI\", \"PingFang SC\", \"HarmonyOS Sans SC\", \"Microsoft YaHei\", \"Noto Sans CJK SC\", sans-serif",
    "--hover": "rgba(40, 40, 40, .06)",
    "--ink": "#1F1F1F",
    "--log-error": "#CF1322",
    "--log-head": "#F5F5F5",
    "--log-info": "#595959",
    "--log-time": "#595959",
    "--log-type": "#0958D9",
    "--log-warn": "#8C5A00",
    "--mono": "var(--font-mono)",
    "--muted": "#595959",
    "--ok": "#52C41A",
    "--ok-border": "rgba(82, 196, 26, .28)",
    "--ok-glow": "rgba(82, 196, 26, .12)",
    "--ok-text": "#237804",
    "--on-accent": "#FFFFFF",
    "--pad-x": "16px",
    "--placeholder": "#767676",
    "--radius": "12px",
    "--radius-sm": "8px",
    "--scroll-thumb": "rgba(40, 40, 40, .16)",
    "--scroll-thumb-hover": "rgba(40, 40, 40, .26)",
    "--shadow": "0 1px 2px rgba(0, 0, 0, .06)",
    "--shadow-inset": "rgba(40, 40, 40, .12)",
    "--shadow-pop": "0 6px 24px rgba(0, 0, 0, .12), 0 1px 2px rgba(0, 0, 0, .06)",
    "--sidebar": "#F2F2F2",
    "--surface": "#FAFAFA",
    "--surface-active": "#F5F5F5",
    "--term-bg": "#FAFAFA",
    "--term-border": "#E5E5E5",
    "--term-ink": "#1F1F1F",
    "--term-muted": "#595959",
    "--toast-bg": "#1F1F1F",
    "--track": "rgba(40, 40, 40, .12)",
    "--warn": "#D48806",
    "--warn-text": "#8C5A00",
  });

  // 新渲染器只复用既有日志色令牌，不引入字面色值。
  const src = fnSource("recordLineHtml");
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(src), false, "渲染器不得新增 hex 色值");
  assert.equal(/rgba?\(/.test(src), false, "渲染器不得新增 rgb 色值");
  for (const token of ["--log-error", "--log-warn", "--log-info", "--log-time", "--log-type"]) {
    assert.ok(html.includes("var(" + token + ")"), "缺少既有令牌 " + token);
  }
});
