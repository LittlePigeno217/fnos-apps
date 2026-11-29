"use strict";
// p115assistant 1.4.7「STRM 同步后台化 + 进度上报」验收单测（零依赖，node --test）。
//
// 覆盖：
//   a) strmSync 立即返回 {queued:true, job_id, queue}（不等待任务完成，<200ms）
//   b) 任务进入 running，扫描/写入过程中 dirsScanned/filesFound 等计数递增
//   c) 完成后 state=done、计数正确、appendHistory 记录一条 ok=true 的 STRM 历史
//   d) 运行中 strm_cancel → state=cancelled，且取消后不再写新 .strm 文件
//   e) 运行中再次提交 → queued:true 且 queue>=1，前一个任务结束后自动执行
//   f) strmStatus().data.job 暴露当前/最近任务快照
//
// 用法：node --test scripts/apps/p115assistant/strm.job.test.js

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SERVER_PATH = path.join(__dirname, "../../../apps/p115assistant/fnos/app/server/server.js");
const { Server } = require(SERVER_PATH);

// 测试用临时目录必须可被 _authorizedLocalPath 放行：清掉宿主机可能存在的静态白名单
delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
delete process.env.TRIM_DATA_SHARE_PATHS;

// 与 DEFAULT_CONFIG.upload_media_extensions 一致
const MEDIA_EXTS = ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.m4a,.flv,.m2ts,.tp,.f4v";

function file(name, fid, size, pc) {
  return { n: name, fid, pc, size, fc: "1", t: 1720000000 };
}

function dirItem(name, cid) {
  return { n: name, cid, fid: cid, fc: "0", size: 0, t: 1720000000 };
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(fn, timeoutMs, label) {
  const deadline = Date.now() + (timeoutMs || 5000);
  while (Date.now() < deadline) {
    const value = fn();
    if (value) return value;
    await sleep(10);
  }
  throw new Error(`等待超时：${label || "条件"}`);
}

// 假 Store：只提供 STRM 后台任务路径需要的读写接口
function makeStore(mappings) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-strm-job-"));
  const history = [];
  const store = {
    dir,
    history,
    _config: {
      upload_media_extensions: MEDIA_EXTS,
      strm_mappings: mappings,
      strm_incremental: true,
      strm_copy_sidecar: false,
      strm_add_subtitles: false,
      relay_port: 3667,
    },
    _records: {},
    getConfig() {
      return Object.assign({}, this._config);
    },
    getRedirectSecret() {
      return "0123456789abcdef0123456789abcdef";
    },
    getStrmRecords() {
      return this._records;
    },
    saveStrmRecords(records) {
      this._records = records;
    },
    appendHistory(entry) {
      this.history.push(entry);
    },
  };
  return store;
}

// 假 115 客户端：getDirList 人为延时 20–50ms，便于观察 running / 取消 / 排队中间态
function makeClient(cidItems, delayMs) {
  const client = {
    dirCalls: 0,
    getDirList: async (cid) => {
      client.dirCalls += 1;
      await sleep(delayMs);
      return cidItems[cid] || [];
    },
    downloadFile: async () => {
      throw new Error("测试不应下载 sidecar");
    },
  };
  return client;
}

function makeApi(mappings, cidItems, delayMs, targetDir) {
  const store = makeStore(mappings.map((m) => Object.assign({}, m, { target_dir: targetDir })));
  const api = new Server(store);
  const client = makeClient(cidItems, delayMs);
  api._getClient = () => client;   // 隔离真实 U115Client，避免读配置/网络
  return { api, store, client };
}

function makeMapping(id) {
  return {
    id: id || "m1",
    name: "测试映射",
    source_cid: "c0",
    source_path: "/测试云",
    target_dir: "",
    enabled: true,
  };
}

function tmpDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-strm-job-out-"));
}

function cleanup(out, store) {
  fs.rmSync(out, { recursive: true, force: true });
  if (store && store.dir) fs.rmSync(store.dir, { recursive: true, force: true });
}

function getJob(api) {
  return api.strmJob().data.job;
}

function waitJob(api, jobId, predicate, label) {
  return waitFor(() => {
    const job = getJob(api);
    return job && job.id === jobId && predicate(job) ? job : null;
  }, 5000, label);
}

test("a) strmSync 立即入队返回：queued:true + job_id + queue，不等待执行（<200ms）", async () => {
  const out = tmpDir();
  const cidItems = { c0: [file("电影.mp4", "f1", 1000, "pc-1")] };
  const { api, store } = makeApi([makeMapping()], cidItems, 40, out);
  try {
    const started = Date.now();
    const r = await api.strmSync({});
    const elapsed = Date.now() - started;
    assert.strictEqual(r.success, true);
    assert.strictEqual(r.data.queued, true);
    assert.ok(typeof r.data.job_id === "string" && r.data.job_id.length > 0, "应返回 job_id");
    assert.ok(r.data.queue >= 1, "首次入队 queue 应 >= 1");
    assert.ok(elapsed < 200, `strmSync 应立即返回，实测 ${elapsed}ms`);
    await waitJob(api, r.data.job_id, (job) => job.state === "done", "任务完成");
  } finally {
    cleanup(out, store);
  }
});

test("b) 任务进入 running，扫描/写入过程中计数递增", async () => {
  const out = tmpDir();
  const cidItems = {
    c0: [dirItem("剧集A", "c1"), dirItem("剧集B", "c2"), file("根目录.mp4", "f1", 1000, "pc-root")],
    c1: [file("E01.mkv", "f2", 1000, "pc-e01"), file("E02.mkv", "f3", 1000, "pc-e02")],
    c2: [file("E03.mkv", "f4", 1000, "pc-e03")],
  };
  const { api, store } = makeApi([makeMapping()], cidItems, 50, out);
  try {
    const r = await api.strmSync({});
    const jobId = r.data.job_id;
    // 运行中：至少扫描过 1 个目录、发现过文件
    const running = await waitJob(
      api, jobId,
      (job) => job.state === "running" && job.dirsScanned >= 1 && job.filesFound >= 1,
      "running 且扫描计数递增"
    );
    assert.ok(running.startedAt > 0, "running 任务应有 startedAt");
    const done = await waitJob(api, jobId, (job) => job.state === "done", "任务完成");
    assert.strictEqual(done.added, 4, "4 个媒体文件应全部新增");
    assert.ok(done.dirsScanned >= 3, "根目录 + 2 个子目录应至少扫描 3 次");
    assert.ok(done.filesFound >= 5, "filesFound 应按目录条目累计");
  } finally {
    cleanup(out, store);
  }
});

test("c) 完成后 state=done，计数正确并写入 STRM 历史记录", async () => {
  const out = tmpDir();
  const cidItems = {
    c0: [dirItem("电影", "c1"), file("a.mp4", "f1", 1000, "pc-a")],
    c1: [file("b.mkv", "f2", 1000, "pc-b"), file("c.avi", "f3", 1000, "pc-c")],
  };
  const { api, store } = makeApi([makeMapping()], cidItems, 25, out);
  try {
    const r = await api.strmSync({});
    const done = await waitJob(api, r.data.job_id, (job) => job.state === "done", "任务完成");
    assert.strictEqual(done.added, 3);
    assert.strictEqual(done.errors, 0);
    assert.ok(done.finishedAt >= done.startedAt, "应有 finishedAt");
    assert.ok(fs.existsSync(path.join(out, "a.strm")), "根目录 STRM 应落盘");
    assert.ok(fs.existsSync(path.join(out, "电影", "b.strm")), "子目录 STRM 应落盘");
    const entry = store.history.find((h) => h && h.type === "strm");
    assert.ok(entry, "应写入一条 STRM 历史记录");
    assert.strictEqual(entry.ok, true);
    assert.ok(/新增 3/.test(entry.detail), `历史 detail 应含新增 3：${entry.detail}`);
  } finally {
    cleanup(out, store);
  }
});

test("d) 运行中取消 → state=cancelled，且不再写新文件", async () => {
  const out = tmpDir();
  // 多目录 + 每次 40ms：确保取消发生在扫描阶段
  const cidItems = { c0: [] };
  for (let i = 1; i <= 8; i += 1) {
    cidItems.c0.push(dirItem(`目录${i}`, `d${i}`));
    cidItems[`d${i}`] = [file(`文件${i}.mp4`, `f${i}`, 1000, `pc-${i}`)];
  }
  const { api, store } = makeApi([makeMapping()], cidItems, 40, out);
  try {
    const r = await api.strmSync({});
    await waitJob(api, r.data.job_id, (job) => job.state === "running", "任务开始运行");
    const cancel = api.strmCancel();
    assert.strictEqual(cancel.success, true);
    assert.strictEqual(cancel.data.cancelling, true, "运行中取消应返回 cancelling:true");
    const job = await waitJob(api, r.data.job_id, (job) => job.state === "cancelled", "任务取消完成");
    assert.strictEqual(job.state, "cancelled");
    assert.strictEqual(fs.readdirSync(out).length, 0, "取消后目标目录不得出现新文件");
  } finally {
    cleanup(out, store);
  }
});

test("e) 运行中再次提交 → queued:true、queue>=1，前一个任务结束后自动执行", async () => {
  const out = tmpDir();
  const cidItems = {
    c0: [dirItem("A", "c1"), file("root.mp4", "f1", 1000, "pc-root")],
    c1: [file("x.mkv", "f2", 1000, "pc-x")],
  };
  const { api, store } = makeApi([makeMapping()], cidItems, 50, out);
  try {
    const r1 = await api.strmSync({});
    const r2 = await api.strmSync({});
    assert.strictEqual(r2.success, true);
    assert.strictEqual(r2.data.queued, true);
    assert.ok(r2.data.queue >= 1, `第二个任务应排队，queue=${r2.data.queue}`);
    assert.notStrictEqual(r1.data.job_id, r2.data.job_id, "两次提交应是不同任务");
    // 任务切换后 strmJob() 只保留当前任务：第二个任务开始 running/完成，即证明第一个已让位
    await waitJob(api, r2.data.job_id, (job) => job.state === "running" || job.state === "done", "第二个任务开始执行");
    const second = await waitJob(api, r2.data.job_id, (job) => job.state === "done", "第二个任务自动执行完成");
    assert.strictEqual(second.state, "done");
    const strmHistory = store.history.filter((h) => h && h.type === "strm");
    assert.strictEqual(strmHistory.length, 2, "两个任务都应写入历史");
    assert.ok(strmHistory.every((h) => h.ok === true), "两个任务都应成功完成");
  } finally {
    cleanup(out, store);
  }
});

test("f) strmStatus().data.job 暴露当前/最近任务快照", async () => {
  const out = tmpDir();
  const cidItems = { c0: [file("电影.mp4", "f1", 1000, "pc-1")] };
  const { api, store } = makeApi([makeMapping()], cidItems, 25, out);
  try {
    const r = await api.strmSync({});
    await waitJob(api, r.data.job_id, (job) => job.state === "done", "任务完成");
    const status = api.strmStatus();
    assert.strictEqual(status.success, true);
    assert.ok(status.data.job && typeof status.data.job === "object", "strmStatus 应返回 job 快照");
    assert.strictEqual(status.data.job.id, r.data.job_id);
    assert.strictEqual(status.data.job.state, "done");
    // 原有字段不因追加 job 而丢失
    assert.strictEqual(typeof status.data.base_url, "string");
    assert.strictEqual(typeof status.data.relay_port, "number");
    assert.strictEqual(typeof status.data.incremental, "boolean");
  } finally {
    cleanup(out, store);
  }
});
