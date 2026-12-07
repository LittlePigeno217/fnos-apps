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

const NAMES = ["dupBatchVariant", "dupBatchResScore", "dupBatchDepth", "dupBatchReason", "dupBatchRecommend", "dupGlobalPlanFor", "dupGlobalSummaryCalc"];
const src = NAMES.map((n) => extractFn(script, n)).join("\n");
const fnFactory = new Function("dupBatchStrategy", src + "\nreturn { dupGlobalPlanFor, dupGlobalSummaryCalc, dupBatchRecommend };");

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

test("G6 逻辑：汇总随勾选变化；scope=local 时云端归零", () => {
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
  assert.equal(one.cloud, 1, "cloud 范围下云端计数 = 1");
  const zero = api.dupGlobalSummaryCalc(plans, new Map([["g1", true]]), "local");
  assert.equal(zero.cloud, 0, "仅本地时云端计数必须归零");
  const both = api.dupGlobalSummaryCalc(plans, new Map([["g1", true], ["g2", true]]), "local");
  assert.equal(both.groups, 2);
  assert.equal(both.del, 2);
});
