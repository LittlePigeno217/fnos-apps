"use strict";

/**
 * 删除文件/目录不再要求打字口令，只保留一次确认弹窗；弹窗必须写清后果。
 * 直接在页面代码上跑行为断言（不是只看字符串）。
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
        id, hidden: false, disabled: false, value: "", textContent: "", innerHTML: "",
        dataset: {}, style: {}, focus() {}, addEventListener() {},
        classList: { add() {}, remove() {} },
      });
    }
    return nodes.get(id);
  };
  const calls = [];
  const call = async (q, method, body) => {
    calls.push({ q, method, body });
    return { success: true, data: { items: [] }, message: "已删除" };
  };
  const code = [
    "let _dlgResolve = null;",
    "function bindPhraseDialog(){}",
    "function esc\(s\){ return String\(s\); }",
    "function escAttr\(s\){ return String\(s\); }",
    "function fmtSize\(n\){ return String\(n\); }",
    "function showToast\(\){}",
    "function refreshDrive\(\){}",
    "function loadDirPreview\(\){}",
    slice("function openPhraseDialog(opts){", "/* 即时校验：失焦提示"),
    slice("async function deleteItem(id, name, isDir){", "/* ---- 二维码 ---- */"),
  ].join("\n");
  const factory = new Function("el", "call", code + "\nreturn { openPhraseDialog, syncPhraseDialogState, submitPhraseDialog, closePhraseDialog, deleteItem };");
  return { api: factory(el, call), el, calls };
}

test("删除文件：不再有口令输入，确认按钮立即可点", async () => {
  const { api, el } = makePage();
  const pending = api.deleteItem("100", "片子.mkv", false);
  const dlg = el("uiDialog");
  assert.equal(dlg.hidden, false, "要弹出确认框");
  assert.equal(el("uiDialogInput").hidden, true, "不该再让人打字");
  assert.equal(el("uiDialogLabel").hidden, true, "口令提示也要藏起来");
  assert.equal(el("uiDialogOk").disabled, false, "没有口令，确认按钮应可点");
  assert.equal(dlg.dataset.phrase, "", "弹窗不再带口令");
  const desc = el("uiDialogDesc").textContent;
  assert.match(desc, /只删这一个文件/, "要写清删什么");
  assert.match(desc, /不动同目录的其它文件/, "要写清不连带什么");
  assert.match(desc, /可从回收站找回/, "要写清能不能恢复");
  api.submitPhraseDialog();
  await pending;
  assert.equal(el("uiDialog").hidden, true, "确认后弹窗要关掉");
});

test("删除目录：写清连带删除子目录与文件，仍可恢复", async () => {
  const { api, el } = makePage();
  const pending = api.deleteItem("200", "整部剧", true);
  const desc = el("uiDialogDesc").textContent;
  assert.match(desc, /该文件夹本身/, "要写清删的是目录本身");
  assert.match(desc, /所有子文件夹和所有文件都会被删除/, "要写清连带删除什么");
  assert.match(desc, /不是只删空目录/, "要说清不是只删空目录");
  assert.match(desc, /都会进 115 回收站/, "要写清可恢复");
  assert.equal(el("uiDialogInput").hidden, true, "目录删除也不打字");
  assert.equal(el("uiDialogOk").disabled, false, "目录删除的确认按钮也应立即可点");
  api.submitPhraseDialog();
  await pending;
  assert.equal(el("uiDialog").hidden, true);
});

test("取消不删：点取消不发删除请求", async () => {
  const { api, calls } = makePage();
  const pending = api.deleteItem("300", "x.mkv", false);
  api.closePhraseDialog(false);
  await pending;
  assert.equal(calls.some((c) => c && c.q === "disk_delete"), false, "取消后不许删");
});

test("确认后才真删：走 disk_delete 且带对 id", async () => {
  const { api, calls } = makePage();
  const pending = api.deleteItem("400", "y.mkv", false);
  api.submitPhraseDialog();
  await pending;
  const del = calls.find((c) => c && c.q === "disk_delete");
  assert.ok(del, "要真的调用删除接口");
  assert.deepEqual(del.body, { file_ids: ["400"] });
});

test("页面里仍需口令的地方不受影响（清空抑制清单）", () => {
  assert.equal(/phrase:\s*"清空日志"/.test(HTML), false, "清空日志已改成一次确认，不再打口令");
  assert.match(HTML, /phrase:\s*"清空"/, "清空抑制清单仍要口令");
  assert.match(HTML, /phrase !== "确认删除"/, "批量网盘删除仍要口令");
});

