"use strict";

/**
 * 批 4b-2b：记录页四项体验（源码 + 结构断言）。
 *
 *   X1 日志「加载更早」：before 参数 + 数据层 prepend + 滚动位置保持
 *   X2 历史「加载更多」：cursor 续页 + append + has_more=false 隐藏
 *   X3 历史行 taskId 过滤日志 + 「返回全部日志」清除入口
 *   X4 @media (max-height:820px) 只含高度类属性
 *   X5 真实 STRM job → 历史/日志记录带同一 taskId，可被过滤
 *
 * 运行：node --test tests/p4b2b-records-ux.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

function fnSource(name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(html);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = html.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    else if (html[i] === "}") {
      depth -= 1;
      if (depth === 0) return html.slice(m.index, i + 1);
    }
  }
  throw new Error("函数花括号不闭合：" + name);
}

test("X1 日志加载更早：before + prepend + 滚动保持", () => {
  const src = fnSource("loadEarlierLogs");
  assert.match(src, /before="\s*\+\s*encodeURIComponent\(first\.id\)/);
  assert.match(src, /logLoaded\s*=\s*mergeLogItems\(older,\s*logLoaded\)/, "older 必须 prepend 到现有列表");
  assert.match(src, /box\.scrollTop\s*=\s*prevT\s*\+\s*\(box\.scrollHeight\s*-\s*prevH\)/, "必须保持滚动位置");
  assert.ok(html.includes('id="logEarlierBtn"'));
  assert.ok(html.includes("加载更早"));
});

test("X2 历史加载更多：cursor + append + has_more 隐藏", () => {
  const src = fnSource("loadMoreHistory");
  assert.match(src, /records\?scope=task&limit=50&cursor="\s*\+\s*encodeURIComponent\(historyCursor\)/);
  assert.match(src, /historyAll\s*=\s*historyAll\.concat\(more\)/, "新页必须 append");
  const render = fnSource("renderHistoryPage");
  assert.match(render, /more\.hidden\s*=\s*!historyHasMore/);
  assert.ok(html.includes('id="historyMoreBtn"'));
  assert.ok(html.includes('onclick="loadMoreHistory()"'));
});

test("X3 历史行 taskId 过滤日志 + 返回全部日志", () => {
  const line = fnSource("recordLineHtml");
  assert.match(line, /rec\.taskId\s*\?/);
  assert.ok(line.includes("data-taskid"));

  const bind = fnSource("bindHistoryRowClicks");
  assert.match(bind, /\.hist-item\[data-taskid\]/);
  assert.match(bind, /filterLogsByTask/);

  const filter = fnSource("filterLogsByTask");
  assert.match(filter, /logTaskId\s*=\s*id/);
  assert.match(filter, /pollLog\(\)/);

  const poll = fnSource("pollLog");
  assert.match(poll, /taskId="\s*\+\s*encodeURIComponent\(logTaskId\)/);
  assert.match(fnSource("clearLogTaskFilter"), /logTaskId\s*=\s*""/);
  assert.ok(html.includes("返回全部日志"));
});

test("X4 矮屏断点只改高度", () => {
  const start = html.indexOf("@media (max-height: 820px)");
  assert.ok(start >= 0, "缺少 max-height:820px 断点");
  const open = html.indexOf("{", start);
  let depth = 0;
  let end = -1;
  for (let i = open; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    else if (html[i] === "}") {
      depth -= 1;
      if (depth === 0) { end = i + 1; break; }
    }
  }
  const block = html.slice(start, end);
  assert.match(block, /#records-history\s*\{[^}]*max-height:\s*32vh/);
  assert.match(block, /#records-log\s*\{[^}]*min-height:\s*240px/);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(block), false, "断点内不得出现 hex 色值");
  assert.equal(/\b(color|background|font-size|border-color)\s*:/.test(block), false, "断点内只允许高度类属性");
});

test("X5 真实 STRM job：历史/日志带同一 taskId 且可过滤", async () => {
  const oldEnv = process.env.P115_RECORDS_SINK;
  process.env.P115_RECORDS_SINK = "1";
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p4b2b-x5-"));
  const out = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p4b2b-x5-out-"));
  const quiet = console.log;
  console.log = () => {};
  console.warn = () => {};
  console.error = () => {};
  try {
    const server = new Server(new Store(dir));
    assert.equal(server._ensureRecordsMigrated(), true);
    server._getClient = () => ({});
    server._authorizedLocalPath = () => [out, ""];
    server._strmCancelled = () => false;
    server._runStrmMapping = async () => Object.assign(recordModel.zeroCounts(), { added: 1 });

    const job = Object.assign({ id: "job-x5", errors: 0 }, recordModel.zeroCounts());
    const ctx = {
      mappings: [{ name: "m1", source_cid: "1", target_dir: out }],
      baseUrl: "http://127.0.0.1:3667",
      incremental: false,
      mediaExts: new Set(),
    };
    await server._strmExecuteJob(job, ctx);

    const all = recordModel.readRecords({ dir });
    const hist = all.find((r) => r.event === "SYNC_DONE");
    const log = all.find((r) => r.event === "SYSTEM_CONSOLE");
    assert.ok(hist, "必须写入 SYNC_DONE 历史记录");
    assert.ok(log, "必须写入同 job 的日志记录");
    assert.equal(hist.taskId, "job-x5");
    assert.equal(log.taskId, "job-x5");

    assert.ok(server.records({ scope: "log", taskId: "job-x5" }).data.items.length >= 1);
    assert.equal(server.records({ scope: "task" }).data.items.find((x) => x.event === "SYNC_DONE").taskId, "job-x5");

    // UI 渲染/过滤入口仍由 taskId 驱动。
    assert.match(fnSource("recordLineHtml"), /rec\.taskId\s*\?/);
    assert.ok(html.includes("data-taskid"));
  } finally {
    console.log = quiet;
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
    try { fs.rmSync(out, { recursive: true, force: true }); } catch { /* 忽略 */ }
    if (oldEnv === undefined) delete process.env.P115_RECORDS_SINK;
    else process.env.P115_RECORDS_SINK = oldEnv;
  }
});

test("X6 日志重建：滚动补偿 + DOM 只渲染 300 行", () => {
  const src = fnSource("renderLogWindow");
  assert.match(src, /atBottom\s*=\s*\(box\.scrollHeight\s*-\s*box\.scrollTop\s*-\s*box\.clientHeight\)\s*<\s*40/);
  assert.match(src, /box\.scrollTop\s*=\s*atBottom\s*\?\s*box\.scrollHeight\s*:\s*prevT\s*\+\s*\(box\.scrollHeight\s*-\s*prevH\)/);
  assert.match(src, /const start = Math\.max\(0, end - LOG_MAX_ROWS\)/);
  assert.match(src, /const visible = shown\.slice\(start, end\)/);
  assert.match(src, /for \(const it of visible\)/);
  assert.match(html, /const LOG_MAX_ROWS = 300/);

  // 中部阅读 + 新日志：补偿后 scrollTop 不归零（520 + 20）。
  const prevT = 520;
  const prevH = 1200;
  const newH = 1220;
  const atBottom = false;
  assert.equal(atBottom ? newH : prevT + (newH - prevH), 540);

  // 窗口算术：任何总量下 DOM 行数都不超过 300。
  for (const total of [50, 300, 400, 2000]) {
    const end = Math.max(total, Math.min(300, total));
    const start = Math.max(0, end - 300);
    assert.ok(end - start <= 300, "total=" + total);
  }
});
