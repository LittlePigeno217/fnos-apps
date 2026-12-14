"use strict";

/**
 * STRM 立即生成的进度：切页签回来要能恢复（进度在后端 strm_job，前端必须重新拉取并续轮询）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function slice(from, to) {
  const i = HTML.indexOf(from);
  const j = HTML.indexOf(to, i);
  assert.ok(i > 0 && j > i, "找不到片段：" + from);
  return HTML.slice(i, j);
}

function makePage(job) {
  const nodes = new Map();
  const el = (id) => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, hidden: true, textContent: "", className: "", style: {}, dataset: {},
        classList: { toggle() {}, add() {}, remove() {} },
      });
    }
    return nodes.get(id);
  };
  const calls = [];
  const call = async (name) => {
    calls.push(name);
    if (name === "strm_job") return { success: true, data: { job, queue: 0 } };
    return { success: true, data: {} };
  };
  const code = [
    "const el = arguments[0]; const call = arguments[1];",
    "const document = { addEventListener(){}, querySelector(){ return null; }, hidden: false };",
    "function showToast(){}",
    "function tint(){}",
    "function loadStrmMappings(){}",
    "function renderStrmOverview(){}",
    "function renderStrmOverview(){}",
    slice("let strmJobTimer = null;", "async function cancelStrmJob"),
  ].join("\n");
  const api = new Function(code + ";\nreturn { resumeStrmJob, stopStrmJobPoll, renderStrmJob, strmJobTerminal, get id() { return strmJobId; }, get timer() { return strmJobTimer; } };")(el, call);
  return { api, el, calls };
}

test("离开页签只停轮询，不再丢掉任务 id", () => {
  const i = HTML.indexOf("function stopStrmJobPoll(hideCard){");
  const seg = HTML.slice(i, i + 600);
  assert.doesNotMatch(seg, /strmJobId = null/, "切走时不能清任务 id");
  assert.match(seg, /clearInterval\(strmJobTimer\)/, "要停掉轮询");
});

test("切回 STRM 页会重新拉取进度并续轮询", async () => {
  const job = { id: "job-1", state: "running", phase: "write", added: 2, updated: 0, removed: 0, skipped: 1, mappingTotal: 3, mappingIndex: 2 };
  const { api, el, calls } = makePage(job);
  await api.resumeStrmJob();
  assert.equal(calls[0], "strm_job", "要先问一次后端");
  assert.ok(calls.every((c) => c === "strm_job"), "只拉任务进度，别乱发请求");
  assert.equal(api.id, "job-1", "要记住任务 id");
  assert.ok(api.timer, "要恢复每秒轮询");
  assert.equal(el("strmJobCard").hidden, false, "进度卡要重新出现");
  assert.match(el("strmJobText").textContent, /写入中/, "文案要反映当前阶段");
  api.stopStrmJobPoll(true);
});

test("切回来时任务已结束：显示结果，不再轮询", async () => {
  const job = { id: "job-2", state: "done", added: 5, updated: 1, removed: 0, skipped: 0, errors: 0 };
  const { api, el } = makePage(job);
  await api.resumeStrmJob();
  assert.equal(api.timer, null, "结束的任务不轮询");
  assert.match(el("strmJobText").textContent, /生成完成/, "要显示完成摘要");
});

test("没有任务时：不显示卡片、不轮询", async () => {
  const { api, el } = makePage(null);
  await api.resumeStrmJob();
  assert.equal(api.timer, null);
  assert.equal(el("strmJobCard").hidden, true);
});

test("切页签与回到前台都接上了恢复逻辑", () => {
  assert.match(HTML, /if \(b\.dataset\.tab === "link"\)\{ loadStrmMappings\(\); startStrmDeletePoll\(\); void resumeStrmJob\(\); void loadRetransfer\(\); void loadProjectionCompare\(\);[^}]*\}/, "切回 STRM 页要恢复并刷新重传/对比卡");
  assert.match(HTML, /if \(active && active\.dataset\.tab === "link"\) void resumeStrmJob\(\);/, "回到前台也要恢复");
});

