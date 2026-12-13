"use strict";

/**
 * 日志页改版：删自检行、工具栏两层、列表卡片、空态三态、底部跟随条。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const section = HTML.slice(HTML.indexOf('<section id="tab-records"'), HTML.indexOf('<section id="tab-dup"'));

test("自检行已删除，错误提示仍保留请求信息", () => {
  assert.equal(section.includes('id="logSelfCheck"'), false);
  assert.equal(HTML.includes("自检：最近一次请求"), false);
  assert.ok(HTML.includes("__net"), "call() 仍回传状态码/地址用于失败提示");
});

test("工具栏分两层：主操作一行、筛选 chips 一行", () => {
  assert.match(section, /id="recordsToolbar"[\s\S]*仅警告及以上[\s\S]*刷新[\s\S]*清空日志/, "主操作一行");
  assert.ok(section.includes('class="log-filter-chips"'), "筛选独立一行");
  assert.ok(section.indexOf('id="logLevelSel"') > section.indexOf("log-filter-chips"));
  assert.match(HTML, /log-earlier-inline/, "加载更早在滚动区顶部（sticky）");
});

test("列表有卡片边界，高度用 dvh", () => {
  const css = HTML.slice(0, HTML.indexOf("</style>"));
  assert.match(css, /\.records-timeline\s*\{[^}]*border:\s*1px solid var\(--border\)/);
  assert.match(css, /\.records-timeline\s*\{[^}]*max-height:\s*70dvh/);
  assert.match(css, /\.log-list-wrap\s*\{[^}]*flex:\s*1 1 auto/, "列表外壳撑满");
});

test("空态三态分开：无日志 / 无匹配 / 加载失败", () => {
  assert.ok(HTML.includes("还没有日志"));
  assert.ok(HTML.includes("没有匹配的日志（当前筛选条件）"));
  assert.ok(HTML.includes("日志加载失败，原因见上方提示"));
  assert.ok(section.includes('id="logEmptyBlock"'), "空态是块级容器");
  assert.match(HTML, /clearBtn\.hidden = !\(items\.length === 0 && active && !logLoadFailed\)/, "只有筛选无匹配才给清除筛选");
});

test("跟随提示改成底部条，不再用浮动按钮", () => {
  assert.ok(section.includes('id="logFollowBar"'), "底部跟随条");
  assert.match(HTML, /回到最新 · " \+ pendingNewCount \+ " 条新/, "合并成一个计数控件");
  assert.equal(/id="logNewBtn"[^>]*position:sticky/.test(section), false, "不再是浮动按钮");
  assert.match(HTML, /bar\.hidden = !logFollowPaused/);
});

test("手机端顶部不再被剩余高度撑开（内容从 69px 开始）", () => {
  const mobile = HTML.slice(HTML.indexOf("@media (max-width: 767.98px)"));
  assert.match(mobile, /\.app \{ align-content: start; \}/, "网格内容不足时不得把余高摊给顶部条");
  assert.equal(/\.app:has\(#tab-dup:not\(\[hidden\]\)\) \{ align-content: start; \}/.test(HTML), false,
    "旧的特例写法已替换为通用规则");
});
