"use strict";

/**
 * 1.6.10 · 固定名刮削件（poster.jpg / fanart.jpg / movie.nfo / season*）「目录空了才删」。
 *
 * 核心 case 是 F4：剧集根目录根层没有 .strm、媒体全在 Season 01 里 ——
 * 只要判定不是递归的，F4 必挂（会删掉整部剧的封面）。
 *
 * 运行：node --test tests/fixed-scrape-cleanup.test.js
 * 约束：不连 115、不读凭据、不启服务；网盘交互由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const quiet = function () {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(function () {
  for (const s of LIVE) {
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch (e) { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch (e) { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch (e) { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-fx-" + (tag || "x") + "-"));
}

function fakeClient() {
  return {
    async getDirList() { return []; },
    async downloadFile() { return true; },
  };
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
    upload_media_extensions: o.mediaExts || ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
    strm_cleanup_sidecars: o.sidecars === undefined ? true : o.sidecars,
  });
  const server = new Server(store);
  server._getClient = fakeClient;
  LIVE.push(server);
  return { dir: dir, outDir: outDir, store: store, server: server, mapping: mapping };
}

function writeFile(dir, rel, agoSec) {
  const full = path.join(dir, rel);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, "x");
  const t = new Date(Date.now() - (agoSec === undefined ? 3 * 3600 : agoSec) * 1000);
  fs.utimesSync(full, t, t);
  return full;
}

function seedRecord(server, mappingId, outDir, rel, mediaName) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: mappingId, mapping_name: mappingId, rel: rel,
    path: path.join(outDir, rel), name: mediaName, size: 1, mtime: 1, pickcode: "pcA",
    cloud_path: "/Media/" + mediaName, cloud_dir: "/Media", source_cid: "1",
    target_dir: outDir, synced_at: 1,
  });
  server._saveStrmRecords(records);
}

async function run(server, mapping, outDir, exts) {
  return server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", true,
    new Set(exts || [".mkv", ".mp4"]), null, {}
  );
}

function exists(dir, rel) {
  return fs.existsSync(path.join(dir, rel));
}

// ── F1 目录空了 → 固定名全删 ────────────────────────────────────
test("F1 最后一个媒体删掉后，本层固定名全部清理（目录本身保留）", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/影片.strm");
  const fixed = ["poster.jpg", "fanart.jpg", "movie.nfo", "season01-poster.jpg"];
  for (const n of fixed) writeFile(c.outDir, "Show/" + n);

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1);
  assert.equal(counts.fixed_scrapes_removed, 4, "四个固定名都该删");
  assert.equal(counts.fixed_scrapes_errors, 0);
  for (const n of fixed) {
    assert.equal(exists(c.outDir, "Show/" + n), false, n + " 应被删");
  }
  assert.equal(fs.existsSync(path.join(c.outDir, "Show")), true, "目录本身要留着（不删目录）");
});

// ── F2 还剩一个媒体 → 一个都不删 ────────────────────────────────
test("F2 目录里还剩一个媒体（属于别的映射）→ 固定名一个都不删", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/a.strm");
  writeFile(c.outDir, "Show/b.strm");
  seedRecord(c.server, "m2", c.outDir, "Show/b.strm", "b.mkv");
  writeFile(c.outDir, "Show/poster.jpg");
  writeFile(c.outDir, "Show/tvshow.nfo");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1, "只删 a.strm");
  assert.equal(counts.fixed_scrapes_removed, 0);
  assert.equal(exists(c.outDir, "Show/poster.jpg"), true);
  assert.equal(exists(c.outDir, "Show/tvshow.nfo"), true);
});

// ── F3 本轮没删过 → 不触发 ─────────────────────────────────────
test("F3 目录里只有固定名、本轮没有任何删除 → 不触发", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Empty/poster.jpg");
  writeFile(c.outDir, "Empty/movie.nfo");
  writeFile(c.outDir, "Other/影片.strm");
  writeFile(c.outDir, "Other/poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1);
  assert.equal(exists(c.outDir, "Empty/poster.jpg"), true, "没删过媒体的目录不许动");
  assert.equal(exists(c.outDir, "Empty/movie.nfo"), true);
  assert.equal(exists(c.outDir, "Other/poster.jpg"), false, "删空的那个目录固定名该删");
});

// ── F4 核心 case：剧集根目录（不递归必挂）──────────────────────
test("F4 剧集根层无 .strm、媒体在 Season 01 里 → 根的封面/剧集 nfo 不删", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/extra.strm");
  writeFile(c.outDir, "Show/poster.jpg");
  writeFile(c.outDir, "Show/tvshow.nfo");
  writeFile(c.outDir, "Show/Season 01/E01.strm");
  seedRecord(c.server, "m2", c.outDir, "Show/Season 01/E01.strm", "E01.mkv");
  writeFile(c.outDir, "Show/Season 01/season01-poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1, "只删根层的 extra.strm");
  assert.equal(exists(c.outDir, "Show/Season 01/E01.strm"), true, "季目录媒体必须还在");
  assert.equal(
    exists(c.outDir, "Show/poster.jpg"), true,
    "【递归判定】季目录还有媒体 → 根目录的 poster.jpg 绝不能删（只看本层就会删掉整部剧封面）"
  );
  assert.equal(exists(c.outDir, "Show/tvshow.nfo"), true, "同理 tvshow.nfo 不能删");
  assert.equal(counts.fixed_scrapes_removed, 0);
});

// ── F5 / F5b 真实媒体文件也算 ──────────────────────────────────
test("F5 目录里还有真实媒体文件（.mkv）→ 固定名不删", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/影片.strm");
  writeFile(c.outDir, "Show/影片.mkv");
  writeFile(c.outDir, "Show/poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1);
  assert.equal(exists(c.outDir, "Show/影片.mkv"), true);
  assert.equal(exists(c.outDir, "Show/poster.jpg"), true, "真实媒体还在 → 封面不能删");
  assert.equal(counts.fixed_scrapes_removed, 0);
});

test("F5b 配置只留 .mkv、目录里有 .avi → 仍算媒体（超集生效）", async function () {
  const c = makeServer({ mediaExts: ".mkv" });
  writeFile(c.outDir, "Show/影片.strm");
  writeFile(c.outDir, "Show/影片.avi");
  writeFile(c.outDir, "Show/poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir, [".mkv"]);

  assert.equal(counts.removed, 1);
  assert.equal(
    exists(c.outDir, "Show/poster.jpg"), true,
    "配置被裁过也不能把 .avi 当不存在（超集口径）"
  );
  assert.equal(counts.fixed_scrapes_removed, 0);
});

// ── F6 开关关着 → 与 1.6.9 一致 ────────────────────────────────
test("F6 开关 false：固定名一个都不动", async function () {
  const c = makeServer({ sidecars: false });
  writeFile(c.outDir, "Show/影片.strm");
  writeFile(c.outDir, "Show/poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 1);
  assert.equal(counts.fixed_scrapes_removed, 0);
  assert.equal(exists(c.outDir, "Show/poster.jpg"), true);
});

// ── F7 读不动 → fail-closed ───────────────────────────────────
test("F7 子目录读不动 → 当作还有媒体：固定名不删，errors 有计数", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/extra.strm");
  writeFile(c.outDir, "Show/poster.jpg");
  writeFile(c.outDir, "Show/Season 01/E01.strm");
  seedRecord(c.server, "m2", c.outDir, "Show/Season 01/E01.strm", "E01.mkv");

  const seasonPath = path.join("Show", "Season 01");
  const orig = fs.readdirSync;
  fs.readdirSync = function (p) {
    if (String(p).endsWith(seasonPath)) {
      const err = new Error("EACCES: permission denied");
      err.code = "EACCES";
      throw err;
    }
    return orig.apply(fs, arguments);
  };
  let counts;
  try {
    counts = await run(c.server, c.mapping, c.outDir);
  } finally {
    fs.readdirSync = orig;
  }

  assert.equal(exists(c.outDir, "Show/poster.jpg"), true, "读不动 = 拿不准 → 不删（fail-closed）");
  assert.equal(counts.fixed_scrapes_removed, 0);
  assert.ok(counts.fixed_scrapes_errors >= 1, "错误要可见");
});

// ── F8 固定名删失败 → 不阻断 ──────────────────────────────────
test("F8 固定名 unlink 失败：其余照删、errors 计数、不抛异常", async function () {
  const c = makeServer();
  writeFile(c.outDir, "Show/影片.strm");
  writeFile(c.outDir, "Show/poster.jpg");
  writeFile(c.outDir, "Show/fanart.jpg");

  const orig = fs.unlinkSync;
  fs.unlinkSync = function (p) {
    if (String(p).endsWith("poster.jpg")) {
      const err = new Error("EACCES: permission denied");
      err.code = "EACCES";
      throw err;
    }
    return orig.apply(fs, arguments);
  };
  let counts;
  try {
    counts = await run(c.server, c.mapping, c.outDir);
  } finally {
    fs.unlinkSync = orig;
  }

  assert.equal(counts.removed, 1, ".strm 照删");
  assert.equal(counts.fixed_scrapes_errors, 1);
  assert.equal(counts.fixed_scrapes_removed, 1, "fanart.jpg 应删掉");
  assert.equal(exists(c.outDir, "Show/poster.jpg"), true);
  assert.equal(exists(c.outDir, "Show/fanart.jpg"), false);
});

// ── F9 安全阀触发 → 全都不删 ──────────────────────────────────
test("F9 安全阀触发：媒体、专属侧车、固定名都不删", async function () {
  const c = makeServer();
  for (let i = 0; i < 20; i += 1) {
    writeFile(c.outDir, "Show/m" + i + ".strm");
    writeFile(c.outDir, "Show/m" + i + ".nfo");
  }
  writeFile(c.outDir, "Show/poster.jpg");

  const counts = await run(c.server, c.mapping, c.outDir);

  assert.equal(counts.removed, 0);
  assert.equal(counts.sidecars_removed, 0);
  assert.equal(counts.fixed_scrapes_removed, 0);
  assert.equal(exists(c.outDir, "Show/poster.jpg"), true);
  assert.equal(
    fs.readdirSync(path.join(c.outDir, "Show")).filter(function (n) { return n.endsWith(".strm"); }).length,
    20
  );
});
