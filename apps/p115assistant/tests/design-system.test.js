"use strict";

/**
 * 设计规范自动检查（对应 docs/design-system.md）。
 * 改样式或新增页签后跑本文件；失败说明偏离规范。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "../fnos/app/ui/index.html"), "utf8");
// 去掉脚本，只看静态标记，避免匹配到 JS 里的拼接字符串
const markup = html.replace(/<script[\s\S]*?<\/script>/g, "");
// 去掉已隐藏的旧日志 DOM（历史遗留，待退役）
const cleanMarkup = (() => {
  const a = markup.indexOf('<div class="tab-stack records-stack">');
  if (a < 0) return markup;
  const b = markup.indexOf("</section>", a);
  return markup.slice(0, a) + markup.slice(b);
})();

const TABS = ["drive", "upload", "signin", "link", "records", "dup", "settings"];

function tabHtml(name) {
  const a = markup.indexOf(`id="tab-${name}"`);
  assert.ok(a >= 0, `找不到页签 ${name}`);
  const b = markup.indexOf("</section>", a);
  return markup.slice(a, b);
}

test("DS1 间距四档 token 存在", () => {
  for (const t of ["--sp-1: 4px", "--sp-2: 8px", "--sp-3: 12px", "--sp-4: 16px"]) {
    assert.ok(html.includes(t), `缺少间距 token ${t}`);
  }
});

test("DS2 卡片只有一种：ui-card 定义唯一外观，内容容器都带 ui-card", () => {
  const defs = html.match(/\.ui-card[^{]*\{[^}]*border-radius[^}]*\}/g) || [];
  assert.ok(defs.length >= 1, "必须存在 .ui-card 圆角/边框/底色/阴影定义");
  assert.ok((cleanMarkup.match(/class="[^"]*\bui-card\b/g) || []).length >= 10, "内容容器应普遍带 ui-card");
  for (const t of ["drive", "upload", "signin", "link", "dup", "settings"]) {
    assert.match(tabHtml(t), /\bui-card\b/, `${t} 页应使用 ui-card 容器`);
  }
});

test("DS3 折叠只有一种：静态 <details> 全部带 .fold", () => {
  const re = /<details\b([^>]*)>/g;
  let m;
  while ((m = re.exec(cleanMarkup))) {
    assert.match(m[1], /class="[^"]*\bfold\b[^"]*"/, `折叠缺少 .fold：${m[0]}`);
  }
  assert.doesNotMatch(cleanMarkup, /<summary class="btn"/, "折叠摘要不得伪装成按钮");
});

test("DS4 危险按钮只有一种描边样式，实心红不存在", () => {
  const rule = html.match(/\.btn\.btn-danger\s*\{[^}]*\}/);
  assert.ok(rule, "必须存在 .btn.btn-danger 规则");
  assert.match(rule[0], /background:\s*var\(--card\)/, "危险按钮必须是描边（卡片底色）");
  assert.doesNotMatch(html, /btn-danger-solid|btn-danger-fill/, "不得引入实心红危险按钮类");
});

test("DS5 术语统一", () => {
  assert.doesNotMatch(cleanMarkup, /清理查重历史/, "查重历史应叫「清空查重历史」");
  assert.doesNotMatch(cleanMarkup, /对指定目录生成一次/, "应统一为「临时生成一次」");
  assert.doesNotMatch(cleanMarkup, /(?<!STRM（)全量生成/, "应统一为「生成 STRM（全量）」");
  assert.ok(cleanMarkup.includes("生成 STRM（全量）"), "按钮应有「生成 STRM（全量）」");
});

test("DS6 页头：每个页签恰好一行 page-desc", () => {
  for (const t of TABS) {
    const sec = tabHtml(t);
    const n = (sec.match(/class="page-desc"/g) || []).length;
    assert.equal(n, 1, `${t} 页应恰好一处 page-desc（实际 ${n}）`);
  }
});

test("DS7 每页最多一个 primary 按钮", () => {
  for (const t of TABS) {
    const sec = tabHtml(t);
    const n = (sec.match(/class="[^"]*\bprimary\b[^"]*"/g) || []).length;
    assert.ok(n <= 1, `${t} 页有 ${n} 个 primary 按钮，只允许 1 个`);
  }
});

test("DS8 内联间距不写死 6/14px", () => {
  assert.doesNotMatch(cleanMarkup, /style="[^"]*(?:margin|padding)[^"]*:\s*(?:[^;"]*\s)?(?:6|14)px/, "内联间距应走 token");
});
