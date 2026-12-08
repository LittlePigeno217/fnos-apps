
"use strict";

/** 目录选择弹窗：行必须同时支持鼠标单击与键盘（回归：只绑 keydown 导致点不进去）。 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("P1 本地目录选择：行同时绑定 click 与键盘", () => {
  assert.ok(html.includes('makeRowInteractive(tr, ()=>srcClick(it));'), "src 行缺键盘绑定");
  assert.ok(html.includes('tr.addEventListener("click", ()=>srcClick(it));'), "src 行缺 click 绑定");
  assert.ok(html.includes('addEventListener("keydown"'), "makeRowInteractive 应保留键盘");
});

test("P2 115 目录选择：行同时绑定 click 与键盘", () => {
  assert.ok(html.includes('makeRowInteractive(tr, ()=>targetDirClick(it));'), "target 行缺键盘绑定");
  assert.ok(html.includes('tr.addEventListener("click", ()=>targetDirClick(it));'), "target 行缺 click 绑定");
});

test("P3 两个确认入口都会回写路径", () => {
  const s = html.indexOf("function srcConfirm()");
  const seg = html.slice(s, s + 700);
  assert.ok(seg.includes("sm.target_dir = fullPath"), "STRM 配对路径未写回");
  assert.ok(seg.includes("m.source = fullPath"), "上传配对路径未写回");
  const t = html.indexOf("function targetConfirm()");
  const tseg = html.slice(t, t + 700);
  assert.ok(tseg.includes("sm.source_cid = targetCid"), "STRM 115 目录未写回");
  assert.ok(tseg.includes("m.target_cid = targetCid"), "上传配对 115 目录未写回");
});
