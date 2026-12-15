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
test('PL1 链接配对先于概览和操作，一次生成在操作行可见', () =>{ 
  const h = page('link');
  assert.match(h, /id="strmList"[\s\S]*id="strmOverview"[\s\S]*runStrmSync\(\)[\s\S]*strm-actions-note/);
  assert.match(h, /id="strmAddBtn"[\s\S]*id="strmGenerateBtn"[\s\S]*id="strmOnceBtn"[\s\S]*>临时生成一次<\/button>[\s\S]*strm-actions-note/);
  assert.doesNotMatch(h, /id="strmMore"|⋯ 更多/, "STRM 页不再有「更多」折叠");
  assert.match(h, /STRM（播放文件，\.strm）只在本地生成播放链接[\s\S]*id="strmHelp"/, "说明与帮助直接可见");
  for (const id of ['strmList','strmOverview','strmOnceCard','strmHelp']) assert.equal(h.split(`id="${id}"`).length, 2);
});
test('PL2 签到状态和按钮同区，结果走 toast，设置折叠', () => {
  const h = page('signin');
  assert.doesNotMatch(html, /signinSource|signinResult/);
  assert.match(h, /class="signin-status-head"[\s\S]*id="signinTodayState"[\s\S]*checkinNow\(\)/);
  // 设置与「立即签到」同一行：展开的控件也在这行里，不再用 details 上下铺开
  assert.match(h, /class="signin-status-head"[\s\S]*id="signinCfgToggle"[\s\S]*checkinNow\(\)[\s\S]*id="signinCfg"[\s\S]*id="checkinEnabled"[\s\S]*id="checkinTimeRange"[\s\S]*saveSigninCfg\(\)/);
  assert.doesNotMatch(h, /<details id="signinSettings"/, "设置不再占用独立的折叠行");
  assert.match(html, /function toggleSigninCfg\(\)/);
  assert.match(html, /call\("checkin_now",[^\n]+showToast\(/);
});
test('PL3 网盘单行路径与单一上级，类型独立，取链在表格外展开', () => {
  const h = page('drive');
  assert.equal((h.match(/id="upBtn"/g)||[]).length,1);
  assert.match(h, /<div class="drive-path" id="crumb"[^>]*title="\/">/);
  assert.doesNotMatch(h, /termline|term-cursor|❯/);
  assert.doesNotMatch(h, /col-type/, "类型列已移除");
  assert.match(h, /<th class="name-col">名称<\/th>[\s\S]*<\/table>[\s\S]*id="driveLinkSlot"/);
  assert.match(html, /function crumbSegments\(\)/);
  assert.match(html, /class="crumb-seg" data-crumb-idx="/);
  assert.match(html, /class="crumb-seg crumb-now" aria-current="page"/);
  assert.match(html, /#driveTable \.name-col { width: auto; min-width: 0; }/);
  assert.match(html, /seq!==driveLoadSeq/);
  assert.doesNotMatch(html, /drive-link-row|jumpDriveDepth/);
  assert.match(html, /slot.append\(el\("driveLinkTemplate"\).content.cloneNode\(true\)\)/);
});
test('PL4 上传配对引导只在摘要，任务空态不重复', () => {
  const h = page('upload');
  assert.equal((h.match(/gotoSettingsUpload\(\)/g) || []).length, 1);
  assert.doesNotMatch(h.slice(h.indexOf('id="taskEmpty"'),h.indexOf('id="mappingBrief"')), /设置|gotoSettingsUpload/);
});
test('PL5 分组归位：STRM 只放生成相关，反向删除在「删除与清理」组', () => {
  const h = page('settings');
  const strm = h.slice(h.indexOf('id="strmGenGroup"'), h.indexOf('danger-zone"', h.indexOf('id="tab-settings"')));
  assert.match(strm, /<header>STRM<\/header>[\s\S]*id="strmBaseUrl"/);
  assert.match(strm, /id="upGenStrm"/, "生成/删源跟着 STRM 组");
  assert.doesNotMatch(strm, /strmReverseSwitch/, "反向删除不再混在 STRM 组");
  const danger = h.slice(h.indexOf('danger-zone"', h.indexOf('id="tab-settings"')));
  assert.match(danger, /<header>删除与清理<\/header>/);
  assert.match(danger, /id="strmPendingBtn"[\s\S]*id="strmLastRun"[\s\S]*id="strmReverseSwitch"/);
  assert.match(danger, /id="cleanupAfterHotfix"/);
  assert.doesNotMatch(danger, /clearLogsBtn/, "清空日志已移到日志页");
});
test('PL6 查重预览和结果空时没有布局盒', () => {
  const h = page('dup');
  assert.match(h,/class="dup-recent" id="dupRecent" aria-live="polite"><\/div>/);
  assert.match(html,/\.dup-recent:empty \{ display: none; \}/);
  assert.doesNotMatch(h,/dupPreview|dupResult/);
});
test('PL7 日志操作和全部筛选控件共用一个工具栏', () => {
  const h = page('records');
  const bar = h.slice(h.indexOf('id="recordsToolbar"'),h.indexOf('id="recordsTimeline"'));
  for (const id of ['warnPlusBtn','logLevelSel','logSourceSel','logRangeSel','clearLogsBtn']) assert.ok(bar.includes(`id="${id}"`),id);
  assert.ok(h.includes('class="log-filter-chips"'), "筛选单独一行");
  assert.match(html, /log-earlier-inline/, "加载更早在滚动区顶部");
  assert.doesNotMatch(h, /class="seg seg-tight"/);
});
test('LN1 页标题只有外壳一处，签到没有重复页标题', () => {
  assert.equal((html.match(/id="pageTitle"/g)||[]).length,1);
  for (const id of ['drive','link','signin','upload','settings','dup','records']) assert.doesNotMatch(page(id), /class="(?:page-title|signin-title)"/);
});
test('LN2 空态统一为 empty-state，保留无数据与无匹配变体', () => {
  assert.doesNotMatch(html, /class="empty(?:\s|")|(?:^|\s)\.empty(?=[\s:{])/);
  assert.match(html, /\.empty-state:empty \{ display: none;/);
  assert.match(html, /\.empty-no-data::before/);
  assert.match(html, /\.empty-no-match::before/);
});
test('LN3 文本左、状态操作居中、数字右等宽', () => {
  assert.match(html, /th, td \{[^}]*text-align: left/);
  assert.match(html, /th\.ops, td\.ops, th\.col-status, td\.col-status, th\.col-result, td\.col-result \{ text-align: center;/);
  assert.match(html, /\.table \.num \{ text-align: right; font-variant-numeric: tabular-nums;/);
  const htmlNoDrive = html.replace(/#driveTable[^{}]*\{[^}]*\}/g, "");   // 网盘表格有专门的右对齐覆盖
  assert.doesNotMatch(htmlNoDrive, /\.ops[^{}]*\{[^}]*text-align: right/);
  assert.match(html, /#driveTable td\.ops \{[^}]*text-align: right/);
});
test('LN4 默认操作与主操作同规格，危险是描边变体', () => {
  assert.doesNotMatch(html, /\bbtn-(?:mini|md)\b/);
  assert.match(html, /\.btn-lg \{ height: 44px/);
  assert.match(html, /\.btn \{[^}]*height: 36px; padding: 0 var\(--sp-3\)/);
  assert.match(html, /\.btn-sm \{ height: 32px; padding: 0 var\(--sp-2\)/);
  assert.match(html, /\.btn\.btn-danger \{[^}]*border-color:[^}]*background: var\(--card\)/);
});
test('LN5 普通布局间距不再硬编码 12/14px', () => {
  assert.doesNotMatch(html, /(?<![\w-])(?:margin|padding|gap)(?:-[\w-]+)?\s*:[^;}\n"<>]*\b(?:12|14)px\b/);
  assert.match(html, /\.tab-stack \{[^}]*gap: var\(--sp-3\)/);
});
test('LN6 通用容器、卡片共用密度内距', () => {
  assert.match(html, /\.seg \{[^}]*padding: var\(--density-pad\) var\(--pad-x\)/);
  assert.match(html, /\.card-body[^{}]*\{[^}]*padding:[^}]*var\(--density-pad\)/);
  assert.doesNotMatch(html, /\.seg \{[^}]*padding: (?:12|14)px/);
});
test('LN7 窄屏先降时间再降次要列，不隐藏名称或操作', () => {
  // 目标列（115 目录）窄屏保留显示：用户要求手机端也能看到配对目录
  assert.match(html, /#driveTable \.col-mtime, #upFailTable \.col-time \{ display: none; \}[\s\S]*grid-template-areas: "name status" "target target" "ops ops"/);
  assert.doesNotMatch(html, /#driveTable \.col-type/, "类型列规则应彻底移除");
  assert.doesNotMatch(html, /[^{}\n]*\.(?:ops|col-name)\s*\{[^{}]*display:\s*none/);
});
test('LN8 临时反馈浮层不占位，危险删除带确认短语', () => {
  assert.match(html, /\.ui-errorbar \{\s*position: fixed;/);
  assert.match(html, /function clearDirty\(area, silent\)\{[\s\S]{0,600}if \(silent !== true\) showToast\("已保存",true\)/);
  assert.match(html, /function deleteItem\(id, name, isDir\)\{/);
  assert.doesNotMatch(html, /const phrase = isDir \? "删除目录" : "删除文件";/, "删除不再要求打字口令");
  assert.match(html, /openPhraseDialog\(\{/);
});

test('P1 体验四项：失败徽标 / 网盘按钮文字 / 设置吸顶 / 签到回执', () => {
  const upload = page('upload');
  assert.match(upload, /id="uploadFailBadge"[\s\S]*id="uploadFailCount"/, "上传页头有失败直达入口");
  assert.match(html, /function jumpToUploadFailures\(/, "有直达函数");
  const drive = page('drive');
  for (const t of ['上级', '扫码登录', '新建文件夹']) assert.ok(drive.includes(t), "网盘按钮要有文字：" + t);
  assert.match(html, /\.settings-group > header \{[\s\S]*position: sticky/, "设置组头吸顶");
  assert.match(html, /\.setting-row\.save-row \{[\s\S]*position: sticky[\s\S]*bottom: 0/, "保存行吸底");
  assert.match(page('signin'), /id="signinSavedAt"/, "签到有行内回执");
  assert.match(html, /已保存 " \+ String\(d\.getHours\(\)\)/, "保存后写入时间");
});

test('LOG-TZ 服务器时间标注与 UTC 对照', () => {
  const rec = page('records');
  assert.match(rec, /log-title-sub">· 服务器时间（\+08:00）/, "标题标注服务器时区");
  assert.doesNotMatch(rec, /· 本地时间/, "不再写含糊的「本地时间」");
  assert.match(html, /<b>UTC<\/b>' \+ escapeHtml\(String\(rec\.ts\)\)/, "展开详情带 UTC 对照");
});
