"use strict";

/**
 * 上传页任务导向重排（T1–T7）
 *
 * 数据边界不变：upload_status 仅 {active, pending, risk}；任务表按配对渲染，无逐文件进度。
 * 本测试只读 index.html，不启动浏览器。
 *
 *   T1 首屏四块：仪表带 + 主按钮 + 失败区 + 任务表；配对管理折叠在第二屏
 *   T2 主按钮唯一且位置固定：只切 data-state/文案/图标，不重建节点
 *   T3 失败区紧跟仪表带：常驻「N 项失败」+ 首条摘要，明细可展开
 *   T4 配对管理 details 折叠，嵌在设置页上传组末尾
 *   T5 上传页无扩展名/风控等配置项残留（配置在设置页）
 *   T6 <768 只留仪表带 + 主操作 + 失败摘要 + 任务表（名称/状态）
 *   T7 成功反馈走 toast，不推挤布局
 *
 * 运行：node --test tests/upload-task-layout.test.js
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

// 按 div 的闭合关系取子树，避免把同级区块误判为组内。
function divBlockById(src, id) {
  const tags = /<\/?div\b(?:[^"'>]|"[^"]*"|'[^']*')*>/g;
  let start = -1, depth = 0;
  for (const m of src.matchAll(tags)) {
    if (start < 0) {
      if (!m[0].includes('id="' + id + '"')) continue;
      start = m.index;
    }
    depth += m[0].startsWith("</") ? -1 : 1;
    if (depth === 0) return src.slice(start, m.index + m[0].length);
  }
  throw new Error("找不到完整 div：" + id);
}

function fnSourceFor(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "找不到函数 " + name);
  let depth = 0;
  for (let i = m.index; i < src.length; i += 1) {
    if (src.charCodeAt(i) === 123) depth += 1;
    else if (src.charCodeAt(i) === 125) {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数不闭合：" + name);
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

const uploadSection = sliceBetween(html, 'id="tab-upload"', "</section>");
const settingsSection = sliceBetween(html, 'id="tab-settings"', "</section>");
const CONFIG_IDS = [
  "uploadIncludeSidecars", "upConflict", "upRisk", "rateLimit",
  "mediaExtensions", "sidecarExtensions", "advExtResult",
  "uploadSaveBtn", "uploadCfgStatus",
];

test("T1 首屏四块：仪表带 + 主按钮 + 失败区 + 任务表", () => {
  const order = [
    'id="uploadStats"',
    'id="uploadMainBtn"',
    'id="uploadFailuresBox"',
    'id="taskTable"',
  ];
  const idx = order.map((sel) => {
    const i = uploadSection.indexOf(sel);
    assert.ok(i >= 0, "缺少节点 " + sel);
    return i;
  });
  for (let k = 1; k < idx.length; k += 1) {
    assert.ok(idx[k] > idx[k - 1], "节点顺序不符：" + order[k - 1] + " 应在 " + order[k] + " 之前");
  }
  const top = uploadSection.slice(uploadSection.indexOf('class="upload-top"'), idx[2]);
  assert.match(top, /id="uploadStats"/, "仪表带在主操作同行");
  assert.match(top, /id="uploadMainBtn"/, "主操作在仪表带同行");
  assert.equal((top.match(/<button\b/g) || []).length, 1, "仪表带同行只允许唯一主操作按钮");
  // 结构变更：配对管理（低频增删改）已移入设置页，首屏不再有折叠块，只留末尾摘要入口。
  assert.equal(uploadSection.includes('id="mappingManager"'), false, "配对管理折叠块不在上传首屏");
  assert.ok(uploadSection.indexOf('id="mappingBrief"') > idx[3], "配对摘要入口收在任务表之后");
  const detailsTag = /<details[^>]*id="mappingManager"[^>]*>/.exec(settingsSection);
  assert.ok(detailsTag, "配对管理应为 details 折叠块（设置页）");
  assert.doesNotMatch(detailsTag[0], /\bopen\b/, "配对管理默认折叠（不在首屏展开）");
  assert.ok(
    settingsSection.indexOf('id="mappingTable"') > settingsSection.indexOf('id="mappingManager"'),
    "配对表收在折叠体内"
  );
  assert.match(uploadSection, /id="riskBar"[^>]*hidden/, "风险条默认隐藏");
  assert.match(uploadSection, /id="uploadErrorBar"[^>]*hidden/, "错误条默认隐藏");
});

test("T2 主按钮唯一且位置固定，状态切换不跳位", () => {
  assert.equal((uploadSection.match(/id="uploadMainBtn"/g) || []).length, 1, "主按钮唯一");
  assert.equal((uploadSection.match(/upload-main-btn/g) || []).length, 1, "主按钮类只出现一次");
  assert.match(
    uploadSection,
    /<button class="btn btn-sm primary upload-main-btn" id="uploadMainBtn" data-state="idle" onclick="onUploadMainAction\(this\)"/,
    "主按钮固定标记"
  );
  const fn = fnSourceFor(html, "updateMainAction");
  assert.match(fn, /btn\.dataset\.state\s*=\s*state/, "只切 data-state");
  assert.match(fn, /classList\.toggle\("primary",\s*!busy\)/, "空闲恢复 primary");
  assert.match(fn, /classList\.toggle\("btn-danger",\s*busy\)/, "忙碌加危险样式");
  assert.match(fn, /立即上传全部/, "空闲文案");
  assert.match(fn, /取消任务/, "忙碌文案");
  assert.doesNotMatch(fn, /outerHTML|replaceWith|replaceChild|removeChild/, "不得重建按钮节点");
  const cancel = fnSourceFor(html, "cancelTask");
  assert.match(cancel, /querySelector\("\.um-label"\)/, "取消中只改标签文本");
  assert.match(cancel, /dataset\.canceling/, "取消中标记防止轮询覆盖");
  assert.doesNotMatch(cancel, /outerHTML|replaceWith|replaceChild|removeChild/, "取消不得重建按钮");
  const css = cssBlockAt(html, ".upload-main-btn {");
  assert.match(css, /flex:\s*none/, "宽不参与收缩");
  assert.match(css, /min-width:\s*132px/, "定宽下限，切状态不跳位");
});

test("T3 失败区紧跟仪表带：N 项失败 + 首条摘要常驻", () => {
  const topIdx = uploadSection.indexOf('class="upload-top"');
  const failIdx = uploadSection.indexOf('id="uploadFailuresBox"');
  const taskIdx = uploadSection.indexOf('id="taskTable"');
  assert.ok(topIdx >= 0 && failIdx > topIdx && failIdx < taskIdx, "失败区应在仪表带与任务表之间");
  assert.match(uploadSection, /失败 <span class="pill danger" id="upFailCount">0<\/span> 项/, "常驻失败条数");
  assert.match(uploadSection, /class="muted up-fails-first" id="upFailFirst"/, "常驻首条摘要");
  assert.match(uploadSection, /id="upFailToggle" aria-expanded="false" onclick="toggleFailures\(\)"/, "明细折叠开关");
  assert.match(uploadSection, /onclick="retryAllFailures\(\)"/, "全部重试入口");
  assert.match(uploadSection, /id="upFailBody" hidden/, "明细默认折叠");
  const fn = fnSourceFor(html, "refreshUploadFailures");
  assert.match(fn, /box\.hidden\s*=\s*!hasFail/, "0 项时整块消失");
  assert.match(fn, /\(items\[0\]\.name \|\| items\[0\]\.path \|\| ""\)/, "摘要取名称/路径");
  assert.match(fn, /" · "/, "名称与原因用间隔点拼接");
  assert.match(fn, /items\[0\]\.error/, "摘要附首条原因");
  const css = cssBlockAt(html, ".upload-fails-summary .up-fails-first {");
  assert.match(css, /overflow:\s*hidden/);
  assert.match(css, /text-overflow:\s*ellipsis/);
  assert.match(css, /white-space:\s*nowrap/, "摘要单行不撑高");
  const toggle = fnSourceFor(html, "toggleFailures");
  assert.match(toggle, /upFailBody/);
  assert.match(toggle, /aria-expanded/);
});

test("T4 配对管理位于设置页上传组内部且默认折叠", () => {
  const uploadGroup = divBlockById(settingsSection, "advUploadExt");
  const details = /<details class="mapping-manager" id="mappingManager">/.exec(uploadGroup);
  assert.ok(details, "配对管理折叠块必须在上传组闭合前，不能是同级区块");
  assert.ok(details.index > uploadGroup.indexOf('id="uploadSaveBtn"'), "配对管理收在上传组末尾");
  const manager = sliceBetween(uploadGroup, details[0], "</details>");
  const summary = sliceBetween(manager, "<summary>", "</summary>");
  assert.match(summary, /配对管理/);
  assert.match(summary, /新增、修改或移除/, "摘要说明可新增/修改/移除配对");
  assert.match(manager, /id="mappingTable"/, "配对表收进折叠体");
  assert.match(manager, /onclick="addMappingCard\(\)"/, "添加配对仍在折叠体内");
  assert.doesNotMatch(uploadSection, /id="(?:mappingManager|mappingTable|mappingList)"|onclick="addMappingCard\(\)"/, "上传页不留配对编辑入口");
  // 上传页原行为仍成立：保留配对摘要，并可一键跳到设置页管理。
  assert.match(uploadSection, /id="mappingBrief"/, "上传页保留配对摘要入口");
  assert.match(uploadSection, /id="mappingBrief"[\s\S]*onclick="gotoSettingsUpload\(\)"/, "摘要入口可跳转设置页");
  const css = cssBlockAt(html, ".mapping-manager > summary {");
  assert.match(css, /list-style:\s*none/);
  assert.match(css, /cursor:\s*pointer/);
  assert.match(html, /\.mapping-manager > summary::-webkit-details-marker\s*\{\s*display:\s*none/);
  assert.match(html, /\.mapping-manager\[open\] > summary::before\s*\{\s*transform:\s*rotate\(90deg\)/, "展开时箭头旋转");
  assert.match(html, /\.mapping-manager-body\s*\{/, "折叠体样式存在");
});

test("T5 上传页无配置项残留", () => {
  for (const id of CONFIG_IDS) {
    assert.equal(uploadSection.includes('id="' + id + '"'), false, "上传页残留配置：" + id);
  }
  assert.doesNotMatch(uploadSection, /<select\b/, "上传页不得有下拉配置");
  for (const id of ["uploadIncludeSidecars", "upConflict", "upRisk", "rateLimit", "uploadSaveBtn", "uploadCfgStatus"]) {
    assert.ok(settingsSection.includes('id="' + id + '"'), "设置页应保留配置：" + id);
  }
});

test("T6 <768 只留仪表带 + 主操作 + 失败摘要 + 任务表（名称/状态）", () => {
  const media = cssBlockAt(html, "@media (max-width: 767.98px)");
  assert.match(media, /#upFailToggle,\s*\.upload-fails-body\s*\{\s*display:\s*none/, "失败明细在窄屏收起");
  assert.match(media, /\.upload-task-table \.task-col-target\s*\{\s*display:\s*none/, "任务表降为名称/状态");
  assert.match(media, /\.upload-task-table \.col-name\s*\{\s*width:\s*58%/, "名称列 58%");
  assert.match(media, /\.upload-task-table \.col-status\s*\{\s*width:\s*42%/, "状态列 42%");
  assert.match(media, /\.upload-top\s*\{\s*gap:\s*var\(--sp-2\)/, "主操作仍在仪表带同行");
  assert.match(media, /\.upload-main-btn\s*\{\s*min-width:\s*108px/, "窄屏主按钮同位置");
  for (const sel of [".upload-top", ".upload-main-btn", "#uploadStats", "#uploadFailuresBox", ".upload-fails-summary", ".up-fails-first", ".upload-task-table"]) {
    const re = new RegExp(sel.replace(".", "\\.") + "\\s*\\{[^}]*display:\\s*none");
    assert.doesNotMatch(media, re, "核心块不得被隐藏：" + sel);
  }
  assert.match(media, /#upFailTable \.col-time/, "失败明细时间列旧规则保留");
});

test("T7 成功反馈走 toast，不推挤布局", () => {
  const toast = cssBlockAt(html, ".toast {");
  assert.match(toast, /position:\s*fixed/, "toast 浮层不占文档流");
  assert.match(fnSourceFor(html, "saveMappingCard"), /showToast\("已保存",\s*true\)/);
  assert.match(fnSourceFor(html, "retryUploadFailure"), /showToast\("已重新加入上传队列",\s*true\)/);
  assert.match(fnSourceFor(html, "retryAllFailures"), /showToast\("已重新加入上传队列",\s*true\)/);
  assert.match(fnSourceFor(html, "sweep"), /showToast\(/);
  for (const name of ["saveMappingCard", "retryUploadFailure", "retryAllFailures"]) {
    assert.doesNotMatch(fnSourceFor(html, name), /\balert\(/, name + " 不得用阻塞式 alert");
  }
});
