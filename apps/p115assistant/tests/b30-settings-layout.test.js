"use strict";

/**
 * 设置页排版六条（桌面留白 / 手机开关右对齐 / 输入框统一 / 反向删除不折 / 说明留白 / 保存行撑满）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function mobileBlock() {
  const i = HTML.indexOf("@media (max-width: 767.98px) {");
  assert.ok(i > 0, "找不到手机端媒体查询");
  // 取到下一个 @media 或文件末尾（这个块很长，截 20000 字符足够覆盖设置页规则）
  return HTML.slice(i, i + 20000);
}

test("① 桌面文字列封顶 720", () => {
  assert.match(HTML, /\.setting-main \{[^}]*max-width: 720px;[^}]*\}/, "文字列要有 720 上限");
  assert.match(HTML, /\.setting-main \{[^}]*min-width: 240px;/, "文字列要有最小宽度，不能被控件挤成一字一行");
  assert.match(mobileBlock(), /#tab-settings \.setting-row:not\(\.save-row\) \.setting-main \{ flex: 1 1 100%; max-width: none; \}/, "手机端取消上限");
});

test("② 手机端开关靠右（控件区整行右对齐）", () => {
  const m = mobileBlock();
  assert.match(m, /#tab-settings \.setting-row:not\(\.save-row\) \.setting-control \{[^}]*justify-content: flex-end;/, "控件区要右对齐");
  assert.match(m, /#tab-settings \.setting-row:not\(\.save-row\) \.setting-control \{[^}]*flex: 1 1 100% !important;/, "控件区要占整行并覆盖行内 flex-basis");
});

test("③ 手机端输入框/下拉统一吃满宽度", () => {
  const m = mobileBlock();
  assert.match(m, /#tab-settings \.setting-row:not\(\.save-row\) \.setting-control > input:not\(\[type=checkbox\]\)/, "单行输入要被覆盖");
  assert.match(m, /width: 100% !important/, "行内写死的 96/260/320 要强制吃满");
});

test("④ 反向删除：下拉 180 + 按钮同一行，提示换行", () => {
  const m = mobileBlock();
  assert.match(m, /#tab-settings \.setting-row \.strm-mode-control > select \{ flex: 0 0 180px !important; width: 180px !important;/, "下拉固定 180");
  assert.match(m, /#tab-settings \.setting-row \.strm-mode-control > select \{ flex: 0 0 180px !important;/, "手机端下拉固定 180");
  assert.match(HTML, /\.setting-hint \{[^}]*flex: 1 1 100%/, "提示文字单独占一行");
  assert.match(HTML, /\.strm-mode-row \{ flex-wrap: wrap; \}/, "反向删除行允许换行，提示才有位置");
  assert.match(HTML, /class="setting-control strm-mode-control"/, "反向删除控件要有类名");
});

test("⑤ 说明文字右侧留 2px", () => {
  assert.match(HTML, /\.setting-desc \{[^}]*padding-right: 2px;/, "说明文字右侧要留 2px");
});

test("⑥ 手机端保存行按钮撑满", () => {
  const m = mobileBlock();
  assert.match(m, /#tab-settings \.setting-row\.save-row \.btn \{ flex: 1 1 0; min-width: 0; \}/, "按钮要均分撑满");
  assert.match(m, /#tab-settings \.setting-row\.save-row \.grow \{ flex: 0 0 0; \}/, "撑满时不再留占位空白");
});

