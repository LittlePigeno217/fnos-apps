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

test("自动删除条件必须说全五个，不能少成四个", () => {
  const rules = renderRegion.slice(renderRegion.indexOf("AUTO_DELETE_RULES"), renderRegion.indexOf("AUTO_DELETE_RULES") + 400);
  assert.ok(rules.includes("五个条件"), "文案要写明是五个条件");
  for (const item of ["同一个配对", "同一个云端目录", "只有一个同名文件", "大小完全一样", "没被别的记录占用"]) {
    assert.ok(rules.includes(item), "五个条件里少了：「" + item + "」");
  }
  assert.equal(/四条|4 条/.test(rules), false, "不得写成四条");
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
  assert.ok(sel.includes("等你决定"), "「只提醒」档要说明结果");
  assert.ok(sel.includes("条件全对才删"), "「自动删除」档要说明条件");
  assert.ok(renderRegion.includes("条件全对才自动删云端"), "自动档缺一句为什么");
  assert.ok(renderRegion.includes("发现你删了播放文件会提醒"), "只提醒档缺一句为什么");
});

test("按钮文案也跟着换成动作词", () => {
  assert.ok(card.includes(">现在处理<"), "「立即处理」要改成「现在处理」");
  assert.ok(card.includes("清理多余播放文件"), "「强制清理孤儿」要换成动作词");
  assert.ok(card.includes("都删掉云端文件"), "待确认区的确认按钮要说清做什么");
  assert.ok(card.includes("都保留，重新生成播放文件"), "放弃按钮要说清结果");
});

