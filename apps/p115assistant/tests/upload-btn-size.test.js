/**
 * 上传页按钮尺寸实测（B1–B4）
 *
 * 背景：上传页重排后顶部只留唯一主操作按钮，配对工具栏只留「添加配对」；
 * 两处都必须是 btn-sm（28px / 0 10px / 12px），不得再有按钮级尺寸覆盖。
 *
 * B1 主操作与添加按钮生效尺寸一致；变体类（primary/danger）不含尺寸声明
 * B2 主操作使用 btn-sm + onUploadMainAction，不含 btn-md/btn-lg
 * B3 主操作/上传头部不存在按钮级尺寸覆盖（height/padding/font/font-size/radius）
 * B4 仪表带同行、间距走令牌，≤560/≤420/≤380 三档规则对主按钮同等生效
 *
 * 运行：node --test tests/upload-btn-size.test.js
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function sliceBetween(src, a, b) {
  const i = src.indexOf(a);
  assert.ok(i >= 0, "找不到起点 " + a);
  const j = src.indexOf(b, i + a.length);
  assert.ok(j > i, "找不到终点 " + b);
  return src.slice(i, j);
}

function cssBlockAt(src, selector) {
  const i = src.indexOf(selector);
  assert.ok(i >= 0, "找不到规则块 " + selector);
  let depth = 0;
  for (let j = i; j < src.length; j += 1) {
    if (src.charCodeAt(j) === 123) depth += 1;
    else if (src.charCodeAt(j) === 125) {
      depth -= 1;
      if (depth === 0) return src.slice(i, j + 1);
    }
  }
  throw new Error("规则块不闭合：" + selector);
}

function declarations(block) {
  const body = block.slice(block.indexOf("{") + 1, block.lastIndexOf("}"));
  const map = {};
  for (const part of body.split(";")) {
    const i = part.indexOf(":");
    if (i < 0) continue;
    map[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return map;
}

const style = sliceBetween(html, "<style>", "</style>");
const uploadSection = sliceBetween(html, '<section id="tab-upload"', "</section>");
const settingsSection = sliceBetween(html, '<section id="tab-settings"', "</section>");
const toolbar = sliceBetween(settingsSection, '<div class="toolbar mapping-toolbar">', "</div>");
const buttonTags = toolbar.match(/<button\b[^>]*>/g) || [];
function buttonTagById(id) {
  const line = uploadSection.split("\n").find((l) => l.includes("<button") && l.includes('id="' + id + '"'));
  assert.ok(line, "找不到按钮 " + id);
  return line;
}
const mainTag = buttonTagById("uploadMainBtn");

const SIZE_CLASSES = ["btn-sm"];
const baseDecl = declarations(cssBlockAt(style, ".btn {\n"));
const sizeDecl = {};
for (const cls of SIZE_CLASSES) sizeDecl[cls] = declarations(cssBlockAt(style, "\n  ." + cls + " {"));

function cssVar(name) {
  const i = style.indexOf(name + ":");
  assert.ok(i >= 0, "找不到令牌 " + name);
  const j = style.indexOf(";", i);
  return style.slice(i + name.length + 1, j).trim();
}

function resolveValue(value) {
  const m = /^var\((--[a-z0-9-]+)\)$/i.exec(value.trim());
  return (m ? cssVar(m[1]) : value.trim()).replace(/\s+/g, " ");
}

function classListOf(tag) {
  const m = /\bclass="([^"]*)"/.exec(tag);
  assert.ok(m, "按钮缺少 class：" + tag);
  return m[1].trim().split(/\s+/);
}

function effectiveSize(tag) {
  const classes = classListOf(tag);
  const out = {};
  for (const prop of ["height", "padding", "font-size"]) {
    let value = baseDecl[prop];
    for (const cls of SIZE_CLASSES) {
      if (classes.includes(cls) && sizeDecl[cls][prop]) value = sizeDecl[cls][prop];
    }
    out[prop] = resolveValue(value);
  }
  return out;
}

test("B1 主操作与添加按钮生效尺寸一致", () => {
  assert.equal(buttonTags.length, 1, "配对工具栏只留「添加配对」一个按钮");
  const addSize = effectiveSize(buttonTags[0]);
  const mainSize = effectiveSize(mainTag);
  assert.deepEqual(addSize, mainSize, "主操作与添加按钮尺寸不一致：" + JSON.stringify({ mainSize, addSize }));
  assert.deepEqual(mainSize, { height: "28px", padding: "0 var(--sp-2)", "font-size": "12px" }, "统一为 btn-sm 实测值");
  for (const sel of [".btn.primary {", ".btn.btn-primary {", ".btn.btn-danger {"]) {
    assert.doesNotMatch(
      cssBlockAt(style, sel),
      /(?:^|[{;])\s*(?:height|padding(?:-[a-z]+)?|font(?:-size)?|border-radius)\s*:/,
      "变体类只允许颜色差异，不得声明尺寸：" + sel
    );
  }
});

test("B2 主操作使用 btn-sm + onUploadMainAction，无页面级大尺寸选择器", () => {
  const classes = classListOf(mainTag);
  assert.ok(classes.includes("btn-sm"), "主操作声明 btn-sm");
  assert.ok(classes.includes("primary"), "主操作默认 primary 变体");
  assert.ok(!classes.includes("btn-md"), "主操作不得带 btn-md");
  assert.ok(!classes.includes("btn-lg"), "主操作不得带 btn-lg");
  assert.match(mainTag, /onclick="onUploadMainAction\(this\)"/, "主操作走 onUploadMainAction");
  assert.doesNotMatch(style, /\.upload-head[^{}]*\.btn-(?:md|lg)\b/, "上传头部不得出现 btn-md/btn-lg 页面选择器");
  assert.doesNotMatch(style, /\.upload-main-btn[^{}]*\.btn-(?:md|lg)\b/, "主按钮不得出现 btn-md/btn-lg 页面选择器");
});

test("B3 主按钮不存在按钮级尺寸覆盖", () => {
  const ruleRe = /([^{}]+)\{([^{}]*)\}/g;
  let checked = 0;
  let m;
  while ((m = ruleRe.exec(style))) {
    const selector = m[1].trim();
    const isMainBtn = selector.includes(".upload-main-btn");
    const isHeadBtn = selector.includes(".upload-head") && selector.includes(".btn");
    if (!isMainBtn && !isHeadBtn) continue;
    checked += 1;
    assert.doesNotMatch(
      m[2],
      /(?:^|;)\s*(?:height|padding(?:-[a-z]+)?|font(?:-size)?|border-radius)\s*:/,
      "页面级按钮尺寸覆盖：" + selector
    );
  }
  assert.ok(checked >= 2, "应扫描到主按钮基础规则与窄屏图标规则");
  const base = declarations(cssBlockAt(style, ".upload-main-btn {"));
  assert.equal(base["min-width"], "132px", "基础最小宽度 132px（其余布局属性不受限）");
  assert.match(
    cssBlockAt(style, "@media (max-width: 420px)"),
    /\.upload-main-btn svg\s*\{\s*display:\s*none/,
    "≤420 只隐藏主按钮图标"
  );
  const narrow = cssBlockAt(style, "@media (max-width: 380px)");
  assert.doesNotMatch(narrow, /\.upload-main-btn\s*\{/, "≤380 不得再单独收紧主按钮");
});

test("B4 仪表带与主操作同行、间距走令牌、窄屏不跳动", () => {
  const base = cssBlockAt(style, ".toolbar { display: flex");
  assert.match(base, /align-items:\s*center/, "工具栏垂直居中");
  assert.match(base, /flex-wrap:\s*wrap/, "窄屏允许换行");
  const top = cssBlockAt(style, ".upload-top {");
  assert.match(top, /display:\s*flex/, "仪表带与主按钮同行");
  assert.match(top, /align-items:\s*center/, "同一视线垂直居中");
  assert.match(top, /gap:\s*var\(--sp-3\)/, "同行间距走 --sp-3 令牌");
  const btn = cssBlockAt(style, ".upload-main-btn {");
  assert.match(btn, /flex:\s*none/, "主按钮宽度不参与收缩（防状态切换抖动）");
  assert.match(cssBlockAt(style, "@media (max-width: 560px)"), /\.btn,\s*\.btn-sm\s*\{\s*height:\s*30px/, "≤560 全局按钮同高规则存在");
  assert.match(
    cssBlockAt(style, "@media (max-width: 420px)"),
    /\.upload-main-btn svg\s*\{\s*display:\s*none/,
    "≤420 图标同隐"
  );
  const narrow = cssBlockAt(style, "@media (max-width: 380px)");
  assert.match(narrow, /\.upload-top\s*\{\s*gap:\s*var\(--sp-1\)/, "≤380 间距统一收紧");
  assert.doesNotMatch(narrow, /\.upload-main-btn\s*\{/, "≤380 不单独改主按钮尺寸");
});
