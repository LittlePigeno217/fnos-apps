"use strict";

/**
 * 1.6.9 · 删除媒体时连带清理「只属于该媒体」的侧车（`strm_cleanup_sidecars`）。
 *
 * 覆盖：T1 同名侧车 / T2 带媒体名后缀刮削 / T3 固定名绝不删（含"媒体叫 poster"的边角）/
 *       T4 同 base 有存活投影 / T5 开关默认关 / T6 侧车删失败不阻断 / T7 阀门触发都不删 /
 *       T8 侧车不进阈值口径 / T9 base 推不出来不删 / T10 开关关闭时与 1.6.8 行为一致。
 *
 * 运行：node --test tests/sidecar-cleanup.test.js
 * 约束：不连 115、不读凭据、不启服务；网盘交互由 fake client 顶替。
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
  return fs.mkdtempSync(path.join(os.tmpdir(), `p115-sc-${tag || "x"}-`));
}

/**
 * 造一个 Server：target_dir 在临时目录；网盘为空（除非 opts.media 指定），
 * 于是"目录里的 .strm 全是候选"——正好用来测清理链路。
 */
function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir("srv");
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  const mapping = { id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: outDir };
  const cfg = {
    strm_reverse_delete: false,
    strm_mappings: [mapping],
    strm_copy_sidecar: false,
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  };
  if (o.sidecars !== undefined) cfg.strm_cleanup_sidecars = o.sidecars;
  store.updateConfig(cfg);
  const server = new Server(store);
  const order = [];
  const watcher = server._strmDeleteWatcher;
  const origNote = watcher.noteSelfUnlink.bind(watcher);
  watcher.noteSelfUnlink = (p) => { order.push(path.relative(outDir, p)); origNote(p); };
  server._getClient = () => ({ async getDirList() { return []; }, async downloadFile() { return true; } });
  LIVE.push(server);
  return { dir, outDir, store, server, mapping, order };
}

function writeFile(dir, rel, opts) {
  const o = opts || {};
  const full = path.join(dir, rel);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, o.body || "x");
  const ago = o.old === false ? 0 : 3 * 3600;
  const t = new Date(Date.now() - ago * 1000);
  fs.utimesSync(full, t, t);
  return full;
}

function seedRecord(server, mappingId, outDir, rel, mediaName) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: mappingId, mapping_name: mappingId, rel,
    path: path.join(outDir, rel), name: mediaName, size: 1, mtime: 1, pickcode: "pcA",
    cloud_path: `/Media/${mediaName}`, cloud_dir: "/Media", source_cid: "1",
    target_dir: outDir, synced_at: 1,
  });
  server._saveStrmRecords(records);
}

async function run(server, mapping, outDir) {
  return server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true, new Set([".mkv", ".mp4"]), null, {}
  );
}

const exists = (dir, rel) => fs.existsSync(path.join(dir, rel));

// ── T1 同名侧车 ────────────────────────────────────────────────
test("T1 同名侧车（.nfo/.srt/.jpg）随媒体一起删", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.strm", "影片.mkv");
  writeFile(outDir, "影片.strm");
  for (const n of ["影片.nfo", "影片.srt", "影片.jpg"]) writeFile(outDir, n);

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 1, ".strm 应被删");
  assert.equal(counts.sidecars_removed, 3, "三个同名侧车都应被删");
  assert.equal(counts.sidecars_errors, 0);
  for (const n of ["影片.nfo", "影片.srt", "影片.jpg"]) {
    assert.equal(exists(outDir, n), false, `${n} 应被删`);
  }
});

// ── T2 带媒体名的后缀刮削（B 类）────────────────────────────────
test("T2 带媒体名后缀刮削（-poster/-fanart/-thumb）也删", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.strm", "影片.mkv");
  writeFile(outDir, "影片.strm");
  for (const n of ["影片-poster.jpg", "影片-fanart.png", "影片-thumb.jpg"]) writeFile(outDir, n);

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.sidecars_removed, 3);
  for (const n of ["影片-poster.jpg", "影片-fanart.png", "影片-thumb.jpg"]) {
    assert.equal(exists(outDir, n), false, `${n} 应被删`);
  }
});

// ── T3 固定名绝不删（含媒体就叫 poster 的边角）──────────────────
test("T3 固定名刮削件一个都不删（poster.jpg/fanart.jpg/movie.nfo/season01-poster.jpg）", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.strm", "影片.mkv");
  writeFile(outDir, "影片.strm");
  // 1.6.10 起：目录"整棵子树没媒体"时固定名会被正当地删掉。这里放一个存活媒体（别的映射），
  // 把本轮要验证的规则隔离出来 —— "同名侧车规则"不能碰固定名。
  writeFile(outDir, "other.strm");
  seedRecord(server, "m2", outDir, "other.strm", "other.mkv");
  writeFile(outDir, "影片.nfo");                 // 对照：这个是该删的
  const fixed = ["poster.jpg", "fanart.jpg", "backdrop.jpg", "folder.jpg", "movie.nfo", "tvshow.nfo",
    "season01.jpg", "season01-poster.jpg", "season2-fanart.png"];
  for (const n of fixed) writeFile(outDir, n);

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.sidecars_removed, 1, "只应删 影片.nfo");
  for (const n of fixed) assert.equal(exists(outDir, n), true, `固定名 ${n} 绝不能被删`);
});

test("T3b 媒体本身叫 poster.mkv 时，poster.jpg 仍然不删（固定名优先）", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "poster.strm", "poster.mkv");
  writeFile(outDir, "poster.strm");
  writeFile(outDir, "other.strm");      // 存活媒体：隔离 1.6.10 的"目录空了才删固定名"
  seedRecord(server, "m2", outDir, "other.strm", "other.mkv");
  writeFile(outDir, "poster.jpg");      // 既是"同名侧车"又是"固定名" → 固定名赢
  writeFile(outDir, "poster.nfo");      // 这个是纯同名件 → 该删

  const counts = await run(server, mapping, outDir);

  assert.equal(exists(outDir, "poster.jpg"), true, "poster.jpg 是目录级封面，不能删");
  assert.equal(exists(outDir, "poster.nfo"), false, "poster.nfo 是专属侧车，应删");
  assert.equal(counts.sidecars_removed, 1);
});

// ── T4 同 base 仍有存活投影 → base 级不删，完整名前缀仍可删 ─────────
test("T4 同 base 还有存活投影时：影片.nfo 不删，影片.mkv.nfo 删", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.mkv.strm", "影片.mkv");
  writeFile(outDir, "影片.mkv.strm");
  writeFile(outDir, "影片.mp4.strm");                       // 存活（属于别的映射）
  seedRecord(server, "m2", outDir, "影片.mp4.strm", "影片.mp4");
  for (const n of ["影片.nfo", "影片.srt", "影片.mkv.nfo", "影片.mkv-poster.jpg"]) writeFile(outDir, n);

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 1, "只删 影片.mkv.strm");
  assert.equal(exists(outDir, "影片.mp4.strm"), true, "别的映射的投影不能删");
  assert.equal(exists(outDir, "影片.nfo"), true, "同 base 仍有存活 → 共用的 影片.nfo 不能删");
  assert.equal(exists(outDir, "影片.srt"), true, "同 base 仍有存活 → 共用的字幕不能删");
  assert.equal(exists(outDir, "影片.mkv.nfo"), false, "完整名前缀无歧义 → 可删");
  assert.equal(exists(outDir, "影片.mkv-poster.jpg"), false, "完整名前缀的刮削件 → 可删");
  assert.equal(counts.sidecars_removed, 2);
});

// ── T5 / T10 开关默认关：与 1.6.8 行为一致 ──────────────────────
test("T5 开关缺省(false)：侧车一个都不动，.strm 照删", async () => {
  const { server, outDir, mapping } = makeServer();   // 不传 sidecars → 走默认 false
  seedRecord(server, "m1", outDir, "影片.strm", "影片.mkv");
  writeFile(outDir, "影片.strm");
  for (const n of ["影片.nfo", "影片.srt", "影片-poster.jpg"]) writeFile(outDir, n);

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 1);
  assert.equal(counts.sidecars_removed, 0, "关着就一个都不许删");
  for (const n of ["影片.nfo", "影片.srt", "影片-poster.jpg"]) {
    assert.equal(exists(outDir, n), true, `${n} 必须留着`);
  }
});

test("T10 显式 false 与缺省 false 结果完全一致（升级安全底线）", async () => {
  const build = async (explicit) => {
    const ctx = makeServer(explicit ? { sidecars: false } : {});
    seedRecord(ctx.server, "m1", ctx.outDir, "影片.strm", "影片.mkv");
    writeFile(ctx.outDir, "影片.strm");
    for (const n of ["影片.nfo", "影片.srt", "影片.jpg", "poster.jpg"]) writeFile(ctx.outDir, n);
    const counts = await run(ctx.server, ctx.mapping, ctx.outDir);
    const left = fs.readdirSync(ctx.outDir).sort();
    return { counts, left, order: ctx.order };
  };
  const a = await build(false);
  const b = await build(true);
  assert.deepEqual(a.order, b.order, "删除顺序一致");
  assert.deepEqual(a.left, b.left, "剩余文件集合一致");
  assert.equal(a.counts.sidecars_removed, 0);
  assert.equal(b.counts.sidecars_removed, 0);
  assert.equal(a.counts.removed, b.counts.removed);
});

// ── T6 侧车删失败不阻断 ────────────────────────────────────────
test("T6 侧车删不掉：.strm 照删，sidecars_errors 计数，不抛异常", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.strm", "影片.mkv");
  writeFile(outDir, "影片.strm");
  writeFile(outDir, "影片.nfo");
  writeFile(outDir, "影片.srt");

  const orig = fs.unlinkSync;
  fs.unlinkSync = (p) => {
    if (String(p).endsWith(".nfo")) {
      const err = new Error("EACCES: permission denied");
      err.code = "EACCES";
      throw err;
    }
    return orig(p);
  };
  let counts;
  try {
    counts = await run(server, mapping, outDir);
  } finally {
    fs.unlinkSync = orig;
  }

  assert.equal(counts.removed, 1, ".strm 必须照删");
  assert.equal(counts.sidecars_errors, 1);
  assert.equal(counts.sidecars_removed, 1, ".srt 仍应删掉");
  assert.equal(exists(outDir, "影片.nfo"), true);
  assert.equal(exists(outDir, "影片.strm"), false);
});

// ── T7 / T8 与安全阀的交互 ─────────────────────────────────────
test("T7 安全阀触发 → 媒体与侧车都不删", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  for (let i = 0; i < 20; i += 1) {
    writeFile(outDir, `m/${i}.strm`);
    writeFile(outDir, `m/${i}.nfo`);
  }

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 0, "被拦时不得删");
  assert.equal(counts.sidecars_removed, 0);
  assert.equal(fs.readdirSync(path.join(outDir, "m")).filter((n) => n.endsWith(".strm")).length, 20);
  assert.equal(fs.readdirSync(path.join(outDir, "m")).filter((n) => n.endsWith(".nfo")).length, 20);
});

test("T8 侧车不进阈值口径：200 个侧车 + 20 个媒体 → held.count 仍是 20", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  for (let i = 0; i < 20; i += 1) writeFile(outDir, `m/${i}.strm`);
  for (let i = 0; i < 200; i += 1) writeFile(outDir, `m/s${i}.${["nfo", "jpg", "srt"][i % 3]}`);

  await run(server, mapping, outDir);

  const st = server._cleanupGuardStatus();
  assert.equal(st.mappings.m1.held.count, 20, "分子只能是媒体 .strm");
  assert.equal(st.mappings.m1.held.ratio, 1);
});

// ── T9 base 推不出来 → 不删 ────────────────────────────────────
test("T9 无账本 + 扩展名不是媒体后缀 → base 推不出来 → 侧车一个都不删", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  writeFile(outDir, "影片.xyz.strm");        // 没有账本，.xyz 不在 upload_media_extensions
  writeFile(outDir, "影片.nfo");
  writeFile(outDir, "影片.xyz.nfo");

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 1, ".strm 照删");
  assert.equal(counts.sidecars_removed, 0, "推不出 base 就不许猜");
  assert.equal(exists(outDir, "影片.nfo"), true);
  assert.equal(exists(outDir, "影片.xyz.nfo"), true);
});

// ── 双扩展名（iso/冲突形态）能命中真正的同名侧车 ──────────────────
test("T11 双扩展名：影片.mkv.strm 删掉时能命中 影片.nfo（账本优先）", async () => {
  const { server, outDir, mapping } = makeServer({ sidecars: true });
  seedRecord(server, "m1", outDir, "影片.mkv.strm", "影片.mkv");
  writeFile(outDir, "影片.mkv.strm");
  writeFile(outDir, "影片.nfo");
  writeFile(outDir, "影片.mkv.nfo");

  const counts = await run(server, mapping, outDir);

  assert.equal(counts.removed, 1);
  assert.equal(exists(outDir, "影片.nfo"), false, "真正的同名侧车要删到");
  assert.equal(exists(outDir, "影片.mkv.nfo"), false);
  assert.equal(counts.sidecars_removed, 2);
});