"use strict";
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const html = readFileSync(join(__dirname, '../fnos/app/ui/index.html'), 'utf8');
function page(id) {
  const start = html.indexOf(`<section id="tab-${id}"`);
  assert.ok(start >= 0, id);
  return html.slice(start, html.indexOf('</section>', start));
}
test('PL1 链接配对先于概览和操作，一次生成只从更多进入', () => {
  const h = page('link');
  assert.match(h, /id="strmList"[\s\S]*id="strmOverview"[\s\S]*runStrmSync\(\)[\s\S]*id="strmMore"/);
  assert.match(h, /id="strmMore"[\s\S]*>对指定目录生成一次<\/button>[\s\S]*?<\/details>/);
  for (const id of ['strmList','strmOverview','strmOnceCard','strmHelp']) assert.equal(h.split(`id="${id}"`).length, 2);
});
test('PL2 签到状态和按钮同区，结果独立且设置折叠，无恒空来源', () => {
  const h = page('signin');
  assert.doesNotMatch(html, /signinSource/);
  assert.match(h, /class="signin-head"[\s\S]*id="signinTodayState"[\s\S]*checkinNow\(\)[\s\S]*id="signinResult"/);
  assert.match(h, /<details id="signinSettings"[^>]*>\s*<summary[^>]*>[^<]+<\/summary>[\s\S]*id="checkinEnabled"[\s\S]*id="checkinTimeRange"[\s\S]*saveSigninCfg\(\)[\s\S]*?<\/details>/);
});
test('PL3 网盘祖先可直达，类型在名称中，取链结果紧邻触发行', () => {
  const h = page('drive');
  assert.match(h, /id="upBtn"[\s\S]*<nav[^>]*id="crumb"/);
  assert.doesNotMatch(h, /termline|term-cursor|col-type|❯/);
  assert.match(h, /<template id="driveLinkTemplate">\s*<div[^>]*id="linkResultCard"/);
  assert.match(html, /item\.addEventListener\("click", \(\)=>jumpDriveDepth\(depth\)\)/);
  assert.match(html, /class="name" title=[^\n]+<small class="drive-type"/);
  assert.match(html, /trigger\.closest\("tr"\)\.after\(row\)/);
  const jump = html.match(/function jumpDriveDepth\(depth\)\{[\s\S]*?\n\}/)[0];
  const result = new Function(`${jump};let cid='c', stack=['0','a','b'], nameStack=['A','B','C']; let calls=0; function refreshDrive(){calls++} jumpDriveDepth(1); return {cid,stack,nameStack,calls}`)();
  assert.deepEqual(result, {cid:'a',stack:['0'],nameStack:['A'],calls:1});
});
test('PL4 上传配对引导只在摘要，任务空态不重复', () => {
  const h = page('upload');
  assert.equal((h.match(/gotoSettingsUpload\(\)/g) || []).length, 1);
  assert.doesNotMatch(h.slice(h.indexOf('id="taskEmpty"'),h.indexOf('id="mappingBrief"')), /设置|gotoSettingsUpload/);
});
test('PL5 STRM 生成和反向删除归在同卡，原互斥判断保留', () => {
  const h = page('settings');
  const group = h.slice(h.indexOf('id="strmGenGroup"'), h.indexOf('class="settings-group danger-zone"'));
  assert.match(group, /<header>STRM<\/header>[\s\S]*id="strmBaseUrl"[\s\S]*id="strmReverseDelete"[\s\S]*id="strmDeleteStatusLine"/);
  assert.doesNotMatch(h.slice(h.indexOf('class="settings-group danger-zone"')), /id="strmReverseDelete"/);
  assert.match(html, /on && String\(cfgSnapshot\.upload_conflict_policy \|\| "ask"\) === "reupload"/);
});
test('PL6 查重预览和结果空时没有布局盒', () => {
  const h = page('dup');
  for (const id of ['dupPreview','dupResult']) assert.match(h, new RegExp(`id="${id}" hidden></div>`));
  assert.match(html, /#dupPreview:empty, #dupResult:empty \{ display: none; \}/);
});
test('PL7 日志操作和全部筛选控件共用一个工具栏', () => {
  const h = page('records');
  const bar = h.slice(h.indexOf('id="recordsToolbar"'),h.indexOf('id="recordsTimeline"'));
  for (const id of ['warnPlusBtn','logEarlierBtn','logLevelSel','logSourceSel','logRangeSel','logKeyword']) assert.ok(bar.includes(`id="${id}"`),id);
  assert.equal((h.match(/class="toolbar\b/g) || []).length,1);
  assert.doesNotMatch(h, /class="seg seg-tight"/);
});
