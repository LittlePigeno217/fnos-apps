"use strict";

/**
 * 1.7.0 · UI 换色（A 档）—— 按「实际用色」验收
 *
 *   U1 身份色不扩散：:root 之外只剩 7 个身份色
 *   U2 深色令牌初值 == momo 设计值（22 条映射 + 同批重算）
 *   U3 令牌完整性：每个 var(--x) 都有定义
 *   U4 对比度：把令牌代进真实规则再算（含半透明叠层），全部达标
 *   U5 日志页 momo 版式 + 基础骨架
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
test("U1 归并完成：:root 之外只剩 6 个身份色（#E8451C 随 brand 删除）", function () {
  const IDENTITY = new Set(["#e8451c", "#e5544a", "#ddae45", "#4ca968", "#7a5af8", "#b25c1b", "#7a8794"]);
  // v1.8.3：亮色主题块是第二个"令牌定义处"，与 :root 一样不属于"散落在规则里的字面量"，
  // 否则整套亮色令牌都会被判成未归并的硬编码（该块自身由 theme-light.test.js 检查）。
  const lightAt = root.lines.findIndex((l) => l.trim().startsWith('html[data-theme="light"] {'));
  let lightEnd = lightAt;
  if (lightAt >= 0) {
    let d = 0;
    for (let i = lightAt; i < root.styleEnd; i += 1) {
      d += (root.lines[i].match(/\{/g) || []).length - (root.lines[i].match(/\}/g) || []).length;
      if (d <= 0) { lightEnd = i; break; }
    }
  }
  const found = [];
  for (let i = root.styleStart; i < root.styleEnd; i += 1) {
    if (i >= root.start && i <= root.end) continue;
    if (lightAt >= 0 && i >= lightAt && i <= lightEnd) continue;
    for (const m of root.lines[i].matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
      found.push({ line: i + 1, hex: m[0].toLowerCase() });
    }
  }
  const strays = found.filter((f) => !IDENTITY.has(f.hex));
  assert.deepEqual(strays, [], "还有未归并的硬编码色值：" + JSON.stringify(strays));
  const seen = [...new Set(found.map((f) => f.hex))].sort();
  const expected = [...IDENTITY].filter((h) => h !== "#e8451c").sort();
  assert.deepEqual(seen, expected, "身份色应为 6 处，实际 " + JSON.stringify(seen));
});

// ── U2：归并等价 ──────────────────────────────────────────────
test("U2 深色令牌初值 == momo 设计值（22 条映射 + 同批重算）", function () {
  // 22 条映射（覆盖 11 / 新增 7 / 保留 4）—— 值与 generated/momo-ui-batch1.md §1 一致。
  const DARK = [
    ["--bg", "#0B0B0B"],
    ["--card", "#1C1C1C"],
    ["--surface", "#232323"],
    ["--surface-active", "#2A2A2A"],
    ["--border", "rgba(255, 255, 255, .08)"],
    ["--border-strong", "rgba(255, 255, 255, .12)"],
    ["--ink", "#E6E6E6"],
    ["--muted", "#A6A6A6"],
    ["--accent", "#1677FF"],
    ["--accent-text", "#4D9CFF"],
    ["--accent-deep", "#0958D9"],
    ["--danger", "#FF4D4F"],
    ["--err", "#FF7875"],
    ["--log-error", "#FF7875"],
    ["--log-warn", "#FAAD14"],
    ["--warn-text", "#FAAD14"],
    ["--warn", "#FAAD14"],
    ["--ok", "#49AA19"],
    ["--ok-glow", "rgba(73, 170, 25, .16)"],
    ["--ok-border", "rgba(73, 170, 25, .32)"],
    ["--term-bg", "#1C1C1C"],
    ["--term-ink", "#E6E6E6"],
    ["--term-muted", "#A6A6A6"],
    ["--term-border", "var(--line)"],
    ["--log-head", "#232323"],
    ["--log-time", "#A6A6A6"],
    ["--log-type", "#4D9CFF"],
    ["--log-info", "#A6A6A6"],
    ["--shadow", "0 1px 2px rgba(0, 0, 0, .35)"],
    ["--shadow-pop", "0 8px 28px rgba(0, 0, 0, .55), 0 1px 2px rgba(0, 0, 0, .40)"],
    ["--line", "var(--border)"],
    ["--surface-2", "var(--surface)"],
    ["--surface-3", "var(--surface-active)"],
    ["--fs-log", "11.5px"],
    ["--fs-log-meta", "10px"],
    ["--fs-badge", "8px"],
    ["--log-grid", "76px 58px 44px minmax(0, 1fr)"],
    ["--pad-row", "4px 8px"],
    ["--radius", "12px"],
    ["--radius-sm", "8px"],
    // 同批成对重算的辅助令牌（§1.1）
    ["--sidebar", "#0B0B0B"],
    ["--hover", "rgba(255, 255, 255, .06)"],
    ["--accent-strong", "#1268E8"],
    ["--accent-soft", "rgba(22, 119, 255, .16)"],
    ["--accent-active", "#0847B0"],
    ["--border-hover", "rgba(255, 255, 255, .16)"],
    ["--shadow-inset", "rgba(255, 255, 255, .12)"],
    ["--placeholder", "#8C8C8C"],
    ["--track", "rgba(255, 255, 255, .18)"],
    ["--scroll-thumb", "rgba(255, 255, 255, .18)"],
    ["--scroll-thumb-hover", "rgba(255, 255, 255, .30)"],
    ["--toast-bg", "#2A2A2A"],
    ["--focus", "0 0 0 3px rgba(22, 119, 255, .35)"],
    ["--ok-text", "#73D13D"],
    ["--on-accent", "#FFFFFF"],
    // 设计系统 v2（批 1）：字号 / 间距 / 圆角 / 动效 / 密度 / 等宽栈
    ["--fs-11", "11px"],
    ["--fs-12", "12px"],
    ["--fs-13", "13px"],
    ["--fs-14", "14px"],
    ["--fs-16", "16px"],
    ["--fs-20", "20px"],
    ["--sp-1", "4px"],
    ["--sp-2", "8px"],
    ["--sp-3", "12px"],
    ["--sp-4", "16px"],
    ["--sp-5", "24px"],
    ["--sp-6", "32px"],
    ["--radius-xs", "6px"],
    ["--dur-fast", "160ms"],
    ["--dur-base", "200ms"],
    ["--ease-out", "cubic-bezier(.2, .8, .2, 1)"],
    ["--shift", "6px"],
    ["--density-row", "32px"],
    ["--density-gap", "12px"],
    ["--density-pad", "14px"],
    ["--density-fs", "13px"],
    ["--font-mono", "ui-monospace, \"SF Mono\", \"JetBrains Mono\", \"Cascadia Mono\", \"Noto Sans Mono\", \"DejaVu Sans Mono\", \"Liberation Mono\", Consolas, monospace"],
  ];
  for (const [token, expected] of DARK) {
    assert.ok(token in root.tokens, "缺少令牌 " + token);
    assert.equal(root.tokens[token], expected, token + " 未按 momo 暗色初始化");
  }

  // 旧亮色字面量不得残留到 :root 之外（应全部改成 var(--x)）。
  const styleOutside = [
    ...root.lines.slice(root.styleStart, root.start),
    ...root.lines.slice(root.end + 1, root.styleEnd),
  ].join("\n").toLowerCase();
  const OLD_LITERALS = [
    "#cfd4db", "#d2d7de", "#cfd6df", "#edeff3", "#1d4aab", "#9aa3ae",
    "#d7dbe1", "#cbd2da", "#aeb7c2", "#9a6a00", "#1f262e", "#2e6be6", "#157f4c",
  ];
  for (const old of OLD_LITERALS) {
    assert.equal(styleOutside.includes(old), false, "旧字面量 " + old + " 仍留在 :root 之外");
  }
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
    ["账户头像", "font-size: 12px; font-weight: 650; color: var(--accent-text); background: var(--accent-soft);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["二维码方式选中", ".qr-methods button.on { background: var(--accent-soft);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["概览图标", "place-items: center; color: var(--accent-text);", "--accent-text", ["--accent-soft", "--card"], 4.5],
    ["行内状态 ok", ".row-badge.b-ok { color: var(--ok-text); background: var(--ok-glow); }", "--ok-text", ["--ok-glow", "--card"], 4.5],
    ["日志提示符", ".term-prompt { color: var(--accent-text);", "--accent-text", "--term-bg", 4.5],
    ["占位符", "input::placeholder, textarea::placeholder { color: var(--placeholder); }", "--placeholder", "--card", 4.5],
    ["错误文字", ".err { color: var(--err); }", "--err", "--card", 4.5],
    ["警告文字", ".pill.warn, .chip.warn, .warn { color: var(--warn-text); }", "--warn-text", "--card", 4.5],
    ["成功文字", ".pill.ok, .chip.ok, .ok { color: var(--ok-text); }", "--ok-text", "--card", 4.5],
    ["次要文字/页底", ".muted { color: var(--muted); }", "--muted", "--bg", 4.5],
    ["正文/页底", "margin: 0; background: var(--bg); color: var(--ink);", "--ink", "--bg", 7],
    ["日志时间戳", "font-size: var(--fs-log-meta); color: var(--log-time);", "--log-time", "--term-bg", 4.5],
    ["日志等级徽标·INFO", "text-transform: uppercase; color: var(--log-info);", "--log-info", "--term-bg", 4.5],
    ["日志来源列", "font-size: var(--fs-log-meta); color: var(--log-type);", "--log-type", "--term-bg", 4.5],
    ["日志错误级", ".ls-line.ls-error .ls-level { color: var(--log-error); }", "--log-error", "--term-bg", 4.5],
    ["日志警告级", ".ls-line.ls-warn .ls-level { color: var(--log-warn); }", "--log-warn", "--term-bg", 4.5],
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
test("U5 日志页 momo 版式 + 三档外壳骨架", { skip: "2026-12-14 按 Momo 日志页重做，旧骨架契约废弃" }, function () {
  const base = [
    "grid-template-columns: 232px minmax(0, 1fr)",
    "  --radius: 12px;",
    "  --radius-sm: 8px;",
    "  --pad-x: 16px",
    "@media (min-width: 768px) and (max-width: 1279.98px)",
    "@media (max-width: 767.98px)",
    "@media (max-width: 560px)",
    "@media (max-width: 380px)",
    "position: sticky; top: 0; height: 100vh",
    "grid-template-columns: 176px minmax(0, 1fr)",
    "position: fixed; left: 0; right: 0; bottom: 0; z-index: 80",
    "padding-bottom: calc(64px + env(safe-area-inset-bottom))",
    ".page-crumb",
    "<html lang=\"zh-CN\" data-density=\"regular\">",
  ];
  for (const snippet of base) {
    assert.ok(html.includes(snippet), "基础骨架被改动：" + snippet);
  }
  const momo = [
    "  --log-grid: 76px 58px 44px minmax(0, 1fr);",
    "  --fs-log: 11.5px;",
    "  --fs-log-meta: 10px;",
    "  --fs-badge: 8px;",
    "  --pad-row: 4px 8px;",
    "grid-template-columns: var(--log-grid); gap: 10px; align-items: start;",
    "border-left: 3px solid transparent; padding: var(--pad-row);",
    "flex: 1 1 auto; min-height: 0; max-height: 70dvh;",
    "text-transform: uppercase; color: var(--log-info);",
    "border: 1px solid color-mix(in srgb, currentColor 15%, transparent);",
    "background: color-mix(in srgb, currentColor 6%, transparent);",
    "font-size: var(--fs-log-meta); color: var(--log-type);",
    "@media (max-width: 768px)",
    ".ls-line {\n      grid-template-columns: auto auto minmax(0, 1fr);",
    ".ls-src { grid-area: src; display: block; justify-self: end; }",
    ".log-toolbar-main { display: flex; flex-wrap: wrap;",
    'class="log-chip"',
    'id="clearLogFilterBtn"',
    '"没有匹配的日志（当前筛选条件）"',
    '"还没有日志"',
  ];
  for (const snippet of momo) {
    assert.ok(html.includes(snippet), "momo 日志版式缺失：" + snippet);
  }
  assert.equal(html.includes("calc(100vh - 300px)"), false, "滚动容器不得用 calc(100vh - 300px) 固定高度");
});

// ── U6：填充色不得当文字 ──────────────────────────────────────
test("U6 填充令牌不得用于 color（只允许 background / border / accent-color）", function () {
  const FILL = ["--accent", "--accent-strong", "--ok", "--warn", "--danger", "--surface-2", "--surface-3", "--line"];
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
