"use strict";
// 批量整理（第 2 批）前端结构断言：入口/策略/范围单选/口令/上限/汇总。纯静态检查，不启动浏览器。
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("U1 详情弹窗里有「批量整理」入口", () => {
  assert.match(html, /id="dupBatchBtn"[^>]*onclick="openDupBatchDialog\(\)"/);
});

test("U2 四个保留策略可选", () => {
  for (const k of ['"resolution"', '"size"', '"pathDepth"', '"mtime"']) {
    assert.ok(html.indexOf(k) >= 0, k);
  }
  assert.match(html, /按清晰度优先/);
  assert.match(html, /按文件体积最大/);
  assert.match(html, /按路径更浅/);
  assert.match(html, /按加入时间最早/);
});

test("U3 范围单选默认都不选，且未选时按钮禁用", () => {
  assert.match(html, /name="dupBatchScope" value="local"/);
  assert.match(html, /name="dupBatchScope" value="cloud"/);
  const markup = html.split("<script>")[0];   // 只看静态标记，避免匹配到脚本里的 .checked 赋值
  assert.doesNotMatch(markup, /name="dupBatchScope"[^>]*checked/);
  assert.match(html, /id="dupBatchOk"[^>]*disabled/);
  assert.match(html, /请先选择删除范围/);
});

test("U4 反向删除关闭时 cloud 项置灰并给出说明", () => {
  assert.match(html, /cloudInput\.disabled = !dupBatchReverseOn/);
  assert.match(html, /当前未开启联动删网盘，无法连带删除网盘/);
});

test("U5 口令为「确认删除」，确认区含三项要素", () => {
  assert.match(html, /phrase !== "确认删除"/);
  assert.match(html, /请输入「确认删除」/);
  assert.match(html, /其中网盘也会被删/);
  assert.match(html, /单次上限/);
  assert.match(html, /超出单次上限/);
});

test("U6 执行走后端 scope 契约并展示汇总与失败原因", () => {
  assert.match(html, /call\("dup_execute", "POST", \{ scope: dupBatchScope, items: items \}\)/);
  assert.match(html, /summary/);
  assert.match(html, /blocked_history/);
  assert.match(html, /dupCurrentReport = null/);
});
