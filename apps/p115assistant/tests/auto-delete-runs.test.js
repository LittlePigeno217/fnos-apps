"use strict";

/**
 * v1.8.8 · 自动删除轮次台账（可查记录）
 *
 *   R1 模块层：追加/读回/汇总/环形保留（超过 500 轮压实到 500）
 *   R2 一轮台账：删了几条、几条转待确认、原因归类、明细上限 10 条
 *   R3 状态接口：strm_delete_status.auto_delete_runs 能查到最新一轮
 *   R4 空轮不写盘（没有动作的轮次不留垃圾记录）
 *   R5 同一路径一轮只记一次（先给出的原因最准，不重复计数）
 *   R6 写入失败不影响删除主流程（目录不可写时只告警）
 *
 * 运行：node --test tests/auto-delete-runs.test.js
 * 约束：不联网、不连 NAS；全部落在临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const runs = require("../fnos/app/server/auto-delete-runs");

const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-autodel-" + tag + "-"));
}

function makeServer(dir) {
  const store = new Store(dir);
  const server = new Server(store);
  LIVE.push(server);
  return { store, server, watcher: server._strmDeleteWatcher };
}

function readLines(dir) {
  try {
    return fs.readFileSync(runs.runsPath(dir), "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
  } catch {
    return [];
  }
}

// ── R1：模块层 ────────────────────────────────────────────────
test("R1 追加/读回/汇总/环形保留", () => {
  const dir = tempDir("module");
  assert.equal(runs.readAll(dir).length, 0, "空目录应读到 0 轮");

  for (let i = 0; i < 3; i += 1) {
    const run = runs.makeRun({
      tsMs: 1796800000000 + i * 1000,
      trigger: "tick",
      deleted: i === 1 ? 2 : 0,
      pending: i === 2 ? 3 : 0,
      absent: 1,
      reasons: i === 2 ? { "evidence:大小不一致": 2, "guard:deferred": 1 } : {},
      items: [{ path: `/tmp/${i}.strm`, kind: "pending", reason: "evidence:大小不一致" }],
    });
    assert.equal(runs.append(dir, run).written, true);
  }
  const all = runs.readAll(dir);
  assert.equal(all.length, 3, "三条都要在盘上");
  assert.equal(all[2].deleted, 0, "第 3 条是删除 0");
  assert.equal(all[1].deleted, 2, "第 2 条删了 2 条");
  assert.deepEqual(all[2].reasons, { "evidence:大小不一致": 2, "guard:deferred": 1 });

  const rep = runs.report(dir, { limit: 2 });
  assert.equal(rep.file, "auto_delete_runs.ndjson");
  assert.equal(rep.total, 3);
  assert.equal(rep.runs.length, 2, "limit 生效");
  assert.equal(rep.runs[0].tsMs, 1796800002000, "最新在前");
  assert.equal(rep.summary.deleted, 2, "汇总删除数");
  assert.equal(rep.summary.pending, 3, "汇总待确认数");
  assert.equal(rep.summary.absent, 3, "汇总网盘已无");
  assert.equal(rep.summary.reasons["evidence:大小不一致"], 2, "原因聚合");

  // 环形保留：600 轮 → 只留最新 500
  for (let i = 0; i < 600; i += 1) {
    runs.append(dir, runs.makeRun({ tsMs: 1796900000000 + i, deleted: 1 }));
  }
  const kept = runs.readAll(dir);
  assert.ok(kept.length <= Math.round(runs.MAX_RUNS * 1.2), "压实后应回到上限量级，实际 " + kept.length);
  assert.ok(kept.length >= runs.MAX_RUNS, "至少保留 500 轮");
  assert.equal(kept[kept.length - 1].tsMs, 1796900000599, "最新一轮必须还在");
});

// ── R2/R3：一轮台账 + 状态接口 ────────────────────────────────
test("R2 一轮台账：删除数、待确认数与原因归类", () => {
  const dir = tempDir("run");
  const { watcher } = makeServer(dir);
  watcher._beginAutoDeleteRun("tick");
  watcher._noteAutoDelete("deleted", "/lib/a.strm", "auto", "");
  watcher._noteAutoDelete("deleted", "/lib/b.strm", "auto", "");
  watcher._noteAutoDelete("pending", "/lib/c.strm", "evidence:大小不一致", "大小不一致");
  watcher._noteAutoDelete("pending", "/lib/d.strm", "evidence:同名文件不唯一", "同名文件不唯一");
  watcher._noteAutoDelete("pending", "/lib/e.strm", "guard:retransfer_busy", "重传中");
  watcher._bumpRun("absent");
  watcher._bumpRun("unresolved");
  watcher._flushAutoDeleteRun();

  const all = readLines(dir);
  assert.equal(all.length, 1, "一轮写一条");
  const run = all[0];
  assert.equal(run.deleted, 2, "删了 2 条");
  assert.equal(run.pending, 3, "3 条转待确认");
  assert.equal(run.absent, 1);
  assert.equal(run.unresolved, 1);
  assert.equal(run.failed, 0);
  assert.equal(run.trigger, "tick");
  assert.equal(typeof run.auto_delete, "boolean");
  assert.deepEqual(run.reasons, {
    "evidence:大小不一致": 1,
    "evidence:同名文件不唯一": 1,
    "guard:retransfer_busy": 1,
  }, "原因按 evidence:/guard: 归类");
  assert.equal(run.items.length, 5, "明细记 5 条");
  assert.equal(run.items[2].path, "/lib/c.strm");
  assert.ok(run.ts && run.tsMs && run.tz, "时间三件套都在");

  // R3：状态接口读得到
  const st = watcher.status();
  assert.equal(typeof st.auto_delete_runs, "object");
  assert.equal(st.auto_delete_runs.file, "auto_delete_runs.ndjson");
  assert.equal(st.auto_delete_runs.total, 1);
  assert.equal(st.auto_delete_runs.runs[0].deleted, 2);
  assert.equal(st.auto_delete_runs.summary.pending, 3);
});

test("R2b 明细上限 10 条，计数不受上限影响", () => {
  const dir = tempDir("items");
  const { watcher } = makeServer(dir);
  watcher._beginAutoDeleteRun("tick");
  for (let i = 0; i < 25; i += 1) {
    watcher._noteAutoDelete("pending", `/lib/x${i}.strm`, "evidence:大小不一致", "");
  }
  watcher._flushAutoDeleteRun();
  const run = readLines(dir)[0];
  assert.equal(run.pending, 25, "25 条全部计入");
  assert.equal(run.items.length, runs.MAX_ITEMS, "明细只留 10 条");
});

// ── R4：空轮不写盘 ───────────────────────────────────────────
test("R4 没有动作的轮次不写盘", () => {
  const dir = tempDir("empty");
  const { watcher } = makeServer(dir);
  watcher._beginAutoDeleteRun("tick");
  watcher._flushAutoDeleteRun();
  assert.equal(readLines(dir).length, 0, "空轮不留记录");
  watcher._flushAutoDeleteRun();  // 再刷一次也不应出错/写盘
  assert.equal(readLines(dir).length, 0);
});

// ── R5：同一路径一轮只记一次 ─────────────────────────────────
test("R5 同一路径一轮只记一次（先给的原因最准）", () => {
  const dir = tempDir("dedupe");
  const { watcher } = makeServer(dir);
  watcher._beginAutoDeleteRun("tick");
  watcher._noteAutoDelete("pending", "/lib/z.strm", "evidence:大小不一致", "大小不一致");
  watcher._noteAutoDelete("pending", "/lib/z.strm", "guard:deferred", "该路径正在重传或处于保护期");
  watcher._flushAutoDeleteRun();
  const run = readLines(dir)[0];
  assert.equal(run.pending, 1, "同一条目不重复计数");
  assert.equal(run.reasons["evidence:大小不一致"], 1);
  assert.equal(run.reasons["guard:deferred"], undefined, "第二次的原因被忽略");
});

// ── R6：写盘失败不影响主流程 ─────────────────────────────────
test("R6 账本目录不可写时只告警，不抛错", () => {
  const dir = tempDir("readonly");
  const { watcher } = makeServer(dir);
  fs.chmodSync(dir, 0o500);   // 去掉写权限
  try {
    watcher._beginAutoDeleteRun("tick");
    watcher._noteAutoDelete("deleted", "/lib/a.strm", "auto", "");
    assert.doesNotThrow(() => watcher._flushAutoDeleteRun(), "写盘失败不得抛错");
    assert.equal(runs.readAll(dir).length, 0, "写不进去就读不到");
  } finally {
    fs.chmodSync(dir, 0o700);
  }
});
