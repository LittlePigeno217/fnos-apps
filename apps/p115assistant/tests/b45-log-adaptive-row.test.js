"use strict";

/**
 * 日志行自适应：短消息单行（时间·级别·消息，约 30px），放不下才两行式。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("有自适应判定函数，且用 canvas 量文本宽度", () => {
  assert.match(HTML, /function applyLogCompact\(box\)/);
  assert.match(HTML, /ctx\.measureText\(text\)\.width/);
  assert.match(HTML, /classList\.toggle\("ls-compact", fits\)/);
});

test("单行样式：时间·级别·消息一行，来源隐藏，超出省略", () => {
  assert.match(HTML, /\.ls-line\.ls-compact\s*\{[^}]*grid-template-areas:\s*"time level msg"/);
  assert.match(HTML, /\.ls-line\.ls-compact \.ls-src\s*\{[^}]*display:\s*none/);
  assert.match(HTML, /\.ls-line\.ls-compact \.ls-area-msg\s*\{[^}]*white-space:\s*nowrap/);
});

test("判定有保护：容器没宽度或量不出宽度时不乱判", () => {
  assert.match(HTML, /box\.clientWidth < 40/);
  assert.match(HTML, /if \(!\(w > 0\)\) continue;/);
});

test("渲染后与页签显示/窗口变化时都会重新判定", () => {
  assert.match(HTML, /\[0, 120, 500, 1200, 2000\]\.forEach/);
  assert.match(HTML, /addEventListener\("resize"/);
  assert.match(HTML, /b\.dataset\.tab === "records"[\s\S]{0,200}applyLogCompact/);
});
