"use strict";
/**
 * UI-7（弹窗可达性：Esc / 焦点陷阱 / role=alert / aria-label）与 UI-5（≤340px 顶栏不溢出）结构断言。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("U1 三个弹窗都有 role=dialog + aria-modal", () => {
  for (const id of ["loginModal", "siteModal", "addModal"]) {
    const re = new RegExp('<div id="' + id + '"[^>]*role="dialog"[^>]*aria-modal="true"');
    assert.match(html, re, id + " 缺 role/aria-modal");
  }
  assert.match(html, /id="siteModal"[^>]*aria-labelledby="modalTitle"/);
  assert.match(html, /id="addModal"[^>]*aria-labelledby="addTitle"/);
});

test("U2 焦点陷阱 + Esc 关闭（与 p115 同一套做法）", () => {
  assert.match(html, /function bindModalA11y\(\)/);
  assert.match(html, /ev\.key !== "Escape"/);
  assert.match(html, /ev\.key !== "Tab"/);
  assert.match(html, /ev\.shiftKey && document\.activeElement === first/);
  assert.match(html, /else if \(!ev\.shiftKey && document\.activeElement === last\)/);
  assert.match(html, /bindModalA11y\(\);/);
});

test("U3 提示消息可被读屏播报（role=alert / aria-live）", () => {
  assert.match(html, /id="toastBox"[^>]*aria-live="assertive"/);
  assert.match(html, /el\.setAttribute\("role", "alert"\)/);
});

test("U4 关键按钮/开关有 aria-label（窄屏图标化后仍可读）", () => {
  for (const label of ["站点签到", "运行设置", "运行日志", "签到历史"]) {
    assert.ok(html.indexOf('aria-label="' + label + '"') > 0, label);
  }
  assert.match(html, /id="cfgEnabled"[^>]*aria-label=/);
  assert.match(html, /id="cfgNotify"[^>]*aria-label=/);
  assert.match(html, /id="cfgProxyEnabled"[^>]*aria-label=/);
});

test("U5 ≤340px 顶栏换行不溢出（UI-5）", () => {
  assert.match(html, /\.topbar{\  flex-wrap: wrap/);
  assert.match(html, /@media \(max-width: 340px\)/);
  assert.match(html, /\.topbar{\  flex-direction: column; align-items: flex-start/);
  assert.match(html, /\.topbar \.chip #appChipText{\  overflow: hidden; text-overflow: ellipsis/);
});
