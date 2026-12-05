"use strict";

/**
 * 重设计第三批：设置页 + 查重页
 *   S1 设置页危险项一律描边 danger，且有输入确认短语入口
 *   S2 查重页三段区块存在且标题正确（可处理 / 仅供参考 / 已排除）
 *   S3 只读档组内零可操作控件（无 checkbox、无删除按钮）
 *   S4 T5b 组带警示：这些是不同的云端文件，删本地只隐藏入口，云端仍占空间
 *   S5 「建议保留」项勾选框 disabled
 *
 * 运行：node --test tests/redesign-batch3.test.js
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
  const open = src.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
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

// 在隔离沙箱里跑真实的 renderDupReport，捕获其生成的 HTML。
function renderWith(report) {
  const src = fnSourceFor(html, "renderDupReport");
  const els = Object.create(null);
  const el = (id) => (els[id] = els[id] || { id, innerHTML: "", textContent: "" });
  const esc = (v) => String(v == null ? "" : v);
  const escAttr = esc;
  const fmtDupSize = (n) => String(n) + "B";
  const fmtDupTime = () => "t";
  const updateDupBadge = () => {};
  const updateDupSelectionSummary = () => {};
  const dupSelection = { clear() {}, set() {}, has() { return false; }, get() {}, delete() {} };
  const make = new Function(
    "el", "esc", "escAttr", "fmtDupSize", "fmtDupTime", "updateDupBadge",
    "updateDupSelectionSummary", "dupSelection",
    "var dupCurrentReport = null; function resetDupApproval(){}\n" + fnSourceFor(html, "dupTypeName") + "\n" + src + "\nreturn renderDupReport;"
  );
  make(el, esc, escAttr, fmtDupSize, fmtDupTime, updateDupBadge, updateDupSelectionSummary, dupSelection)(report);
  return {
    html: els.dupGroups ? els.dupGroups.innerHTML : "",
    status: els.dupStatus ? els.dupStatus.textContent : "",
    counts: els.dupCounts ? els.dupCounts.textContent : "",
    coverage: els.dupCoverage ? els.dupCoverage.textContent : "",
    els,
  };
}

function fixture() {
  return {
    scannedAt: 1700000000000,
    groups: [
      {
        groupId: "g1", mode: "T5a", semantic: false, readonly: false, canProcess: true, idBody: "ABC-123",
        keepSuggestion: "/tv/A.strm", reclaimBytes: 4096,
        note: "同号同源：多份 .strm 指向同一个云端文件",
        members: [
          { path: "/tv/A.strm", size: 2048, mtime: 1700000000000, pickcode: "pickaaaabbbb" },
          { path: "/tv/B.strm", canProcess: true, size: 2048, mtime: 1700000000001, pickcode: "pickccccdddd" },
        ],
      },
      {
        groupId: "g2", mode: "T5b", semantic: true, readonly: true, canProcess: false, idBody: "ABC-123",
        keepSuggestion: "/tv/C.strm", reclaimBytes: 0,
        note: "这些是不同的云端文件，删本地只隐藏入口，云端仍占空间",
        members: [
          { path: "/tv/C.strm", size: 1000, mtime: 0, pickcode: "x" },
          { path: "/tv/D.strm", size: 2000, mtime: 0, pickcode: "y" },
        ],
      },
    ],
    counts: {
      byMode: {
        "T5a": { groups: 1, files: 2, reclaimBytes: 4096 },
        "T5b": { groups: 1, files: 2, reclaimBytes: 0 },
      },
      excludedT8: { groups: 3, files: 7 },
    },
    coverage: { totalFiles: 100, withId: 80, withIdRate: 0.8, excludedT8: 3 },
  };
}

test("S1 设置页危险项均为描边 danger，且含输入确认短语", () => {
  const settings = sliceBetween(html, 'id="tab-settings"', "</section>");
  assert.ok(settings.includes("settings-group danger-zone"), "危险区应独立成卡");
  const btns = settings.split("\n").filter((l) => l.includes("<button") && (l.includes("clearLogs()") || l.includes("runDupPurge()")));
  assert.equal(btns.length, 1, "设置页只保留清空日志一个危险操作入口");
  assert.match(btns[0], /id="clearLogsBtn"[^\n]*clearLogs\(\)/, "设置页保留清空按钮和绑定");
  const records = sliceBetween(html, 'id="tab-records"', "</section>");
  assert.doesNotMatch(records, /clearLogsBtn|clearLogs\(\)/, "日志页不得保留重复清空按钮");
  assert.doesNotMatch(settings, /runDupPurge\(\)/, "设置页只指向查重回收区，不再直接处理");
  const dup = sliceBetween(html, 'id="tab-dup"', "</section>");
  const trashActions = sliceBetween(dup, 'id="dupTrashBox"', 'id="dupTrashList"');
  assert.match(trashActions, /<button[^>]*class="btn btn-sm btn-danger"[^\n]*runDupPurge\(\)/, "彻底删除在查重回收区，仍使用描边危险按钮");
  assert.equal((html.match(/<button[^\n]*runDupPurge\(\)/g) || []).length, 1, "彻底删除按钮全页唯一");
  for (const b of btns) {
    assert.match(b, /class="btn btn-danger"/, "危险项必须是描边 danger 变体：" + b);
    assert.ok(!/class="btn danger"/.test(b), "旧 danger 类名已并入 btn-danger：" + b);
  }
  assert.ok(!/class="btn danger"/.test(settings), "设置页不得再出现旧 danger 类名");

  const clear = fnSourceFor(html, "clearLogs");
  assert.match(clear, /openPhraseDialog\(\{/, "清空日志需弹确认框");
  assert.match(clear, /phrase:\s*"清空日志"/, "清空日志确认短语必须校验");
  assert.match(clear, /call\("records_clear", "POST", \{ scope: "log" \}\)/, "保留原提交调用");

  const purge = fnSourceFor(html, "runDupPurge");
  assert.match(purge, /openPhraseDialog\(\{/, "彻底删除需弹确认框");
  assert.match(purge, /phrase:\s*"彻底删除" \+ count/, "彻底删除确认短语必须校验");
});

test("S2 查重页三段区块存在且标题正确", () => {
  const out = renderWith(fixture());
  const h = out.html;
  assert.ok(h.includes('id="dupSecActionable"'), "缺少可处理区块");
  assert.ok(h.includes('id="dupSecReadonly"'), "缺少仅供参考区块");
  assert.ok(h.includes('id="dupSecExcluded"'), "缺少已排区块");
  assert.ok(h.includes('<span class="dup-sec-title">可处理</span>'), "可处理标题错误");
  assert.ok(h.includes('<span class="dup-sec-title">仅供参考</span>'), "仅供参考标题错误");
  assert.ok(h.includes('<span class="dup-sec-title">已排除</span>'), "已排除标题错误");
  assert.ok(h.includes("同号同源"), "可处理档应标注 T1–T5a");
  assert.ok(h.includes("同号异源（云端不同文件）"), "仅供参考档应标注 T5b–T9");
  assert.ok(h.includes("3 组 / 7 个文件"), "已排除应显示 T8 计数说明");
  assert.ok(h.indexOf('id="dupSecActionable"') < h.indexOf('id="dupSecReadonly"'), "三段顺序应为可处理、仅供参考、已排除");
  assert.ok(h.indexOf('id="dupSecReadonly"') < h.indexOf('id="dupSecExcluded"'), "三段顺序应为可处理、仅供参考、已排除");
  assert.ok(out.coverage.includes("80/100"), "应显示覆盖率");
  assert.ok(out.coverage.includes("80.0%"), "应显示番号覆盖率");
});

test("S3 只读档组内零可操作控件（可复制路径）", () => {
  const h = renderWith(fixture()).html;
  const ro = h.slice(h.indexOf('id="dupSecReadonly"'), h.indexOf('id="dupSecExcluded"'));
  assert.ok(ro.includes('>同号异源（云端不同文件）<'), "只读档应渲染 T5b 组");
  assert.ok(!/<input/i.test(ro), "只读档不得有勾选框");
  assert.ok(!/checkbox/i.test(ro), "只读档不得有 checkbox");
  assert.ok(!/toggleDupSelection/.test(ro), "只读档不得绑定选择逻辑");
  assert.ok(!/删除/.test(ro), "只读档不得有删除按钮");
  assert.ok(ro.includes("复制路径"), "只读档仍可复制路径");
  // 反证：可处理档确实有勾选框
  const act = h.slice(h.indexOf('id="dupSecActionable"'), h.indexOf('id="dupSecReadonly"'));
  assert.ok(/<input type="checkbox"/.test(act), "可处理档应有勾选框");
});

test("S4 T5b 组带明确警示文案", () => {
  const h = renderWith(fixture()).html;
  const ro = h.slice(h.indexOf('id="dupSecReadonly"'), h.indexOf('id="dupSecExcluded"'));
  assert.ok(ro.includes("这些是不同的云端文件，删本地只隐藏入口，云端仍占空间"), "T5b 必须有云端占用警示");
  assert.ok(html.includes("这些是不同的云端文件，删本地只隐藏入口，云端仍占空间"), "警示文案应写入源码");
});

test("S5 「建议保留」项勾选框 disabled", () => {
  const h = renderWith(fixture()).html;
  const act = h.slice(h.indexOf('id="dupSecActionable"'), h.indexOf('id="dupSecReadonly"'));
  assert.ok(
    act.includes('<input type="checkbox" data-path="/tv/A.strm" data-group="g1" disabled onchange='),
    "建议保留项勾选框必须 disabled"
  );
  assert.ok(act.includes('data-path="/tv/B.strm" data-group="g1" onchange='), "非建议保留项可勾选");
  assert.equal((act.match(/ disabled /g) || []).length, 1, "只有建议保留项被禁用");
  assert.ok(act.includes('<span class="pill ok">建议保留</span>'), "建议保留应有 Badge");
});

test("H1 全部只读时解释为何没有可选项，只读组数来自报告", () => {
  const report = fixture();
  const readOnly = report.groups[1];
  report.groups = [readOnly, { ...readOnly, groupId: "g3" }, { ...readOnly, groupId: "g4" },
    { ...readOnly, groupId: "g5", readonly: undefined }];
  const { els, html: rendered } = renderWith(report);
  assert.equal(els.dupReadonlyHint.hidden, false);
  assert.match(els.dupReadonlyHint.textContent, /其中 3 组只读.*删本地不会释放云端空间/);
  assert.equal(els.dupReadonlyHint.title, els.dupReadonlyHint.textContent);
  assert.doesNotMatch(rendered, /type="checkbox"/);
});

test("H2 有可处理组、无只读组或报告无效时不显示说明", () => {
  const report = fixture();
  for (const data of [report, { ...report, groups: [] }, null]) {
    const hint = renderWith(data).els.dupReadonlyHint;
    assert.equal(hint.hidden, true);
    assert.equal(hint.textContent, "");
  }
});

test("H3 说明只用次要色，固定单行与计数概览分离", () => {
  assert.match(html, /id="dupCoverage"[^>]*><\/span>\s*<\/div>\s*<div class="dup-readonly-hint-line">\s*<span class="muted" id="dupReadonlyHint" hidden>/);
  assert.match(html, /\.dup-readonly-hint-line\s*\{[^}]*block-size:\s*1lh/);
  assert.match(html, /#dupReadonlyHint\s*\{[^}]*white-space:\s*nowrap;\s*text-overflow:\s*ellipsis/);
  assert.doesNotMatch(html.match(/#dupReadonlyHint\s*\{[^}]*\}/)[0], /color|--err|--warn/);
});
