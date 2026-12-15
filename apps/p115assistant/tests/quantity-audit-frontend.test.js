"use strict";

/**
 * 前端数量口径审计（只改 index.html）：
 *   C1 上传统计栏随全局轮询刷新
 *   C2 日志概览「全部日志」用后端 total，不把本地缓冲当全量
 *   C3 目录删除预览不把「直属文件大小」说成「合计」
 *   C4 签到 / STRM 投影天数停留页面也会刷新
 *   B1 进查重页无条件重拉 dup_report
 *
 * 纯静态断言，不联网、不连 NAS。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

// 截取某个顶层函数体（从 `function 名` 后第一个 { 到配平的 }）
function fnSource(name) {
  const start = HTML.indexOf("function " + name + "(");
  assert.ok(start >= 0, "找不到函数：" + name);
  let depth = 0, i = HTML.indexOf("{", start);
  const from = i;
  for (; i < HTML.length; i++) {
    if (HTML[i] === "{") depth++;
    else if (HTML[i] === "}") { depth--; if (depth === 0) break; }
  }
  return HTML.slice(from, i + 1);
}

test("C1 updateStatusCapsule 复用 upload_status 写上传统计栏", () => {
  const fn = fnSource("updateStatusCapsule");
  assert.match(fn, /bumpStat\("upStatActive", act\)/, "统计栏「进行中」要跟着全局轮询走");
  assert.match(fn, /bumpStat\("upStatPending", pend\)/, "统计栏「待处理」要跟着全局轮询走");
  assert.match(fn, /refreshUploadFailures\(\{ onlyIfChanged: true \}\)/, "风险数（失败清单）要一起刷新，且数量没变不重渲染");
  assert.match(fn, /upTab\.hidden/, "只在上传页可见时刷新，别在别的页白花请求");
  assert.match(HTML, /setInterval\(updateStatusCapsule, 8000\)/);
});

test("C2 日志概览「全部日志」取后端 total，缓冲口径单独标注", () => {
  const render = fnSource("render");
  assert.match(render, /serverTotal/, "「全部日志」不能直接用 items.length");
  assert.match(render, /lv2OvTotal:\s*Math\.max\(serverTotal, baseItems\.length\)/);
  assert.match(render, /baseItems\s*=\s*items\.filter\([^;]*debug/i, "统计缓冲要排除 DEBUG");
  const fetchLogs = fnSource("fetchLogs");
  assert.match(fetchLogs, /typeof d\.total\s*===\s*"number"/, "要读后端 logs_list 的 total");
  assert.match(fetchLogs, /serverTotal\s*=\s*d\.total/);
  assert.match(HTML, /id="lv2OvRun"[\s\S]{0,120}自动运行（已加载）/);
  assert.match(HTML, /id="lv2OvOp"[\s\S]{0,120}手动操作（已加载）/);
  assert.match(HTML, /id="lv2OvWarn"[\s\S]{0,120}警告 \/ 错误（已加载）/);
  const foot = (HTML.match(/<div class="lv2-foot">[\s\S]*?<\/div>/) || [""])[0];
  assert.ok(foot.length > 0, "找不到日志页脚");
  assert.doesNotMatch(foot, /最近 1500 条/, "页脚不能把缓冲条数说成全量");
  assert.match(foot, /缓冲最多 1500 条/);
  assert.match(HTML, /setInterval\(function\(\)\{ if\(live\) fetchLogs\(false\); \}, 2000\)/);
  assert.match(render, /filtered\(\)/);
});

test("C2b DEBUG 不纳入「全部」：后端 total 排除 DEBUG，前端 all 过滤掉 DEBUG，但保留 DEBUG 单独查看", () => {
  const server = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  assert.match(server, /entries\.filter\([\s\S]{0,120}DEBUG[\s\S]{0,60}\)\.length/, "后端 total 必须排除 DEBUG 级别");
  const filtered = fnSource("filtered");
  assert.match(filtered, /level==="all"[\s\S]{0,80}debug/, "「全部」视图要跳过 DEBUG");
  assert.match(HTML, /data-v="debug"/, "DEBUG 单独查看按钮必须保留");
});

test("C3 目录删除预览：有子目录时只报直属文件大小，不写「合计」", () => {
  const fn = fnSource("loadDirPreview");
  assert.match(fn, /直属文件 ' \+ fmtSize\(bytes\) \+ '（不含子目录）/);
  assert.match(fn, /共 ' \+ fmtSize\(bytes\)/, "无子目录时才是整目录总量");
  assert.doesNotMatch(fn, /合计 <b>/, "不能再用「合计」暗示含子目录总量");
  assert.match(fn, /含 ' \+ dirs\.length \+ ' 个子目录，删除会一并删除/, "连带删除提示要保留");
});

test("C4 签到 / STRM 投影卡有低频刷新（定时 + 可见性/聚焦）", () => {
  const boot = fnSource("boot");
  assert.match(boot, /function refreshPassiveTabData\(\)/);
  assert.match(boot, /refreshSigninStatus\(\)/, "签到页停留时也要刷新今日签到");
  assert.match(boot, /loadProjectionCompare\(\)/, "STRM 投影天数要刷新");
  assert.match(boot, /setInterval\(refreshPassiveTabData, 60000\)/);
  assert.match(boot, /visibilitychange/);
  assert.match(boot, /addEventListener\("focus", refreshPassiveTabData\)/);
  assert.doesNotMatch(boot, /loadStrmMappings\(\)/);
});

test("B1 进查重页无条件重拉 dup_report，失败回退旧报告", () => {
  const fn = fnSource("loadDupPage");
  assert.doesNotMatch(fn, /if \(dupCurrentReport\)\{ renderDupReport\(dupCurrentReport\); return; \}/, "不再有缓存短路");
  assert.match(fn, /await call\("dup_report"\)/);
  assert.match(fn, /else if \(dupCurrentReport\) renderDupReport\(dupCurrentReport\)/, "失败时保留旧报告，不闪空态");
  assert.match(HTML, /dupCurrentReport = null;\s*\n\s*await loadDupPage\(\);/);
});
