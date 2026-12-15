"use strict";

/**
 * 复现并回归：配对新增/修改/移除后，目录状态列偶发显示「未监听」。
 *
 * 根因（前端竞态）：refreshWatchStatus() 原本无重入保护，多个调用点（保存链、
 * 10s 轮询、sweep、cancel）并发发起 watcher_status。较早发出的请求携带旧
 * mappings（不含刚保存的配对），若它晚于新请求返回，会重置并覆盖
 * watchPendingByMapping，导致新配对 id 不在 map 里 → watched=false → 默认文案「未监听」。
 *
 * 修复：refreshWatchStatus() 开头取序号 ++watchStatusSeq，await 返回后比对，
 * 若已有更新请求发出（序号落后）则直接丢弃本次结果。
 *
 * 本测试用 node:vm 直接执行 index.html 里真实的 refreshWatchStatus 函数体，
 * 注入可控乱序响应，验证过期响应不会抹掉新配对状态。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const HTML_PATH = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(HTML_PATH, "utf8");

function extractFunction(src, header){
  const start = src.indexOf(header);
  assert.ok(start >= 0, `找不到函数: ${header}`);
  let i = src.indexOf("{", start);
  let depth = 0;
  for (; i < src.length; i++){
    if (src[i] === "{") depth++;
    else if (src[i] === "}"){ depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error(`函数未闭合: ${header}`);
}

function refreshSrc(){
  return extractFunction(html, "async function refreshWatchStatus()");
}

// 构造受控执行环境。函数体里 `++watchStatusSeq` 依赖外层 `let watchStatusSeq=0`，
// 抽取后运行时必须预置该变量，否则 ++undefined = NaN 会让比较恒假、所有响应被丢弃。
function makeCtx(callImpl){
  const ctx = {
    call: callImpl,
    el: function(){
      return { textContent:"", hidden:false, style:{}, classList:{ toggle(){}, add(){}, remove(){} } };
    },
    refreshMappingStatusCells: function(){},
    watchStatusSeq: 0,
    watchRunning: false,
    watchPendingByMapping: {},
    watchStartingByMapping: {},
    String, Number, Array, Object, Math, console,
  };
  vm.createContext(ctx);
  vm.runInContext(refreshSrc(), ctx);
  return ctx;
}

const okResp = (mappings, running) => ({
  success:true,
  data:{ running: running !== false, watch:{ mappings: mappings || [] }, risk:{} },
});

test("refreshWatchStatus 源码含 stale guard（序号 + 过期丢弃）", () => {
  const src = refreshSrc();
  assert.match(src, /watchStatusSeq/, "必须有刷新序号变量");
  assert.match(src, /seq\s*=\s*\+\+watchStatusSeq/, "每次刷新应自增序号");
  assert.match(src, /if\s*\(\s*seq\s*!==\s*watchStatusSeq\s*\)\s*return/,
    "响应返回时必须比对序号，过期则丢弃");
});

test("乱序响应：旧 mappings 晚到不得覆盖新配对的监听状态", async () => {
  // 请求1（序号1，先发出）：旧 mappings，只有 old-1，但晚返回
  // 请求2（序号2，最新）：含新配对 new-1，先返回并落地
  const deferreds = [];
  const ctx = makeCtx(function(){
    let resolve;
    const p = new Promise(r => { resolve = r; });
    deferreds.push(resolve);
    return p;
  });

  const p1 = ctx.refreshWatchStatus();   // seq=1
  const p2 = ctx.refreshWatchStatus();   // seq=2
  assert.equal(deferreds.length, 2, "应发出两次 watcher_status 请求");

  // 最新请求(seq2)先返回，含 new-1
  deferreds[1](okResp([
    { id:"old-1", pending:0, starting:false },
    { id:"new-1", pending:0, starting:true },
  ]));
  await p2;
  assert.equal(Object.prototype.hasOwnProperty.call(ctx.watchPendingByMapping, "new-1"), true,
    "最新响应落地后，新配对应在 watchPendingByMapping 中");

  // 旧请求(seq1)晚返回，其 mappings 不含 new-1
  deferreds[0](okResp([ { id:"old-1", pending:0, starting:false } ]));
  await p1;

  // 关键断言：过期响应必须被丢弃，不得抹掉新配对
  assert.equal(Object.prototype.hasOwnProperty.call(ctx.watchPendingByMapping, "new-1"), true,
    "过期响应晚到不得覆盖掉新配对 new-1（无 stale guard 时此断言失败）");
});

test("乱序响应：过期响应也不得改写 watchRunning 总状态", async () => {
  const deferreds = [];
  const ctx = makeCtx(function(){
    let resolve;
    const p = new Promise(r => { resolve = r; });
    deferreds.push(resolve);
    return p;
  });

  const p1 = ctx.refreshWatchStatus();   // seq=1 旧请求
  const p2 = ctx.refreshWatchStatus();   // seq=2 最新请求

  // 最新请求：running=true
  deferreds[1](okResp([{ id:"new-1", pending:2, starting:false }], true));
  await p2;
  assert.equal(ctx.watchRunning, true);

  // 旧请求晚到，谎报 running=false（模拟监听启动瞬态）
  deferreds[0](okResp([{ id:"old-1", pending:0, starting:false }], false));
  await p1;
  assert.equal(ctx.watchRunning, true,
    "过期响应不得把总运行态改回 false（否则状态列会误显示未监听）");
});

test("正常单次刷新：新配对进入 pending/starting 映射", async () => {
  let n = 0;
  const ctx = makeCtx(async function(){
    n++;
    return okResp([
      { id:"m-1", pending:3, starting:false },
      { id:"m-2", pending:0, starting:true },
    ]);
  });

  await ctx.refreshWatchStatus();
  assert.equal(n, 1);
  assert.equal(ctx.watchRunning, true);
  assert.equal(ctx.watchPendingByMapping["m-1"], 3);
  assert.equal(ctx.watchStartingByMapping["m-2"], true);
});
