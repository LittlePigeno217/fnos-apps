"use strict";

/**
 * 交互打磨 Top 10（Task F）静态回归。
 *   U1 交互行键盘可达：tabindex + role=button + Enter/Space + focus-visible 环
 *   U2 统一错误条 + 重试：五个宿主、showErrorBar/retryErrorBar、失败路径接线
 *   U3 骨架补全：日志首屏 / 查重扫描 / 上传失败列表均用 .skeleton-line
 *   U4 危险操作不再用 window.prompt，改为自绘确认弹窗
 *   U5 弹窗默认焦点取消、Esc 关闭、Tab 陷阱、口令不符就地提示
 *   U6 即时表单校验：FIELD_VALIDATORS + blur 绑定 + 提交强制校验
 *   U7 统一按钮 loading：withBusy 写 aria-busy，CSS 已禁用指针
 *   U8 回日志页恢复阅读位置：离开时抓取，进入时按底部/中途恢复
 *   U9 动词统一：清空 / 移入回收区并移除 / 彻底删除 三套用语
 *
 * 运行：node --test tests/ux-polish.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function fnSource(name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(html);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = html.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    else if (html[i] === "}") {
      depth -= 1;
      if (depth === 0) return html.slice(m.index, i + 1);
    }
  }
  throw new Error("函数不闭合：" + name);
}

test("U1 交互行键盘可达（tabindex/role/Enter/Space/focus-visible）", () => {
  const mk = fnSource("makeRowInteractive");
  assert.match(mk, /setAttribute\("tabindex",\s*"0"\)/);
  assert.match(mk, /setAttribute\("role",\s*"button"\)/);
  assert.match(mk, /ev\.key === "Enter"/);
  assert.match(mk, /ev\.key === " "/);
  assert.ok((html.match(/makeRowInteractive\(/g) || []).length >= 4, "目录/来源/目标三类行都要接入");
  assert.ok(html.includes('tr[role="button"]:focus-visible'), "必须有可见焦点环");
});

test("U2 统一错误条：五宿主 + 重试接线 + 失败不清内容", () => {
  assert.equal((html.match(/class="ui-errorbar"/g) || []).length, 5, "上传/签到/STRM/设置/查重五个宿主");
  assert.match(fnSource("showErrorBar"), /data-retry/);
  assert.match(fnSource("retryErrorBar"), /ERR_RETRY\[key\]/);
  assert.ok((html.match(/showErrorBar\(/g) || []).length >= 15, "失败路径必须接错误条");
  assert.match(fnSource("runDupScan"), /showErrorBar\("dup", "扫描失败/);
  assert.match(fnSource("runDupSingleDelete"),/dupRowResults.set\(path,\{file,groupKey,ok:false,reason:/);
  assert.match(fnSource("dupFeedbackHtml"), /失败：/);
});

test("U3 骨架补全：日志首屏 / 查重扫描 / 上传失败列表", () => {
  assert.ok((html.match(/skeleton-line/g) || []).length >= 10, "三处骨架点都要用 .skeleton-line");
  assert.match(html, /id="logSkeleton"[\s\S]{0,400}skeleton-line/, "日志首屏骨架");
  assert.match(fnSource("runDupScan"), /skeleton-line/, "查重扫描骨架");
  assert.match(fnSource("refreshUploadFailures"), /skeleton-line/, "上传失败列表骨架");
});

test("U4 危险操作不再使用 window.prompt", () => {
  assert.equal(html.includes("window.prompt"), false);
  assert.equal(/prompt\(/.test(html), false, "全文件不得再有 prompt(");
  assert.match(fnSource("clearLogs"), /confirmAction\(\{/, "清空日志要自绘确认弹窗（不再要口令）");
  assert.match(fnSource("runDupSingleDelete"), /openPhraseDialog\(\{/, "单条删除仍走自绘弹窗");
});

test("U5 确认弹窗：默认焦点取消 / Esc / Tab 陷阱 / 口令提示", () => {
  const bind = fnSource("bindPhraseDialog");
  assert.match(bind, /ev\.key === "Escape"/);
  assert.match(bind, /ev\.key !== "Tab"/);
  assert.match(bind, /shiftKey/);
  assert.match(fnSource("openPhraseDialog"), /el\("uiDialogCancel"\)\.focus\(\)/);
  assert.match(fnSource("submitPhraseDialog"), /口令不匹配/);
  assert.match(fnSource("runDupSingleDelete"), /本地文件将直接删除，不可还原/);
});

test("U6 即时表单校验：blur 提示 + 提交强制校验", () => {
  const fv = html.slice(html.indexOf("const FIELD_VALIDATORS"), html.indexOf("function extListError"));
  for (const id of ["relayPortInput", "checkinTimeRange", "strmBaseUrl", "feishuWebhook", "mediaExtensions", "sidecarExtensions"]) {
    assert.ok(fv.includes(id + ":"), "缺少校验器 " + id);
  }
  assert.match(fnSource("bindLiveValidation"), /addEventListener\("blur"/);
  assert.match(fnSource("boot"), /bindLiveValidation\(\)/);
  for (const name of ["saveUploadCfg", "saveSigninCfg", "saveStrmCfg", "saveRunCfg", "saveNotifyCfg"]) {
    assert.match(fnSource(name), /validateField\(/, name + " 提交时必须再校验");
  }
});

test("U7 统一按钮 loading：withBusy 写 aria-busy 且覆盖主要提交按钮", () => {
  const wb = fnSource("withBusy");
  assert.match(wb, /getAttribute\("aria-busy"\) === "true"/, "in-flight 早退防连点");
  assert.match(wb, /setAttribute\("aria-busy", "true"\)/);
  assert.match(wb, /finally/);
  assert.ok(html.includes('.btn[aria-busy="true"]'), "统一 loading 样式");
  for (const action of ["saveSigninCfg","runStrmSync","cancelStrmJob","runStrmOnce","saveRunCfg","saveNotifyCfg","saveUploadCfg","saveStrmCfg","clearLogs","runDupScan","runDupSingleDelete"]) {
    assert.ok(html.includes("withBusy(this,()=>"+action+"("),action+" 保留防重入");
  }
  assert.match(fnSource("dupRenderFile"), /withBusy\(this,\(\)=>runDupSingleDelete/);
  assert.match(html, /id="dupScanBtn"[^>]*onclick="withBusy/);
});

test("U8 回日志页恢复阅读位置（底部吸附 / 中途原位）", () => {
  assertOK: {
    assert.ok(html.includes("captureLogView()"), "离开日志页时抓取位置");
  }
  const cap = fnSource("captureLogView");
  assert.match(cap, /logSavedScrollTop = box\.scrollTop/);
  assert.match(cap, /logSavedAtBottom/);
  const enter = fnSource("enterRecords");
  assert.ok(enter.includes("await pollLog()"));
  assert.match(enter, /scrollTop\s*=\s*[^;]*scrollHeight/, "原在底部仍吸附底部");
  assert.match(enter, /box\.scrollTop = logSavedScrollTop/, "中途阅读恢复原 scrollTop");
  assert.match(enter, /logSavedFollowPaused/, "恢复暂停跟随状态");
});

test("U9 动词区分清空日志和不可还原的本地删除", () => {
  assert.equal(html.includes("删除全部运行日志"),false);
  assert.doesNotMatch(html,/runDupPurge|彻底删除超 14 天/);
  assert.match(html, /清空运行日志/, "清空日志入口文案");
  assert.match(fnSource("clearLogs"), /okText:\s*"清空"/);
  assert.match(fnSource("runDupSingleDelete"), /本地文件将直接删除，不可还原/);
});
