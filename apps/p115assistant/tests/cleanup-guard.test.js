"use strict";

/**
 * 1.6.8 · 清理安全阀（三道闸）与"未触发时行为与 1.6.7 逐条等价"的回归断言。
 *
 *   A 单元：比例/失败/三次 CV 三个阀门各自能触发、能放行；0/0/5 放行；0/0/60 被 V3 拦；
 *           强制放行绕过阀门但保留"本应被拦"的原因；guard 文件损坏 fail-open；24h 强制计数。
 *   B 集成：走真实 _runStrmMapping 的清理路径——触发时一个文件都不删、强制时全删、
 *           未触发时删除顺序/计数/登记与 1.6.7 的实现**逐条一致**。
 *
 * 运行：node --test tests/cleanup-guard.test.js
 * 约束：不连 115、不读凭据、不启动服务；网盘交互全部由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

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
  return fs.mkdtempSync(path.join(os.tmpdir(), `p115-guard-${tag || "x"}-`));
}

function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir("srv");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  const mapping = { id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: outDir };
  store.updateConfig({
    strm_reverse_delete: false,
    strm_mappings: [mapping],
    strm_copy_sidecar: false,
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  const calls = { dirList: 0, unlink: [] };
  const media = Array.isArray(o.media) ? o.media : [{ fid: "2", fn: "a.mkv", pc: "pcA", fc: "1", fs: 100, ut: 1 }];
  const fake = {
    async getDirList(cid) {
      calls.dirList += 1;
      return String(cid) === "1" ? media : [];
    },
    async downloadFile() { return true; },
    // D6：强制清理会独立回查网盘；返回 null = 网盘确实没有这个媒体
    async getItem() { return null; },
  };
  server._getClient = () => fake;
  // 记录"删了哪些、按什么顺序"（删前会 noteSelfUnlink，顺序与删除顺序一致）
  const order = [];
  const origNote = server._strmDeleteWatcher.noteSelfUnlink.bind(server._strmDeleteWatcher);
  server._strmDeleteWatcher.noteSelfUnlink = (p) => { order.push(path.relative(outDir, p)); origNote(p); };
  LIVE.push(server);
  return { dir, outDir, store, server, mapping, calls, order };
}

/** 在 outDir 里造一棵"有该删的、有不该删的"树 */
function seedTree(outDir) {
  const mk = (rel, mtimeAgoSec) => {
    const full = path.join(outDir, rel);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, "http://x/redirect?pickcode=pcA\n");
    if (typeof mtimeAgoSec === "number") {
      const t = new Date(Date.now() - mtimeAgoSec * 1000);
      fs.utimesSync(full, t, t);
    }
    return full;
  };
  mk("stale/b.strm", 3600);
  mk("stale/c.strm", 3600);
  mk("stale/nested/d.strm", 3600);      // 递归删除
  mk("stale/note.txt", 3600);            // 非 .strm，不碰
  mk("fresh/e.strm", 0);                 // 5 秒 grace 内 → 跳过
  return { keep: mk("keep/a.strm", 3600) };
}

// ── A 单元：三个阀门 ────────────────────────────────────────────

test("A1 候选 ≤ ABS_FLOOR（10）→ 永不因比例触发", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", { candidateCount: 2, expectedCount: 0, errors: 0 });
  assert.equal(v.trip, false, "2 个候选即使比例 100% 也不能拦");
  assert.equal(v.reason, "");
});

test("A2 比例恰好 2.00% → 放行（判据是严格大于）", () => {
  const { server } = makeServer();
  // 60/(2940+60) = 2.00%
  const v = server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 2940, errors: 0 });
  assert.equal(v.trip, false);
  assert.ok(Math.abs(v.ratio - 0.02) < 1e-9, `ratio=${v.ratio}`);
});

test("A3 比例 2.03% → 被 V2 拦下", () => {
  const { server } = makeServer();
  // 61/(3001) = 2.03%
  const v = server._cleanupGuard("m1", { candidateCount: 61, expectedCount: 2940, errors: 0 });
  assert.equal(v.trip, true);
  assert.equal(v.reason, "ratio");
});

test("A4 本轮有 .strm 写失败 → 即使只删 2 个也被 V1 拦下", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", { candidateCount: 2, expectedCount: 3000, errors: 1 });
  assert.equal(v.trip, true);
  assert.equal(v.reason, "fail_writes");
});

test("A5 0/0/5 → 不触发（均值 1.67 < 3，CV 无意义）", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3013, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3013, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 5, expectedCount: 3013, errors: 0 });
  assert.equal(v.trip, false, "小打小闹必须放行");
  const st = server._cleanupGuardStatus();
  assert.deepEqual(st.mappings.m1.window.map((w) => w.removed), [0, 0, 5]);
});

test("A6 0/0/60 → 被 V3 拦下（V2 只有 1.96%，拦不住）", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 3000, errors: 0 });
  assert.ok(v.ratio < 0.02, `V2 本不该触发，ratio=${v.ratio}`);
  assert.equal(v.trip, true);
  assert.equal(v.reason, "cv");
  assert.ok(v.cv > 1.0, `cv=${v.cv}`);
});

test("A7 强制放行：绕过阀门，但保留「本应被拦」的原因与比例，并记 24h 计数", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", {
    candidateCount: 300, expectedCount: 3000, errors: 0, force: true,
  });
  assert.equal(v.trip, false, "强制时不得拦");
  assert.equal(v.reason, "ratio", "原因仍要算出（供判断阀门是否误配）");
  assert.equal(v.forced, true);
  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.last_verdict, "forced_ratio");
  assert.equal(st.mappings.m1.forced_count_24h, 1);

  const v2 = server._cleanupGuard("m1", {
    candidateCount: 300, expectedCount: 3000, errors: 0, force: true,
  });
  assert.equal(v2.trip, false);
  assert.equal(server._cleanupGuardStatus().mappings.m1.forced_count_24h, 2);
});

test("A8 guard 文件损坏 → 留档 + 按空状态继续（V3 无历史可依 → 放行）", () => {
  const { server, dir } = makeServer();
  const file = path.join(dir, "strm_cleanup_guard.json");
  fs.writeFileSync(file, "{ this is not json ");
  // 60/(3000+60)=1.96% 不触发 V2；V3 需要 3 条历史，空状态拿不出来 → 放行（fail-open）
  const v = server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 3000, errors: 0 });
  assert.equal(v.trip, false, "状态损坏时不能凭残缺历史拦人（V1/V2 仍照常生效）");
  assert.ok(fs.readdirSync(dir).some((n) => n.startsWith("strm_cleanup_guard.json.corrupt-")),
    "必须留档，不能静默丢证据");
});

test("A9 触发时会写下 held（数量/比例/原因/样例≤20）", () => {
  const { server } = makeServer();
  const sample = Array.from({ length: 30 }, (_, i) => `x/${i}.strm`);
  const v = server._cleanupGuard("m1", {
    candidateCount: 300, expectedCount: 3000, errors: 0, sample,
  });
  assert.equal(v.trip, true);
  const st = server._cleanupGuardStatus();
  assert.equal(st.tripped, true);
  assert.equal(st.mappings.m1.held.count, 300);
  assert.equal(st.mappings.m1.held.reason, "ratio");
  assert.equal(st.mappings.m1.held.sample.length, 20, "样例最多留 20 条");
});

test("A10 侧车数量不影响比例判定（阈值只算媒体 .strm）", async () => {
  const { server, outDir, mapping } = makeServer({ media: [] });   // 网盘空 → 全部 .strm 都是候选
  // 20 个失效 .strm + 200 个侧车（.nfo/.jpg/.srt）
  for (let i = 0; i < 20; i += 1) {
    const f = path.join(outDir, `m/${i}.strm`);
    fs.mkdirSync(path.dirname(f), { recursive: true });
    fs.writeFileSync(f, "x");
    const t = new Date(Date.now() - 3600 * 1000);
    fs.utimesSync(f, t, t);
  }
  const sidecarNames = [];
  for (let i = 0; i < 200; i += 1) {
    const ext = ["nfo", "jpg", "srt"][i % 3];
    const f = path.join(outDir, `m/s${i}.${ext}`);
    fs.writeFileSync(f, "y");
    sidecarNames.push(f);
    const t = new Date(Date.now() - 3600 * 1000);
    fs.utimesSync(f, t, t);
  }

  await server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null, {}
  );

  const st = server._cleanupGuardStatus();
  const held = st.mappings.m1.held;
  assert.ok(held, "应当触发阀门");
  assert.equal(held.count, 20, "分子只能是 20 个媒体 .strm，不能把 200 个侧车算进去");
  assert.equal(held.ratio, 1, "ratio = 20/(0+20) = 1.0（侧车不进分母）");
  assert.equal(server._cleanupGuardStatus().mappings.m1.window[0].removed, 20, "V3 的样本同样只记媒体数");
  assert.ok(sidecarNames.every((f) => fs.existsSync(f)), "侧车一个都不能被删（清理只删 .strm）");
  assert.equal(fs.readdirSync(path.join(outDir, "m")).filter((n) => n.endsWith(".strm")).length, 20,
    "被拦时 .strm 也一个都不删");
});

// ── B 集成：真实 _runStrmMapping 的清理路径 ────────────────────

test("B1 触发阀门 → 本地一个文件都不删（但状态里能看到被拦）", async () => {
  const { server, outDir, mapping } = makeServer({ media: [] });   // 网盘空 → 全部候选
  for (let i = 0; i < 20; i += 1) {
    const f = path.join(outDir, `s/${i}.strm`);
    fs.mkdirSync(path.dirname(f), { recursive: true });
    fs.writeFileSync(f, "x");
    const t = new Date(Date.now() - 3600 * 1000);
    fs.utimesSync(f, t, t);
  }
  const counts = await server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null, {}
  );
  assert.equal(counts.removed, 0, "被拦时不得删除");
  assert.equal(fs.readdirSync(path.join(outDir, "s")).length, 20, "文件必须还在");
  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.held.count, 20);
  assert.equal(st.mappings.m1.held.reason, "ratio");
});

test("B2 强制放行 → 真的删掉（且登记了 noteSelfUnlink/noteSelfCleaned）", async () => {
  const { server, outDir, mapping, order } = makeServer({ media: [] });
  for (let i = 0; i < 20; i += 1) {
    const f = path.join(outDir, `s/${i}.strm`);
    fs.mkdirSync(path.dirname(f), { recursive: true });
    fs.writeFileSync(f, "x");
    const t = new Date(Date.now() - 3600 * 1000);
    fs.utimesSync(f, t, t);
  }
  const records = server._getStrmRecords();
  for (let i = 0; i < 20; i += 1) {
    const f = path.join(outDir, `s/${i}.strm`);
    records["k:" + f] = { mapping_id: "m1", path: f, rel: `s/${i}.strm`, name: `${i}.mkv`, pickcode: `pc${i}`, cloud_path: `/Media/s/${i}.mkv`, cloud_dir: "/Media/s" };
  }
  server._saveStrmRecords(records);
  const counts = await server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null,
    { forceCleanup: true }
  );
  assert.equal(counts.removed, 20);
  assert.equal(fs.readdirSync(path.join(outDir, "s")).length, 0);
  assert.equal(order.length, 20, "每个删除都必须登记 noteSelfUnlink");
  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.forced_count_24h, 1);
});

// 1.6.7 的 walkRemove（原样复制，用作"未触发时必须一致"的参照实现）
function legacyWalkRemove(ctx) {
  const { targetDir, expectedByRel, ownedByOthers, recordsByPath, syncStartedAt, counts, watcher, report } = ctx;
  const walkRemove = (directory) => {
    let names;
    try { names = fs.readdirSync(directory); } catch { return; }
    for (const name of names) {
      const fullPath = path.join(directory, name);
      let st;
      try { st = fs.statSync(fullPath); } catch { continue; }
      if (st.isDirectory()) { walkRemove(fullPath); continue; }
      if (!st.isFile()) continue;
      if (!name.toLowerCase().endsWith(".strm")) continue;
      const relPart = path.relative(targetDir, fullPath).split(path.sep).join("/");
      if (expectedByRel.has(relPart)) continue;
      if (ownedByOthers.has(fullPath)) continue;
      const record = recordsByPath.get(path.resolve(fullPath));
      const recordSyncedMs = record ? (parseInt(record.synced_at, 10) || 0) * 1000 : 0;
      if (st.mtimeMs >= syncStartedAt - 5000 || recordSyncedMs >= syncStartedAt - 5000) {
        counts.cleanup_skipped += 1;
        if (report) report({ phase: "finalize", cleanup_skipped: 1 });
        continue;
      }
      try {
        watcher.noteSelfUnlink(fullPath);
        fs.unlinkSync(fullPath);
        watcher.noteSelfCleaned(fullPath);
        counts.removed += 1;
        if (report) report({ phase: "finalize", removed: 1 });
      } catch (err) {
        watcher.clearSelfUnlink(fullPath);
        counts.errors += 1;
      }
    }
  };
  walkRemove(targetDir);
  return counts;
}

// 阶段 8/9 真机现场的形状（.old 目录、_p8src 副本、部分有账本记录）——用副本重放，
// 验证"有记录/无记录/在 .old 子目录里"这三种候选在 1.6.7 与 1.6.8 下删得一模一样。
test("B4 阶段 8/9 形状重放：.old 目录 + 有/无账本记录，两版删除结果一致", async () => {
  const layout = [
    "p8/stale/p8-del.strm",          // 有记录
    "p8/stale/p8-self.strm",         // 有记录
    "_p8src/p8-del.strm",            // 无记录（upload_once 的网盘副本投影）
    "p9sub/deepA/p9-a.strm",         // 有记录
    "p9sub/deepA.old/p9-a.strm",     // 无记录（.old 里的残留）
    "p9sub/deepB/p9-b.strm",         // 有记录
    "p9sub/deepB.old/p9-b.strm",     // 无记录
    "p9sub/deepB.old/p9-b.nfo",      // 非 .strm，不能碰
  ];
  const seed = (out) => {
    for (const rel of layout) {
      const f = path.join(out, rel);
      fs.mkdirSync(path.dirname(f), { recursive: true });
      fs.writeFileSync(f, rel.endsWith(".strm") ? "http://x/redirect?pickcode=pcA\n" : "nfo");
      const t = new Date(Date.now() - 3 * 3600 * 1000);
      fs.utimesSync(f, t, t);
    }
    return layout.filter((r) => r.endsWith(".strm"));
  };

  const a = makeServer({ media: null });
  a.server._getClient = () => ({ async getDirList() { return []; }, async downloadFile() { return true; } });
  const strms = seed(a.outDir);
  // 造 4 条"有账本记录"（synced_at 很老 → 不触发 grace）
  const records = a.server._getStrmRecords();
  for (const rel of ["p8/stale/p8-del.strm", "p8/stale/p8-self.strm", "p9sub/deepA/p9-a.strm", "p9sub/deepB/p9-b.strm"]) {
    a.server._upsertStrmRecord(records, {
      mapping_id: "m1", mapping_name: "m1", rel,
      path: path.join(a.outDir, rel), name: "x.mkv", size: 1, mtime: 1, pickcode: "pcA",
      cloud_path: "/Media/x.mkv", cloud_dir: "/Media", source_cid: "1",
      target_dir: a.outDir, synced_at: 1,
    });
  }
  a.server._saveStrmRecords(records);
  const countsNew = await a.server._runStrmMapping(
    a.server._getClient(), a.mapping, "1", a.outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null, {}
  );

  const b = makeServer({ media: null });
  seed(b.outDir);
  const recordMap = new Map();
  for (const rel of ["p8/stale/p8-del.strm", "p8/stale/p8-self.strm", "p9sub/deepA/p9-a.strm", "p9sub/deepB/p9-b.strm"]) {
    recordMap.set(path.resolve(path.join(b.outDir, rel)), { synced_at: 1 });
  }
  const countsOld = legacyWalkRemove({
    targetDir: b.outDir, expectedByRel: new Set(), ownedByOthers: new Set(),
    recordsByPath: recordMap, syncStartedAt: Date.now(),
    counts: { removed: 0, cleanup_skipped: 0, errors: 0 },
    watcher: b.server._strmDeleteWatcher, report: null,
  });

  assert.deepEqual(a.order, b.order, "删除顺序必须与 1.6.7 完全一致");
  assert.equal(countsNew.removed, countsOld.removed);
  assert.equal(countsNew.removed, strms.length, "8 个 .strm 全部应删（候选 ≤10 不触发服务阀）");
  assert.ok(fs.existsSync(path.join(a.outDir, "p9sub/deepB.old/p9-b.nfo")), "侧车不能碰");
});

test("B3 未触发阀门时：删除顺序/计数与 1.6.7 实现逐条一致", async () => {
  // 网盘结构：/Media 下有子目录 keep/，keep/ 下有 a.mkv → expectedByRel = { "keep/a.strm" }
  const mediaTree = () => ({
    "1": [{ cid: "9", fn: "keep", fc: "0" }],
    "9": [{ fid: "2", fn: "a.mkv", pc: "pcA", fc: "1", fs: 100, ut: 1 }],
  });
  // ① 新实现
  const a = makeServer({ media: null });
  a.server._getClient = () => {
    const t = mediaTree();
    return { async getDirList(cid) { return t[String(cid)] || []; }, async downloadFile() { return true; } };
  };
  seedTree(a.outDir);
  const countsNew = await a.server._runStrmMapping(
    a.server._getClient(), a.mapping, "1", a.outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null, {}
  );
  const orderNew = a.order.slice();

  // ② 参照实现（同一棵树的拷贝）
  const b = makeServer({ media: null });
  const { keep } = seedTree(b.outDir);
  const expected = new Set(["keep/a.strm"]);
  const ownedByOthers = new Set();
  const countsOld = legacyWalkRemove({
    targetDir: b.outDir,
    expectedByRel: expected,
    ownedByOthers,
    recordsByPath: new Map(),
    syncStartedAt: Date.now(),
    counts: { removed: 0, cleanup_skipped: 0, errors: 0 },
    watcher: b.server._strmDeleteWatcher,
    report: null,
  });
  const orderOld = b.order.slice();

  assert.deepEqual(orderNew, orderOld, "删除顺序必须完全一致");
  assert.equal(countsNew.removed, countsOld.removed, "删除数量一致");
  assert.equal(countsNew.cleanup_skipped, countsOld.cleanup_skipped, "grace 跳过数量一致");
  assert.equal(countsNew.errors, countsOld.errors);
  assert.equal(countsNew.removed, 3, "应删 stale/b、stale/c、stale/nested/d");
  assert.ok(fs.existsSync(keep), "expectedByRel 里的文件绝不能被删");
  assert.ok(fs.existsSync(path.join(a.outDir, "fresh/e.strm")), "grace 内的新文件不能被删");
  assert.ok(fs.existsSync(path.join(a.outDir, "stale/note.txt")), "非 .strm 不能碰");
});

// ── A11–A15：V3 绝对下限（2026-12-07：cv 闸补 removed > ABS_FLOOR 前置）──

test("A11 极小候选（1 条）+ 历史高波动（8/0）→ 放行，不再被 CV 牵连", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 8, expectedCount: 3000, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 1, expectedCount: 10491, errors: 0 });
  assert.equal(v.trip, false, "1 条候选不得被历史 CV 牵连（修复前此处 trip=true, reason=cv）");
  assert.equal(v.reason, "");
});

test("A12 历史极值 60/0 + 候选 1 条 → 仍放行（绝对下限优先于 CV）", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 3000, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 1, expectedCount: 10491, errors: 0 });
  assert.equal(v.trip, false, "候选 1 条 ≤ ABS_FLOOR，V3 不参与判定");
});

test("A13 候选超过绝对下限（12）+ CV 异常 → 仍被 V3 拦下（拦截能力未丢）", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 3000, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 12, expectedCount: 3000, errors: 0 });
  assert.ok(v.ratio < 0.02, `V2 本不该触发，ratio=${v.ratio}`);
  assert.equal(v.trip, true, "超过下限时 CV 仍要生效");
  assert.equal(v.reason, "cv");
  assert.ok(v.cv > 1.0, `cv=${v.cv}`);
});

test("A14 历史基线缺失（窗口不足 3 条）+ 候选 15 → 放行（无历史不定罪）", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", { candidateCount: 15, expectedCount: 3000, errors: 0 });
  assert.equal(v.trip, false, "没有 3 轮历史时不得触发 CV");
});

test("A15 strm_cleanup_force：无参数也强制放行；带 mapping_id 时透传（接口语义如此，无「缺参被拒」）", async () => {
  const { server } = makeServer();
  let seen = null;
  const orig = server.strmSync.bind(server);
  server.strmSync = async (p) => { seen = p; return { success: true, data: { queued: true, job_id: "j1" } }; };
  const r1 = await server.strmCleanupForce();
  assert.equal(r1.success, true);
  assert.equal(seen.force_cleanup, true, "必须强制放行");
  assert.equal(seen.mapping_id, "", "无参数时映射为空 → 全部映射");
  const r2 = await server.strmCleanupForce({ mapping_id: "m1" });
  assert.equal(r2.success, true);
  assert.equal(seen.mapping_id, "m1");
  assert.equal(seen.force_cleanup, true);
  server.strmSync = orig;
});

// ── 1.7.8：force 不能绕过「写失败」这道闸 ─────────────────────

test("A11 写失败 + force → 仍然被拦（force_rejected），且不记 forced 计数", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", {
    candidateCount: 2, expectedCount: 3000, errors: 1, force: true,
    failures: ["a.strm：EISDIR: illegal operation on a directory"],
  });
  assert.equal(v.trip, true, "写失败时强制也必须被拦");
  assert.equal(v.reason, "fail_writes");
  assert.equal(v.forced, false, "没放行就不算强制放行");
  assert.equal(v.force_rejected, true);
  assert.deepEqual(v.failure_sample, ["a.strm：EISDIR: illegal operation on a directory"]);
  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.last_verdict, "fail_writes_force_rejected");
  assert.equal(st.mappings.m1.held.reason, "fail_writes");
  assert.equal(st.mappings.m1.held.force_rejected, true);
  assert.deepEqual(st.mappings.m1.held.failures, ["a.strm：EISDIR: illegal operation on a directory"]);
});

test("A12 无写失败 + force + 比例超限 → 放行（保持原语义）", () => {
  const { server } = makeServer();
  const v = server._cleanupGuard("m1", { candidateCount: 300, expectedCount: 3000, errors: 0, force: true });
  assert.equal(v.trip, false);
  assert.equal(v.reason, "ratio");
  assert.equal(v.forced, true);
  assert.equal(v.force_rejected, false);
  assert.equal(server._cleanupGuardStatus().mappings.m1.last_verdict, "forced_ratio");
});

test("A13 无写失败 + force + 历史波动异常 → 放行", () => {
  const { server } = makeServer();
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  server._cleanupGuard("m1", { candidateCount: 0, expectedCount: 3000, errors: 0 });
  const v = server._cleanupGuard("m1", { candidateCount: 60, expectedCount: 3000, errors: 0, force: true });
  assert.equal(v.reason, "cv");
  assert.equal(v.trip, false, "波动异常 + 强制 → 放行");
  assert.equal(v.forced, true);
  assert.equal(server._cleanupGuardStatus().mappings.m1.last_verdict, "forced_cv");
});

test("B-new 集成：写失败 + 强制清理 → 一个文件都不删，job 说明原因", async () => {
  const media = [
    { fid: "2", fn: "a.mkv", pc: "pcA", fc: "1", fs: 100, ut: 1 },
    { fid: "3", fn: "b.mkv", pc: "pcB", fc: "1", fs: 100, ut: 1 },
  ];
  const { server, outDir, mapping, order } = makeServer({ media });
  // 1) b.strm 的落点被占成目录 → 写入必然失败（EISDIR）
  fs.mkdirSync(path.join(outDir, "b.strm"), { recursive: true });
  // 2) 一个陈旧孤儿 .strm（候选，本来会被删）
  const orphan = path.join(outDir, "stale/b.strm");
  fs.mkdirSync(path.dirname(orphan), { recursive: true });
  fs.writeFileSync(orphan, "x");
  { const recs = server._getStrmRecords();
    recs["k:" + orphan] = { mapping_id: "m1", path: orphan, rel: "stale/b.strm", name: "b.mkv", pickcode: "pcOrphan", cloud_path: "/Media/stale/b.mkv", cloud_dir: "/Media/stale" };
    server._saveStrmRecords(recs); }
  const t = new Date(Date.now() - 3600 * 1000);
  fs.utimesSync(orphan, t, t);

  const counts = await server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true, new Set([".mkv"]), null,
    { forceCleanup: true }
  );
  assert.equal(counts.errors >= 1, true, "应当有写失败");
  assert.equal(fs.existsSync(orphan), true, "写失败时强制清理也不许删本地文件");
  assert.deepEqual(order, [], "零删除");
  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.held.reason, "fail_writes");
  assert.equal(st.mappings.m1.held.force_rejected, true);
});
