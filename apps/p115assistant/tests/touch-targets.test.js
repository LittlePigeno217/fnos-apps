
"use strict";

/** 手机触摸目标 ≥44 高；网盘页错误走统一提示条（driveErrorBar）。 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("T1 560 以下：主题按钮/开关/明细/错误条按钮最小 44 高", () => {
  const rules = [
    ".theme-pick button { min-height: 44px;",
    ".switch { min-height: 44px;",
    ".so-toggle { min-height: 44px;",
    ".ui-errorbar .btn { min-height: 44px; min-width: 44px;",
  ];
  for (const r of rules) assert.ok(html.includes(r), "缺少移动端触摸规则：" + r);
});

test("T2 网盘页有统一错误条容器并接入重试", () => {
  assert.ok(html.includes('id="driveErrorBar"'), "缺少 driveErrorBar 容器");
  assert.ok(html.includes('showErrorBar("drive", msg || "加载失败", "drive")'), "加载失败未走提示条");
  assert.ok(html.includes("drive: function(){ return refreshDrive(); }"), "缺少 drive 重试映射");
  assert.ok(html.includes('hideErrorBar("drive")'), "成功时应收起提示条");
});

test("T3 其他页签的错误条容器仍在", () => {
  for (const id of ["uploadErrorBar", "signinErrorBar", "settingsErrorBar", "strmErrorBar", "dupErrorBar", "driveErrorBar"]) {
    assert.ok(html.includes('id="' + id + '"'), "缺少 " + id);
  }
});
