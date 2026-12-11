"use strict";

/**
 * 设置页格式对齐（Q1–Q6）：上传组必须与「服务与接入 / 通知 / 清理与安全」同构。
 *
 * 标准格式（由 index.html 既有分组定义）：
 *   - 卡：.settings-group，卡头 <header>，组间由 .settings-stack 的 --sp-5 控制
 *   - 行：.setting-row（左 .setting-main 标签列 + 右 .setting-control 控件列）
 *   - 说明：.setting-desc，12px muted，位于标签下方
 *   - 操作：.setting-row.save-row 常驻卡尾
 *   - <768：设置页统一堆叠，标签在上、控件在下
 *
 * 本测试只读 index.html，不启动浏览器。
 * 运行：node --test tests/settings-format.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function sliceBetween(src, a, b) {
  const i = src.indexOf(a);
  assert.ok(i >= 0, "找不到起点 " + a);
  const j = src.indexOf(b, i + a.length);
  assert.ok(j > i, "找不到终点 " + b);
  return src.slice(i, j);
}

function cssBlockAt(src, selector) {
  const i = src.indexOf(selector);
  assert.ok(i >= 0, "找不到规则块 " + selector);
  let depth = 0;
  for (let j = i; j < src.length; j += 1) {
    if (src.charCodeAt(j) === 123) depth += 1;
    else if (src.charCodeAt(j) === 125) {
      depth -= 1;
      if (depth === 0) return src.slice(i, j + 1);
    }
  }
  throw new Error("CSS 块不闭合：" + selector);
}

const settingsSection = sliceBetween(html, '<section id="tab-settings"', "</section>");
const GROUP_START = '<div class="settings-group" id="advUploadExt">';
const GROUP_END = '<div class="settings-group adv-card strm-card" id="strmGenGroup">';
const uploadGroup = sliceBetween(settingsSection, GROUP_START, GROUP_END);
const rowsBlock = sliceBetween(uploadGroup, "<header>上传</header>", '<div class="setting-row save-row">');
const rows = rowsBlock.split('<div class="setting-row">').slice(1);

test("Q1 上传组用标准 settings-group 容器，与其它组同类", () => {
  assert.ok(settingsSection.indexOf('<div class="tab-stack settings-stack">') < settingsSection.indexOf(GROUP_START),
    "上传组位于设置页 settings-stack 内");
  assert.ok(uploadGroup.startsWith(GROUP_START), "上传组以标准 settings-group 开卡，id 仅作锚点");
  assert.doesNotMatch(uploadGroup, /class="[^"]*\badv-(flat|frow|fctl|flabel|check|note|factions)\b/,
    "卡内不得再有上传专用包裹层");
  const opens = settingsSection.match(/<div class="settings-group[^"]*"[^>]*>/g) || [];
  assert.equal(opens.length, 6, "设置页共 6 张分组卡（v1.8.3 新增「外观」，主题是本机偏好、不进保存条）");
  assert.ok(opens.includes(GROUP_START), "上传卡 class 与普通组一致，只有 settings-group");
});

test("Q2 6 个配置项全部 label + control 两列，标签列共用等宽规则", () => {
  assert.equal(rows.length, 6, "上传组配置行恰好 6 个");
  rows.forEach((row, i) => {
    const n = i + 1;
    assert.match(row, /<div class="setting-main">[\s\S]*<div class="setting-label"/, `第 ${n} 行标签在 setting-main 内`);
    assert.match(row, /<div class="setting-main">[\s\S]*<div class="setting-desc">/, `第 ${n} 行说明位于标签下方`);
    assert.match(row, /class="setting-control"/, `第 ${n} 行有独立控件列`);
    assert.ok(row.indexOf('<div class="setting-control"') > row.indexOf('<div class="setting-main">'),
      `第 ${n} 行左标签右控件`);
    const main = sliceBetween(row, '<div class="setting-main">', '<div class="setting-control"');
    assert.doesNotMatch(main, /style=/, `第 ${n} 行标签列无内联宽度，宽度统一来自共享规则`);
  });
  assert.match(cssBlockAt(html, ".setting-main {"), /flex:\s*1 1 260px;\s*min-width:\s*240px/, "标签列共享同一弹性宽度（含最小宽度）");
  assert.match(cssBlockAt(html, ".setting-control {"), /flex:\s*0 1 auto[\s\S]*max-width:\s*100%/, "控件列共用同一宽度上限");
});

test("Q3 组间距 / 行距 / 卡头内边距使用设置页同一套 token", () => {
  assert.match(cssBlockAt(html, ".settings-stack {"), /gap:\s*var\(--sp-5\)/, "组间 24px token");
  assert.match(cssBlockAt(html, ".settings-group > header {"), /padding:\s*var\(--sp-3\) var\(--pad-x\)/, "卡头内边距与其它组一致");
  assert.match(cssBlockAt(html, ".setting-row {"), /padding:\s*var\(--sp-3\) var\(--pad-x\)/, "行内边距与其它组一致");
  assert.match(cssBlockAt(html, ".setting-row {"), /gap:\s*var\(--sp-4\)/, "两列间距使用 --sp-4");
  assert.doesNotMatch(uploadGroup, /\sstyle="[^"]*(?:padding|gap|margin)\s*:/, "上传组不得写内联间距");
});

test("Q4 <768 设置页所有分组统一堆叠（含上传组）", () => {
  const mobile = cssBlockAt(html, "@media (max-width: 767.98px) {");
  assert.match(mobile, /#tab-settings \.setting-row:not\(\.save-row\)\s*\{\s*flex-wrap:\s*wrap;\s*row-gap:\s*var\(--sp-2\);\s*\}/,
    "非保存行统一允许换行");
  // 标签列要占满整行（新增 max-width: none，取消桌面的 720 上限）
  assert.match(mobile, /#tab-settings \.setting-row:not\(\.save-row\) \.setting-main\s*\{\s*flex:\s*1 1 100%;[^}]*\}/,
    "标签列占满整行，控件自然落到下一行");
  assert.doesNotMatch(mobile, /advUploadExt|adv-flat|adv-frow/, "堆叠规则按设置页生效，不是上传组专属");
});

test("Q5 语义边界不变：id / option / onchange / 保存链", () => {
  assert.match(rowsBlock, /<input type="checkbox" id="uploadIncludeSidecars" onchange="markDirty\('upload'\)">/);
  const optionsOf = (anchor) =>
    [...sliceBetween(rowsBlock, anchor, "</select>").matchAll(/<option value="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(optionsOf('id="upConflict"'), ["ask", "adopt", "reupload"], "身份冲突选项不变");
  assert.deepEqual(optionsOf('id="upRisk"'), ["conservative", "balanced", "aggressive"], "上传节奏选项不变");
  assert.deepEqual(optionsOf('id="rateLimit"'), ["conservative", "balanced", "fast"], "接口频率选项不变");
  assert.match(rowsBlock, /<input class="input mono" type="text" id="mediaExtensions" placeholder="\.mp4,\.mkv,\.ts,\.iso,…"/);
  assert.match(rowsBlock, /<input class="input mono" type="text" id="sidecarExtensions" placeholder="\.nfo,\.jpg,\.jpeg,\.png,\.srt,\.ass,…"/);
  assert.equal((rowsBlock.match(/onchange="markDirty\('upload'\)"/g) || []).length, 6, "6 项仍标记 upload 脏");
  const saveRow = uploadGroup.slice(uploadGroup.indexOf('<div class="setting-row save-row">'));
  assert.match(saveRow, /id="advExtResult"/, "结果占位仍在");
  assert.match(saveRow, /onclick="restoreDefaultExtensions\(\)"/, "恢复默认仍在");
  assert.match(saveRow, /id="uploadCfgStatus"/, "保存状态仍在");
  assert.match(saveRow, /id="uploadSaveBtn" onclick="withBusy\(this,\(\)=>saveUploadCfg\(\)\)"/, "保存按钮链路不变");
  const fnStart = html.indexOf("async function saveUploadCfg");
  assert.ok(fnStart >= 0, "找不到 saveUploadCfg");
  const fn = html.slice(fnStart, html.indexOf("async function saveSigninCfg", fnStart));
  for (const key of ["upload_include_sidecars", "upload_conflict_policy", "upload_risk_profile",
    "rate_limit_profile", "upload_media_extensions", "upload_sidecar_extensions"]) {
    assert.ok(fn.includes(key), "保存字段仍在：" + key);
  }
});

test("Q6 无上传专用样式残留，高级设置卡样式保留", () => {
  assert.equal(html.indexOf("#advUploadExt"), -1, "不存在 #advUploadExt 专属选择器");
  assert.doesNotMatch(html, /\.adv-(flat|frow|flabel|fctl|check|note|factions)\b/, "上传专用类已删净");
  assert.match(html, /\.adv-card > \.setting-row\.save-row/, "高级设置卡保存行样式仍保留");
  assert.match(html, /<div class="settings-group adv-card strm-card" id="strmGenGroup">/, "STRM 生成组在设置页");
});
