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
const cardStart = HTML.indexOf('id="strmReverseDelete"');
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

test("自动删除条件必须说全五个，不能少成四个", () => {
  const rules = renderRegion.slice(renderRegion.indexOf("AUTO_DELETE_RULES"), renderRegion.indexOf("AUTO_DELETE_RULES") + 400);
  assert.ok(rules.includes("五个条件"), "文案要写明是五个条件");
  for (const item of ["同一个配对", "同一个云端目录", "只有一个同名文件", "大小完全一样", "没被别的记录占用"]) {
    assert.ok(rules.includes(item), "五个条件里少了：「" + item + "」");
  }
  assert.equal(/四条|4 条/.test(rules), false, "不得写成四条");
});

test("主界面只留两个开关，其余收进「高级」折叠", () => {
  assert.ok(card.includes('id="strmReverseDelete"'), "反向删除开关要在主界面");
  assert.ok(card.includes('id="autoDeleteToggle"'), "自动删除开关要在主界面");
  const advStart = card.indexOf('id="strmAdvancedBox"');
  assert.ok(advStart > 0, "要有高级折叠");
  const adv = card.slice(advStart);
  assert.ok(card.includes("<details class=\"strm-advanced\""), "高级区必须是可折叠的，默认收起");
  for (const id of ["strmPollSeconds", "strmRetentionDays", "strmJournalToggle"]) {
    assert.ok(adv.includes('id="' + id + '"'), "高级区缺少：" + id);
  }
  // 三个高级项不许出现在折叠之外
  const beforeAdv = card.slice(0, advStart);
  for (const id of ["strmPollSeconds", "strmRetentionDays", "strmJournalToggle"]) {
    assert.equal(beforeAdv.includes('id="' + id + '"'), false, id + " 不应露在折叠外面");
  }
});

test("每个开关都配一句「为什么」，且是人话", () => {
  assert.ok(card.includes("删掉本地播放文件，云端片子和字幕也会跟着删"), "反向删除缺一句原因");
  assert.ok(card.includes("多久看一眼播放文件还在不在"), "检查间隔缺一句原因");
  assert.ok(card.includes("删过的路径要留痕"), "记录保留缺一句原因");
  assert.ok(card.includes("能看到停在哪一步"), "事务记录缺一句原因");
  assert.ok(renderRegion.includes("只提醒你，不会自动删云端"), "自动删除关闭态缺一句说明");
});

test("按钮文案也跟着换成动作词", () => {
  assert.ok(card.includes(">现在处理<"), "「立即处理」要改成「现在处理」");
  assert.ok(card.includes("清理多余播放文件"), "「强制清理孤儿」要换成动作词");
  assert.ok(card.includes("都删掉云端文件"), "待确认区的确认按钮要说清做什么");
  assert.ok(card.includes("都保留，重新生成播放文件"), "放弃按钮要说清结果");
});

