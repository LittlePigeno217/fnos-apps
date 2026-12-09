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

test("B4 颜色令牌锁定（momo 暗色批 1 快照）", () => {
  // 锁定 :root 的 {name: value} 映射：值变化必须变红。momo 批 1 有意换成暗色，快照同步更新。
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
    "--accent-edge": "rgba(22, 119, 255, .32)",
    "--accent-edge-strong": "rgba(22, 119, 255, .35)",
    "--accent-soft": "rgba(22, 119, 255, .16)",
    "--accent-strong": "#1268E8",
    "--accent-text": "#4D9CFF",
    "--bg": "#0B0B0B",
    "--border": "rgba(255, 255, 255, .08)",
    "--border-hover": "rgba(255, 255, 255, .16)",
    "--border-strong": "rgba(255, 255, 255, .12)",
    "--card": "#1C1C1C",
    "--danger": "#FF4D4F",
    "--danger-alt-edge": "rgba(217, 56, 67, .28)",
    "--danger-alt-tint": "rgba(217, 56, 67, .12)",
    "--danger-edge": "rgba(255, 77, 79, .32)",
    "--danger-edge-soft": "rgba(255, 77, 79, .24)",
    "--danger-edge-strong": "rgba(255, 77, 79, .38)",
    "--danger-ring": "rgba(255, 77, 79, .28)",
    "--danger-tint": "rgba(255, 77, 79, .12)",
    "--danger-tint-active": "rgba(255, 77, 79, .18)",
    "--danger-tint-strong": "rgba(255, 77, 79, .16)",
    "--err": "#FF7875",
    "--focus": "0 0 0 3px rgba(22, 119, 255, .35)",
    "--font-mono": "ui-monospace, \"SF Mono\", \"JetBrains Mono\", \"Cascadia Mono\", \"Noto Sans Mono\", \"DejaVu Sans Mono\", \"Liberation Mono\", Consolas, monospace",
    "--font-ui": "system-ui, -apple-system, \"Segoe UI\", \"PingFang SC\", \"HarmonyOS Sans SC\", \"Microsoft YaHei\", \"Noto Sans CJK SC\", sans-serif",
    "--fs-badge": "8px",
    "--fs-log": "11.5px",
    "--fs-log-meta": "10px",
    "--hover": "rgba(255, 255, 255, .06)",
    "--hover-faint": "rgba(255, 255, 255, .04)",
    "--ink": "#E6E6E6",
    "--line": "var(--border)",
    "--log-error": "#FF7875",
    "--log-grid": "76px 58px 44px minmax(0, 1fr)",
    "--log-head": "#232323",
    "--log-info": "#A6A6A6",
    "--log-time": "#A6A6A6",
    "--log-type": "#4D9CFF",
    "--log-warn": "#FAAD14",
    "--mono": "var(--font-mono)",
    "--muted": "#A6A6A6",
    "--nav-icon": "#C9CDD4",
    "--ok": "#49AA19",
    "--ok-border": "rgba(73, 170, 25, .32)",
    "--ok-glow": "rgba(73, 170, 25, .16)",
    "--ok-text": "#73D13D",
    "--on-accent": "#FFFFFF",
    "--overlay": "rgba(0, 0, 0, .62)",
    "--pad-row": "4px 8px",
    "--pad-x": "16px",
    "--placeholder": "#8C8C8C",
    "--radius": "12px",
    "--radius-sm": "8px",
    "--shade-hair": "rgba(16, 24, 40, .06)",
    "--shade-soft": "rgba(16, 24, 40, .08)",
    "--scroll-thumb": "rgba(255, 255, 255, .18)",
    "--scroll-thumb-hover": "rgba(255, 255, 255, .30)",
    "--shadow": "0 1px 2px rgba(0, 0, 0, .35)",
    "--shadow-inset": "rgba(255, 255, 255, .12)",
    "--shadow-pop": "0 8px 28px rgba(0, 0, 0, .55), 0 1px 2px rgba(0, 0, 0, .40)",
    "--sidebar": "#0B0B0B",
    "--surface": "#232323",
    "--surface-2": "var(--surface)",
    "--surface-3": "var(--surface-active)",
    "--surface-active": "#2A2A2A",
    "--term-bg": "#1C1C1C",
    "--term-border": "var(--line)",
    "--term-ink": "#E6E6E6",
    "--term-muted": "#A6A6A6",
    "--toast-bg": "#2A2A2A",
    "--toast-err-bg": "#5A0A10",
    "--track": "rgba(255, 255, 255, .18)",
    "--warn": "#FAAD14",
    "--warn-text": "#FAAD14",
    "--warn-tint": "rgba(250, 173, 20, .14)",
    // 令牌 v2（全站重设计批 1）：字号/间距/圆角/动效/密度
    "--fs-11": "11px",
    "--fs-12": "12px",
    "--fs-13": "13px",
    "--fs-14": "14px",
    "--fs-16": "16px",
    "--fs-20": "20px",
    "--sp-1": "4px",
    "--sp-2": "8px",
    "--sp-3": "12px",
    "--sp-4": "16px",
    "--sp-5": "24px",
    "--sp-6": "32px",
    "--radius-xs": "6px",
    "--dur-fast": "160ms",
    "--dur-base": "200ms",
    "--ease-out": "cubic-bezier(.2, .8, .2, 1)",
    "--shift": "6px",
    "--density-row": "32px",
    "--density-gap": "12px",
    "--density-pad": "14px",
    "--density-fs": "13px",
  });

  // 新渲染器只复用既有日志色令牌，不引入字面色值。
  const src = fnSource("recordLineHtml");
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(src), false, "渲染器不得新增 hex 色值");
  assert.equal(/rgba?\(/.test(src), false, "渲染器不得新增 rgb 色值");
  for (const token of ["--log-error", "--log-warn", "--log-info", "--log-time", "--log-type"]) {
    assert.ok(html.includes("var(" + token + ")"), "缺少既有令牌 " + token);
  }
});
