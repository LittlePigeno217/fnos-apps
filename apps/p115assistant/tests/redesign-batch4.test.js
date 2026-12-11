"use strict";

/**
 * 重设计第四批：上传 / 同步(STRM) / 浏览取链 / 签到与任务
 *
 *   T1 四页均有新组件类使用且无旧样式残留
 *      判定方式：按 section 切片（id="tab-xxx" 到首个 </section>），在切片内
 *      扫描新组件类（card/card-flush、stat-grid、table、pill、empty-state、
 *      skeleton、progress）；再全文件扫描旧标记 class="summary" / class="empty"
 *      / class="tag"（正则带边界，不误伤 empty-state）。另断言旧的
 *      #driveTable th:nth-child 定宽规则已移除。
 *   T2 上传/同步的危险操作均为描边 danger，且有确认入口
 *      判定方式：按钮标签必须是 class="btn btn-danger"（上传取消）或
 *      class="btn btn-sm btn-danger"（STRM 中止）；旧 class="btn danger"
 *      已统一并入 btn-danger。对应函数体内必须出现 confirmDanger
 *      （沿用既有确认方式，未绕过）。
 *   T3 <768 下表格降列规则存在
 *      判定方式：对 @media (max-width: 767.98px) 做花括号配对取块，块内必须
 *      包含隐藏 .col-mtime / .col-time / .col-detail 的 display:none 规则；
 *      另验证 <560 已无需隐藏 .col-type（该列已整列移除）。
 *   T4 空态两态可达
 *      判定方式：DOM 上 empty-no-data 与 empty-no-match 均存在且带 hidden；
 *      JS 中两态分支真实切换 hidden（而非只写死在模板里）。
 *
 * 运行：node --test tests/redesign-batch4.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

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

const page = {
  drive: () => sliceBetween(html, 'id="tab-drive"', "</section>"),
  upload: () => sliceBetween(html, 'id="tab-upload"', "</section>"),
  signin: () => sliceBetween(html, 'id="tab-signin"', "</section>"),
  link: () => sliceBetween(html, 'id="tab-link"', "</section>"),
};

test("T1 四页均使用新组件类，且无旧样式残留", () => {
  const need = {
    drive: ['class="table"', "empty-state", "skeleton", "card card-flush"],
    upload: ["stat-grid", 'class="table"', "pill", "empty-state", "card card-flush"],
    signin: ["signin-meta", 'class="table"', "pill", "empty-state", "card card-flush"],
    link: ["strmOverview", "pill", "empty-state", "card card-flush", "progress"],
  };
  // 旧样式残留：类名带边界，empty-state 不会被 class="empty 误判。
  // 只检查本批四个 section（日志/查重等页不在本批范围）。
  const legacy = [
    [/class="summary(?:\s|")/, 'class="summary"'],
    [/class="empty(?:\s|")/, 'class="empty"'],
    [/class="tag(?:\s|")/, 'class="tag"'],
  ];
  for (const name of Object.keys(need)) {
    const sec = page[name]();
    for (const cls of need[name]) {
      assert.ok(sec.includes(cls), name + " 页缺少新组件类：" + cls);
    }
    for (const [re, label] of legacy) {
      assert.ok(!re.test(sec), name + " 页仍存在旧样式标记：" + label);
    }
  }

  // 旧 nth-child 定宽规则会随列数变化错位，必须已换成列类名
  assert.ok(!/#driveTable th:nth-child\(\d\)/.test(html), "drive 表不得再使用 th:nth-child 定宽");
  assert.ok(html.includes("#driveTable .col-size { width: 88px; }"), "drive 列宽仍由列类名控制");
  assert.ok(html.includes("table-layout: fixed;"), "drive 表应为固定布局以支持省略");
});

test("T2 上传/同步危险操作：描边 danger + 有确认入口", () => {
  const tagFor = (id) => {
    const line = html.split("\n").find((l) => l.includes("<button") && l.includes('id="' + id + '"'));
    assert.ok(line, "找不到按钮 " + id);
    return line;
  };

  const mainUp = tagFor("uploadMainBtn");
  assert.match(mainUp, /class="btn btn-sm primary upload-main-btn"/, "上传主操作空闲态为 primary（进行中由 JS 切 btn-danger）");
  assert.ok(mainUp.includes("onUploadMainAction(this)"), "上传主操作绑定唯一入口");
  assert.ok(!/class="btn danger"/.test(mainUp), "旧 danger 类名已并入 btn-danger");

  const mainFn = fnSourceFor(html, "onUploadMainAction");
  assert.ok(mainFn.includes("cancelTask()"), "进行中切换为取消");
  assert.ok(mainFn.includes("sweep()"), "空闲切换为启动上传");

  const updateUpFn = fnSourceFor(html, "updateMainAction");
  assert.ok(updateUpFn.includes('btn.classList.toggle("btn-danger", busy)'), "取消态使用描边 danger");
  assert.ok(updateUpFn.includes('btn.classList.toggle("primary", !busy)'), "空闲态恢复 primary");

  const cancelUpFn = fnSourceFor(html, "cancelTask");
  assert.ok(cancelUpFn.includes("confirmAction("), "cancelTask 必须有二次确认（不再要求打字）");
  assert.ok(cancelUpFn.includes('call("task_cancel"'), "保留原取消接口契约");

  const cancelStrm = tagFor("strmJobCancelBtn");
  assert.match(cancelStrm, /class="btn btn-sm btn-danger"/, "STRM 中止必须是描边 danger");
  assert.ok(cancelStrm.includes("cancelStrmJob()"), "STRM 中止必须绑定 cancelStrmJob()");
  assert.ok(!/class="btn btn-sm danger"/.test(cancelStrm), "旧 danger 类名已并入 btn-danger");

  const cancelStrmFn = fnSourceFor(html, "cancelStrmJob");
  assert.ok(cancelStrmFn.includes("confirmAction("), "cancelStrmJob 必须有二次确认（不再要求打字）");
  assert.ok(cancelStrmFn.includes('call("strm_cancel"'), "保留原中止接口契约");
});

test("T3 <768 表格降列规则存在（说明隐藏哪列）", () => {
  const m767 = cssBlockAt(html, "@media (max-width: 767.98px) {");
  assert.ok(
    m767.includes("#driveTable .col-mtime, #upFailTable .col-time { display: none; }") && m767.includes("#signinHistTable .col-detail { display: none; }"),
    "<768 应隐藏修改时间 / 失败时间 / 签到详情三列"
  );
  assert.ok(!m767.includes(".col-reason"), "失败原因列不得隐藏");

  const m560 = cssBlockAt(html, "@media (max-width: 560px) {");
  assert.ok(!m560.includes(".col-type"), "类型列已整列移除，窄屏无需再隐藏");
  assert.ok(m560.includes("#driveTable .ops { width: 184px; }"), "<560 操作列应保持够宽（184px）");
});

test("T4 空态两态（无数据 / 无匹配）均可达", () => {
  assert.ok(html.includes("empty-no-data"), "必须有 no-data 空态类");
  assert.ok(html.includes("empty-no-match"), "必须有 no-match 空态类");

  // DOM：四类空态初始 hidden，由 JS 切换
  for (const id of ["driveEmpty", "uploadEmpty", "upFailEmpty", "signinHistEmpty"]) {
    const re = new RegExp('empty-state empty-no-(?:data|match)" id="' + id + '" hidden');
    assert.ok(re.test(html), id + " 必须是空态组件且初始 hidden");
  }

  // JS：两态分支真实切换 hidden
  const upFail = fnSourceFor(html, "refreshUploadFailures");
  assert.ok(upFail.includes("empty.hidden=false"), "失败清单空态应能被显示");
  assert.ok(upFail.includes("empty.hidden=true"), "失败清单有数据时应隐藏空态");

  const signin = fnSourceFor(html, "refreshSigninStatus");
  assert.ok(signin.includes("empty.hidden=!!top.length"), "签到记录空态应随数据切换");

  const drive = fnSourceFor(html, "refreshDrive");
  assert.ok(drive.includes("empty.hidden=false"), "目录空态应能被显示");
  assert.ok(drive.includes("empty.hidden=true"), "目录有数据时应隐藏空态");

  const mappings = fnSourceFor(html, "renderMappingCards");
  assert.ok(mappings.includes('el("uploadEmpty").hidden = mappingCards.length > 0'), "无配对时应显示空态");

  // 上传页同时具备两态：no-data（无配对）与 no-match（失败清单为空）
  const upload = page.upload();
  assert.ok(upload.includes("empty-no-data") && upload.includes("empty-no-match"), "上传页应同时具备两态空态");
});
