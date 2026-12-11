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
const cardStart = HTML.indexOf('id="strmModeSelect"');
const cardEnd = HTML.indexOf('settings-group danger-zone', cardStart);
const card = HTML.slice(cardStart - 2000, cardEnd > 0 ? cardEnd : cardStart + 6000);
const scriptStart = HTML.indexOf('/* ---- STRM 反向删除');
const renderRegion = HTML.slice(scriptStart, scriptStart + 26000);

test("卡片里不再出现内部术语", () => {
  const forbidden = ["待确认", "墓碑", "冻结", "台账意图", "扫描级", "快照"];
  for (const word of forbidden) {
    assert.equal(card.includes(word), false, "反向删除卡片不应再出现：「" + word + "」");
  }
});

test("自动档文案改成直删（不再提五个条件）", () => {
  const rules = renderRegion.slice(renderRegion.indexOf("AUTO_DELETE_RULES"), renderRegion.indexOf("AUTO_DELETE_RULES") + 600);
  assert.equal(/五个条件|条件全对/.test(rules), false, "不再走证据判定，文案不能还写五个条件");
  assert.ok(rules.includes("删掉本地播放文件后，云端对应的媒体文件会一起删"), "要写清删什么");
  assert.ok(rules.includes("同名词幕"), "要写清连带字幕");
  assert.ok(rules.includes("115 回收站"), "要写清能不能恢复");
  assert.ok(rules.includes("只有这个目录里一集都不剩时才会一起清掉"), "目录级共用文件的规则要写清");
  assert.ok(rules.includes("程序自己删的"), "自删跳过要写清");
});

test("主界面只有一个三档开关，三个高级项都不再暴露", () => {
  assert.ok(card.includes('id="strmModeSelect"'), "只能有一个三档选择控件");
  const select = card.slice(card.indexOf('id="strmModeSelect"'), card.indexOf("</select>", card.indexOf('id="strmModeSelect"')));
  for (const v of ["off", "notify", "auto"]) {
    assert.ok(select.includes('value="' + v + '"'), "三档缺少：" + v);
  }
  for (const gone of ["autoDeleteToggle", "strmAdvancedBox", "strmPollSeconds", "strmRetentionDays", "strmJournalToggle"]) {
    assert.equal(card.includes(gone), false, "不应再暴露：" + gone);
  }
});

test("三档每档都配一句人话说明", () => {
  assert.ok(card.includes("删掉本地播放文件，云端片子和字幕也会跟着删"), "反向删除缺一句原因");
  const sel = card.slice(card.indexOf('id="strmModeSelect"'), card.indexOf("</select>", card.indexOf('id="strmModeSelect"')));
  assert.ok(sel.includes("不跟着删云端"), "「关闭」档要说明结果");
  assert.ok(sel.includes("只记日志，云端不动"), "「只提醒」档要说明结果");
  assert.ok(sel.includes("删了本地就删云端"), "「自动删除」档要说明结果");
  assert.ok(renderRegion.includes("删了本地就删云端"), "自动档缺一句说明");
  assert.ok(renderRegion.includes("只记一条日志，云端一点不动"), "只提醒档缺一句说明");
});

test("按钮文案也跟着换成动作词", () => {
  assert.ok(card.includes(">现在处理<"), "「立即处理」要改成「现在处理」");
  assert.ok(card.includes("清理多余播放文件"), "「强制清理孤儿」要换成动作词");
  assert.ok(card.includes("都删掉云端文件"), "待确认区的确认按钮要说清做什么");
  assert.ok(card.includes("都保留，重新生成播放文件"), "放弃按钮要说清结果");
});

