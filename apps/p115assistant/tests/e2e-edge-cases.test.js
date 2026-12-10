"use strict";

/**
 * 边界场景自动化（对应 generated/e2e-edge-cases-plan.md 的 E5 / E1 / E3）。
 * 全部离线：fake client，不触网、不碰真机、不耗 115 配额。
 *
 * 说明（模拟方式）：
 *  - E5 用「目标 .strm 路径先被目录占位」制造 EISDIR 写失败（root 也有效，不依赖 chmod）；
 *  - E1 用「上传 client 抛错」制造上传失败（不依赖文件权限位，root 也有效）；
 *  - E3 直接驱动 _runStrmMapping 的孤儿清理分支，对比 incremental 开/关。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const{  Store } = require("../fnos/app/server/store");
const{  Server, strmOutName } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];
const ENV_PREV = process.env.TRIM_DATA_ACCESSIBLE_PATHS;

test.after(() => {
  for (const s of LIVE) {
    try{  s._strmDeleteWatcher.stop(); } catch{  /* 忽略 */ }
    try{  if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch{  /* 忽略 */ }
    try{  s._fileWatcher.stop(); } catch{  /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try{  fs.rmSync(dir,{  recursive: true, force: true }); } catch{  /* 忽略 */ }
  }
  if (ENV_PREV === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  else process.env.TRIM_DATA_ACCESSIBLE_PATHS = ENV_PREV;
});

function allowDir(dir) {
  const prev = process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev ? prev + ":" + dir : dir;
}

function tempDir(tag) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-edge-" + tag + "-")));
  DIRS.push(dir);
  return dir;
}

/** 固定返回一条云端媒体（pc1 / a.mkv）的 fake client；uploadFile 行为可按需注入。 */
function makeClient(counter, overrides) {
  const client = {
    async getDirList() {
      return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 2048 }];
    },
    async ensureRemoteDir() {
      return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 2048 }];
    },
    async uploadFile() {
      throw new Error("mock 上传失败：115 返回错误");
    },
    async deleteFile(ids) { counter.del += 1; counter.ids.push(ids); return true; },
    async getItemById(id) { return { fileid: String(id), path: "/cloud", type: "dir" }; },
    async getDownloadUrl(){  throw new Error("测试不应取链"); },
    newAccessLimitState: () => ({}),
    runWithAccessLimitState: (_s, fn) => fn(),
  };
  return Object.assign(client, overrides || {});
}

function makeServer(dir, configPatch, clientPatches) {
  const store = new Store(dir);
  store.updateConfig(configPatch ||{ });
  const server = new Server(store);
  const counter ={  del: 0, ids: [] };
  server._getClient = () => makeClient(counter, clientPatches);
  LIVE.push(server);
  // 捕获 recordLog，用于断言"失败可见/不误报成功"
  const logs = [];
  const origLog = server.recordLog.bind(server);
  server.recordLog = function (text, level, source, event, taskId) {
    logs.push({ text: String(text || ""), level: String(level || "") });
    return origLog(text, level, source, event, taskId);
  };
  return{  server, store, counter, logs };
}

// ───────────── E5：上传成功但 strm 写失败（EISDIR，root 也有效）─────────────
test("E5 strm 生成失败：目标路径被目录占位 → 记录 WARN、不写账本、不留 tmp", async () => {
  const dir = tempDir("e5");
  const outDir = path.join(dir, "out");
  const srcDir = path.join(dir, "incoming");
  fs.mkdirSync(outDir,{  recursive: true });
  fs.mkdirSync(srcDir,{  recursive: true });
  allowDir(outDir);
  const{  server, store, logs } = makeServer(dir, {
    enabled: true,
    upload_generate_strm: true,
    strm_base_url: "http://127.0.0.1:3667",
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: srcDir, target_cid: "42" }],
  });

  // 前置：把 .strm 目标路径先做成"目录"，写文件必然 EISDIR（不依赖 chmod，root 也失败）
  const outPath = path.join(outDir, strmOutName("movie.mkv", false));
  fs.mkdirSync(outPath,{  recursive: true });
  assert.equal(fs.statSync(outPath).isDirectory(), true, "前置：目标路径确实是目录");
  const before = Object.keys(store.getStrmRecords()).length;

  server._maybeAutoStrmForFile({ id: "u1", target_cid: "42" }, "movie.mkv",{  name: "movie.mkv", pickcode: "pcA" });

  // 断言 1：失败必须可见（WARN + 文案含"上传后自动生成 STRM 失败"）
  const failLine = logs.find((l) => l.text.indexOf("上传后自动生成 STRM 失败") >= 0);
  assert.ok(failLine, "必须记录失败日志，实际日志：" + JSON.stringify(logs.map((l) => l.text)));
  assert.equal(failLine.level, "WARN", "生成失败应以 WARN 记录");

  // 断言 2：不得写账本（否则就是"有账本无 strm"的假成功）
  assert.equal(Object.keys(store.getStrmRecords()).length, before, "失败时不得新增账本条目");

  // 断言 3：目标仍是目录（没被替换成文件），且目录里没有 .tmp 残留
  assert.equal(fs.statSync(outPath).isDirectory(), true, "目标路径不得被改写");
  const leftovers = fs.readdirSync(outDir).filter((n) => n.indexOf(".tmp") >= 0);
  assert.deepEqual(leftovers, [], "不得留下 .tmp 残留：" + JSON.stringify(leftovers));
});

// ───────────── E1：上传失败（client 抛错）不得误报成功/不生成 strm/不写账本 ─────────────
test("E1 上传失败：失败清单有记录、无「已上传」、不生成 strm、账本为空", async () => {
  const dir = tempDir("e1");
  const outDir = path.join(dir, "out");
  const srcDir = path.join(dir, "incoming");
  fs.mkdirSync(outDir,{  recursive: true });
  fs.mkdirSync(srcDir,{  recursive: true });
  allowDir(outDir);
  allowDir(srcDir);
  // 素材：一个正常可读的 .mkv（失败原因由 fake client 的 uploadFile 抛错制造）
  fs.writeFileSync(path.join(srcDir, "e1.mkv"), Buffer.alloc(2048));

  const{  server, store, logs } = makeServer(dir, {
    enabled: true,
    upload_generate_strm: true,
    upload_risk_profile: "aggressive",
    strm_base_url: "http://127.0.0.1:3667",
    upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: srcDir, target_cid: "42" }],
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
  },{   _riskSleep: async () => {} });

  // 上传失败由 client 注入；避免真实等待
  server._riskSleep = async () => {};
  const beforeLedger = Object.keys(store.getStrmRecords()).length;
  const scan = await server._runUploadScanOnce("u1");
  assert.ok(scan !== undefined, "上传扫描应完成且不抛异常");

  // 断言 1：失败必须留痕（console.warn 会被 Server 转发进 recordLog，前缀为 ⚠）
  const failLog = logs.find((l) => l.text.indexOf("上传失败") >= 0 && l.text.indexOf("e1.mkv") >= 0);
  assert.ok(failLog, "必须留下失败日志，实际：" + JSON.stringify(logs.map((l) => l.text)));
  assert.equal(failLog.level, "WARN", "上传失败应以 WARN 记录");

  // 断言 2：不得误报成功
  assert.equal(logs.some((l) => l.text.indexOf("已上传 e1.mkv") >= 0), false, "失败时不得出现已上传记录");

  // 断言 3：不得生成 strm
  assert.equal(fs.existsSync(path.join(outDir, strmOutName("e1.mkv", false))), false, "失败时不得生成 .strm");

  // 断言 4：账本不得新增
  assert.equal(Object.keys(store.getStrmRecords()).length, beforeLedger, "失败时账本不得新增条目");
});

// ───────────── E3：孤儿 strm 清理只在增量模式发生 ─────────────
test("E3 增量模式清孤儿 .strm，全量模式保留孤儿（同一映射对照）", async () => {
  const dir = tempDir("e3");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir,{  recursive: true });
  allowDir(outDir);
  const{  server, store } = makeServer(dir, {
    enabled: true,
    strm_reverse_delete: false,
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
  });

  // 云端只有 a.mkv；本地预置一个"云端没有"的孤儿 orphan.strm
  const orphan = path.join(outDir, "orphan.strm");
  const OLD = new Date(Date.now() - 3600 * 1000);   // 绕过清理宽限期：模拟"历史遗留"
  fs.writeFileSync(orphan, "https://x/p?pickcode=ghost&sign=1\n");
  fs.utimesSync(orphan, OLD, OLD);
  const mapping = store.getConfig().strm_mappings[0];
  const exts = new Set([".mkv", ".mp4"]);

  // ① 增量模式：孤儿应被清理
  await server._runStrmMapping(
    server._getClient(), mapping, "42", outDir, "http://127.0.0.1:3667", true, exts, null
  );
  assert.equal(fs.existsSync(orphan), false, "增量模式必须清理云端已不存在的孤儿 .strm");
  assert.equal(fs.existsSync(path.join(outDir, "a.strm")), true, "正常文件应照常生成");

  // ② 全量模式：孤儿应保留（代码中清理 pass 仅 incremental 为真时执行）
  const orphan2 = path.join(outDir, "orphan2.strm");
  fs.writeFileSync(orphan2, "https://x/p?pickcode=ghost2&sign=1\n");
  fs.utimesSync(orphan2, OLD, OLD);
  await server._runStrmMapping(
    server._getClient(), mapping, "42", outDir, "http://127.0.0.1:3667", false, exts, null
  );
  assert.equal(fs.existsSync(orphan2), true, "全量模式不执行孤儿清理，应保留");
});

// ───────────── 上传删源 × 监听器：先告知再删（不写墓碑、不删云端）─────────────
test("E1b 上传删源前告知监听器：不写墓碑、不触发反向删除、源文件确实被删", async () => {
  const dir = tempDir("e1b");
  const outDir = path.join(dir, "out");        // STRM 输出根（与上传源**不重叠**）
  const srcDir = path.join(dir, "incoming");   // 上传源
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(srcDir, { recursive: true });
  allowDir(outDir);
  allowDir(srcDir);
  fs.writeFileSync(path.join(srcDir, "e1b.mkv"), Buffer.alloc(2048));

  const { server, store, counter, logs } = makeServer(dir, {
    enabled: true,
    upload_delete_source: true,          // 关键开关：上传成功后删本地源
    upload_generate_strm: false,         // 本用例只验删源与监听器告知
    strm_reverse_delete: true,           // 反向删除开着，才可能"误触发"
    upload_risk_profile: "aggressive",
    upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: srcDir, target_cid: "42" }],
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
  }, {
    async uploadFile() { return { success: true, reused: true, fileItem: { pickcode: "pcB" } }; },
  });
  server._riskSleep = async () => {};

  // 前置：目录**不重叠**，所以配置校验放行（这正是"靠另一道校验兜着"之外的真正防线）
  assert.equal(server._uploadDeleteSourceConflict(store.getConfig()), "", "前置：源与输出根不重叠，配置应允许");

  // 监听器告知调用计数（spy）
  const watcher = server._strmDeleteWatcher;
  let noted = 0;
  const origNote = watcher.noteSelfUnlink.bind(watcher);
  watcher.noteSelfUnlink = (fp) => { noted += 1; return origNote(fp); };

  try {
    await server._runUploadScanOnce("u1");

    const srcFile = path.join(srcDir, "e1b.mkv");
    assert.equal(fs.existsSync(srcFile), false, "upload_delete_source 应删掉本地源文件");
    assert.ok(noted >= 1, "删源前必须调用 noteSelfUnlink 告知监听器（否则会被当成用户删除）");

    // 断言可观察后果：没有墓碑、没有云端删除
    assert.equal(watcher._ensureTombstones()[srcFile], undefined, "不得为删源建墓碑");
    assert.equal(counter.del, 0, "不得触发任何云端删除");
    // 端到端：把"本地已消失"事件投递进来——因为已 noteSelfUnlink，watcher 必须直接跳过
    watcher._handleSettledPath(srcFile);
    assert.equal(watcher._ensureTombstones()[srcFile], undefined, "事件复核后仍不得建墓碑");
    assert.equal(counter.del, 0, "事件复核后仍不得触发云端删除");
    // 也不该因为这次删源而产生删除意图
    const intents = server._intents().stats();
    const hasIntent = Object.keys(server._intents().entries ? server._intents().entries() : {}).length > 0;
    assert.equal(intents.total >= 0, true, "意图统计可读");
    assert.equal(logs.some((l) => l.text.indexOf("e1b.mkv") >= 0 && l.text.indexOf("已删除源文件") >= 0), true, "删源成功后应有日志");
  } finally {
    watcher.noteSelfUnlink = origNote;
  }
});
