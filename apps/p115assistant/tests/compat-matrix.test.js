"use strict";

/**
 * 兼容性矩阵高风险用例 R1–R3（只新增测试，未改任何源码）。
 * 对应报告 generated/compat-matrix-2026-12-07.md §5 R1/R2/R3。
 *
 *  R1 上传删源 × 反向删除：删源不得让 watcher 误删云端
 *  R2 移除 pending 抑制项 × 反向删除：不得触发云端删除，且意图状态可查
 *  R3 上传后生成 STRM × 查重删除：抑制生效期间不重建；移除抑制后才放行
 *
 * 断言一律落到可观察后果：云端是否被调用（fake client 计数）、磁盘文件是否存在、
 * 意图/抑制/墓碑的实际条目。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server, strmOutName } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];
const ENV_PREV = process.env.TRIM_DATA_ACCESSIBLE_PATHS;

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
  if (ENV_PREV === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  else process.env.TRIM_DATA_ACCESSIBLE_PATHS = ENV_PREV;
});

function allowDir(dir) {
  const prev = process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev ? prev + ":" + dir : dir;
  return () => {
    if (prev === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
    else process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev;
  };
}

function tempDir(tag) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-compat-" + tag + "-")));
  DIRS.push(dir);
  return dir;
}

/** 建实例：fake client 记录 deleteFile 调用次数（云端副作用唯一可信证据）。 */
function makeServer(dir, configPatch, clientPatch) {
  const store = new Store(dir);
  store.saveConfig(configPatch || {});
  const server = new Server(store);
  const calls = { del: 0, deleted: [] };
  const client = {
    async getDirList() { return []; },
    async deleteFile(ids) { calls.del += 1; calls.deleted.push(ids); return true; },
    newAccessLimitState: () => ({}),
    runWithAccessLimitState: (_s, fn) => fn(),
    async getDownloadUrl() { throw new Error("测试不应取链"); },
  };
  Object.assign(client, clientPatch || {});
  server._getClient = () => client;
  LIVE.push(server);
  return { server, store, calls, client };
}

function seedRecord(store, p, extra) {
  const records = store.getStrmRecords() || {};
  records["m1:" + path.basename(p)] = {
    path: p, mapping_id: "m1", rel: path.basename(p), name: path.basename(p),
    pickcode: "pcA", source_cid: "42", target_dir: path.dirname(p),
    cloud_dir: "/cloud", cloud_path: "/cloud/" + path.basename(p),
    size: 10, mtime: 1, synced_at: 1, ...(extra || {}),
  };
  store.saveStrmRecords(records);
}

function writeSuppress(dir, entries) {
  fs.writeFileSync(
    path.join(dir, "strm_projection_suppress.json"),
    JSON.stringify({ entries, updatedAt: new Date().toISOString() }, null, 2) + "\n"
  );
}

// ───────────────────────── R1 ─────────────────────────
test("R1 上传删源 × 反向删除：源目录不在输出根内、删源不触发云端删除", async () => {
  const dir = tempDir("r1");
  const outDir = path.join(dir, "out");
  const uploadSrc = path.join(dir, "incoming");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(uploadSrc, { recursive: true });
  const restore = allowDir(outDir);
  const restore2 = allowDir(uploadSrc);
  try {
    const baseConfig = {
      upload_delete_source: true,
      strm_reverse_delete: true,
      upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: uploadSrc, target_cid: "99" }],
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    };
    const { server, calls } = makeServer(dir, baseConfig);
    const watcher = server._strmDeleteWatcher;

    // ① 非重叠组合被允许（重叠才被保存校验拒绝）——这是 R1 风险的第一道防线
    assert.equal(server._uploadDeleteSourceConflict(server.store.getConfig()), "", "非重叠组合应允许保存");

    // ② 一旦源目录落进输出根内，保存必须被拒（否则删源会被 watcher 当成用户删 .strm）
    server.store.updateConfig({ upload_mappings: [{ ...baseConfig.upload_mappings[0], source: path.join(outDir, "incoming") }] });
    const conflict = server._uploadDeleteSourceConflict(server.store.getConfig());
    assert.notEqual(conflict, "", "上传源与输出根重叠时必须被拒绝");
    assert.match(conflict, /不能重叠/);
    server.store.updateConfig({ upload_mappings: baseConfig.upload_mappings });

    // ③ 真正删源：模拟上传成功后 upload_delete_source 的 unlinkSync（server.js:4188-4191）
    const srcFile = path.join(uploadSrc, "a.mkv");
    fs.writeFileSync(srcFile, "video");
    fs.unlinkSync(srcFile);
    assert.equal(fs.existsSync(srcFile), false, "源文件已被删除");

    // ④ 隔离性：该路径不属于任何启用的 STRM 输出根 → 守卫拿不到 ownerRoot
    assert.equal(watcher._ownerRootFor(srcFile), "", "上传源目录不得落在 STRM 输出根内");

    // ⑤ 即使事件被投递到这里，也绝不产生云端删除
    watcher._handleSettledPath(srcFile);
    assert.equal(calls.del, 0, "云端删除调用次数必须为 0");
    assert.equal(watcher._ensureTombstones()[srcFile], undefined, "不得为上传源建墓碑");
  } finally {
    restore();
    restore2();
  }
});

// ───────────────────────── R2 ─────────────────────────
test("R2 移除 pending 抑制项 × 反向删除：不触发云端删除，且落可查的未解析意图", async () => {
  const dir = tempDir("r2");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const restore = allowDir(outDir);
  try {
    const target = path.join(outDir, "gone.strm"); // 文件已被查重删除，磁盘不存在
    const { server, calls } = makeServer(dir, {
      strm_reverse_delete: true,
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
      dup_enabled: true,
    });
    const watcher = server._strmDeleteWatcher;
    // 前置：云端已排队删的抑制项存在，账本已清（查重删除成功后的真实状态）
    writeSuppress(dir, [{
      path: target, reason: "dup_execute_trash", at: "2026-12-07T04:00:00.000Z", groupKey: "g1",
      cloudDelete: "pending", coords: { pickcode: "pcA", source_cid: "42", cloud_dir: "/cloud", mapping_id: "m1" },
    }]);
    assert.equal(server._dupSuppressedEntry(target).cloudDelete, "pending", "前置：抑制项应为 pending");
    assert.equal(server._projectionBlocked(target), true, "前置：抑制项应否决重建");
    assert.equal(fs.existsSync(target), false, "前置：本地文件已不存在");

    // 执行移除
    const removed = server.dupSuppressRemove({ path: target });
    assert.equal(removed.success, true, removed.message);
    assert.equal(removed.data.remaining, 0);
    assert.equal(server._dupSuppressedEntry(target), null, "抑制项已被移除");

    // 移除后即使收到"本地已消失"事件：必须云端零删除
    watcher._handleSettledPath(target);
    assert.equal(calls.del, 0, "云端删除调用次数必须为 0（移除抑制不等于放行删云端）");
    assert.equal(watcher._ensureTombstones()[target], undefined, "不得补建墓碑");

    // 且状态可查：意图台账里应留下 unresolved（而不是静默什么都不记）
    const intent = server._intents().get(target);
    assert.ok(intent, "应留下删除意图，便于事后判断云端到底删没删");
    assert.equal(intent.state, "unresolved", "意图状态应为 unresolved（云端未改动）");

    // 审计可追溯
    const audit = server.dupAudit();
    assert.ok(audit.data.items.some((it) => it.action === "suppress_remove" && it.path === target),
      "审计里应有 suppress_remove 记录");
  } finally {
    restore();
  }
});

// ───────────────────────── R3 ─────────────────────────
test("R3 上传后生成 STRM × 查重删除：抑制期间不重建，移除抑制后才放行", async () => {
  const dir = tempDir("r3");
  const outDir = path.join(dir, "out");
  const uploadSrc = path.join(dir, "incoming");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(uploadSrc, { recursive: true });
  const restore = allowDir(outDir);
  const restore2 = allowDir(uploadSrc);
  try {
    const target = path.join(outDir, "movie.strm");       // 与 _maybeAutoStrmForFile 的 outPath 同名同路径
    const dupCopy = path.join(outDir, "movie-copy.strm");
    fs.writeFileSync(target, "https://x/p?pickcode=pcA\n");
    fs.writeFileSync(dupCopy, "https://x/p?pickcode=pcA\n");

    const { server, store } = makeServer(dir, {
      enabled: true,
      dup_enabled: true,
      upload_generate_strm: true,
      upload_delete_source: false,
      strm_base_url: "http://127.0.0.1:3667",
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
      upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: uploadSrc, target_cid: "42" }],
    });
    seedRecord(store, target);
    seedRecord(store, dupCopy);

    // ① 用真实查重链路删掉 target（写入抑制项）
    const scan = await server.dupScan();
    assert.equal(scan.success, true, scan.message);
    const groupKey = scan.data.groups.find((g) => g.files.some((f) => f.path === target))?.groupKey;
    assert.ok(groupKey, "扫描应给出包含该文件的重复组");
    const exec = await server.dupExecute({ items: [{ path: target, groupKey }] });
    assert.equal(exec.success, true, exec.message);
    assert.equal(exec.data.results[0].ok, true, exec.data.results[0].reason || "查重删除应成功");
    assert.equal(fs.existsSync(target), false, "文件已被查重删除");
    assert.equal(server._dupSuppressCheck(target), true, "抑制项已写入");

    // ② 上传后生成 STRM：同路径应被抑制拦住，不得重建
    const uploadMapping = { target_cid: "42" };
    const outName = strmOutName("movie.mkv", false);
    assert.equal(path.join(outDir, outName), target, "测试假设：rel=movie.mkv 的输出路径就是被删的那条");
    server._maybeAutoStrmForFile(uploadMapping, "movie.mkv", { name: "movie.mkv", pickcode: "pcA" });
    assert.equal(fs.existsSync(target), false, "抑制期间上传兜底不得把 .strm 重建回来");

    // ③ 移除抑制后同样的调用应放行（把"移除=放行"这条语义钉死）
    const removed = server.dupSuppressRemove({ path: target });
    assert.equal(removed.success, true, removed.message);
    server._maybeAutoStrmForFile(uploadMapping, "movie.mkv", { name: "movie.mkv", pickcode: "pcA" });
    assert.equal(fs.existsSync(target), true, "移除抑制后上传兜底应重新生成 .strm");
    assert.match(fs.readFileSync(target, "utf8"), /127\.0\.0\.1:3667/, "重建内容应为 base_url 重定向地址");
  } finally {
    restore();
    restore2();
  }
});
