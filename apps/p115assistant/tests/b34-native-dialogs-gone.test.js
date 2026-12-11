"use strict";

/**
 * 原生弹窗清零：失败/结果用单按钮「知道了」，需要选择的地方用双按钮确认。
 * 死代码（7 个函数）已删除。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("页面里原生 alert / confirm / prompt 归零", () => {
  const calls = [...HTML.matchAll(/(^|[^.\w])(alert|confirm|prompt)\(/g)].map((m) => m[2]);
  const real = calls.filter((k) => k !== undefined);
  assert.deepEqual(real, [], "还有原生弹窗：" + real.join(","));
});

test("单按钮提示 showNotice 存在且隐藏取消", () => {
  const i = HTML.indexOf("function showNotice(");
  assert.ok(i > 0, "要新增 showNotice");
  const seg = HTML.slice(i, i + 400);
  assert.match(seg, /hideCancel: true/, "单按钮提示不该有取消");
  assert.match(seg, /okText: okText \|\| "知道了"/, "默认按钮是「知道了」");
});

test("失败提示都写清原因，不只四个字", () => {
  const must = [
    ["保存失败", /"原因：" \+ \(r\.message/],
    ["开关保存", /"原因：" \+ \(\(r && r\.message\)/],
    ["逐条处理", /"处理失败：" \+ label/],
  ];
  for (const [name, re] of must) {
    assert.match(HTML, re, name + " 缺原因说明");
  }
  assert.ok(HTML.includes("这条还没被处理，可以稍后重试"), "处理失败要说明条目状态");
  assert.ok(HTML.includes("排队中的条目没有被删除"), "排队失败要说明结果");
  assert.ok(HTML.includes("本地文件没有被删除"), "清理失败要说明结果");
});

test("生成一次：双按钮确认，写清源/输出目录", () => {
  const i = HTML.indexOf("const okOnce = await confirmAction({");
  assert.ok(i > 0, "生成一次要走自绘确认");
  const seg = HTML.slice(i, i + 500);
  assert.match(seg, /title: "生成一次 STRM"/);
  assert.match(seg, /源目录：/);
  assert.match(seg, /输出目录：/);
  assert.match(seg, /okText: "开始生成"/);
  assert.equal(seg.includes("confirm("), false, "不能再有原生 confirm");
});

test("7 个死函数已删除，且没有残留调用", () => {
  const dead = ["onStrmModeChange", "dismissAndRebuild", "resolveStrmConfirm", "retryStrmReverseDelete", "forceStrmCleanup", "renderStrmDeleteConfirm", "renderStrmRebuild"];
  for (const fn of dead) {
    assert.equal(HTML.includes(fn), false, "死函数还在：" + fn);
  }
});

test("自绘弹窗才有的取消按钮逻辑：hideCancel 时改聚焦确认", () => {
  assert.match(HTML, /cancelBtn\.hidden = opts\.hideCancel === true/, "要支持隐藏取消");
  assert.match(HTML, /if \(cancelBtn && cancelBtn\.hidden\) el\("uiDialogOk"\)\.focus\(\)/, "隐藏取消时焦点给确认");
});

