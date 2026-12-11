"use strict";

/**
 * v1.8.3 · 亮色主题（新增第二套令牌 + 三档切换）
 *
 *   L1 亮色块覆盖全部颜色令牌（纯别名令牌除外，它们靠 var() 继承）
 *   L2 对比度实测：正文 ≥4.5:1、次要文字 ≥3:1（含淡底叠层，两套主题都测）
 *   L3 亮色块里不得出现"中性暗色"（防止以后从暗色块误抄回浅底）
 *   L4 三档切换：head 首帧脚本 + localStorage + matchMedia + 按钮 aria-pressed 接线
 *   L5 组件级覆盖：toast 字色、开关球（这两处不是令牌能解决的）
 *
 * 运行：node --test tests/theme-light.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

// ── 取某个选择器的声明块 ──────────────────────────────────────
function blockOf(source, selector) {
  const at = source.indexOf(selector);
  assert.ok(at >= 0, "找不到选择器：" + selector);
  const open = source.indexOf("{", at);
  let depth = 0;
  for (let i = open; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(open, i + 1);
    }
  }
  throw new Error("块不闭合：" + selector);
}

function tokensOf(block) {
  const bare = block.replace(/\/\*[\s\S]*?\*\//g, "");
  const out = {};
  for (const m of bare.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) out[m[1]] = m[2].trim().replace(/\s+/g, " ");
  return out;
}

const DARK = tokensOf(blockOf(html, ":root {"));
const LIGHT = tokensOf(blockOf(html, 'html[data-theme="light"] {'));
const THEMES = { 暗色: DARK, 亮色: LIGHT };

// ── 颜色工具 ──────────────────────────────────────────────────
function parse(color, toks, depth = 0) {
  const v = String(color || "").trim();
  const asVar = v.match(/^var\((--[a-z0-9-]+)\)$/i) || v.match(/^(--[a-z0-9-]+)$/i);
  if (asVar) {
    assert.ok(depth < 8, "令牌循环引用：" + v);
    return parse(toks[asVar[1]], toks, depth + 1);
  }
  if (/^#[0-9a-f]{3,8}$/i.test(v)) {
    let h = v.slice(1);
    if (h.length === 3) h = h.split("").map((c) => c + c).join("");
    return { rgb: [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)], a: 1 };
  }
  const m = v.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)$/i);
  assert.ok(m, "无法解析的颜色：" + v);
  return { rgb: [Number(m[1]), Number(m[2]), Number(m[3])], a: m[4] === undefined ? 1 : Number(m[4]) };
}

function over(top, base) {
  return [0, 1, 2].map((i) => Math.round(top.rgb[i] * top.a + base[i] * (1 - top.a)));
}

/** 背景：令牌名，或 [半透明令牌, 底令牌]（按真实叠层算） */
function bg(token, toks) {
  if (Array.isArray(token)) {
    const top = parse(token[0], toks);
    return over(top, bg(token[1], toks));
  }
  return parse(token, toks).rgb;
}

function luminance(rgb) {
  const f = (c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
}

function contrast(fgToken, bgToken, toks) {
  const fg = parse(fgToken, toks).rgb;
  const b = bg(bgToken, toks);
  const a = luminance(fg);
  const c = luminance(b);
  const hi = Math.max(a, c);
  const lo = Math.min(a, c);
  return (hi + 0.05) / (lo + 0.05);
}

// ── L1：亮色必须覆盖全部颜色令牌 ──────────────────────────────
test("L1 亮色块覆盖 :root 的全部颜色令牌（纯别名除外）", function () {
  const ALIAS = new Set(["--mono", "--line", "--surface-2", "--surface-3", "--term-border"]);
  const missing = [];
  for (const [name, value] of Object.entries(DARK)) {
    if (ALIAS.has(name)) continue;
    if (!/#[0-9a-f]{3,8}|rgba?\(/.test(value)) continue;   // 字号/间距等非颜色令牌
    if (!(name in LIGHT)) missing.push(name);
  }
  assert.deepEqual(missing, [], "亮色缺少覆写：" + missing.join(", "));
  // 别名必须仍指向已被覆写的基令牌，否则亮色会漏改
  for (const alias of ALIAS) {
    if (!(alias in DARK)) continue;
    const target = DARK[alias].match(/var\((--[a-z0-9-]+)\)/);
    if (!target) continue;
    if (!/#[0-9a-f]{3,8}|rgba?\(/.test(DARK[target[1]] || "")) continue;   // 非颜色别名（如 --mono）
    assert.ok(target[1] in LIGHT || ALIAS.has(target[1]),
      "别名 " + alias + " 指向的 " + target[1] + " 没有亮色覆写");
  }
  assert.ok(Object.keys(LIGHT).length >= 55, "亮色覆写数量异常：" + Object.keys(LIGHT).length);
});

// ── L2：对比度实测 ────────────────────────────────────────────
test("L2 两套主题对比度：正文 ≥4.5:1、次要文字 ≥3:1", function () {
  // [标签, 前景令牌, 背景（令牌 或 [半透明令牌, 底令牌]）, 门槛]
  const TEXT = [
    ["正文 / 页底", "--ink", "--bg", 4.5],
    ["正文 / 卡片", "--ink", "--card", 4.5],
    ["次要文字 / 页底", "--muted", "--bg", 3],
    ["次要文字 / 卡片", "--muted", "--card", 3],
    ["次要文字 / 侧栏", "--muted", "--sidebar", 3],
    ["占位符 / 卡片", "--placeholder", "--card", 3],
    ["错误文字 / 卡片", "--err", "--card", 4.5],
    ["错误条（淡红底）", "--err", ["--danger-tint", "--card"], 4.5],
    ["错误徽标 / 胶囊", "--err", ["--danger-tint-strong", "--card"], 4.5],
    ["警告徽标", "--warn-text", ["--warn-tint", "--card"], 4.5],
    ["警告文字 / 卡片", "--warn-text", "--card", 4.5],
    ["成功文字 / 卡片", "--ok-text", "--card", 4.5],
    ["成功徽标", "--ok-text", ["--ok-glow", "--card"], 4.5],
    ["链接 / 卡片", "--accent-text", "--card", 4.5],
    ["链接 / 页底", "--accent-text", "--bg", 4.5],
    ["信息胶囊", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["导航选中项", "--accent-text", ["--accent-soft", "--sidebar"], 4.5],
    ["主按钮 / 默认", "--on-accent", "--accent-deep", 4.5],
    ["主按钮 / hover", "--on-accent", "--accent-strong", 4.5],
    ["主按钮 / 按下", "--on-accent", "--accent-active", 4.5],
    ["终端正文", "--term-ink", "--term-bg", 4.5],
    ["终端次要文字", "--term-muted", "--term-bg", 3],
    ["日志时间戳", "--log-time", "--term-bg", 4.5],
    ["日志来源", "--log-type", "--term-bg", 4.5],
    ["日志 ERROR", "--log-error", "--term-bg", 4.5],
    ["日志 WARN", "--log-warn", "--term-bg", 4.5],
    ["日志 INFO", "--log-info", "--term-bg", 4.5],
    ["错误 toast", "--err", "--toast-err-bg", 4.5],
  ];
  const failed = [];
  for (const [name, toks] of Object.entries(THEMES)) {
    for (const item of TEXT) {
      const r = contrast(item[1], item[2], toks);
      if (!(r >= item[3])) failed.push(name + " · " + item[0] + " = " + r.toFixed(2) + " < " + item[3]);
    }
    // 亮色的 toast 走深字（见 L5 的规则覆盖），暗色走白字
    const toastFg = name === "亮色" ? "--ink" : "--on-accent";
    const tr = contrast(toastFg, "--toast-bg", toks);
    if (!(tr >= 4.5)) failed.push(name + " · toast 常规 = " + tr.toFixed(2) + " < 4.5");
  }
  assert.deepEqual(failed, [], "对比度不达标：\n" + failed.join("\n"));
  assert.ok(TEXT.length >= 20, "覆盖点应 ≥20");
});

// ── L3：亮色块不得出现中性暗色 ────────────────────────────────
test("L3 亮色底色层必须真亮、文字层必须真深（不是简单反色）", function () {
  const SURFACES = ["--bg", "--card", "--sidebar", "--surface", "--surface-active", "--term-bg", "--log-head", "--toast-bg", "--toast-err-bg"];
  const TEXTS = ["--ink", "--muted", "--placeholder", "--err", "--ok-text", "--warn-text", "--accent-text", "--log-time", "--log-type", "--log-error", "--log-warn", "--term-ink"];
  const bad = [];
  for (const token of SURFACES) {
    const l = luminance(bg(token, LIGHT));
    if (l <= 0.7) bad.push("亮色 " + token + " 亮度只有 " + l.toFixed(2) + "（浅底主题里还留着暗面）");
  }
  for (const token of TEXTS) {
    const l = luminance(bg(token, LIGHT));
    if (l >= 0.4) bad.push("亮色 " + token + " 亮度 " + l.toFixed(2) + "（文字色没转深）");
  }
  for (const token of ["--bg", "--card", "--surface", "--term-bg", "--sidebar", "--log-head"]) {
    const l = luminance(bg(token, DARK));
    if (l >= 0.2) bad.push("暗色 " + token + " 亮度 " + l.toFixed(2) + "（:root 初值被改动？）");
  }
  assert.deepEqual(bad, [], bad.join("\n"));
});

// ── L4：三档切换的接线 ────────────────────────────────────────
test("L4 三档主题：首帧脚本 + localStorage + 跟随系统 + 按钮态", function () {
  // 首帧脚本必须在 <style> 之前（否则亮色用户先闪一帧暗色），且不能被当成"业务脚本"
  const bootAt = html.indexOf('<script id="themeBoot">');
  const styleAt = html.indexOf("<style");
  assert.ok(bootAt > 0 && bootAt < styleAt, "主题首帧脚本必须在 <style> 之前");
  assert.match(html.slice(0, styleAt), /localStorage\.getItem\(K\)/, "首帧就要读 localStorage");
  assert.match(html.slice(0, styleAt), /prefers-color-scheme: light/, "首帧要能跟随系统");

  assert.ok(html.includes('const THEME_KEY = "p115.theme"'), "存储键必须固定");
  assert.match(html, /const THEME_PREFS = \["light", "dark", "system"\]/, "三档：亮色/暗色/跟随系统");
  assert.match(html, /localStorage\.setItem\(THEME_KEY, pref\)/, "选择要落盘，刷新后保持");
  assert.match(html, /root\.setAttribute\("data-theme", eff\)/, "折算成 data-theme 再挂到 <html>");
  assert.match(html, /m\.addEventListener\("change", onSys\)/, "跟随系统时要监听系统明暗变化");
  assert.equal(html.includes("initTheme();"), true, "boot 里必须调用 initTheme()");

  // 设置页三档按钮：三个 data-theme-pref + aria-pressed，点击只改本机偏好
  const pick = html.slice(html.indexOf('id="themePick"'), html.indexOf("</div>", html.indexOf('id="themePick"')));
  for (const pref of ["light", "dark", "system"]) {
    assert.ok(pick.includes('data-theme-pref="' + pref + '"'), "缺少 " + pref + " 按钮");
  }
  assert.equal((pick.match(/aria-pressed="false"/g) || []).length, 3, "三个按钮都要有 aria-pressed 初始态");
  assert.match(html, /b\.setAttribute\("aria-pressed", String\(/, "选中态要回写到按钮");
  // 主题是本机偏好，不进服务端配置（保存条不该被它弄脏）
  const pickBlock = html.slice(html.indexOf('id="themePick"'), html.indexOf('id="cfgEnabled"'));
  assert.equal(/markDirty\(/.test(pickBlock), false, "切主题不得触发配置保存（本机偏好，不进保存条）");
});

// ── L5：组件级覆盖 ────────────────────────────────────────────
test("L5 组件级覆盖：toast 字色与开关球", function () {
  assert.match(html, /html\[data-theme="light"\] \.toast \{ color: var\(--ink\);/, "亮色 toast 必须改深字，否则白字白底");
  assert.match(html, /html\[data-theme="light"\] \.switch \.track::after \{ background: var\(--card\);/, "亮色开关球必须改白");
  // 覆盖规则要写在基准规则之后，既符合层叠直觉，也不打乱既有测试对规则切片的假设
  assert.ok(html.indexOf("html[data-theme=\"light\"] .toast ") > html.indexOf(".toast-err {"), "覆盖规则应在 .toast-err 之后");
});
