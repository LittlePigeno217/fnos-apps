"use strict";

/**
 * 反向删除卡只留三样：开关 / 「待处理 N 项」入口 / 「上次处理」一句；
 * 点入口开弹窗，逐条处理（删掉网盘 / 保留并重新生成 / 立即重新生成）。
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

function makeNode(tag) {
  return {
    tag, children: [], textContent: "", title: "", className: "", onclick: null,
    appendChild(c) { this.children.push(c); return c; },
  };
}

function makePage(d, opts) {
  opts = opts || {};
  const nodes = new Map();
  const el = (id) => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, hidden: true, disabled: false, checked: false, textContent: "", innerHTML: "", className: "",
        children: [],
        appendChild(c) { this.children.push(c); return c; },
        classList: { toggle() {}, add() {}, remove() {} },
      });
    }
    return nodes.get(id);
  };
  const calls = [];
  const call = async (name, method, body) => {
    calls.push([name, body]);
    if (name === "save_config") return { success: true };
    if (name === "strm_delete_status") return { success: true, data: d };
    return { success: true, data: {} };
  };
  const document = {
    createElement: (tag) => makeNode(tag),
    __confirm: opts.confirm === true,
  };
  let cfgSnapshot = {};
  const code = [
    "const el = arguments[0], call = arguments[1], document = arguments[2];",
    "let cfgSnapshot = {};",
    "function confirmAction(o) { return Promise.resolve(document.__confirm === true); }",
    "async function refreshStrmDeleteStatus(){ const r = await call(\"strm_delete_status\"); if (r && r.success) renderStrmDeleteStatus(r.data); }",
    "function renderStrmMode(){}",
    slice("function renderStrmDeleteStatus(d){", "async function refreshStrmDeleteStatus("),
  ].join("\n");
  const api = new Function(code + ";\nreturn { renderStrmDeleteStatus, openStrmPending, closeStrmPending, strmPendingAct, onStrmReverseToggle, strmPendingCounts };")(el, call, document);
  return { api, el, calls };
}

function payload() {
  return {
    enabled: true,
    running: true,
    auto_delete: { enabled: true },
    confirm_queue: { items: [{ path: "/Strm/剧/a.strm" }, { path: "/Strm/剧/b.strm" }] },
    rebuild_pending: [{ path: "/Strm/剧/c.strm", at: 1700000000000, reason: "dismiss" }],
    auto_delete_runs: { runs: [{ tsMs: 1700000000000, deleted: 3, pending: 1 }] },
  };
}

test("只渲染三样：开关 / 待处理 N 项 / 上次处理一句", () => {
  const { api, el } = makePage(payload());
  api.renderStrmDeleteStatus(payload());
  assert.equal(el("strmReverseSwitch").checked, true, "开关反映真实运行态");
  assert.equal(el("strmPendingBtn").textContent, "待处理 3 项", "入口显示总数（2 条等你决定 + 1 条待重建）");
  assert.match(el("strmLastRun").textContent, /上次处理（[0-9-]+ [0-9:]+）：删掉 3 个，待你确认 1 条/, "一句记录要写清上次处理结果");
});

test("关着的时候入口禁用、开关为关", () => {
  const { api, el } = makePage(null);
  api.renderStrmDeleteStatus({ enabled: false, running: false, confirm_queue: { items: [] }, rebuild_pending: [] });
  assert.equal(el("strmReverseSwitch").checked, false);
  assert.equal(el("strmPendingBtn").disabled, true);
  assert.match(el("strmLastRun").textContent, /暂无记录/);
});

test("弹窗：两组各自列出条目，每项都有处理按钮", async () => {
  const { api, el } = makePage(payload());
  api.renderStrmDeleteStatus(payload());
  await api.openStrmPending();
  assert.equal(el("strmPendingDialog").hidden, false, "入口要打开弹窗");
  const body = el("strmPendingBody");
  const heads = body.children.filter((c) => c.className === "strm-pending-head").map((c) => c.textContent);
  assert.deepEqual(heads, ["等你决定（2）", "等着重新生成（1）"]);
  const rows = body.children.filter((c) => c.className === "strm-pending-row");
  assert.equal(rows.length, 3, "三条都要列出来");
  const actions = rows.map((r) => r.children[1].children.map((b) => b.textContent));
  assert.deepEqual(actions[0], ["删掉网盘", "保留并重新生成"]);
  assert.deepEqual(actions[2], ["立即重新生成"]);
  api.closeStrmPending();
  assert.equal(el("strmPendingDialog").hidden, true);
});

test("空队列：弹窗显示暂无待处理", async () => {
  const d = { enabled: true, confirm_queue: { items: [] }, rebuild_pending: [], auto_delete_runs: { runs: [] } };
  const { api, el } = makePage(d);
  api.renderStrmDeleteStatus(d);
  await api.openStrmPending();
  assert.match(el("strmPendingBody").children[0].textContent, /暂无待处理/);
  api.closeStrmPending();
});

test("逐条处理：删网盘/保留都走单条 resolve，处理完刷新", async () => {
  const { api, el, calls } = makePage(payload(), { confirm: true });
  api.renderStrmDeleteStatus(payload());
  await api.strmPendingAct("confirm", "/Strm/剧/a.strm", "删掉网盘", true);
  const del = calls.find((c) => c[0] === "strm_delete_resolve");
  assert.deepEqual(del[1], { action: "confirm", paths: ["/Strm/剧/a.strm"] }, "只处理这一条");
  await api.strmPendingAct("dismiss", "/Strm/剧/c.strm", "立即重新生成", false);
  const dis = calls.filter((c) => c[0] === "strm_delete_resolve").pop();
  assert.deepEqual(dis[1], { action: "dismiss", paths: ["/Strm/剧/c.strm"] });
  assert.equal(calls.filter((c) => c[0] === "strm_delete_status").length >= 2, true, "处理完要刷新");
});

test("取消确认：不发任何处理请求", async () => {
  const { api, calls } = makePage(payload(), { confirm: false });
  await api.strmPendingAct("confirm", "/Strm/剧/a.strm", "删掉网盘", true);
  assert.equal(calls.some((c) => c[0] === "strm_delete_resolve"), false);
});

test("开关：开=直接删（两开关一起写），关=都关掉", async () => {
  const { api, el, calls } = makePage(payload(), { confirm: true });
  el("strmReverseSwitch").checked = true;
  await api.onStrmReverseToggle();
  const save = calls.find((c) => c[0] === "save_config");
  assert.deepEqual(save[1], { strm_reverse_delete: true, strm_auto_delete: true });
  el("strmReverseSwitch").checked = false;
  await api.onStrmReverseToggle();
  const save2 = calls.filter((c) => c[0] === "save_config").pop();
  assert.deepEqual(save2[1], { strm_reverse_delete: false, strm_auto_delete: false });
});


test("标准设置行：标题+状态在左，开关在右控件列，说明常驻可见", () => {
  const row = HTML.slice(HTML.indexOf('id="strmReverseRow"'), HTML.indexOf('id="strmReverseRow"') + 3000);
  assert.match(row, /class="setting-main"/, "使用标准设置行两列结构");
  assert.match(row, /strm-reverse-title/, "要有标题");
  assert.match(row, /id="strmReverseBadge"/, "标题旁要有状态词");
  assert.match(row, /class="setting-control"[\s\S]*id="strmReverseSwitch"/, "开关在右侧控件列");
  assert.match(row, /id="strmReverseDesc"/, "风险说明常驻可见");
  assert.match(row, /title="[^"]*删掉本地 STRM/, "完整规则仍在悬停提示");
});

test("紧凑版：有 N 项主色突出，0 项灰化不可点", async () => {
  const { api, el } = makePage(payload());
  api.renderStrmDeleteStatus(payload());
  assert.equal(el("strmPendingBtn").textContent, "待处理 3 项");
  assert.match(el("strmPendingBtn").className, /\bprimary\b/, "有 N 项要用主色");
  assert.equal(el("strmPendingBtn").disabled, false);
  assert.match(el("strmReverseBadge").textContent, /已开启/);

  api.renderStrmDeleteStatus({ enabled: true, auto_delete: { enabled: true }, confirm_queue: { items: [] }, rebuild_pending: [], auto_delete_runs: { runs: [] } });
  assert.equal(el("strmPendingBtn").textContent, "暂无待处理");
  assert.equal(/\bprimary\b/.test(el("strmPendingBtn").className), false, "0 项不该是主色");
  assert.equal(el("strmPendingBtn").disabled, true);
});

test("紧凑版：上次处理是一行小字，带悬停全文", async () => {
  const { api, el } = makePage(payload());
  api.renderStrmDeleteStatus(payload());
  assert.match(el("strmLastRun").textContent, /^上次处理（.+）：删掉 3 个，待你确认 1 条$/);
  assert.equal(el("strmLastRun").title, el("strmLastRun").textContent, "悬停要能看全文");
  assert.match(HTML, /\.strm-last-run \{[^}]*white-space: nowrap/, "小字不换行");
  assert.match(HTML, /\.strm-last-run \{[^}]*text-overflow: ellipsis/, "超长省略号");
});
