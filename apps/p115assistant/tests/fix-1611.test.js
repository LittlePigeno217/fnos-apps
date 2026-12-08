"use strict";

/**
 * 1.6.11 · 三个已知问题的最小修复回归：
 *   #16 解密失败不再导致"双重加密/清空"（不可逆损坏 → 需重新登录 + 告警）
 *   #17 映射已删除的孤儿记录不再产生意图、不再当扫描根（反向：正常映射照旧）
 *   #18 台账成分可见（pending / 从未尝试执行 / 最老天数）；**不自动淘汰**
 *
 * 运行：node --test tests/fix-1611.test.js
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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-1611-" + (tag || "x") + "-"));
}

const CONFIG_FILE = "p115assistant_config.json";

/** 造一个"格式合法但解不开"的 Fernet 密文（HMAC 必然不匹配）。 */
function bogusCipher(tag) {
  const body = Buffer.from((tag + "-").repeat(40)).toString("base64url");
  return "gAAAAA" + body;
}

function readRawConfig(dir) {
  return JSON.parse(fs.readFileSync(path.join(dir, CONFIG_FILE), "utf8"));
}

// ── #16 ────────────────────────────────────────────────────────

test("#16 密钥漂移：解不开的密文原样保留，save 后不再包一层", function () {
  const dir = tempDir("enc");
  const store = new Store(dir);
  const tokensCipher = bogusCipher("tokens");
  const cookieCipher = bogusCipher("cookie");
  fs.writeFileSync(
    path.join(dir, CONFIG_FILE),
    JSON.stringify({ tokens: tokensCipher, cookie: cookieCipher, fnos_password: "", feishu_webhook: "" })
  );

  const cfg = store.getConfig();
  // tokens 形状仍是对象（消费方安全），但原密文被记下来了
  assert.deepEqual(cfg.tokens, {}, "解不开时对外给空对象，避免调用方拿到字符串");
  assert.equal(cfg.cookie, cookieCipher, "非 tokens 字段直接保留原密文");

  store.saveConfig(cfg);

  const raw = readRawConfig(dir);
  assert.equal(raw.tokens, tokensCipher, "【核心】tokens 必须原样写回：不许二次加密");
  assert.equal(raw.cookie, cookieCipher, "【核心】cookie 必须原样写回");
  assert.equal(raw.tokens.length, tokensCipher.length, "长度不变 = 没有被再包一层");
  assert.ok(raw.tokens.startsWith("gAAAAA"));
});

test("#16 正常路径不受影响：新 tokens 仍能正确加解密", function () {
  const dir = tempDir("enc-ok");
  const store = new Store(dir);
  store.saveConfig(Object.assign(store.getConfig(), { tokens: { access_token: "at-1", refresh_token: "rt-1" } }));
  const raw = readRawConfig(dir);
  assert.ok(raw.tokens.startsWith("gAAAAA"), "落盘必须是密文");
  assert.notEqual(raw.tokens, JSON.stringify({ access_token: "at-1" }));

  const store2 = new Store(dir);
  const cfg2 = store2.getConfig();
  assert.deepEqual(cfg2.tokens, { access_token: "at-1", refresh_token: "rt-1" }, "同一密钥下能正常解回");
});

test("#16 用户重新登录（显式给新 token）→ 正常加密覆盖旧密文", function () {
  const dir = tempDir("enc-relogin");
  const store = new Store(dir);
  const tokensCipher = bogusCipher("old");
  fs.writeFileSync(path.join(dir, CONFIG_FILE), JSON.stringify({ tokens: tokensCipher }));
  const cfg = store.getConfig();
  assert.deepEqual(cfg.tokens, {});

  cfg.tokens = { access_token: "new-at" };
  store.saveConfig(cfg);
  const raw = readRawConfig(dir);
  assert.notEqual(raw.tokens, tokensCipher, "显式更新后应写入新密文");

  const cfg2 = new Store(dir).getConfig();
  assert.deepEqual(cfg2.tokens, { access_token: "new-at" });
});

// ── #17 ────────────────────────────────────────────────────────

function makeServer(opts) {
  const o = opts || {};
  const dir = tempDir("srv");
  const outDir = path.join(dir, "out");
  const goneDir = path.join(dir, "gone-out");
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(goneDir, { recursive: true });
  const store = new Store(dir);
  const mapping = { id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: outDir };
  store.updateConfig({
    strm_reverse_delete: false,
    strm_mappings: o.mappings || [mapping],
    strm_copy_sidecar: false,
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  server._getClient = () => ({ async getDirList() { return []; }, async downloadFile() { return true; } });
  LIVE.push(server);
  return { dir: dir, outDir: outDir, goneDir: goneDir, store: store, server: server, mapping: mapping };
}

function seedRecord(server, mappingId, rel, targetDir) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: mappingId, mapping_name: mappingId, rel: rel,
    path: path.join(targetDir, rel), name: "x.mkv", size: 1, mtime: 1, pickcode: "pcA",
    cloud_path: "/Media/x.mkv", cloud_dir: "/Media", source_cid: "1",
    target_dir: targetDir, synced_at: 1,
  });
  server._saveStrmRecords(records);
}

test("#17 孤儿记录的缺失文件不再产生意图；正常映射照旧产生（反向）", async function () {
  const c = makeServer();
  seedRecord(c.server, "m1", "keep/missing.strm", c.outDir);        // 映射存在、文件不存在
  seedRecord(c.server, "gone", "old/orphan.strm", c.goneDir);       // 映射已删除

  await c.server._sweepIntents();

  const ledger = c.server._intents();
  const normalPath = path.resolve(path.join(c.outDir, "keep/missing.strm"));
  const orphanPath = path.resolve(path.join(c.goneDir, "old/orphan.strm"));

  assert.ok(ledger.get(normalPath) !== null, "【反向】正常映射的缺失文件仍要记意图");
  assert.equal(ledger.get(orphanPath), null, "孤儿记录不许再产生意图");
});

test("#17 孤儿记录的 target_dir 不再作为扫描根；正常映射仍在（反向）", function () {
  const c = makeServer();
  seedRecord(c.server, "m1", "keep/a.strm", c.outDir);
  seedRecord(c.server, "gone", "old/b.strm", c.goneDir);

  const config = c.store.getConfig();
  const roots = c.server._strmDeleteWatcher._collectScanRoots(config, c.server._getStrmRecords());
  const dirs = roots.map(function (r) { return path.resolve(r.dir); });

  assert.ok(dirs.indexOf(path.resolve(c.outDir)) >= 0, "【反向】启用的映射目录必须还在扫描根里");
  assert.equal(dirs.indexOf(path.resolve(c.goneDir)), -1, "映射已删除 → 其目录不再当扫描根");
});

test("#17 已禁用（但存在）的映射不受影响：目录仍保留在扫描根里", function () {
  const disabled = { id: "m2", name: "m2", enabled: false, source_cid: "2", source_name: "/Media2", target_dir: "" };
  const c = makeServer({ mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: path.join(tempDir("d"), "o") }, disabled] });
  const disabledDir = path.join(tempDir("dd"), "o2");
  fs.mkdirSync(disabledDir, { recursive: true });
  seedRecord(c.server, "m2", "x.strm", disabledDir);

  const roots = c.server._strmDeleteWatcher._collectScanRoots(c.store.getConfig(), c.server._getStrmRecords());
  const dirs = roots.map(function (r) { return path.resolve(r.dir); });
  assert.ok(dirs.indexOf(path.resolve(disabledDir)) >= 0, "映射只是禁用、没被删除 → 行为不变");
});

// ── #18 ────────────────────────────────────────────────────────

test("#18 台账摘要可见，且不淘汰任何条目", function () {
  const c = makeServer();
  const p1 = path.join(c.outDir, "a.strm");
  const p2 = path.join(c.outDir, "b.strm");
  c.server._recordDeleteIntent(p1, { mapping_id: "m1", path: p1 }, "sweep");
  c.server._recordDeleteIntent(p2, { mapping_id: "m1", path: p2 }, "watch");

  const before = (c.server._intents().list({}) || []).length;
  const summary = c.server._intentLedgerSummary();
  const after = (c.server._intents().list({}) || []).length;

  assert.equal(summary.pending, 2);
  assert.equal(summary.pending_never_attempted, 2);
  assert.equal(summary.auto_expire, false, "本轮明确不做自动淘汰");
  assert.equal(after, before, "摘要只读，不许改动台账");
});

test("#18 状态接口带上 intent_ledger（不改其它字段）", async function () {
  const c = makeServer();
  const res = await c.server.strmDeleteStatus();
  assert.equal(res.success, true);
  assert.ok(res.data && typeof res.data.intent_ledger === "object", "必须存在摘要");
  assert.equal(res.data.intent_ledger.auto_expire, false);
  assert.equal(typeof res.data.intent_ledger.pending, "number");
});
