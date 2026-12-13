"use strict";

/**
 * P0-2 B1：写回阶段的上游限流必须上抛到任务终态，且错误只计一次。
 *
 *   W1  写回阶段的第一次上游调用（附件下载）即抛 U115AccessLimitError
 *       → 最终 job.state === "error"、errors 严格 === 1（锁死双计）。
 *   W2  写回阶段抛普通（非限流）错误
 *       → 仍按单文件失败计数（errors===1），任务不因它整体变 error（回归护栏）。
 *   W3  连续两个文件普通写入失败
 *       → errors === 2，确认计数语义未被改动（回归护栏）。
 *
 * 运行：node --test tests/p0-2-writeback-limit.test.js
 * 约束：不联网、不连 NAS；上游行为全部由 fake client 注入。
 * W2/W3 用「目标 .strm 位置预置非空目录」制造 rename 失败，与运行用户权限无关。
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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p02b1-" + tag + "-"));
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

test("W1 写回阶段限流：state=error、errors 严格为 1（锁双计）", async () => {
  const { server, store, mappings, ctx } = makeHarness();
  const limitMsg = "已达到当前访问上限";
  // 媒体 + 同名字幕：只有走写回阶段的附件下载，才会触发 _copySidecarFile 里的上游调用。
  const dirItems = [
    item("lab-a.mkv", "pca", 1),
    item("lab-a.srt", "pcsub", 2, 100),
  ];
  let downloads = 0;
  server._getClient = () => ({
    async getDirList() { return dirItems; },
    async downloadFile() { downloads += 1; throw new U115AccessLimitError(limitMsg); },
  });

  const { job, totals } = await runJob(server, mappings, ctx);

  assert.equal(downloads, 1, "写回阶段应真的调用了上传下载（证明命中写回，而不是扫描阶段）");
  assert.equal(job.state, "error", "写回限流必须落 error，实际：" + job.state);
  assert.equal(Number(job.errors), 1, "错误必须严格为 1；出现 2 即双计，实际：" + job.errors);
  assert.equal(Number(totals.errors), 1, "totals.errors 也只能是 1，实际：" + totals.errors);
  assert.ok(String(job.message || "").includes("上限"), "job.message 应保留限流原文，实际：" + job.message);

  const entry = store.getHistory().slice().reverse().find((it) => it && it.type === "strm");
  assert.ok(entry, "应写入一条 strm 历史");
  assert.equal(entry.ok, false, "限流中止的历史不能是 ok:true");
  assert.ok(String(entry.detail || "").includes("错误 1"), "detail 应只计 1 个错误，实际：" + entry.detail);
});

test("W2 写回普通错误：按单文件失败计数，任务不整体变 error", async () => {
  const { server, outDir, mappings, ctx } = makeHarness();
  blockWrite(outDir, "lab-a", "w2");
  server._getClient = () => ({
    async getDirList() { return [item("lab-a.mkv", "pca", 1)]; },
    async downloadFile() { throw new Error("本用例不应触发附件下载"); },
  });

  const { job } = await runJob(server, mappings, ctx);

  assert.notEqual(job.state, "error", "普通写入失败不应把任务整体判为 error，实际：" + job.state);
  assert.equal(Number(job.errors), 1, "普通写入失败仍应计 1 个错误，实际：" + job.errors);
});

test("W3 连续两个普通写入失败：errors=2（计数语义不变），并聚合成一条 WARN 记录", async () => {
  const { server, outDir, mappings, ctx } = makeHarness();
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level, String(msg)]);
  blockWrite(outDir, "lab-a", "w3a");
  blockWrite(outDir, "lab-b", "w3b");
  server._getClient = () => ({
    async getDirList() {
      return [item("lab-a.mkv", "pca", 1), item("lab-b.mkv", "pcb", 2)];
    },
    async downloadFile() { throw new Error("本用例不应触发附件下载"); },
  });

  const { job } = await runJob(server, mappings, ctx);

  assert.equal(Number(job.errors), 2, "两个文件失败应计 2 个错误，实际：" + job.errors);
  const warn = logs.filter(([level, msg]) => level === "WARN" && msg.includes("STRM 写入失败"));
  assert.equal(warn.length, 1, "写入失败应聚合成一条 WARN 记录，实际 " + JSON.stringify(logs));
  assert.match(warn[0][1], /写入失败 2 个/);
  assert.match(warn[0][1], /配对/);
  assert.notEqual(job.state, "error", "普通写入失败不应把任务整体判为 error，实际：" + job.state);
});
