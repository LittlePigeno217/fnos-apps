"use strict";
/**
 * Vue3 骨架 UI 可达性（tablist / aria-selected / role=alert / aria-live / aria-label）
 * 与 UI-5（≤340px 顶栏换行不溢出）结构断言。
 * 旧 Node UI 的多站点弹窗已随 Python+Vue3 迁移移除，对应弹窗测试同步删除。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("U1 登录方式切换有 tablist + aria-selected", () => {
  assert.match(html, /role:"tablist","aria-label":"登录方式"/);
  assert.match(html, /role:"tab"/);
  assert.match(html, /\["aria-selected"\]/);
});

test("U2 提示消息可被读屏播报（role=alert / aria-live）", () => {
  assert.match(html, /class:"error",role:"alert"/);
  assert.match(html, /role:"status","aria-live":"polite"/);
});

test("U3 关键按钮有 aria-label", () => {
  for (const label of ["保存配置", "测试连接", "立即签到"]) {
    assert.ok(html.indexOf('"aria-label":"' + label + '"') > 0, label);
  }
});

test("U4 ≤340px 顶栏换行不溢出（UI-5）", () => {
  assert.match(html, /\.topbar\{display:flex;flex-wrap:wrap/);
  assert.match(html, /@media \(max-width: 340px\)/);
  assert.match(html, /\.topbar\{flex-direction:column;align-items:flex-start\}/);
});
