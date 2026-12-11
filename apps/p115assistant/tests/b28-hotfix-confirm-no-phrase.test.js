"use strict";

/**
 * 热更新去掉打字口令：一次确认弹窗，写清「会重启 / 短暂不可用 / 更新到哪个版本」。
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

function makePage() {
  const nodes = new Map();
  const el = (id) => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, hidden: false, disabled: false, value: "", textContent: "",
        dataset: {}, style: {}, focus() {}, addEventListener() {},
        classList: { add() {}, remove() {} },
      });
    }
    return nodes.get(id);
  };
  const calls = [];
  const call = async (q) => {
    calls.push(q);
    return { success: true, data: { message: "功能已更新", restarting: false } };
  };
  const code = [
    "let _dlgResolve = null;",
    "function bindPhraseDialog(){}",
    "let hotfixState = { has_update: true, version: \"2.0.7\", changed: 3 };",
    slice("function openPhraseDialog(opts){", "/* 即时校验：失焦提示"),
    slice("async function hotfixMiniApply(){", "/* ---- 日志 ---- */"),
  ].join("\n");
  const api = new Function("el", "call", code + ";\nreturn { hotfixMiniApply, submitPhraseDialog, closePhraseDialog };")(el, call);
  return { api, el, calls };
}

test("热更新弹窗：不要求打字，确认按钮立即可点", async () => {
  const { api, el } = makePage();
  const p = api.hotfixMiniApply();
  assert.equal(el("uiDialog").hidden, false);
  assert.equal(el("uiDialogInput").hidden, true, "不该让人打字");
  assert.equal(el("uiDialogOk").disabled, false, "确认按钮应立即可点");
  assert.equal(el("uiDialog").dataset.phrase || "", "", "不该带口令");
  const desc = el("uiDialogDesc").textContent;
  assert.match(desc, /重启应用/, "要写清会重启");
  assert.match(desc, /短暂不可用/, "要写清期间不可用");
  assert.match(desc, /v2\.0\.7/, "要写清更新到哪个版本");
  assert.match(desc, /3 个文件/, "要写清改了几个文件");
  assert.match(desc, /任务会被打断/, "要说明正在跑的任务会受影响");
  assert.match(el("uiDialogTitle").textContent, /v2\.0\.7/, "标题也带版本");
  api.closePhraseDialog(false);
  await p;
});

test("取消不发更新请求；确认才真的走 apply_hotfix", async () => {
  const { api, calls } = makePage();
  let p = api.hotfixMiniApply();
  api.closePhraseDialog(false);
  await p;
  assert.equal(calls.includes("apply_hotfix"), false, "取消不许发起更新");
  p = api.hotfixMiniApply();
  api.submitPhraseDialog();
  await p;
  assert.equal(calls.filter((c) => c === "apply_hotfix").length, 1, "确认后要发起一次更新");
});

test("确认按钮文案说清后果（更新并重启）", () => {
  assert.match(HTML, /okText: "更新并重启"/);
});

