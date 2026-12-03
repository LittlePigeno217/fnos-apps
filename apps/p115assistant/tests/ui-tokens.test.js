"use strict";

/**
 * 1.7.0 · UI 换色（A 档）—— 按「实际用色」验收
 *
 *   U1 归并完成：:root 之外只剩 7 个身份色
 *   U2 归并等价：12 个新令牌的初值 == 被替换的原字面量
 *   U3 令牌完整性：每个 var(--x) 都有定义
 *   U4 对比度：把令牌代进真实规则再算（含半透明叠层），20 处全部达标
 *   U5 布局未动：这版只换颜色
 *   U6 填充色不得当文字（防止以后再接错）
 *
 * 运行：node --test tests/ui-tokens.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

// ── 解析 :root ────────────────────────────────────────────────
function parseRoot(source) {
  const lines = source.split("\n");
  const styleStart = lines.findIndex((l) => l.includes("<style"));
  const styleEnd = lines.findIndex((l) => l.includes("</style>"));
  let start = -1;
  let depth = 0;
  let end = -1;
  for (let i = styleStart; i < styleEnd; i += 1) {
    if (start < 0 && /:root\s*\{/.test(lines[i])) {
      start = i;
      depth = (lines[i].match(/\{/g) || []).length - (lines[i].match(/\}/g) || []).length;
      continue;
    }
    if (start >= 0) {
      depth += (lines[i].match(/\{/g) || []).length - (lines[i].match(/\}/g) || []).length;
      if (depth <= 0) { end = i; break; }
    }
  }
  const block = lines.slice(start, end + 1).join("\n").replace(/\/\*[\s\S]*?\*\//g, "");
  const tokens = {};
  for (const m of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    tokens[m[1]] = m[2].trim().replace(/\s+/g, " ");
  }
  return { tokens, lines, styleStart, styleEnd, start, end };
}

const root = parseRoot(html);
const css = root.lines.slice(root.styleStart, root.styleEnd).join("\n");

// ── 颜色工具 ──────────────────────────────────────────────────
function hexToRgb(hex) {
  let h = hex.replace("#", "").trim();
  if (h.length === 3) h = h.split("").map((c) => c + c).join("");
  if (h.length !== 6) return null;
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

function parseColor(value) {
  const v = String(value === undefined || value === null ? "" : value).trim();
  let m = v.match(/^var\((--[a-z0-9-]+)\)$/i) || v.match(/^(--[a-z0-9-]+)$/i);
  if (m) return parseColor(root.tokens[m[1]]);
  if (/^#[0-9a-f]{3,8}$/i.test(v)) return hexToRgb(v);
  m = v.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+))?\s*\)$/i);
  if (m) return [Number(m[1]), Number(m[2]), Number(m[3])];
  return null;
}

function alphaOf(value) {
  const m = String(value || "").match(/^rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*([\d.]+)\s*\)$/i);
  return m ? Number(m[1]) : 1;
}

function blendOver(colorValue, baseValue) {
  const fg = parseColor(colorValue);
  const bg = parseColor(baseValue);
  const a = alphaOf(colorValue);
  if (!fg || !bg) return null;
  return [0, 1, 2].map((i) => Math.round(fg[i] * a + bg[i] * (1 - a)));
}

function luminance(rgb) {
  const f = (c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
}

/** bg 可以是单个令牌，也可以是 [半透明令牌, 底令牌] 两层叠出来的实际底色 */
function bgRgb(bg) {
  if (Array.isArray(bg)) return blendOver(root.tokens[bg[0]], root.tokens[bg[1]]);
  return parseColor(bg);
}

function contrast(fgToken, bg) {
  const fg = parseColor(fgToken);
  const bgc = bgRgb(bg);
  if (!fg || !bgc) return NaN;
  const la = luminance(fg);
  const lb = luminance(bgc);
  const hi = Math.max(la, lb);
  const lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}

// ── U1：:root 之外只剩身份色 ──────────────────────────────────
test("U1 归并完成：:root 之外只剩 7 个身份色", function () {
  const IDENTITY = new Set(["#e8451c", "#e5544a", "#ddae45", "#4ca968", "#7a5af8", "#b25c1b", "#7a8794"]);
  const found = [];
  for (let i = root.styleStart; i < root.styleEnd; i += 1) {
    if (i >= root.start && i <= root.end) continue;
    for (const m of root.lines[i].matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
      found.push({ line: i + 1, hex: m[0].toLowerCase() });
    }
  }
  const strays = found.filter((f) => !IDENTITY.has(f.hex));
  assert.deepEqual(strays, [], "还有未归并的硬编码色值：" + JSON.stringify(strays));
  assert.equal(found.length, IDENTITY.size, "身份色应恰好 7 处，实际 " + found.length);
});

// ── U2：归并等价 ──────────────────────────────────────────────
test("U2 归并等价：12 个令牌的初值 == 被替换的原字面量", function () {
  const STEP1 = [
    ["--on-accent", "#FFFFFF"],
    ["--border-strong", "#CFD4DB"],
    ["--border-hover", "#D2D7DE"],
    ["--shadow-inset", "#CFD6DF"],
    ["--surface-active", "#EDEFF3"],
    ["--accent-deep", "#1D4AAB"],
    ["--placeholder", "#9AA3AE"],
    ["--track", "#D7DBE1"],
    ["--scroll-thumb", "#CBD2DA"],
    ["--scroll-thumb-hover", "#AEB7C2"],
    ["--warn-text", "#9A6A00"],
    ["--toast-bg", "#1F262E"],
  ];
  const styleOutside = [
    ...root.lines.slice(root.styleStart, root.start),
    ...root.lines.slice(root.end + 1, root.styleEnd),
  ].join("\n").toLowerCase();
  for (const [token, original] of STEP1) {
    assert.ok(token in root.tokens, "缺少令牌 " + token);
    assert.equal(
      styleOutside.includes(original.toLowerCase()), false,
      "原字面量 " + original + " 仍留在 :root 之外（应已改成 var(" + token + ")）"
    );
  }
  assert.equal(styleOutside.includes("#2e6be6"), false, "#2E6BE6 仍在（应改为 var(--accent)）");
  assert.equal(styleOutside.includes("#157f4c"), false, "#157F4C 仍在（应改为 var(--ok)）");
});

// ── U3：令牌完整性 ────────────────────────────────────────────
test("U3 页面里每个 var(--x) 都有定义", function () {
  const refs = new Set(Array.from(html.matchAll(/var\((--[a-z0-9-]+)\)/gi)).map((m) => m[1]));
  const missing = [...refs].filter((r) => !(r in root.tokens));
  assert.deepEqual(missing, [], "未定义的令牌：" + missing.join(", "));
  assert.ok(refs.size >= 40, "令牌引用数量异常（" + refs.size + "）");
});

// ── U4：按实际用色算对比度 ───────────────────────────────────
test("U4 按实际用色算对比度（含半透明叠层），每处都达标", function () {
  // [标签, 必须存在于 CSS 的规则片段（用于验证"接线"）, 前景令牌, 背景（令牌 或 [半透明令牌, 底令牌]）, 门槛]
  const USAGE = [
    ["链接/卡片", "a { color: var(--accent-text); }", "--accent-text", "--card", 4.5],
    ["链接/页底", "a { color: var(--accent-text); }", "--accent-text", "--bg", 4.5],
    ["主按钮·默认", ".btn.primary { background: var(--accent-deep)", "--on-accent", "--accent-deep", 4.5],
    ["主按钮·hover", ".btn.primary:hover { background: var(--accent-strong)", "--on-accent", "--accent-strong", 4.5],
    ["主按钮·active", ".btn.primary:active { background: var(--accent-active)", "--on-accent", "--accent-active", 4.5],
    ["导航选中·文字", ".nav button.active { background: var(--accent-soft); color: var(--accent-text);", "--accent-text", ["--accent-soft", "--sidebar"], 4.5],
    ["导航选中·图标", ".nav button.active svg { color: var(--accent-text); }", "--accent-text", ["--accent-soft", "--sidebar"], 4.5],
    ["账户头像字", "color: var(--accent-text); background: var(--accent-soft);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["子标签选中", ".subtab.active { background: var(--accent-soft); border-color: transparent; color: var(--accent-text);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["二维码方式选中", ".qr-methods button.on { background: var(--accent-soft);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["概览图标", "place-items: center; color: var(--accent-text);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["行内状态 ok", ".row-badge.b-ok { color: var(--ok-text); background: var(--ok-glow); }", "--ok-text", ["--ok-glow", "--card"], 4.5],
    ["日志提示符", ".term-prompt { color: var(--accent-text);", "--accent-text", "--term-bg", 4.5],
    ["占位符", "input::placeholder, textarea::placeholder { color: var(--placeholder); }", "--placeholder", "--card", 4.5],
    ["错误文字", ".err { color: var(--err); }", "--err", "--card", 4.5],
    ["警告文字", ".pill.warn, .chip.warn, .warn { color: var(--warn-text); }", "--warn-text", "--card", 4.5],
    ["成功文字", ".pill.ok, .chip.ok, .ok { color: var(--ok-text); }", "--ok-text", "--card", 4.5],
    ["次要文字/页底", "  --muted: #595959;", "--muted", "--bg", 4.5],
    ["正文/页底", "  --ink: #1F1F1F;", "--ink", "--bg", 7],
    ["日志时间戳", "  --log-time: #595959;", "--log-time", "--term-bg", 4.5],
    ["日志错误级", "  --log-error: #CF1322;", "--log-error", "--term-bg", 4.5],
    ["日志警告级", "  --log-warn: #8C5A00;", "--log-warn", "--term-bg", 4.5],
  ];
  const failed = [];
  const notWired = [];
  for (const item of USAGE) {
    const label = item[0];
    const snippet = item[1];
    const fg = item[2];
    const bg = item[3];
    const min = item[4];
    if (!css.includes(snippet)) {
      notWired.push(label + " ← 规则里没用到该令牌：" + snippet);
      continue;
    }
    const r = contrast(fg, bg);
    if (!Number.isFinite(r) || r < min) failed.push(label + " = " + (Number.isFinite(r) ? r.toFixed(2) : "NaN") + " < " + min);
  }
  assert.deepEqual(notWired, [], "接线不对（该用深色的地方没用文字令牌）：\n" + notWired.join("\n"));
  assert.deepEqual(failed, [], "对比度不达标：\n" + failed.join("\n"));
  assert.ok(USAGE.length >= 8, "覆盖点应 ≥8");
});

// ── U5：布局未动 ──────────────────────────────────────────────
test("U5 布局关键声明保持不变（只换颜色，不动结构）", function () {
  const must = [
    "grid-template-columns: 216px minmax(0, 1fr)",
    "  --radius: 12px;",
    "  --radius-sm: 8px;",
    "  --pad-x: 16px",
    "@media (max-width: 860px)",
    "@media (max-width: 560px)",
    "@media (max-width: 380px)",
    "position: sticky; top: 0; height: 100vh",
  ];
  for (const snippet of must) {
    assert.ok(html.includes(snippet), "布局声明被改动（本版不该动）：" + snippet);
  }
});

// ── U6：填充色不得当文字 ──────────────────────────────────────
test("U6 填充令牌不得用于 color（只允许 background / border / accent-color）", function () {
  const FILL = ["--accent", "--accent-strong", "--ok", "--warn", "--danger"];
  const bad = [];
  for (let i = root.styleStart; i < root.styleEnd; i += 1) {
    const line = root.lines[i];
    const m = line.match(/(^|[^-\w])color:\s*var\((--[a-z0-9-]+)\)/i);
    if (m && FILL.indexOf(m[2]) >= 0) {
      bad.push("L" + (i + 1) + "  color: var(" + m[2] + ")   ← " + line.trim().slice(0, 70));
    }
  }
  assert.deepEqual(bad, [], "以下位置把填充色当文字用了：\n" + bad.join("\n"));
});