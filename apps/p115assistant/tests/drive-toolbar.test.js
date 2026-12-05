"use strict";

/**
 * 网盘页工具栏：上级置左 + 扫码登录按需显示（Z1–Z4）
 *
 *   Z1 「上级」是 .seg-nav 第一个子元素，位于路径框之前；间距用 gap 令牌
 *   Z2 正常登录态 / 状态缺失时扫码登录隐藏（hidden 属性，不可聚焦）
 *   Z3 未登录 / auth_mode:none / 接口报登录过期时扫码登录显示且可点击
 *   Z4 显隐不改变工具栏行数/行高：桌面单行 nowrap + 路径可压缩；
 *      窄屏路径独占一行、按钮固定第二行（order 布局）
 *
 * 运行：node --test tests/drive-toolbar.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function fnSourceFor(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "找不到函数 " + name);
  let depth = 0;
  for (let i = m.index; i < src.length; i += 1) {
    if (src.charCodeAt(i) === 123) depth += 1;
    else if (src.charCodeAt(i) === 125) {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数不闭合：" + name);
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
  throw new Error("CSS 块不闭合：" + selector);
}

// 直接执行页面里的 authStateOf + applyAuthStatus，用假 el 读取 hidden 结果
function qrHiddenFor(status, expired) {
  const src = fnSourceFor(html, "authStateOf") + "\n" + fnSourceFor(html, "applyAuthStatus");
  const fn = new Function("status", "expired", [
    "let qrAuthExpired = expired;",
    "const els = { qrBtn: { hidden: false } };",
    "const el = (id) => els[id];",
    src,
    "applyAuthStatus(status);",
    "return els.qrBtn.hidden;",
  ].join("\n"));
  return fn(status, expired);
}

test("Z1 上级按钮是网盘工具栏第一个元素", () => {
  const anchor = '<div class="seg seg-nav">';
  const s = html.indexOf(anchor);
  assert.ok(s >= 0, "找不到 .seg-nav");
  const m = html.slice(s + anchor.length).match(/^\s*<(\w+)([^>]*)>/);
  assert.ok(m, "找不到 .seg-nav 首个子元素");
  assert.equal(m[1], "button", ".seg-nav 首个子元素必须是按钮");
  assert.match(m[2], /id="upBtn"/, "首个子元素必须是上级按钮");

  const up = html.indexOf('id="upBtn"');
  const crumb = html.indexOf('id="crumb"');
  const qr = html.indexOf('id="qrBtn"');
  assert.ok(up < crumb && crumb < qr, "DOM 顺序应为 上级 → 路径 → 其他按钮");

  const navCss = cssBlockAt(html, ".seg-nav { display: flex");
  assert.match(navCss, /gap:\s*var\(--sp-2\)/, "间距必须用 gap 令牌");
});

test("Z2 正常登录态下扫码登录隐藏且不可达", () => {
  assert.match(html, /<button[^>]*id="qrBtn"[^>]*\shidden(?:\s|>)/, "首屏标记必须带 hidden");

  const normal = [
    { authenticated: true, auth_mode: "cookie", user_id: "1" },
    { authenticated: true, auth_mode: "open", user_id: "1" },
  ];
  for (const st of normal) {
    assert.equal(qrHiddenFor(st, false), true, "正常登录态必须隐藏：" + JSON.stringify(st));
  }
  for (const st of [{}, null, { authenticated: true }, { authenticated: "true", auth_mode: "cookie" }]) {
    assert.equal(qrHiddenFor(st, false), true, "状态无法判断时默认隐藏：" + JSON.stringify(st));
  }

  const applySrc = fnSourceFor(html, "applyAuthStatus");
  assert.match(applySrc, /b\.hidden\s*=/, "必须切 hidden 属性（键盘不可达）");
  assert.doesNotMatch(applySrc, /display\s*[:=]/, "不得用 CSS display 隐藏");
});

test("Z3 异常登录态下扫码登录显示且可点击", () => {
  const qrTag = html.match(/<button[^>]*id="qrBtn"[^>]*>/);
  assert.ok(qrTag, "找不到扫码登录按钮");
  assert.match(qrTag[0], /onclick="openQr\(\)"/, "扫码登录入口必须保留");

  assert.equal(qrHiddenFor({ authenticated: false, auth_mode: "none" }, false), false, "未登录必须显示");
  assert.equal(qrHiddenFor({ authenticated: true, auth_mode: "none" }, false), false, "auth_mode:none 必须显示");
  assert.equal(qrHiddenFor({ authenticated: true, auth_mode: "cookie" }, true), false, "登录过期标记必须显示");

  const rd = fnSourceFor(html, "refreshDrive");
  assert.match(rd, /qrAuthExpired=true/, "接口报登录失效时必须置过期标记");
  assert.match(rd, /重新扫码|登录超时|登录状态已失效/, "过期识别规则必须存在");
  assert.match(rd, /qrAuthExpired=false/, "刷新成功必须清过期标记");
});

test("Z4 扫码登录显隐不改变工具栏布局", () => {
  const navCss = cssBlockAt(html, ".seg-nav { display: flex");
  assert.match(navCss, /flex-wrap:\s*nowrap/, "桌面单行，不因按钮增减换行");
  assert.match(navCss, /gap:\s*var\(--sp-2\)/);
  assert.doesNotMatch(navCss, /(?:^|;)\s*(?:width|height)\s*:/, "容器不得写死宽高");

  const termCss = cssBlockAt(html, ".seg-nav .drive-crumb {");
  assert.match(termCss, /min-width:\s*0/, "路径框必须可压缩");
  assert.match(termCss, /flex:\s*1 1 220px/, "路径框用弹性宽度吸收按钮增减");
  assert.match(cssBlockAt(html, ".seg-nav > .btn {"), /flex:\s*none/, "上级按钮不得被压缩");

  const mobile = cssBlockAt(html, "@media (max-width: 560px)");
  assert.match(mobile, /\.seg-nav \{ flex-wrap: wrap; \}/, "窄屏允许分行");
  assert.match(mobile, /\.seg-nav \.drive-crumb \{ flex: 1 1 100%; order: 1; \}/, "窄屏路径第一行");
  assert.match(mobile, /\.seg-nav > \.btn \{ order: 2; \}/, "窄屏上级在按钮行首位");
  assert.match(mobile, /\.seg-nav \.toolbar \{ order: 3; \}/, "窄屏按钮组固定第二行");
});
