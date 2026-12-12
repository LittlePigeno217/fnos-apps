"use strict";
// 全局批处理（前端）：结构断言 + 纯逻辑函数（从页面脚本中抽取后直接跑）
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const script = html.split("<script>").slice(1).join("\n");   // 两个 script 块都要覆盖
const markup = html.split("<script>")[0] || "";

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

const NAMES = ["dupBatchVariant", "dupBatchResScore", "dupBatchDepth", "dupBatchReason", "dupBatchRecommend", "dupGlobalPlanFor", "dupGlobalSummaryCalc", "dupGlobalMatchesFilter"];
const src = NAMES.map((n) => extractFn(script, n)).join("\n");
const fnFactory = new Function("dupBatchStrategy", src + "\nreturn { dupGlobalPlanFor, dupGlobalSummaryCalc, dupBatchRecommend, dupGlobalMatchesFilter };");

function makeGroup(files, key) {
  return { groupKey: key || "g1", files: files.map((f) => Object.assign({ hasCoords: true }, f)) };
}

test("G1 页面有「批量处理」入口，且默认禁用（无结果时不可点）", () => {
  assert.match(markup, /id="dupGlobalBtn"[^>]*disabled/);
  assert.match(markup, /onclick="openDupGlobalDialog\(\)"/);
});

test("G2 预览面板结构：汇总条 / 每组行 / 范围单选 / 口令 / 快捷操作", () => {
  assert.match(markup, /id="dupGlobalSummary"/);
  assert.match(markup, /id="dupGlobalRows"/);
  assert.match(markup, /name="dupGlobalScope" value="local"/);
  assert.match(markup, /name="dupGlobalScope" value="cloud"/);
  assert.doesNotMatch(markup, /name="dupGlobalScope"[^>]*checked/);
  assert.match(markup, /id="dupGlobalPhrase"/);
  assert.match(markup, /id="dupGlobalOk"[^>]*disabled/);
  assert.match(markup, /全选/);
  assert.match(markup, /全不选/);
  assert.match(markup, /只选建议明确的组/);
  assert.match(markup, /按顺序取前 50 条/);
});

test("G3 文案：需人工判断 / 超上限提示 / 口令", () => {
  assert.match(html, /需人工判断/);
  assert.match(html, /超过单次上限/);
  assert.match(html, /请减少勾选后再执行/);
  assert.match(html, /确认删除/);
});

test("G4 逻辑：同集 1080p vs 2160p → 保留 2160p、删 1 个、非人工", () => {
  const api = fnFactory("resolution");
  const g = makeGroup([
    { path: "/s/Show.S01E01.1080p.mkv.strm", size: 1000, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/Show.S01E01.2160p.mkv.strm", size: 4000, mtime: 2, variant: "2160p/mkv" },
  ]);
  const plan = api.dupGlobalPlanFor(g);
  assert.equal(plan.manual, false);
  assert.equal(plan.delCount, 1);
  assert.match(plan.keep, /2160p/);
});

test("G5 逻辑：组内文件完全等价（无清晰度/体积/后缀差异）→ 需人工判断", () => {
  const api = fnFactory("resolution");
  const g = makeGroup([
    { path: "/s/A/x.strm", size: 1000, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/B/x.strm", size: 1000, mtime: 2, variant: "1080p/mkv" },
  ]);
  const plan = api.dupGlobalPlanFor(g);
  assert.equal(plan.manual, true, "无差异应标记需人工判断");
});

test("G6 逻辑：汇总随勾选变化；scope=local 时网盘归零", () => {
  const api = fnFactory("resolution");
  const p1 = api.dupGlobalPlanFor(makeGroup([
    { path: "/s/1/a.mkv.strm", size: 100, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/1/a.mkv-1.strm", size: 100, mtime: 2, variant: "1080p/mkv" },
  ], "g1"));
  const p2 = api.dupGlobalPlanFor(makeGroup([
    { path: "/s/2/b.mkv.strm", size: 100, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/2/b.mkv-1.strm", size: 100, mtime: 2, variant: "1080p/mkv" },
  ], "g2"));
  const plans = [p1, p2];
  const one = api.dupGlobalSummaryCalc(plans, new Map([["g1", true]]), "cloud");
  assert.equal(one.groups, 1);
  assert.equal(one.del, 1);
  assert.equal(one.cloud, 1, "cloud 范围下网盘计数 = 1");
  const zero = api.dupGlobalSummaryCalc(plans, new Map([["g1", true]]), "local");
  assert.equal(zero.cloud, 0, "仅本地时网盘计数必须归零");
  const both = api.dupGlobalSummaryCalc(plans, new Map([["g1", true], ["g2", true]]), "local");
  assert.equal(both.groups, 2);
  assert.equal(both.del, 2);
});

test("G7 面板有筛选（全部/只看需人工判断/只看建议明确）", () => {
  assert.match(markup, /onclick="dupGlobalSetFilter\('all'\)"/);
  assert.match(markup, /onclick="dupGlobalSetFilter\('manual'\)"/);
  assert.match(markup, /onclick="dupGlobalSetFilter\('clear'\)"/);
  assert.match(html, /没有匹配的组（当前筛选条件）/);
});

test("G8 明细行有改选入口「设为保留」，且标注保留/删除与版本标签", () => {
  assert.match(script, /dupGlobalSetKeep/);
  assert.match(script, /设为保留/);
  assert.match(script, /"✓ " : "✕ "/);
  assert.match(script, /esc\(tag\)/);
});

test("G9 网盘危险提示单独一行，且只在 scope=cloud 且有网盘删除时出现", () => {
  assert.match(markup, /id="dupGlobalDanger"[^>]*hidden/);
  assert.match(script, /本次还会删除 " \+ t.cloud \+ " 个网盘文件/);
  assert.match(script, /dupGlobalUpdateDanger/);
});

test("G10 失败原因码覆盖更全 + 键盘焦点陷阱", () => {
  for (const k of ["duplicate_item", "not_regular_file", "group_changed", "file_changed", "ledger_changed"]) {
    assert.ok(script.indexOf(k) >= 0, k);
  }
  assert.match(script, /ev.shiftKey && document\.activeElement === first/);
  assert.match(script, /ev.key === "Escape"/);
});

test("G11 逻辑：筛选函数按人工/明确分类", () => {
  const api = fnFactory("resolution");
  const m = api.dupGlobalPlanFor(makeGroup([
    { path: "/s/A/x.strm", size: 1000, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/B/x.strm", size: 1000, mtime: 2, variant: "1080p/mkv" },
  ]));
  const c = api.dupGlobalPlanFor(makeGroup([
    { path: "/s/C/1.mkv.strm", size: 100, mtime: 1, variant: "1080p/mkv" },
    { path: "/s/C/1.mkv-1.strm", size: 100, mtime: 2, variant: "1080p/mkv" },
  ], "g2"));
  const matchFn = (p, f) => api.dupGlobalMatchesFilter(p, f);
  assert.equal(matchFn(m, "manual"), true);
  assert.equal(matchFn(c, "manual"), false);
  assert.equal(matchFn(m, "clear"), false);
  assert.equal(matchFn(c, "clear"), true);
  assert.equal(matchFn(m, "all"), true);
});

test("G12 预览容器是卡片墙（复用 .dup-body 网格），有 0 组空态", () => {
  assert.match(markup, /class="dup-dialog-list dup-body" id="dupGlobalRows"/);
  assert.ok(html.includes(".dup-body") && html.includes("display: grid"), "复用既有 .dup-body 网格");
  assert.ok(html.includes("min-width: 420px") && html.includes("repeat(2,minmax(0,1fr))"), "中屏两列");
  assert.ok(html.includes("min-width: 768px") && html.includes("repeat(3,minmax(0,1fr))"), "宽屏三列");
  assert.match(script, /没有匹配的组（当前筛选条件）/);
});

test("G13 每张卡是 .dup-card，含勾选框（stopPropagation）、指标行、保留行、徽章", () => {
  assert.match(script, /dup-card dup-global-card/);
  assert.match(script, /dup-global-head" onclick="event\.stopPropagation\(\)"/);
  assert.match(script, /个文件 · 建议删 /);
  assert.match(script, /保留：/);
  assert.match(script, /dup-global-badges/);
  assert.match(script, /建议明确/);
  assert.match(script, /需人工判断/);
});

test("G14 点卡片展开、同一时刻只展开一个、选中态类名 is-sel", () => {
  assert.match(script, /onclick="dupGlobalExpand\(this\.dataset\.dupGlobalKey\)"/);
  assert.match(script, /dupGlobalOpen === key \? null : key/);
  assert.match(script, /is-sel/);
  assert.match(html, /\.dup-global-card\.is-sel/);
  assert.match(script, /设为保留/);
});

test("G15 汇总只在整次渲染后算一次（不在每卡内调用）", () => {
  const render = extractFn(script, "dupGlobalRender");
  const calls = (render.match(/dupGlobalUpdateSummary\(\)/g) || []).length;
  assert.equal(calls, 1, "渲染函数内只调用一次汇总更新");
});

test("G16 弹窗限制在视口内：三段布局 + 卡片区独立滚动 + 背景不滚", () => {
  assert.ok(html.includes(".qr-card.dup-global-dialog") && html.includes("max-height: 90vh"), "弹窗高度受限");
  assert.ok(html.includes("max-width: 94vw"), "弹窗宽度受限");
  assert.ok(html.includes("overflow: hidden"), "弹窗自身不溢出");
  assert.ok(html.includes(".dup-global-top"), "有顶部固定段");
  assert.ok(html.includes(".dup-global-foot"), "有底部固定段");
  assert.ok(html.includes("overscroll-behavior: contain"), "卡片区滚动不带动背景");
  assert.ok(html.includes("scrollbar-gutter: stable"), "滚动条不遮挡内容");
  assert.ok(html.includes("html:has(#dupGlobalDialog:not([hidden]))"), "弹窗打开时锁定页面滚动");
  assert.match(markup, /class="dup-global-top"[\s\S]*class="dup-dialog-list dup-body" id="dupGlobalRows"[\s\S]*class="dup-global-foot"/, "顶/中/底顺序正确");
});

test("G17 窄屏（≤520px）卡片强制一列", () => {
  assert.ok(html.includes("@media (max-width: 520px)"), "存在窄屏断点");
  assert.ok(html.includes("grid-template-columns: minmax(0,1fr)"), "窄屏一列");
});
