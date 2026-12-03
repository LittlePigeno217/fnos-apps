"use strict";

/**
 * P0-2 收尾批：混合场景 totals.errors 偏低 + _maybeAutoStrmForFile 可见性日志。
 *
 *   P1  2 次普通写失败 + 第 3 个文件限流
 *       → job.errors / totals.errors / 历史 detail 的错误数都为 3（1 次限流 + 2 次普通）。
 *   P2  同场景 added 计数一致：job.added === 历史 detail「新增」数（本场景 3）。
 *   P3  全成功回归护栏：totals.errors === 0，历史 detail 与改动前逐字符一致。
 *   P4  单文件 STRM 生成失败 → 恰好一条 WARN 级运行日志（含文件名与原因）。
 *
 * 运行：node --test tests/p0-2-totals-and-visibility.test.js
 * 约束：不联网、不连 NAS；上游行为全部由 fake client / 预置目录注入。
 * 普通写失败用「目标 .strm 位置预置非空目录」制造 rename 失败，与运行用户权限无关。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const { U115AccessLimitError } = require("../fnos/app/server/client");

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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p02vis-" + tag + "-"));
}

// 每个用例独立一套 Store/Server + 输出目录，避免互相污染。
function makeHarness() {
  const outBase = tempDir("out");
  const outDir = path.join(outBase, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const dir = tempDir("srv");
  const store = new Store(dir);
  store.updateConfig({
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
    strm_copy_sidecar: true,
    strm_mappings: [{
      id: "m1", name: "m1", enabled: true,
      source_cid: "1", source_path: "/Media", target_dir: outDir,
    }],
  });
  const server = new Server(store);
  LIVE.push(server);
  const mappings = [{
    id: "m1", name: "m1", enabled: true,
    source_cid: "1", source_path: "/Media", target_dir: outDir,
  }];
  const ctx = {
    mappings,
    baseUrl: "http://127.0.0.1:3667",
    incremental: true,
    mediaExts: new Set([".mkv", ".mp4"]),
    forceCleanup: false,
  };
  return { server, store, outDir, mappings, ctx };
}

function item(name, pickcode, fid, size) {
  return { fid, cid: "0", n: name, s: size || 1048576, pc: pickcode };
}

async function runJob(server, mappings, ctx) {
  const job = server._strmCreateJob(mappings);
  const totals = await server._strmExecuteJob(job, ctx);
  return { job, totals };
}

// 在 outDir 里预置一个「同名但其实是非空目录」的 .strm，使 renameSync 必失败。
function blockWrite(outDir, base, tag) {
  const blocked = path.join(outDir, base + ".strm");
  fs.mkdirSync(blocked, { recursive: true });
  fs.writeFileSync(path.join(blocked, "keep-" + (tag || "x") + ".txt"), "x");
  return blocked;
}

// 从历史 detail 里取某个中文标签后的数字，如「新增 3」「错误 3」。
function numIn(detail, label) {
  const m = String(detail).match(new RegExp(label + "\\s*(\\d+)"));
  return m ? Number(m[1]) : NaN;
}

function findStrmEntry(store) {
  return store.getHistory().slice().reverse().find((it) => it && it.type === "strm");
}

const LIMIT = "已达到当前访问上限";

// P1/P2 共用构造：lab-a、lab-b 普通写失败；lab-c 写入成功后其字幕下载触发限流。
// 排序（sanRel）保证 lab-a < lab-b < lab-c，因此限流发生时已累计 2 个普通错误。
async function runMixed() {
  const { server, store, outDir, mappings, ctx } = makeHarness();
  blockWrite(outDir, "lab-a", "mix");
  blockWrite(outDir, "lab-b", "mix");
  const dirItems = [
    item("lab-a.mkv", "pca", 1),
    item("lab-b.mkv", "pcb", 2),
    item("lab-c.mkv", "pcc", 3),
    item("lab-c.srt", "pcsub", 4, 100),
  ];
  let downloads = 0;
  server._getClient = () => ({
    async getDirList() { return dirItems; },
    async downloadFile() { downloads += 1; throw new U115AccessLimitError(LIMIT); },
  });
  const { job, totals } = await runJob(server, mappings, ctx);
  return { job, totals, entry: findStrmEntry(store), downloads };
}

test("P1 混合场景：job/totals/历史 错误数都为 3", async () => {
  const { job, totals, entry, downloads } = await runMixed();

  assert.equal(downloads, 1, "限流应命中写回阶段的附件下载（证明非扫描阶段）");
  assert.equal(job.state, "error", "限流中止必须落 error，实际：" + job.state);
  assert.equal(Number(job.errors), 3, "job.errors 应为 2 普通 + 1 限流，实际：" + job.errors);
  assert.equal(Number(totals.errors), 3, "totals.errors 应并回普通失败，实际：" + totals.errors);

  assert.ok(entry, "应写入一条 strm 历史");
  assert.equal(entry.ok, false, "限流中止的历史不能是 ok:true");
  assert.equal(numIn(entry.detail, "错误"), 3, "历史 detail 错误数应为 3，实际：" + entry.detail);
});

test("P2 混合场景：job.added 与历史「新增」数一致", async () => {
  const { job, entry } = await runMixed();
  const histAdded = numIn(entry.detail, "新增");
  assert.ok(Number.isFinite(histAdded), "历史 detail 应含新增数，实际：" + entry.detail);
  assert.equal(Number(job.added), histAdded, `job.added(${job.added}) 必须等于历史新增(${histAdded})`);
  assert.equal(histAdded, 3, "本场景 3 个媒体文件的 added 均已计入，实际：" + histAdded);
});

test("P3 全成功回归：totals.errors===0，历史 detail 逐字符一致", async () => {
  const { server, store, mappings, ctx } = makeHarness();
  server._getClient = () => ({
    async getDirList() { return [item("lab-a.mkv", "pca", 1)]; },
    async downloadFile() { throw new Error("本用例不应触发附件下载"); },
  });

  const { job, totals } = await runJob(server, mappings, ctx);

  assert.equal(Number(totals.errors), 0, "全成功不应有错误，实际：" + totals.errors);
  assert.equal(job.state, "done", "全成功应为 done，实际：" + job.state);
  const entry = findStrmEntry(store);
  assert.ok(entry, "应写入一条 strm 历史");
  assert.equal(entry.ok, true, "全成功历史应为 ok:true");
  assert.equal(
    entry.detail,
    "新增 1，更新 0，删除 0，跳过 0，错误 0；字幕 0/0/0，刮削 0/0/0",
    "全成功 detail 必须与改动前逐字符一致，实际：" + entry.detail
  );
});

test("P4 单文件 STRM 生成失败：恰好一条 WARN 运行日志", async () => {
  const { server, store, outDir } = makeHarness();
  store.updateConfig({
    upload_generate_strm: true,
    upload_media_extensions: ".mkv,.mp4",
    strm_mappings: [{
      id: "m1", name: "m1", enabled: true,
      source_cid: "1", source_path: "/Media", target_dir: outDir,
    }],
  });
  server._authorizedLocalPath = () => [outDir, ""];
  server._resolveStrmBaseUrl = () => "http://127.0.0.1:3667";
  server._projectionBlocked = () => false;
  // 预置非空目录占住 lab.strm，使原子写最后的 renameSync 必失败。
  const blocked = path.join(outDir, "lab.strm");
  fs.mkdirSync(blocked, { recursive: true });
  fs.writeFileSync(path.join(blocked, "keep.txt"), "x");

  const logs = [];
  server.recordLog = (m, l, s) => logs.push({ m, l, s });

  server._maybeAutoStrmForFile({ target_cid: "1" }, "lab.mkv", { name: "lab.mkv", pickcode: "pca" });

  assert.equal(logs.length, 1, "失败应恰好写一条运行日志，实际：" + JSON.stringify(logs));
  assert.equal(logs[0].l, "WARN", "运行日志级别应为 WARN，实际：" + logs[0].l);
  assert.match(logs[0].m, /自动生成 STRM 失败/, "日志应说明 STRM 生成失败，实际：" + logs[0].m);
  assert.ok(logs[0].m.includes("lab.strm"), "日志应含文件名 lab.strm，实际：" + logs[0].m);
});
