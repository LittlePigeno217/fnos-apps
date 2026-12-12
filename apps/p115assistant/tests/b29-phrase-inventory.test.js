"use strict";

/**
 * 口令收敛：8 处去掉打字口令（改一次确认），保留「清空日志 / 清空抑制清单」并要求显示条数；
 * 移除 STRM 配对提示「该名下已有 N 条记录」。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-phrase-"));
  DIRS.push(d);
  return d;
}
test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("8 处口令都改成一次确认：不再调用 confirmDanger", () => {
  const calls = [...HTML.matchAll(/confirmDanger\(/g)].map((m) => m.index);
  assert.equal(calls.length, 1, "confirmDanger 只应剩定义本身，不许有调用");
  // 逐个动作都必须走 confirmAction
  for (const fn of ["acctLogout", "cancelTask", "cancelStrmJob"]) {
    const i = HTML.indexOf("function " + fn + "(");
    assert.ok(i > 0, "找不到函数：" + fn);
    const seg = HTML.slice(i, i + 4000);
    assert.ok(seg.includes("confirmAction("), fn + " 应改为一次确认");
  }
  // 两个「移除配对」也走 confirmAction
  assert.ok((HTML.match(/confirmAction\(\{/g) || []).length >= 8, "至少 8 处使用一次确认");
});

test("清空日志：一次确认即可，但仍要显示条数与不可恢复", () => {
  const i = HTML.indexOf("async function clearLogs(");
  const seg = HTML.slice(i, i + 2000);
  assert.equal(/phrase:/.test(seg), false, "不再要求输入口令");
  assert.match(seg, /confirmAction\(\{/, "走一次确认弹窗");
  assert.match(seg, /records_count/, "弹窗里要取当前日志条数");
  assert.match(seg, /当前 " \+ logCount \+ " 条/, "文案要写出条数");
  assert.match(seg, /不可恢复/, "要说明不可恢复");
});

test("清空抑制清单仍要口令，并显示当前条数", () => {
  const i = HTML.indexOf("async function clearDupSuppress(");
  const seg = HTML.slice(i, i + 1600);
  assert.match(seg, /phrase: "清空"/, "抑制清单清空必须保留口令");
  assert.match(seg, /dupSuppressTotal/, "要用总数显示影响面");
  assert.match(seg, /当前 " \+ total \+ " 条/);
});

test("移除 STRM 配对会先查名下记录数，并在弹窗写出来", () => {
  assert.match(HTML, /strm_mapping_stats\?id=/, "要先查这个配对的记录数");
  assert.match(HTML, /该名下已有 " \+ records \+ " 条记录/, "弹窗要写明已有 N 条记录");
  assert.match(HTML, /无主记录/, "要提醒会变成无主记录");
});

test("后端两个计数接口：记录条数与配对记录数", () => {
  const dir = tmp();
  const store = new Store(dir);
  const server = new Server(store);
  try {
    const r1 = server.recordsCount();
    assert.equal(r1.success, true);
    assert.equal(typeof r1.data.log, "number");
    assert.equal(typeof r1.data.task, "number");
    // 造两条台账记录，一条属于 m1、一条属于 m2
    const records = store.getStrmRecords();
    records["m1:a.strm"] = { mapping_id: "m1", path: "/tmp/a.strm", name: "a.mkv", pickcode: "p1" };
    records["m2:b.strm"] = { mapping_id: "m2", path: "/tmp/b.strm", name: "b.mkv", pickcode: "p2" };
    store.saveStrmRecords(records);
    const r2 = server.strmMappingStats({ id: "m1" });
    assert.equal(r2.success, true);
    assert.equal(r2.data.records, 1, "m1 名下应有 1 条");
    assert.equal(server.strmMappingStats({ id: "m2" }).data.records, 1);
    assert.equal(server.strmMappingStats({ id: "nope" }).data.records, 0);
  } finally {
    try { server._strmDeleteWatcher.stop(); } catch (e) {}
    try { server._fileWatcher.stop(); } catch (e) {}
    try { server._clearWatchRetry && server._clearWatchRetry(); } catch (e) {}
  }
});


test("清空日志：一次确认 + 条数 + 不可恢复；抑制清单仍要口令", () => {
  const i = HTML.indexOf("async function clearLogs(");
  const seg = HTML.slice(i, HTML.indexOf("function fmtDupSize"));
  assert.match(seg, /confirmAction\(\{/);
  assert.equal(/label:\s*"请输入/.test(seg), false, "不再出现口令输入提示");
  assert.match(seg, /当前 " \+ logCount \+ " 条/);
  assert.match(seg, /不可恢复/);
  assert.match(seg, /records_count/);
  const sup = HTML.slice(HTML.indexOf("async function clearDupSuppress("), HTML.indexOf("async function clearDupSuppress(") + 1200);
  assert.match(sup, /phrase:\s*"清空"/, "抑制清单的口令先留着");
});
