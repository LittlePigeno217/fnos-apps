"use strict";

/**
 * 反向删除界面精简（只改展示）：术语说人话、配置收进高级、每条一句原因。
 * 断言的是「用户看得到的文案」，不做实现细节绑定。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

// 反向删除卡片 + 相关渲染函数（只看用户能看到的这段）
const cardStart = HTML.indexOf('id="strmReverseSwitch"');
const cardEnd = HTML.indexOf('settings-group danger-zone', cardStart);
const card = HTML.slice(cardStart - 1200, cardEnd > 0 ? cardEnd : cardStart + 8000);
const scriptStart = HTML.indexOf('/* ---- STRM 反向删除');
const renderRegion = HTML.slice(scriptStart, scriptStart + 26000);

test("卡片里不再出现内部术语", () => {
  const forbidden = ["待确认", "墓碑", "冻结", "台账意图", "扫描级", "快照"];
  for (const word of forbidden) {
    assert.equal(card.includes(word), false, "反向删除卡片不应再出现：「" + word + "」");
  }
});

test("说明文案改成直删（不再提五个条件）", () => {
  const title = (card.match(/title="([^"]*删掉本地 STRM[^"]*)"/) || [])[1] || "";
  assert.ok(title.length > 20, "悬停提示要承载完整说明");
  assert.equal(/五个条件|条件全对/.test(title), false, "不再走证据判定，文案不能还写五个条件");
  assert.ok(title.includes("删掉本地 STRM，网盘对应的媒体文件和它的字幕、海报会一起删"), "要写清删什么");
  assert.ok(title.includes("同名词幕") || title.includes("字幕"), "要写清连带字幕");
  assert.ok(title.includes("115 回收站"), "要写清能不能恢复");
  assert.ok(title.includes("一集不剩"), "目录级共用文件的规则要写清");
  assert.ok(title.includes("程序自己删的"), "自删跳过要写清");
});

test("反向删除只剩三样：开关 / 待处理入口 / 一句记录", () => {
  assert.equal(card.includes('id="strmModeSelect"'), false, "不再有三档下拉");
  assert.ok(card.includes('id="strmReverseSwitch"'), "要有一个开关");
  assert.ok(card.includes('id="strmPendingBtn"'), "要有一个待处理入口");
  assert.ok(card.includes('id="strmLastRun"'), "要有一句上次处理记录");
  for (const gone of ["strmConfirmBox", "strmRebuildBox", "autoRunLog", "ledgerWriteLine", "strmDeleteStatusLine", "strmForceCleanupBtn", "strmReverseRetryBtn"]) {
    assert.equal(card.includes(gone), false, "设置页不该再出现：" + gone);
  }
});

test("开关 / 入口 / 记录都写清了做什么", () => {
  assert.ok(card.includes("删掉本地 STRM，网盘对应的媒体文件和它的字幕、海报会一起删"), "开关缺一句说明");
  assert.ok(card.includes("进 115 回收站，能找回"), "要写清能不能恢复");
  assert.ok(card.includes("同目录的剧集封面只在这个目录一集不剩时才清"), "目录级共用文件规则要写清");
  assert.ok(card.includes("程序自己删的一律跳过"), "自删跳过要写清");
  assert.ok(renderRegion.includes("待处理 "), "入口要显示多待处理");
});

test("按钮文案：入口与弹窗内动作都是动词", () => {
  assert.ok(card.includes('openStrmPending()'), "待处理入口要能开弹窗");
  assert.ok(renderRegion.includes("删掉网盘"), "弹窗里要有「删掉网盘」");
  assert.ok(renderRegion.includes("保留并重新生成"), "弹窗里要有「保留并重新生成」");
  assert.ok(renderRegion.includes("立即重新生成"), "弹窗里要有「立即重新生成」");
});

