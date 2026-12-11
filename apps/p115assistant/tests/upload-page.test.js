"use strict";

/**
 * 上传页 V2（仪表带 / 去空列 / 就地改名 / 常驻失败区 / 配置搬家）：V1–V7 + 回归
 *
 * 数据边界不变：upload_status 仅 {active, pending, risk}，无当前文件名、无逐文件进度、
 * 无配对级大小/时间。本测试只读 index.html，不启动浏览器。
 *
 *   V1 状态条不再包含「当前」占位，写入逻辑一并删除
 *   V2 配对表删除恒为 — 的大小/时间/进度三列
 *   V3 名称默认只读文本，点击就地编辑（失焦/回车保存，Esc 取消）
 *   V4 失败区在状态条正下方、非折叠，0 项整块消失
 *   V5 动效（呼吸点/数字脉冲/顶边闪烁）受 prefers-reduced-motion 约束
 *   V6 上传扩展名配置只在设置页出现，上传页彻底移除
 *   V7 搬家后 id / 字段名 / 保存接口未变
 *   V8 回归：取消按钮常驻禁用态、上传区无拖拽处理
 *
 * 运行：node --test tests/upload-page.test.js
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
const statusBar = sliceBetween(uploadSection, 'id="uploadStats"', "</div>");
// 结构变更：配对管理是低频操作，已从上传页整体移入设置页（上传页只留 #mappingBrief
// 摘要 + 「去设置页管理配对」跳转）。断言对象随之改为设置页，检查项本身不变。
const mappingTable = sliceBetween(settingsSection, 'id="mappingTable"', "</table>");
const CONFIG_IDS = [
  "uploadIncludeSidecars", "upConflict", "upRisk", "rateLimit",
  "mediaExtensions", "sidecarExtensions", "advExtResult",
  "uploadSaveBtn", "uploadCfgStatus",
];

test("V1 状态条不含「当前」占位，写入逻辑已删除", () => {
  assert.doesNotMatch(statusBar, /当前/, "状态条不得出现「当前」");
  assert.doesNotMatch(uploadSection, /up-current|upCurrentFile/, "旧占位节点应清除");
  assert.equal(html.includes("setUploadCurrentFile"), false, "当前文件名逻辑应整体删除");
  // 三项指标与监听小字仍在
  assert.match(statusBar, /进行中\s*<b id="upStatActive">/);
  assert.match(statusBar, /待处理\s*<b id="upStatPending">/);
  assert.match(statusBar, /风险\s*<b id="upStatFail">/);
  assert.match(statusBar, /class="up-watch muted" id="upStatWatch"/);
});

test("V2 大小/时间/进度三个空列已删除", () => {
  assert.doesNotMatch(mappingTable, /col-size|col-time|col-progress/, "配对表不得再有三个空列");
  const rowFn = fnSourceFor(html, "mappingRowEl");
  assert.doesNotMatch(rowFn, /col-size|col-time|col-progress/, "行模板不得再生成空单元格");
  const tableCss = cssBlockAt(html, ".upload-map-table { table-layout: fixed; }");
  assert.doesNotMatch(tableCss, /col-size|col-time|col-progress/, "列宽样式应同步清理");
  // 失败表的时间列保留（batch4 T3 精确行依赖）
  assert.match(uploadSection, /<th class="col-time">时间<\/th>/);
});

test("V3 名称默认只读文本，点击就地编辑", () => {
  const rowFn = fnSourceFor(html, "mappingRowEl");
  assert.match(rowFn, /data-role="name-view"[^>]*role="button"/, "默认是只读文本");
  assert.match(rowFn, /class="input mono"[^>]*data-field="name"[^>]*hidden/, "编辑框默认隐藏");
  assert.match(rowFn, /nameView\.addEventListener\("click", beginNameEdit\)/, "点击进入编辑");
  assert.match(rowFn, /nameInput\.addEventListener\("blur"/, "失焦提交");
  assert.match(rowFn, /e\.key==="Enter"/, "回车提交");
  assert.match(rowFn, /e\.key==="Escape"/, "Esc 取消");
  assert.match(rowFn, /nameInput\.hidden = true; nameView\.hidden = false/, "提交/取消后回到只读");
  assert.match(rowFn, /data-act="edit"[\s\S]*data-act="del"/, "操作列收成 编辑 + 移除");
});

test("V4 失败区紧贴仪表带、摘要常驻、明细可展开、0 项消失", () => {
  const iStatus = uploadSection.indexOf('id="uploadStats"');
  const iFail = uploadSection.indexOf('id="uploadFailuresBox"');
  const iTasks = uploadSection.indexOf('id="taskTable"');
  assert.ok(iStatus >= 0 && iFail > iStatus && iTasks > iFail, "顺序应为 仪表带 → 失败区 → 任务表");
  // 配对管理折叠块已移入设置页：上传页不得再有 <details>，末位只留配对摘要入口，
  // 「失败区 + 任务表在低频配对块之前」的原意改由摘要入口承接。
  assert.equal(uploadSection.includes("<details"), false, "配对管理折叠块已移出上传页");
  assert.ok(iTasks < uploadSection.indexOf('id="mappingBrief"'), "失败区与任务表都在配对摘要入口之前");
  const failSlice = sliceBetween(uploadSection, 'class="card card-flush upload-fails"', '<div class="risk-bar"');
  assert.match(failSlice, /id="uploadFailuresBox"[\s\S]*hidden/, "初始隐藏，待数据返回再出现");
  assert.match(failSlice, /失败 <span class="pill danger" id="upFailCount">/, "标题含 失败 N 项");
  assert.match(failSlice, /id="upFailFirst"/, "摘要展示第一条失败");
  assert.match(failSlice, /id="upFailToggle"[\s\S]*aria-expanded="false"/, "查看全部按钮带展开态");
  assert.match(failSlice, /id="upFailBody"[\s\S]*hidden/, "明细默认收起，不占首屏");
  assert.doesNotMatch(failSlice, /up-fails-chev|<summary/, "失败区自身不使用折叠头");
  const fn = fnSourceFor(html, "refreshUploadFailures");
  assert.doesNotMatch(fn, /box\.open/, "不再操作折叠态");
  assert.match(fn, /box\.hidden = !hasFail/, "0 项整块隐藏");
  const toggleFn = fnSourceFor(html, "toggleFailures");
  assert.match(toggleFn, /uploadFailsOpen\s*=\s*!uploadFailsOpen/, "展开状态独立维护");
  assert.match(cssBlockAt(html, "#upFailTable tbody tr"), /color-mix\(in srgb, var\(--err\) 6%, transparent\)/, "失败行浅色底");
  assert.match(cssBlockAt(html, "#upFailTable tbody td:first-child"), /inset 3px 0 0 var\(--err\)/, "失败行左侧 3px 边");
});

test("V5 动效受 prefers-reduced-motion 约束", () => {
  assert.match(cssBlockAt(html, "@keyframes up-dot-breathe"), /opacity:\s*1[\s\S]*opacity:\s*\.4/, "呼吸点关键帧");
  assert.match(cssBlockAt(html, "@keyframes up-num-tick"), /transform/, "数字脉冲关键帧");
  assert.match(cssBlockAt(html, "@keyframes up-band-flash"), /opacity:\s*0[\s\S]*opacity:\s*1/, "顶边闪烁关键帧");
  assert.match(cssBlockAt(html, ".stat-grid.upload-statbar"), /background:\s*var\(--surface\)/, "仪表带用 surface 底");
  assert.match(cssBlockAt(html, ".stat-grid.upload-statbar"), /border:\s*1px solid var\(--line\)/, "仪表带用 line 边");
  assert.match(cssBlockAt(html, ".upload-statbar .up-dot.on"), /animation:\s*up-dot-breathe 2s/, "进行中呼吸 2s");
  assert.match(cssBlockAt(html, ".upload-statbar .up-metric b.up-num-tick"), /up-num-tick 160ms/, "数字变化 160ms");
  const rm = cssBlockAt(html, "@media (prefers-reduced-motion: reduce)");
  assert.match(rm, /animation-duration:\s*\.001ms !important/, "降级时动画归零");
  assert.match(rm, /transition-duration:\s*\.001ms !important/, "降级时过渡归零");
});

test("V6 上传扩展名配置只在设置页出现", () => {
  assert.match(settingsSection, /id="advUploadExt"/, "设置页应有扩展名配置");
  assert.doesNotMatch(uploadSection, /advUploadExt|uploadIncludeSidecars/, "上传页应彻底移除");
  for (const id of CONFIG_IDS) {
    assert.match(settingsSection, new RegExp('id="' + id + '"'), id + " 应在设置页");
    assert.doesNotMatch(uploadSection, new RegExp('id="' + id + '"'), id + " 不应留在上传页");
  }
  assert.match(settingsSection, /<header>上传<\/header>/, "新增「上传」分组标题");
  assert.ok(settingsSection.indexOf('id="advUploadExt"') < settingsSection.indexOf("danger-zone"), "上传组应在清理与安全之前");
});

test("V7 搬家后 id / 字段名 / 保存接口未变", () => {
  for (const id of CONFIG_IDS) {
    const n = (html.match(new RegExp('id="' + id + '"', "g")) || []).length;
    assert.equal(n, 1, id + " 应恰好出现一次");
  }
  const block = sliceBetween(settingsSection, 'id="advUploadExt"', '<div class="setting-row save-row">');
  assert.match(block, /<option value="ask">/);
  assert.match(block, /<option value="adopt">/);
  assert.match(block, /<option value="reupload">/);
  assert.match(block, /<select id="upRisk"[\s\S]*value="conservative"[\s\S]*value="balanced"[\s\S]*value="aggressive"/);
  assert.match(block, /<select id="rateLimit"[\s\S]*value="conservative"[\s\S]*value="balanced"[\s\S]*value="fast"/);
  assert.match(block, /id="uploadIncludeSidecars"[^>]*onchange="markDirty\('upload'\)"/);
  const saveFn = fnSourceFor(html, "saveUploadCfg");
  for (const key of [
    "upload_include_sidecars", "upload_conflict_policy", "upload_risk_profile",
    "rate_limit_profile", "upload_media_extensions", "upload_sidecar_extensions",
  ]) assert.match(saveFn, new RegExp(key), "提交字段 " + key + " 不得改名");
});

test("V8 回归：主操作按钮常驻唯一、上传区无拖拽", () => {
  const line = uploadSection.split("\n").find((l) => l.includes("<button") && l.includes('id="uploadMainBtn"'));
  assert.ok(line, "主操作按钮必须常驻");
  assert.doesNotMatch(line, /\shidden(\s|>)/, "不允许用 hidden 移除按钮");
  assert.match(line, /data-state="idle"/, "初始为可启动态");
  assert.match(line, /onclick="onUploadMainAction\(this\)"/, "点击走唯一入口");
  const btnFn = fnSourceFor(html, "onUploadMainAction");
  assert.match(btnFn, /cancelTask\(\)/, "进行中时切换为取消");
  assert.match(btnFn, /sweep\(\)/, "空闲时启动上传");
  assert.match(fnSourceFor(html, "updateMainAction"), /btn\.disabled=false/, "主按钮始终可点，不用禁用态占位");
  assert.equal((uploadSection.match(/\b(?:drag|drop)\b/gi) || []).length, 0, "上传区不得出现 drag/drop");
  assert.doesNotMatch(html, /draggable|ondrag|ondrop|dragstart|dragover|dropzone/i, "全文件不得注册拖拽处理");
});

// ---- 对齐修复 W1–W5：媒体库/配对表的列对齐 ----

test("W1 表头与单元格逐列共用同一对齐声明", () => {
  const cols = [
    [".upload-map-table .col-name {", "left"],
    [".upload-map-table .col-target {", "left"],
  ];
  for (const [sel, align] of cols) {
    const block = cssBlockAt(html, sel);
    assert.match(block, new RegExp("text-align:\\s*" + align), sel + " 应为 " + align);
    assert.doesNotMatch(block, /\b(?:th|td)\./, "类规则需同时作用于 th 与 td：" + sel);
  }
  assert.match(html, /th\.ops, td\.ops, th\.col-status, td\.col-status[^{}]*\{ text-align: center;/);
  for (const c of ["col-name", "col-target", "col-status", "ops"]) {
    assert.match(mappingTable, new RegExp('class="' + c + '"'), "表头列 " + c);
  }
  const rowFn = fnSourceFor(html, "mappingRowEl");
  for (const c of ["col-name", "col-target", "col-status", "ops"]) {
    assert.match(rowFn, new RegExp('td class="' + c + '"'), "单元格列 " + c);
  }
});

test("W2 状态列与操作列水平居中", () => {
  const rule = cssBlockAt(html, "th.ops, td.ops,");
  assert.match(rule, /th\.col-status, td\.col-status.*text-align:\s*center/, "状态列居中");
  assert.match(rule, /th\.ops, td\.ops,.*text-align:\s*center/, "操作列居中");
});

test("W3 操作列 flex 居中容器，按钮不换行", () => {
  const box = cssBlockAt(html, ".upload-map-table .ops .ops-btns");
  assert.match(box, /display:\s*flex/, "容器为 flex");
  assert.match(box, /justify-content:\s*center/, "水平居中");
  assert.match(box, /align-items:\s*center/, "垂直居中");
  assert.match(box, /flex-wrap:\s*nowrap/, "不换行");
  assert.match(cssBlockAt(html, ".upload-map-table .ops .btn"), /white-space:\s*nowrap/, "按钮文字不换行");
  const rowFn = fnSourceFor(html, "mappingRowEl");
  assert.match(rowFn, /class="ops-btns"[\s\S]*data-act="edit"[\s\S]*data-act="del"/, "两个按钮在 flex 容器内");
});

test("W4 状态/操作列有最小宽度，防列宽跳动", () => {
  assert.match(cssBlockAt(html, ".upload-map-table .col-status {"), /min-width:\s*96px/, "状态列 min-width 96px");
  assert.match(cssBlockAt(html, ".upload-map-table .ops {"), /min-width:\s*120px/, "操作列 min-width 120px");
  assert.match(cssBlockAt(html, ".upload-map-table { table-layout: fixed; }"), /table-layout:\s*fixed/, "固定表格布局");
});

test("W5 「监听中」所在状态列垂直居中", () => {
  assert.match(cssBlockAt(html, ".upload-map-table .col-status {"), /vertical-align:\s*middle/, "状态格垂直居中");
  assert.match(cssBlockAt(html, ".upload-map-table .ops {"), /vertical-align:\s*middle/, "操作格垂直居中");
  assert.match(cssBlockAt(html, ".upload-map-table .col-status .switch,"), /vertical-align:\s*middle/, "开关与徽标同基线");
  const fn = fnSourceFor(html, "refreshMappingStatusCells");
  assert.match(fn, /● 监听中/, "状态文案仍为 ● 监听中");
});

// ---- 删行内「已保存」X1–X3：操作列只留两个按钮 ----

test("X1 操作列不再有行内「已保存」文本及写入逻辑", () => {
  const rowFn = fnSourceFor(html, "mappingRowEl");
  assert.doesNotMatch(rowFn, /data-role="save-state"/, "行模板不得再有保存态节点");
  assert.doesNotMatch(rowFn, /已保存|未保存|保存中/, "行模板不得再写保存态文案");
  assert.doesNotMatch(rowFn, /(?:_stateEl|stateEl|setState)/, "行模板不得再绑定保存态写入");
  const saveFn = fnSourceFor(html, "saveMappingCard");
  assert.doesNotMatch(saveFn, /(?:_stateEl|stateEl|setState)/, "保存函数不得再更新行内状态");
  assert.doesNotMatch(saveFn, /\.textContent\s*=\s*["'](?:已保存|保存失败)/, "保存函数不得向行内写文案");
  assert.doesNotMatch(html, /\[data-role="save-state"\]/, "save-state 样式一并删除");
});

test("X2 保存成功改 toast，提示挂 body 不占表格布局", () => {
  const saveFn = fnSourceFor(html, "saveMappingCard");
  assert.match(saveFn, /showToast\(\s*"已保存"\s*,\s*true\s*\)/, "成功提示走 showToast");
  const toastFn = fnSourceFor(html, "showToast");
  assert.match(toastFn, /document\.body\.appendChild\(/, "toast 挂 body（表格外）");
  assert.match(toastFn, /setTimeout\(/, "toast 自动消失");
  assert.match(cssBlockAt(html, ".toast"), /position:\s*fixed/, "toast 固定定位，不参与文档流");
});

test("X3 操作列固定两按钮，无随保存态变化的子节点", () => {
  const rowFn = fnSourceFor(html, "mappingRowEl");
  const opsTd = sliceBetween(rowFn, '<td class="ops">', "</td>");
  assert.equal((opsTd.match(/<div/g) || []).length, 1, "操作格只保留 ops-btns 容器");
  const box = sliceBetween(opsTd, '<div class="ops-btns">', "</div>");
  const acts = (box.match(/data-act="[^"]+"/g) || []).map((s) => s.replace(/.*"([^"]+)"$/, "$1"));
  assert.deepEqual(acts, ["edit", "del"], "ops-btns 仅编辑/移除两个按钮");
  assert.equal((box.match(/<button/g) || []).length, 2, "仅两个按钮");
  assert.doesNotMatch(box, /data-role=/, "不得有状态文本节点");
  const css = cssBlockAt(html, ".upload-map-table .ops .ops-btns");
  assert.match(css, /flex-wrap:\s*nowrap/, "容器不换行");
  assert.match(cssBlockAt(html, ".upload-map-table .ops .btn"), /flex:\s*none/, "按钮不伸缩");
  assert.match(cssBlockAt(html, ".upload-map-table .ops .btn"), /white-space:\s*nowrap/, "按钮文字不换行");
});

// ---- 上传扩展名平铺 + 「立即上传全部」按钮对齐 Y1–Y4 ----

test("Y1 上传组无折叠容器，6 个配置项直接可见", () => {
  // 配对管理 details 现在位于「上传配置组 → 危险区」之间，切片终点改到它之前，
  // 保证本用例只覆盖上传配置组本身（原意不变：配置平铺、无折叠）。
  const group = sliceBetween(settingsSection, '<div class="settings-group" id="advUploadExt">', '<details class="mapping-manager"');
  assert.doesNotMatch(group, /<details|<summary|aria-expanded/, "上传组不得再有折叠容器/触发器");
  assert.doesNotMatch(group, /adv-block|adv-flat|adv-frow/, "不得再套折叠/平铺专用样式类");
  assert.doesNotMatch(sliceBetween(group, '<header>上传</header>', '<div class="setting-row save-row">'), /\shidden(\s|>)/, "配置区不得初始隐藏");
  const ids = ["uploadIncludeSidecars", "upRisk", "rateLimit", "mediaExtensions", "sidecarExtensions", "upConflict"];
  let last = -1;
  for (const id of ids) {
    const i = group.indexOf('id="' + id + '"');
    assert.ok(i > last, id + " 应按顺序直接出现在平铺容器内");
    last = i;
  }
});

test("Y2 配置项 id/字段名不变，保存链路照旧", () => {
  const ids = ["uploadIncludeSidecars", "upConflict", "upRisk", "rateLimit", "mediaExtensions", "sidecarExtensions"];
  for (const id of ids) {
    assert.equal((settingsSection.match(new RegExp('id="' + id + '"', "g")) || []).length, 1, id + " 在设置页恰好一次");
  }
  const flat = sliceBetween(settingsSection, 'id="advUploadExt"', '<div class="setting-row save-row">');
  for (const v of ["ask", "adopt", "reupload", "conservative", "balanced", "aggressive", "fast"]) {
    assert.match(flat, new RegExp('value="' + v + '"'), "选项值 " + v + " 不得改");
  }
  for (const id of ["uploadIncludeSidecars", "upConflict", "upRisk", "rateLimit"]) {
    assert.match(flat, new RegExp('id="' + id + '"[^>]*onchange="markDirty\\(\'upload\'\\)"'), id + " 的 onchange 不得改");
  }
  const saveFn = fnSourceFor(html, "saveUploadCfg");
  for (const key of [
    "upload_include_sidecars", "upload_conflict_policy", "upload_risk_profile",
    "rate_limit_profile", "upload_media_extensions", "upload_sidecar_extensions",
  ]) assert.match(saveFn, new RegExp(key), "提交字段 " + key + " 不得改名");
});

test("Y3 主操作与「添加配对」统一 btn-sm 尺寸类", () => {
  const mainTag = uploadSection.split("\n").find((l) => l.includes("<button") && l.includes('id="uploadMainBtn"'));
  assert.ok(mainTag, "唯一主操作按钮存在");
  assert.match(mainTag, /\bbtn-sm\b/, "主操作声明 btn-sm");
  assert.match(mainTag, /\bprimary\b/, "主操作保留 primary 变体");
  assert.doesNotMatch(mainTag, /\bbtn-md\b|\bbtn-lg\b/, "主操作不使用大尺寸类");
  // 配对工具栏随配对管理移入设置页：按钮尺寸/唯一性断言不变，只改取样位置。
  const toolbar = sliceBetween(settingsSection, '<div class="toolbar mapping-toolbar">', "</div>");
  const buttons = toolbar.match(/<button[^>]*>/g) || [];
  assert.equal(buttons.length, 1, "配对工具栏只保留添加按钮");
  assert.match(buttons[0], /\bbtn-sm\b/, "添加按钮声明 btn-sm");
  assert.match(buttons[0], /onclick="addMappingCard\(\)"/, "添加按钮动作不变");
  const sm = cssBlockAt(html, "\n  .btn-sm {");
  assert.match(sm, /height:\s*28px/, "btn-sm 高 28px");
  assert.match(sm, /padding:\s*0 var\(--sp-2\)/, "btn-sm 内边距用 --sp-2");
  assert.match(sm, /font-size:\s*var\(--fs-12\)/, "btn-sm 字号走 --fs-12");
});

test("Y4 仪表带与主操作同行、间距走令牌、窄屏不跳动", () => {
  const base = cssBlockAt(html, ".toolbar { display: flex");
  assert.match(base, /display:\s*flex/, "工具栏为 flex");
  assert.match(base, /align-items:\s*center/, "垂直居中");
  assert.match(base, /flex-wrap:\s*wrap/, "允许换行");
  const top = cssBlockAt(html, ".upload-top {");
  assert.match(top, /display:\s*flex/, "仪表带与主操作同一行");
  assert.match(top, /align-items:\s*center/, "同一视线垂直居中");
  assert.match(top, /gap:\s*var\(--sp-3\)/, "间距走 --sp-3 令牌");
  assert.match(cssBlockAt(html, ".upload-main-btn {"), /min-width:\s*132px/, "主按钮定宽，状态切换不跳位");
  assert.match(html, /--sp-3:/, "--sp-3 令牌存在");
  assert.match(html, /--sp-1:\s*4px/, "--sp-1 值为 4px");
  assert.match(cssBlockAt(html, "@media (max-width: 420px)"), /\.upload-main-btn svg\s*\{\s*display:\s*none/, "≤420 隐藏装饰图标，文字完整");
  const narrow = cssBlockAt(html, "@media (max-width: 380px)");
  assert.match(narrow, /\.upload-top\s*\{\s*gap:\s*var\(--sp-1\)/, "≤380 间距改用 --sp-1");
  assert.doesNotMatch(narrow, /\.upload-main-btn\s*\{/, "≤380 不得再有按钮级尺寸覆盖");
});
