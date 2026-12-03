"use strict";

/**
 * 1.6.13 · 同步分段计时（纯观测）。
 *
 *   T1 开启时输出一条汇总行，五段齐全、次数正确
 *   T2 关闭时**不输出**任何 [timing] 行，且 counts 与开启时完全一致（零行为变化）
 *   T3 开启/关闭两次跑同一棵树 → 磁盘结果一致
 *   T4 格式化与除零（0 次 → 0ms，不出现 NaN）
 *   T5 侧车两段（stat / 下载）都能记到
 *   T6 开关读取：strm_timing=false → _strmTiming() 返回 null
 *
 * 运行：node --test tests/timing-1613.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const quiet = function () {};
console.warn = quiet;
console.error = quiet;

const LIVE = [];
const LOGS = [];
console.log = function () {
  LOGS.push(Array.prototype.slice.call(arguments).join(" "));
};

test.after(function () {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch (e) { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch (e) { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch (e) { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-tm-" + (tag || "x") + "-"));
}

/** 云端假数据：/Media 下 1 个子目录，子目录里 1 个媒体（可选 1 个字幕） */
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
    strm_copy_sidecar: true,
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  };
  if (o.timing !== undefined) cfg.strm_timing = o.timing;
  store.updateConfig(cfg);
  const server = new Server(store);

  const subItems = [{ fid: "2", fn: "a.mkv", pc: "pcA", fc: "1", fs: 100, ut: 1 }];
  if (o.withSubtitle) subItems.push({ fid: "3", fn: "a.srt", pc: "pcSub", fc: "1", fs: 10, ut: 1 });
  const tree = {
    "1": [{ cid: "9", fn: "keep", fc: "0" }],
    "9": subItems,
  };
  const downloads = [];
  server._getClient = () => ({
    async getDirList(cid) { return tree[String(cid)] || []; },
    async downloadFile(pickcode, outPath) {
      downloads.push(pickcode);
      fs.mkdirSync(path.dirname(outPath), { recursive: true });
      fs.writeFileSync(outPath, "x");
      return true;
    },
  });
  LIVE.push(server);
  return { dir: dir, outDir: outDir, store: store, server: server, mapping: mapping, downloads: downloads };
}

async function run(c) {
  return c.server._runStrmMapping(
    c.server._getClient(), c.mapping, "1", c.outDir, "http://127.0.0.1:3667", true,
    new Set([".mkv", ".mp4"]), null, {}
  );
}

function timingLines() {
  return LOGS.filter(function (l) { return l.indexOf("[STRM][timing]") >= 0; });
}
/** 1.6.14：汇总行（映射 xxx | …） */
function summaryLines() {
  return LOGS.filter(function (l) { return l.indexOf("[STRM][timing] 映射") === 0; });
}
/** 1.6.14：明细行（明细 映射 xxx | …） */
function detailLines() {
  return LOGS.filter(function (l) { return l.indexOf("[STRM][timing] 明细") === 0; });
}

// ── T1 开启：一条汇总行，五段齐全、次数正确 ────────────────────
test("T1 开启计时：输出一条汇总行，扫描 2 次 / 写 1 个", async function () {
  LOGS.length = 0;
  const c = makeServer();   // 默认 true
  await run(c);

  const lines = summaryLines();
  assert.equal(lines.length, 1, "每次映射应只输出一条汇总行，实际：" + JSON.stringify(lines));
  const line = lines[0];
  for (const seg of ["总计", "扫描", "写", "侧车stat", "侧车下载", "清理", "其他"]) {
    assert.ok(line.indexOf(seg) >= 0, "缺少分段：" + seg + " → " + line);
  }
  assert.ok(/扫描 \S+\/2次\/\d+ms/.test(line), "扫描应记 2 次（根目录 + keep）→ " + line);
  assert.ok(/写 \S+\/1个\/\d+ms/.test(line), "写应记 1 个 → " + line);
  assert.ok(line.indexOf("映射 m1") >= 0, "应带映射名 → " + line);
});

// ── T2 关闭：不输出，且 counts 与开启时一致 ────────────────────
test("T2 关闭计时：不输出 [timing]，counts 与开启时完全相同", async function () {
  LOGS.length = 0;
  const on = makeServer({ timing: true });
  const countsOn = await run(on);
  const linesOn = timingLines().length;   // 1.6.14：汇总行 + 明细行 = 2

  LOGS.length = 0;
  const off = makeServer({ timing: false });
  const countsOff = await run(off);
  const linesOff = timingLines().length;

  assert.equal(linesOn, 2, "开启时应有汇总行 + 明细行两条");
  assert.equal(linesOff, 0, "关掉后不许留任何 [timing] 输出");
  assert.deepEqual(countsOff, countsOn, "【核心】开关不许改变任何计数");
});

// ── T3 开关切换：磁盘结果一致 ─────────────────────────────────
test("T3 开启/关闭两次跑同一棵树 → 落盘文件集合完全一致", async function () {
  LOGS.length = 0;
  const on = makeServer({ timing: true });
  await run(on);
  const off = makeServer({ timing: false });
  await run(off);

  const list = function (root) {
    const out = [];
    const walk = function (d) {
      for (const n of fs.readdirSync(d)) {
        const p = path.join(d, n);
        if (fs.statSync(p).isDirectory()) walk(p);
        else out.push(path.relative(root, p));
      }
    };
    if (fs.existsSync(root)) walk(root);
    return out.sort();
  };
  assert.deepEqual(list(off.outDir), list(on.outDir), "落盘结果必须一致");
  assert.ok(list(on.outDir).indexOf("keep/a.strm") >= 0, "正常应生成 keep/a.strm");
});

// ── T4 格式化与除零 ──────────────────────────────────────────
test("T4 毫秒格式化 + 0 次调用不产生 NaN", function () {
  const c = makeServer({ timing: false });
  const s = c.server;
  assert.equal(s._fmtMs(0), "0ms");
  assert.equal(s._fmtMs(999), "999ms");
  assert.equal(s._fmtMs(1500), "1.5s");
  assert.equal(s._fmtMs(65000), "1m5s");
  assert.equal(s._fmtMs(-5), "0ms", "负数按 0 处理");

  // 空计时器：全部 0 次 → 平均必须是 0ms，不许 NaN
  const empty = { t0: Date.now(), scanMs: 0, scanN: 0, writeMs: 0, writeN: 0, sideMs: 0, sideN: 0, dlMs: 0, dlN: 0, cleanMs: 0, cleanN: 0 };
  LOGS.length = 0;
  s._strmTimingDone({ name: "x" }, empty, {});
  const line = summaryLines()[0];
  assert.ok(line, "应输出一行");
  assert.equal(line.indexOf("NaN"), -1, "不许出现 NaN → " + line);
  assert.ok(/扫描 0ms\/0次\/0ms/.test(line), "0 次应显示 0ms → " + line);
});

// ── T5 侧车两段都能记到 ──────────────────────────────────────
test("T5 侧车：stat 与下载两段都有次数", async function () {
  LOGS.length = 0;
  const c = makeServer({ withSubtitle: true });
  await run(c);

  const line = summaryLines()[0];
  assert.ok(line, "应有汇总行");
  const mSide = line.match(/侧车stat \S+\/(\d+)次/);
  const mDl = line.match(/侧车下载 \S+\/(\d+)次/);
  assert.ok(mSide && Number(mSide[1]) >= 1, "应至少 stat 一次侧车 → " + line);
  assert.ok(mDl && Number(mDl[1]) >= 1, "侧车缺失时应发生一次下载 → " + line);
  assert.ok(c.downloads.indexOf("pcSub") >= 0, "确实下载了字幕");
});

// ── T6 开关读取 ──────────────────────────────────────────────
test("T6 strm_timing=false → _strmTiming() 返回 null；true/缺省 → 返回计时器", function () {
  const off = makeServer({ timing: false });
  assert.equal(off.server._strmTiming(), null);

  const on = makeServer({ timing: true });
  const t = on.server._strmTiming();
  assert.ok(t && typeof t.scanMs === "number", "开启时应返回计时器");

  const dflt = makeServer();
  assert.ok(dflt.server._strmTiming(), "缺省应为开启（默认 true）");
});


// ── 1.6.14：「其他」明细 ─────────────────────────────────────

test("T7 明细行：六项 + 其他未归类都在", async function () {
  LOGS.length = 0;
  const c = makeServer({ withSubtitle: true });
  await run(c);
  const lines = detailLines();
  assert.equal(lines.length, 1, "每次映射应有一条明细行");
  const line = lines[0];
  for (const seg of ["账本读", "账本写", "快照读", "快照写", "侧车匹配", "日志", "内容解析", "其他未归类"]) {
    assert.ok(line.indexOf(seg) >= 0, "明细缺项：" + seg + " → " + line);
  }
  assert.equal(line.indexOf("NaN"), -1, "不许出现 NaN → " + line);
});

test("T8 账本读/写次数与实际调用一致（≥1 次）", async function () {
  LOGS.length = 0;
  const c = makeServer();
  await run(c);
  const line = detailLines()[0];
  const read = line.match(/账本读 \S+\/(\d+)次/);
  const write = line.match(/账本写 \S+\/(\d+)次/);
  assert.ok(read && Number(read[1]) >= 1, "本轮应至少读一次账本 → " + line);
  assert.ok(write && Number(write[1]) >= 1, "本轮应至少写一次账本 → " + line);
});

test("T9 内容解析次数 = 写段文件数（parse ⊂ 写，不重复计）", async function () {
  LOGS.length = 0;
  const c = makeServer();
  await run(c);
  const summary = summaryLines()[0];
  const detail = detailLines()[0];
  const writeN = Number((summary.match(/写 \S+\/(\d+)个/) || [0, 0])[1]);
  const parseN = Number((detail.match(/内容解析 \S+\/(\d+)次/) || [0, 0])[1]);
  assert.equal(parseN, writeN, "每个写段文件解析一次，不应多也不应少 → " + detail);
});


// ── 1.6.15：限流等待 + 意图扫描/影子账本/清理stat ─────────────

test("T10 明细行新增：意图扫描 / 影子账本 / 清理stat", async function () {
  LOGS.length = 0;
  const c = makeServer();
  await run(c);
  const line = detailLines()[0];
  for (const seg of ["意图扫描", "影子账本", "清理stat"]) {
    assert.ok(line.indexOf(seg) >= 0, "明细缺项：" + seg + " → " + line);
  }
});

test("T11 限流等待按通道统计：open/route/page 三条都记到", async function () {
  const { RequestPacer, setPacerStats, pacerSnapshot } = require("../fnos/app/server/limiter");
  setPacerStats(true);
  const pacer = new RequestPacer("fast");
  const before = pacerSnapshot();
  const n = (key) => ((pacerSnapshot()[key] || { n: 0 }).n - (before[key] || { n: 0 }).n);

  await pacer.acquire("metadata", { isOpen: true });   // open:metadata + route:metadata
  await pacer.acquire("metadata", { isOpen: true });
  await pacer.acquireDirectoryPage();                   // page:directory
  await pacer.acquireDirectoryPage();

  assert.ok(n("open:metadata") >= 2, "open 通道应记到 ≥2 次");
  assert.ok(n("route:metadata") >= 2, "route 通道应记到 ≥2 次");
  assert.ok(n("page:directory") >= 2, "目录翻页通道应记到 ≥2 次");
  setPacerStats(false);
});

test("T12 计时关闭时限流统计也停（零开销）", async function () {
  const { RequestPacer, setPacerStats, pacerSnapshot } = require("../fnos/app/server/limiter");
  const c = makeServer({ timing: false });
  assert.equal(c.server._strmTiming(), null, "关闭时 _strmTiming 返回 null（内部会 setPacerStats(false)）");

  const before = JSON.stringify(pacerSnapshot());
  const pacer = new RequestPacer("fast");
  await pacer.acquire("metadata", { isOpen: true });
  await pacer.acquireDirectoryPage();
  assert.equal(JSON.stringify(pacerSnapshot()), before, "关掉后不许再累加");
});
