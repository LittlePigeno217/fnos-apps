"use strict";

/**
 * 1.6.12 · #18 方案 A（收紧版）：过期 pending 意图 → 转终态 absent（留痕，仍拦重建）。
 *
 * 覆盖：
 *   E1 五条判据全满足 → 转 absent，且 _projectionBlocked 仍为 true（不会突然解封）
 *   E2 媒体仍在 strm_records 里 → 不转（关键护栏）
 *   E3 attempts > 0 → 不转
 *   E4 armed === true → 不转
 *   E5 未超保留期 → 不转
 *   E6 保留期读配置：改小则转、改大则不转
 *   E7 转终态后 outcome_at 已置位（下一保留期由既有裁剪删除）
 *   E8 摘要里的 pending_expirable 只读计数正确
 *   E9 降级后的条目能被 max_entries 正常淘汰（方案第三个收益）
 *   E10 降级时保留原始 state/attempts（expired_from_*）
 *
 * 运行：node --test tests/fix-1612.test.js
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
    try { s._strmDeleteWatcher.stop(); } catch (e) { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch (e) { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch (e) { /* 忽略 */ }
  }
});

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-1612-" + (tag || "x") + "-"));
}

const DAY = 86400000;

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
  if (o.retentionDays !== undefined) cfg.strm_intent_retention_days = o.retentionDays;
  if (o.maxEntries !== undefined) cfg.strm_intent_max_entries = o.maxEntries;
  store.updateConfig(cfg);
  const server = new Server(store);

  const entries = {};
  for (const item of o.intents || []) {
    const key = path.resolve(path.join(outDir, item.rel));
    entries[key] = {
      path: key,
      mapping_id: "m1",
      rel: item.rel,
      state: item.state || "pending",
      attempts: item.attempts || 0,
      armed: item.armed === true,
      recorded_at: Date.now() - (item.ageDays || 0) * DAY,
      updated_at: Date.now() - (item.ageDays || 0) * DAY,
      outcome_at: item.outcomeAt || 0,
      source: item.source || "sweep",
      last_error: "",
    };
  }
  fs.writeFileSync(
    path.join(dir, "strm_delete_intents.json"),
    JSON.stringify({ entries: entries, baseline_at: 0, baseline_reason: "test" })
  );

  if ((o.records || []).length) {
    const records = server._getStrmRecords();
    for (const rel of o.records) {
      server._upsertStrmRecord(records, {
        mapping_id: "m1", mapping_name: "m1", rel: rel,
        path: path.join(outDir, rel), name: "x.mkv", size: 1, mtime: 1, pickcode: "pcA",
        cloud_path: "/Media/x.mkv", cloud_dir: "/Media", source_cid: "1",
        target_dir: outDir, synced_at: 1,
      });
    }
    server._saveStrmRecords(records);
  }

  server._getClient = () => ({ async getDirList() { return []; }, async downloadFile() { return true; } });
  LIVE.push(server);
  return { dir: dir, outDir: outDir, store: store, server: server, mapping: mapping };
}

function runExpire(c) {
  return c.server._expireStalePendingIntents(c.store.getConfig(), c.server._getStrmRecords());
}

const keyOf = (c, rel) => path.resolve(path.join(c.outDir, rel));

// ── E1 五条判据全满足 → 转 absent，但仍拦重建 ──────────────────
test("E1 过期且从未执行、媒体不在账本 → 转 absent，_projectionBlocked 仍为 true", function () {
  const c = makeServer({ intents: [{ rel: "a.strm", ageDays: 200 }] });
  const key = keyOf(c, "a.strm");

  assert.equal(c.server._intents().get(key).state, "pending");
  const out = runExpire(c);

  const entry = c.server._intents().get(key);
  assert.equal(out.expired, 1);
  assert.equal(entry.state, "absent", "转成终态留痕");
  assert.ok(entry.outcome_at > 0, "必须置 outcome_at（后续裁剪靠它）");
  assert.equal(
    c.server._projectionBlocked(key), true,
    "【核心】转 absent 后仍然拦住重建 —— 不会出现批量解封"
  );
});

// ── E2 媒体仍在账本 → 保留（关键护栏）────────────────────────
test("E2 媒体仍在 strm_records 里 → 即使超期也不转", function () {
  const c = makeServer({ intents: [{ rel: "b.strm", ageDays: 400 }], records: ["b.strm"] });
  const out = runExpire(c);
  assert.equal(out.expired, 0);
  assert.equal(c.server._intents().get(keyOf(c, "b.strm")).state, "pending");
});

// ── E3 attempts > 0 → 保留 ────────────────────────────────────
test("E3 attempts>0（试过但失败）→ 不淘汰", function () {
  const c = makeServer({ intents: [{ rel: "c.strm", ageDays: 400, attempts: 2 }] });
  assert.equal(runExpire(c).expired, 0);
  assert.equal(c.server._intents().get(keyOf(c, "c.strm")).state, "pending");
});

// ── E4 armed === true → 保留 ──────────────────────────────────
test("E4 armed===true（真要执行）→ 即使超期也不淘汰", function () {
  const c = makeServer({ intents: [{ rel: "d.strm", ageDays: 400, armed: true }] });
  assert.equal(runExpire(c).expired, 0);
  assert.equal(c.server._intents().get(keyOf(c, "d.strm")).state, "pending");
});

// ── E5 未超保留期 → 保留 ──────────────────────────────────────
test("E5 未超保留期（30 天 < 90 天）→ 不转", function () {
  const c = makeServer({ intents: [{ rel: "e.strm", ageDays: 30 }] });
  assert.equal(runExpire(c).expired, 0);
  assert.equal(c.server._intents().get(keyOf(c, "e.strm")).state, "pending");
});

// ── E6 保留期读配置 ──────────────────────────────────────────
test("E6 保留期读配置：1 天则转、365 天则不转", function () {
  const small = makeServer({ retentionDays: 1, intents: [{ rel: "f.strm", ageDays: 10 }] });
  assert.equal(runExpire(small).expired, 1, "配置 1 天 → 10 天前应当过期");
  assert.equal(small.server._intents().get(keyOf(small, "f.strm")).state, "absent");

  const big = makeServer({ retentionDays: 365, intents: [{ rel: "f.strm", ageDays: 10 }] });
  assert.equal(runExpire(big).expired, 0, "配置 365 天 → 还早");
  assert.equal(big.server._intents().get(keyOf(big, "f.strm")).state, "pending");
});

// ── E7 终态后由既有裁剪规则删除 ────────────────────────────────
test("E7 转终态后 outcome_at 已置位：把保留期调小即可被裁剪删除", function () {
  const c = makeServer({ retentionDays: 1, intents: [{ rel: "g.strm", ageDays: 10 }] });
  runExpire(c);
  const key = keyOf(c, "g.strm");
  const entry = c.server._intents().get(key);
  assert.ok(entry.outcome_at > 0);

  // 把 outcome_at 挪到"两个保留期之前"，模拟"降级后又过了一个保留期"
  const file = path.join(c.dir, "strm_delete_intents.json");
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  raw.entries[key].outcome_at = Date.now() - 3 * DAY;
  fs.writeFileSync(file, JSON.stringify(raw));
  c.server._intentLedger = null;   // 丢弃缓存，重新读盘

  const removed = c.server._intents().prune();
  assert.ok(removed >= 1, "终态条目到期必须被裁剪，实际 " + removed);
  assert.equal(c.server._intents().get(key), null);
});

// ── E8 摘要只读计数 ──────────────────────────────────────────
test("E8 摘要 pending_expirable 只读、与实际可过期条数一致", function () {
  const c = makeServer({
    intents: [
      { rel: "h1.strm", ageDays: 200 },
      { rel: "h2.strm", ageDays: 200 },
      { rel: "h3.strm", ageDays: 10 },
    ],
  });
  const before = c.server._intents().list({}).length;
  const summary = c.server._intentLedgerSummary();
  assert.equal(summary.pending, 3);
  assert.equal(summary.pending_expirable, 2, "只有两条超期且可过期");
  assert.equal(summary.auto_expire, false, "不做直接删除");
  assert.equal(summary.expire_mode, "to_absent_only");
  assert.equal(c.server._intents().list({}).length, before, "摘要只读");
});

// ── E9 max_entries 能淘汰降级后的条目 ─────────────────────────
test("E9 降级后的条目能被 max_entries 正常淘汰（方案第三个收益）", function () {
  const c = makeServer({
    retentionDays: 1,
    intents: [
      { rel: "i1.strm", ageDays: 10 },
      { rel: "i2.strm", ageDays: 10 },
      { rel: "i3.strm", ageDays: 10 },
    ],
  });
  assert.equal(c.server._intents().list({}).length, 3);
  runExpire(c);
  assert.deepEqual(
    c.server._intents().list({}).map(function (e) { return e.state; }).sort(),
    ["absent", "absent", "absent"]
  );

  // 收窄上限 → 终态条目可被溢出淘汰（pending 永远不行，这正是"台账无界"的根因）
  const ledger = c.server._intents();
  ledger._maxEntries = 1;
  const removed = ledger.prune();
  assert.ok(removed >= 2, "应淘汰 2 条以上，实际 " + removed);
  assert.ok(ledger.list({}).length <= 1);
});

// ── E10 保留原始信息 ─────────────────────────────────────────
test("E10 降级时把原 state/attempts 记进 expired_from_*（审计用）", function () {
  const c = makeServer({ intents: [{ rel: "j.strm", ageDays: 200 }] });
  runExpire(c);
  const entry = c.server._intents().get(keyOf(c, "j.strm"));
  assert.equal(entry.state, "absent");
  assert.equal(entry.expired_from_state, "pending", "原始状态必须留痕");
  assert.equal(entry.expired_from_attempts, 0, "原始 attempts 必须留痕");
});
