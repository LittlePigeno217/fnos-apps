"use strict";
/**
 * p115assistant：网盘「新建文件夹 / 重命名」入口 + fnos_login/fnos_forget 下线后的结构断言。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..");
const html = fs.readFileSync(path.join(ROOT, "fnos", "app", "ui", "index.html"), "utf8");
const mainJs = fs.readFileSync(path.join(ROOT, "fnos", "app", "server", "main.js"), "utf8");
const serverJs = fs.readFileSync(path.join(ROOT, "fnos", "app", "server", "server.js"), "utf8");

function extractFn(src, name) {
  const at = src.indexOf("function " + name + "(");
  if (at < 0) throw new Error("not found: " + name);
  let i = src.indexOf("{", at);
  let depth = 0;
  for (let j = i; j < src.length; j += 1) {
    if (src[j] === "{") depth += 1;
    else if (src[j] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(at, j + 1);
    }
  }
  throw new Error("unbalanced: " + name);
}

const validateSrc = extractFn(html, "validateDiskName");
const validate = new Function("dupBatchStrategy", validateSrc + "\nreturn validateDiskName;")();

test("D1 网盘工具栏有「新建文件夹」与「重命名」两个可见按钮", () => {
  assert.match(html, /id="mkdirBtn"[^>]*onclick="diskMkdirFlow\(\)"/);
  assert.equal(html.indexOf('id="renameBtn"'), -1, "工具栏不再有重命名按钮");
  assert.match(html, /新建文件夹/);
  assert.match(html, /重命名/);
  assert.match(html, /data-rename="\$\{escjs\(it\.id\)\}" aria-label="重命名"/, "行内重命名按钮（aria-label 留全称）");
  assert.match(html, /action=rn \+ rm;/, "目录行只有重命名与删除（单击整行进入）");
  assert.match(html, /rn \+ rm;/, "文件行插入重命名与删除按钮");
  assert.match(html, /const rm = `<button class="btn btn-sm btn-danger" data-del=/, "目录行与文件行都有删除按钮");
});

test("D2 两个流程调用既有接口（cid / file_id 契约不变）", () => {
  assert.match(html, /call\("disk_mkdir", "POST", \{ cid: cid, name: name \}\)/);
  assert.match(html, /async function renameRow\(fileId, oldName\)/);
  assert.match(html, /call\("disk_rename", "POST", \{ file_id: fileId, name: name \}/);
  assert.match(html, /if \(r\.success\) refreshDrive\(\);/, "成功后刷新当前目录");
});

test("D3 名称校验：空 / 非法字符 / . / .. 全部拒绝，正常名通过", () => {
  assert.equal(validate("").ok, false);
  assert.equal(validate("   ").ok, false);
  assert.equal(validate(".").ok, false);
  assert.equal(validate("..").ok, false);
  for (const bad of ["a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b"]) {
    assert.equal(validate(bad).ok, false, bad);
  }
  const goodName = "第 1 季 合集";
  assert.equal(validate("  " + goodName + "  ").ok, true);
  assert.equal(validate("  " + goodName + "  ").value, goodName);
});

test("D4 名称弹窗可键盘操作（Esc 取消 + Tab 焦点陷阱），并就地提示错误", () => {
  assert.match(html, /aria-labelledby="nameDialogTitle"[^>]*aria-describedby="nameDialogDesc"/);
  assert.match(html, /id="nameDialog" class="qr-overlay" hidden/);
  assert.match(html, /id="nameDialogInput"/);
  const dlg = extractFn(html, "bindNameDialog");
  assert.match(dlg, /ev\.key === "Escape"/);
  assert.match(dlg, /ev\.key !== "Tab"/);
  assert.match(dlg, /ev\.shiftKey && document\.activeElement === first/);
  assert.match(extractFn(html, "submitNameDialog"), /nameDialogHint/);
});

test("D5 单击恢复原行为；行内重命名按钮不触发行动作", () => {
  assert.equal(html.indexOf("selectDriveRow"), -1, "选中态逻辑已移除");
  assert.equal(html.indexOf('addEventListener("dblclick"'), -1, "不再依赖双击进入");
  assert.match(html, /if \(it\.is_dir\) enterDir\(it\.id, it\.name\);/, "点目录行直接进入");
  assert.match(html, /const rnm=ev\.target\.closest\("button\[data-rename\]"\),?/, "行内重命名命中");
  assert.match(html, /if \(rnm\) \{ ev\.stopPropagation\(\); renameRow\(rnm\.dataset\.rename, it\.name\); return; \}/, "按钮点不触发行动作");
});

test("D6 fnos_login / fnos_forget 已从路由与 handler 移除，无悬空引用", () => {
  for (const word of ["fnos_login", "fnos_forget", "fnosLogin", "fnosForget"]) {
    assert.equal(mainJs.indexOf(word), -1, word + " 仍出现在 main.js");
    assert.equal(serverJs.indexOf(word), -1, word + " 仍出现在 server.js");
    assert.equal(html.indexOf(word), -1, word + " 仍出现在页面");
  }
});

test("D7 fnOS 凭据仍被其它功能使用（辅助逻辑保留，未误删）", () => {
  assert.match(serverJs, /publicConfig\.fnos_configured/);
  assert.match(serverJs, /cfg\.fnos_username/);
  assert.match(serverJs, /cfg\.fnos_password/);
});

test("D8 行内删除：目录/文件都有，一次确认弹窗写清后果（名字 + 连带 + 可恢复）", () => {
  // 目录行：打开 + 重命名 + 删除
  assert.match(html, /action=rn \+ rm;/);
  // 文件行：取链 + 重命名 + 删除
  assert.match(html, /rn \+ rm;/);
  // 删除按钮不触发行默认动作
  assert.match(html, /if \(del\) \{ ev\.stopPropagation\(\); deleteItem\(del\.dataset\.del, it\.name, !!it\.is_dir\); return; \}/);
  // 确认弹窗文案：名字、连带范围、可恢复性
  assert.match(html, /async function deleteItem\(id, name, isDir\)/);
  // 不再要求打字口令：保持一次确认弹窗，但必须写清后果
  assert.doesNotMatch(html, /const phrase = isDir \? "删除目录" : "删除文件";/, "删除文件/目录都不该再有打字口令");
  assert.match(html, /该文件夹本身、它下面的所有子文件夹和所有文件都会被删除/);
  assert.match(html, /只删这一个文件，不动同目录的其它文件/);
  assert.match(html, /可从回收站找回/);
  assert.match(html, /function syncPhraseDialogState\(\)/);
  assert.match(html, /okBtn\.disabled = !matched \|\| previewBlocked;/);
  assert.match(html, /el\("uiDialogOk"\)\.disabled = needPhrase;/);
  assert.match(html, /删除网盘文件夹/);
  assert.match(html, /都会进 115 回收站/);
  assert.match(html, /const dlg = openPhraseDialog\(/);
  assert.match(html, /if \(!confirmed\) return;/);
  assert.match(html, /call\("disk_delete","POST",\{file_ids:\[id\]\}\)/);
  // 目录专用文案：连带删除其下所有文件
  assert.match(html, /它下面的所有子文件夹和所有文件都会被删除/);
  assert.match(html, /删除网盘文件夹「" \+ shown \+ "」/);
  assert.match(html, /const desc = isDir/);
});

test("D9 目录删除弹窗的文件预览（数据来自 disk_list，失败即禁删）", () => {
  // 预览容器在口令输入框上方
  const pv = html.indexOf('id="uiDialogPreview"');
  const inp = html.indexOf('id="uiDialogInput"');
  assert.ok(pv > 0 && inp > 0 && pv < inp, "预览必须位于口令输入框上方");

  // 打开弹窗后拉一次目录内容
  assert.match(html, /async function loadDirPreview\(dirId\)/);
  assert.match(html, /call\("disk_list\?cid=" \+ encodeURIComponent\(dirId\)\)/);
  assert.match(html, /if \(isDir\) loadDirPreview\(id\);/);

  // 前 15 条 + 还有 N 项 + 总数/大小/子目录
  assert.match(html, /const LIMIT = 15;/);
  assert.match(html, /还有 ' \+ \(items\.length - shown\.length\) \+ ' 项未显示/);
  assert.match(html, /共 ' \+ items\.length \+ ' 项/);
  // 有子目录时只报「直属文件」大小（后端目录项 size 恒为 0，不能写成「合计」）
  assert.match(html, /直属文件 ' \+ fmtSize\(bytes\) \+ '（不含子目录）/);
  assert.match(html, /共 ' \+ fmtSize\(bytes\)/);
  assert.doesNotMatch(html, /合计 <b>' \+ fmtSize\(bytes\)/, "不能再用「合计」暗示含子目录总量");
  assert.match(html, /含 ' \+ dirs\.length \+ ' 个子目录，删除会一并删除/);

  // 加载失败：明确提示 + 禁止删除
  assert.match(html, /目录内容加载失败：/);
  assert.match(html, /为避免误删，已禁止删除/);
  assert.match(html, /setPhraseDialogPreview\("error"/);
  assert.match(html, /const previewBlocked = \(_previewState === "loading" \|\| _previewState === "error"\);/);
  assert.match(html, /okBtn\.disabled = !matched \|\| previewBlocked;/);
});

test("D10 面包屑：分段可点、当前级不可点、层级过深中间省略、id 来自导航记录（无额外接口）", () => {
  // 分段来源：根 + nameStack/stack 记录
  assert.match(html, /function crumbSegments\(\)/);
  assert.match(html, /const id = \(i === nameStack\.length - 1\) \? cid : stack\[i \+ 1\];/);
  // 可点分段 = button[data-crumb-idx]；当前级 = span.crumb-now + aria-current
  assert.match(html, /class="crumb-seg" data-crumb-idx="/);
  assert.match(html, /class="crumb-seg crumb-now" aria-current="page"/);
  // 层级过深时省略 + 可展开
  assert.match(html, /segs\.length > 4 && !crumbExpanded/);
  assert.match(html, /data-crumb-expand="1"/);
  // 点跳转：裁掉后续层级，id 直接取记录值
  assert.match(html, /function gotoCrumb\(idx\)/);
  assert.match(html, /nameStack = nameStack\.slice\(0, k \+ 1\);/);
  assert.match(html, /stack = stack\.slice\(0, k\);/);
  // 面包屑渲染不发起任何接口调用（不靠接口回溯猜 id）
  const seg = html.slice(html.indexOf("function crumbSegments()"), html.indexOf("let driveLoadSeq"));
  assert.equal(seg.indexOf("call("), -1, "面包屑不应额外调用接口");
  // 目录行不再有「打开」按钮
  assert.equal(html.indexOf("data-enter="), -1, "目录行不应再有打开按钮");
});

test("D11 表格布局：手机端不溢出、名称可省略、操作列完整可点", () => {
  const css = html.replace(/\s+/g, "");
  const must = [
    "#driveTable{table-layout:fixed;width:100%;max-width:100%;}",
    "#driveTable.name-col{width:auto;min-width:0;}",
    "#driveTabletd.name{min-width:0;overflow:hidden;white-space:nowrap;}",
    "#driveTabletd.namespan.name{display:inline-block;max-width:calc(100%-26px);",
    "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;}",
    "#driveTabletd.ops{text-align:right;white-space:nowrap;overflow:hidden;}",
    "#driveTabletd.ops.btn+.btn{margin-left:6px;}",
    "#driveTable.ops{width:196px;}",
    "#driveTable.ops{width:184px;}",
    "#driveTable.col-size{display:none;}",
    "#driveTabletd.ops.btn{height:34px;padding:07px;font-size:12px;white-space:nowrap;}",
    "#driveTabletd.ops.lbl-full{display:none;}",
    "#driveTabletd.ops.lbl-short{display:inline;}",
    "#driveTabletd.ops.lbl-short{display:none;}",
    "#crumb.crumb-seg{max-width:40vw;}",
  ];
  must.forEach(function (needle) {
    assert.ok(css.indexOf(needle) >= 0, "缺少规则：" + needle);
  });
  assert.equal(css.indexOf("#driveTable.ops{width:96px;}"), -1, "操作列不应再压到 96px");
  assert.equal(css.indexOf("#driveTabletd.name{display:flex"), -1, "td 不能改成 flex（会让行高翻倍）");
});
