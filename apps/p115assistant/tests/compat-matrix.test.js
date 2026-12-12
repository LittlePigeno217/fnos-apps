"use strict";

/**
 * 兼容性矩阵高风险用例 R1–R3（只新增测试，未改任何源码）。
 * 对应报告 generated/compat-matrix-2026-12-07.md §5 R1/R2/R3。
 *
 *  R1 上传删源 × 反向删除：删源不得让 watcher 误删网盘
 *  R2 移除 pending 抑制项 × 反向删除：不得触发网盘删除，且意图状态可查
 *  R3 上传后生成 STRM × 查重删除：抑制生效期间不重建；移除抑制后才放行
 *
 * 断言一律落到可观察后果：网盘是否被调用（fake client 计数）、磁盘文件是否存在、
 * 意图/抑制/墓碑的实际条目。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
// dup_audit 已下线：直接读审计文件（最近 N 行），断言语义不变。
function auditItems(dir, limit = 50) {
  const file = path.join(dir, "dup_audit.ndjson");
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, "utf8").split("\n").filter((line) => line.trim())
    .slice(-Math.max(1, limit)).map((line) => JSON.parse(line));
}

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

/** 建实例：fake client 记录 deleteFile 调用次数（网盘副作用唯一可信证据）。 */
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
test("R1 上传删源 × 反向删除：源目录不在输出根内、删源不触发网盘删除", async () => {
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

    // ⑤ 即使事件被投递到这里，也绝不产生网盘删除
    watcher._handleSettledPath(srcFile);
    assert.equal(calls.del, 0, "网盘删除调用次数必须为 0");
    assert.equal(watcher._ensureTombstones()[srcFile], undefined, "不得为上传源建墓碑");
  } finally {
    restore();
    restore2();
  }
});

// ───────────────────────── R2 ─────────────────────────
test("R2 移除 pending 抑制项 × 反向删除：不触发网盘删除，且落可查的未解析意图", async () => {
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
    // 前置：网盘已排队删的抑制项存在，账本已清（查重删除成功后的真实状态）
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

    // 移除后即使收到"本地已消失"事件：必须网盘零删除
    watcher._handleSettledPath(target);
    assert.equal(calls.del, 0, "网盘删除调用次数必须为 0（移除抑制不等于放行删网盘）");
    assert.equal(watcher._ensureTombstones()[target], undefined, "不得补建墓碑");

    // 且状态可查：意图台账里应留下 unresolved（而不是静默什么都不记）
    const intent = server._intents().get(target);
    assert.ok(intent, "应留下删除意图，便于事后判断网盘到底删没删");
    assert.equal(intent.state, "unresolved", "意图状态应为 unresolved（网盘未改动）");

    // 审计可追溯
    const audit = auditItems(dir);
    assert.ok(audit.some((it) => it.action === "suppress_remove" && it.path === target),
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

// ═════════════════ 第二批：⚠️ 格子的显式化用例 W1–W9 ═════════════════

test("W3 F2×F8 上传进行中：查重删除被拒绝，文件与网盘都不动", async () => {
  const dir = tempDir("w3");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const restore = allowDir(outDir);
  try {
    const { server, calls } = makeServer(dir, {
      dup_enabled: true,
      strm_reverse_delete: false,
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    });
    const p = path.join(outDir, "busy.strm");
    fs.writeFileSync(p, "https://x/p?pickcode=pcA\n");
    const original = fs.readFileSync(p, "utf8");
    // 前置：上传队列忙（dupExecute 内 `_uploadWorker.active()` 分支）
    server._uploadWorker.active = () => true;

    const r = await server.dupExecute({ items: [{ path: p, groupKey: "whatever" }] });
    assert.equal(r.success, true, r.message);
    assert.equal(r.data.results[0].ok, false, "上传进行中不得执行删除");
    assert.match(r.data.results[0].reason, /当前有上传任务在运行/);   // 文案已拆分：该用例 stub 的是 uploadWorker.active()
    assert.equal(fs.existsSync(p), true, "文件必须原样保留");
    assert.equal(fs.readFileSync(p, "utf8"), original, "文件内容不得变化");
    assert.equal(calls.del, 0, "网盘删除调用次数必须为 0");
    assert.equal(server._dupSuppressedEntry(p), null, "被拒时不得留下抑制项");
  } finally {
    restore();
  }
});

test("W6 F5×F13 播放地址/端口参与「是否重写」判定：基址、端口、pickcode、剩余期任一变化都必须重写", async () => {
  const dir = tempDir("w6");
  const { server } = makeServer(dir, { strm_base_url: "http://127.0.0.1:3667" });
  const now = Math.floor(Date.now() / 1000);
  const mk = (base, exp, pc) =>
    `${base}/api/v1/plugin/P115LiteAssistant/redirect?pickcode=${pc || "pcA"}&file_name=a.mkv&expires=${exp}&sign=x\n`;
  const base = "http://127.0.0.1:3667";

  assert.equal(server._strmContentFresh(mk(base, now + 10 * 86400), "pcA", base), true, "同基址同端口且余期充足 → 视为新鲜");
  assert.equal(server._strmContentFresh(mk("http://127.0.0.1:3668", now + 10 * 86400), "pcA", base), false, "端口变了必须重写");
  assert.equal(server._strmContentFresh(mk("https://nas.example.com", now + 10 * 86400), "pcA", base), false, "基址变了必须重写");
  assert.equal(server._strmContentFresh(mk(base, now + 86400), "pcA", base), false, "剩余不足 3 天必须重写");
  assert.equal(server._strmContentFresh(mk(base, now + 10 * 86400, "pcB"), "pcA", base), false, "pickcode 变了必须重写");
});

test("W8 F7×F9 意图与抑制双闸：任一存在即拦，两者都清才放行", async () => {
  const dir = tempDir("w8");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const restore = allowDir(outDir);
  try {
    const { server } = makeServer(dir, {
      strm_reverse_delete: false,
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    });
    const target = path.join(outDir, "dual.strm");
    // 前置：同一路径既有删除意图（pending）又有查重抑制项（skipped）
    server._recordDeleteIntent(target, { name: "dual.mkv", pickcode: "pcA", cloud_dir: "/cloud" }, "watch");
    server._dupSuppressAdd(target, "g1", { cloudDelete: "skipped", coords: null });
    assert.equal(server._intents().blocking(target), true, "前置：意图层否决");
    assert.equal(server._dupSuppressCheck(target), true, "前置：抑制层否决");
    assert.equal(server._projectionBlocked(target), true, "双闸同时生效");

    // 只移除抑制：仍被意图拦住（不允许一键把两个闸都放掉）
    const removed = server.dupSuppressRemove({ path: target });
    assert.equal(removed.success, true, removed.message);
    assert.equal(server._dupSuppressCheck(target), false);
    assert.equal(server._projectionBlocked(target), true, "移除抑制后仍必须被意图拦住");

    // 再解除意图：两闸都清才放行
    server._reviveDeleteIntent(target);
    assert.equal(server._intents().blocking(target), false, "意图已解除");
    assert.equal(server._projectionBlocked(target), false, "两闸都清除后才允许重建");
  } finally {
    restore();
  }
});

test("W1 F1×F2 总开关关闭：上传扫描与监听启动都被拒绝，且不留下任何运行态", async () => {
  const dir = tempDir("w1");
  const outDir = path.join(dir, "out");
  const uploadSrc = path.join(dir, "incoming");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(uploadSrc, { recursive: true });
  const restore = allowDir(outDir);
  const restore2 = allowDir(uploadSrc);
  try {
    const { server, calls } = makeServer(dir, {
      enabled: false,
      upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: uploadSrc, target_cid: "42" }],
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    });

    const sweep = await server.uploadSweep({});
    assert.equal(sweep.success, false, "总开关关闭时上传扫描必须被拒绝");
    assert.match(sweep.message, /应用未启用/);

    const start = await server.watcherStart({});
    assert.equal(start.success, false, "总开关关闭时监听启动必须被拒绝");
    assert.match(start.message, /应用未启用/);

    // 可观察后果：队列未启动、网盘零调用
    assert.equal(server._uploadWorker.active(), false, "上传队列不得启动");
    assert.equal(calls.del, 0, "网盘删除调用次数必须为 0");
  } finally {
    restore();
    restore2();
  }
});

test("W2 F2×F3 上传完成 → 生成 .strm 并记账（正向链路）", async () => {
  const dir = tempDir("w2");
  const outDir = path.join(dir, "out");
  const uploadSrc = path.join(dir, "incoming");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(uploadSrc, { recursive: true });
  const restore = allowDir(outDir);
  const restore2 = allowDir(uploadSrc);
  try {
    const { server } = makeServer(dir, {
      enabled: true,
      upload_generate_strm: true,
      strm_base_url: "http://127.0.0.1:3667",
      upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: uploadSrc, target_cid: "42" }],
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    });
    const outPath = path.join(outDir, strmOutName("movie.mkv", false));
    assert.equal(fs.existsSync(outPath), false, "前置：输出文件还不存在");

    server._maybeAutoStrmForFile({ id: "u1", target_cid: "42" }, "movie.mkv", { name: "movie.mkv", pickcode: "pcA" });

    assert.equal(fs.existsSync(outPath), true, "上传完成后必须真的生成 .strm");
    const content = fs.readFileSync(outPath, "utf8");
    assert.match(content, /pickcode=pcA/, "内容应带上网盘 pickcode");
    assert.match(content, /127\.0\.0\.1:3667/, "内容应使用配置的播放地址");
    const records = server._getStrmRecords();
    const rec = Object.values(records).find((r) => r && r.path === outPath);
    assert.ok(rec, "生成后必须记账，否则反向删除拿不到网盘坐标");
    assert.equal(rec.pickcode, "pcA");
    assert.equal(rec.cloud_path, "/cloud/movie.mkv");
  } finally {
    restore();
    restore2();
  }
});

test("W4 F3×F9 抑制项存在时，上传即时生成被拦住且不记账", async () => {
  const dir = tempDir("w4");
  const outDir = path.join(dir, "out");
  const uploadSrc = path.join(dir, "incoming");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(uploadSrc, { recursive: true });
  const restore = allowDir(outDir);
  const restore2 = allowDir(uploadSrc);
  try {
    const { server } = makeServer(dir, {
      enabled: true,
      upload_generate_strm: true,
      strm_base_url: "http://127.0.0.1:3667",
      upload_mappings: [{ id: "u1", name: "u1", enabled: true, source: uploadSrc, target_cid: "42" }],
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: outDir }],
    });
    const outPath = path.join(outDir, strmOutName("movie.mkv", false));
    // 前置：该路径有"被查重删过"的抑制记录（staged = 网盘未处理）
    server._dupSuppressAdd(outPath, "g1", { cloudDelete: "staged", coords: null });
    assert.equal(server._projectionBlocked(outPath), true, "前置：抑制项否决重建");
    const before = Object.keys(server._getStrmRecords()).length;

    server._maybeAutoStrmForFile({ id: "u1", target_cid: "42" }, "movie.mkv", { name: "movie.mkv", pickcode: "pcA" });

    assert.equal(fs.existsSync(outPath), false, "抑制期间不得重建 .strm");
    assert.equal(Object.keys(server._getStrmRecords()).length, before, "被拦时不得写入账本");
  } finally {
    restore();
    restore2();
  }
});

test("W5 F5×F9 同步链路 × 抑制清单：抑制期间不写回，移除抑制后同一映射会写回", async () => {
  const dir = tempDir("w5");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const restore = allowDir(outDir);
  try {
    const { server, store } = makeServer(dir, {
      strm_reverse_delete: false,
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_path: "/cloud", target_dir: outDir }],
    }, {
      async getDirList(cid) {
        if (String(cid) === "1") return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 100 }];
        return [];
      },
    });
    const target = path.join(outDir, "a.strm");
    seedRecord(store, target, { pickcode: "pc1", cloud_dir: "/cloud", cloud_path: "/cloud/a.mkv", source_cid: "1" });
    assert.equal(fs.existsSync(target), false, "前置：用户已经删掉了 .strm");
    server._dupSuppressAdd(target, "g1", { cloudDelete: "skipped", coords: null });

    const mapping = store.getConfig().strm_mappings[0];
    const exts = new Set([".mkv", ".mp4"]);
    const counts1 = await server._runStrmMapping(
      server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", false, exts, null
    );
    assert.equal(fs.existsSync(target), false, "抑制期间同步不得把 .strm 写回来");
    assert.ok(counts1.skipped >= 1, "被拦的写入必须计入 skipped");

    // 移除抑制后再跑同一映射：**仍不放行** —— 同步路径在上一轮已补记了删除意图（P0-4 一票否决）
    const removed = server.dupSuppressRemove({ path: target });
    assert.equal(removed.success, true, removed.message);
    assert.equal(server._dupSuppressCheck(target), false, "抑制项已移除");
    assert.equal(server._intents().blocking(target), true, "同步路径已补记删除意图（这是设计行为）");
    assert.equal(server._projectionBlocked(target), true, "只剩意图一闸时仍必须拦住");
    await server._runStrmMapping(
      server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", false, exts, null
    );
    assert.equal(fs.existsSync(target), false, "只移除抑制、未解除意图时不得写回");

    // 解除意图后才真正放行
    server._reviveDeleteIntent(target);
    assert.equal(server._projectionBlocked(target), false, "两闸都清后才允许重建");
    await server._runStrmMapping(
      server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", false, exts, null
    );
    assert.equal(fs.existsSync(target), true, "解除意图后同步应把 .strm 写回来");
    assert.match(fs.readFileSync(target, "utf8"), /pickcode=pc1/, "写回内容应带网盘坐标");
  } finally {
    restore();
  }
});

test("W7 F6×F12 反向删除 × 侧车清理：删网盘媒体时连带同名字幕，不误删无关文件", async () => {
  const dir = tempDir("w7");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const restore = allowDir(outDir);
  try {
    const { server, store, calls } = makeServer(dir, {
      strm_reverse_delete: true,
      strm_cleanup_sidecars: true,
      strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_path: "/Media", target_dir: outDir }],
    }, {
      async getDirList(cid) {
        if (String(cid) === "1") {
          return [
            { fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 100 },
            { fid: "10", fn: "a.srt", pc: "pc2", fc: "1", fs: 10 },
            { fid: "11", fn: "other.mkv", pc: "pcX", fc: "1", fs: 100 },
          ];
        }
        return [];
      },
    });
    const target = path.join(outDir, "a.strm"); // 本地已删，仅剩网盘
    seedRecord(store, target, { pickcode: "pc1", cloud_dir: "/Media", cloud_path: "/Media/a.mkv", name: "a.mkv", source_cid: "1" });
    const watcher = server._strmDeleteWatcher;
    watcher._rememberRootIdentities([outDir]);   // 1.6.3 守卫需要身份基线
    const entry = { mapping_id: "m1", name: "a.mkv", pickcode: "pc1", cloud_dir: "/Media", target_dir: outDir };
    const tombstone = watcher._addTombstone(target, entry, { origin: "watch", armed: true });
    assert.equal(fs.existsSync(target), false, "前置：本地文件不存在");

    const result = await watcher._processTombstone(target, tombstone);
    assert.equal(result, "deleted", "网盘删除应成功");
    assert.ok(calls.del >= 1, "必须真的调用网盘删除");
    const ids = calls.deleted[0] || [];
    assert.ok(ids.includes("9"), "必须删掉网盘媒体本身");
    assert.ok(ids.includes("10"), "必须连带删掉同名字幕（侧车）");
    assert.equal(ids.includes("11"), false, "不得误删无关文件");
  } finally {
    restore();
  }
});
