"use strict";

/**
 * 批 5 第 2 步：前端清理五项。
 *
 *   C1 loadMoreHistory / loadEarlierLogs in-flight 防重 + finally 恢复
 *   C2 .subtab* 因 ui-tokens 依赖而保留
 *   C3 histItemHtml 已删除
 *   C4 转义合并后文本/属性上下文输出与合并前一致
 *
 * 运行：node --test tests/p5-step2-cleanup.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..");
const UI = path.join(ROOT, "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");
const uiTokens = fs.readFileSync(path.join(__dirname, "ui-tokens.test.js"), "utf8");

function fnSource(name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(html);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = html.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    else if (html[i] === "}") {
      depth -= 1;
      if (depth === 0) return html.slice(m.index, i + 1);
    }
  }
  throw new Error("函数花括号不闭合：" + name);
}

test("C1 历史/日志分页均有 in-flight 防重与 finally 恢复", () => {
  const hist = fnSource("loadMoreHistory");
  assert.match(hist, /if \(historyLoading \|\| !historyHasMore/);
  assert.match(hist, /historyLoading = true/);
  assert.match(hist, /btn\.disabled = true/);
  assert.match(hist, /finally\s*\{[\s\S]*historyLoading = false[\s\S]*btn\.disabled = false/);

  const log = fnSource("loadEarlierLogs");
  assert.match(log, /if \(logEarlierLoading\) return/);
  assert.match(log, /logEarlierLoading = true/);
  assert.match(log, /btn\.disabled = true/);
  assert.match(log, /finally\s*\{[\s\S]*logEarlierLoading = false[\s\S]*btn\.disabled = false/);
});

test("C2 .subtab* 已删除，ui-tokens 改用真实选择器", () => {
  assert.equal(html.includes(".subtab"), false, "UI 不得再残留 .subtab 规则");
  assert.equal(uiTokens.includes(".subtab"), false, "ui-tokens 不得再引用 .subtab");
  assert.ok(uiTokens.includes("账户头像"), "U4 应改用账户头像等真实选择器");
});

test("C3 histItemHtml 已删除，统一走 recordLineHtml", () => {
  assert.equal(html.includes("function histItemHtml"), false);
  assert.ok(html.includes("function recordLineHtml("));
});

test("C4 转义核心合并后文本/属性输出不变", () => {
  const src = fnSource("escapeHtml") + "\n" + fnSource("esc") + "\n" + fnSource("escAttr") + "\nreturn { escapeHtml, esc, escAttr };";
  const fns = new Function(src)();
  const input = '&<>"\'';

  // 合并前：escapeHtml 只转 &<>；esc/escAttr 额外转双引号。
  assert.equal(fns.escapeHtml(input), '&amp;&lt;&gt;"\'');
  assert.equal(fns.esc(input), "&amp;&lt;&gt;&quot;'");
  assert.equal(fns.escAttr(input), "&amp;&lt;&gt;&quot;'");
  assert.equal(fns.escAttr(input), fns.esc(input));

  // 属性上下文：title="…" 的引号必须转义，不能提前闭合。
  const attr = 'title="' + fns.escAttr('a"b<c&d') + '"';
  assert.equal(attr, 'title="a&quot;b&lt;c&amp;d"');
  assert.equal(attr.includes('"a"b'), false);
});
