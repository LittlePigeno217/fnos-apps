"use strict";

/**
 * P0 影子账本 —— 回放式集成测试。
 *
 * 用「固定样本目录 + 真实 Store + 临时 dataDir」重放一组已知状态，
 * 断言：①观测结果正确；②**对既有账本零写入**（只读性）；③关闭后不产生任何文件。
 *
 * 不连 115、不读真实账号数据、不启动 HTTP 服务。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");

const { Store } = require("../fnos/app/server/store");
const { IncrementalRecordStore } = require("../fnos/app/server/records");
const { runShadow, STATES, REASONS } = require("../fnos/app/server/shadow");
const { Server } = require("../fnos/app/server/server");

const FIXTURE_TREE = path.join(__dirname, "fixtures", "sample-tree");

function makeEnv() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-shadow-"));
  const dataDir = path.join(root, "data");
  const tree = path.join(root, "tree");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.cpSync(FIXTURE_TREE, tree, { recursive: true });
  return { root, dataDir, tree };
}

function hashIfExists(p) {
  try {
    return crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex");
  } catch {
    return null;
  }
}

function snapshotDir(dir) {
  const out = {};
  for (const name of fs.readdirSync(dir)) {
    if (!name.endsWith(".json")) continue;
    out[name] = hashIfExists(path.join(dir, name));
  }
  return out;
}

function seedLedgers(store, tree) {
  const moviePath = path.join(tree, "movies", "Movie.A.2024", "Movie.A.2024.strm");
  const showPath = path.join(tree, "shows", "S01", "E01.strm");
  const brokenPath = path.join(tree, "broken", "NoCoords.strm");
  const degradedPath = path.join(tree, "movies", "Degraded.strm");
  fs.writeFileSync(degradedPath, "http://127.0.0.1:3667/redirect?file_name=Degraded.mkv");

  store.saveStrmRecords({
    "m1:Movie.A.2024.strm": {
      mapping_id: "m1", mapping_name: "Movies", rel: "Movie.A.2024.strm", path: moviePath,
      name: "Movie.A.2024.mkv", size: 100, pickcode: "pcfixturea1",
      cloud_dir: "/Movies", cloud_path: "/Movies/Movie.A.2024.mkv", source_cid: "c1",
      target_dir: path.join(tree, "movies"), synced_at: 1700000000,
    },
    "m1:shows/S01/E01.strm": {
      mapping_id: "m1", mapping_name: "Shows", rel: "shows/S01/E01.strm", path: showPath,
      name: "E01.mkv", size: 200, pickcode: "pcfixturee1",
      cloud_dir: "/Shows/S01", cloud_path: "/Shows/S01/E01.mkv", source_cid: "c2",
      target_dir: path.join(tree, "shows"), synced_at: 1700000001,
    },
    "m1:broken/NoCoords.strm": {
      mapping_id: "m1", mapping_name: "Broken", rel: "broken/NoCoords.strm", path: brokenPath,
      name: "", size: 0, pickcode: "", cloud_path: "", cloud_dir: "", source_cid: "",
      target_dir: path.join(tree, "broken"), synced_at: 1700000002,
    },
    "m1:Degraded.strm": {
      mapping_id: "m1", mapping_name: "Movies", rel: "Degraded.strm", path: degradedPath,
      name: "Degraded.mkv", size: 300, pickcode: "", cloud_path: "/Movies/Degraded.mkv",
      cloud_dir: "/Movies", source_cid: "", target_dir: path.join(tree, "movies"), synced_at: 1700000003,
    },
  });

  // 上传账本：一条已上传无投影（CLOUD_ONLY），一条缺 pickcode（UNRESOLVED）
  const uploads = new IncrementalRecordStore({
    [path.join(tree, "src", "Uploaded.mkv")]: {
      size: 10, mtime_ns: "1", target: "c9", pickcode: "pcUploaded", name: "Uploaded.mkv",
      method: "upload", uploaded_at: "2026-01-01T00:00:00",
    },
    [path.join(tree, "src", "NoPick.mkv")]: {
      size: 11, mtime_ns: "2", target: "c9", name: "NoPick.mkv", uploaded_at: "2026-01-01T00:00:01",
    },
  });
  store.saveUploadRecords(uploads);

  // 墓碑：账本已清但意图还在
  fs.writeFileSync(
    path.join(store.dir, "strm_delete_tombstones.json"),
    JSON.stringify({
      [path.join(tree, "gone", "Gone.strm")]: {
        path: path.join(tree, "gone", "Gone.strm"), mapping_id: "m1", name: "Gone.mkv",
        pickcode: "pcGone", cloud_path: "/Gone/Gone.mkv", cloud_dir: "/Gone",
        state: "pending", attempts: 0, ts: 1700000004,
      },
    })
  );

  // 快照：无法解析坐标的 .strm
  fs.writeFileSync(
    path.join(store.dir, "strm_watch_snapshot.json"),
    JSON.stringify({
      [path.join(tree, "snap", "Unknown.strm")]: {
        path: path.join(tree, "snap", "Unknown.strm"), mapping_id: "m1",
        unresolved: true, size: 1, mtime: 1, first_seen: 1700000005,
      },
    })
  );

  return { moviePath, showPath, brokenPath, degradedPath };
}

test("集成：固定样本回放 → 状态分布 / 弱锚占比 / UNRESOLVED 归因正确", () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);
  // 模拟「用户删了 E01 的投影」
  fs.unlinkSync(path.join(tree, "shows", "S01", "E01.strm"));

  const report = runShadow({ store, config: { strm_shadow_max_items: 5000 } });

  assert.equal(report.items_total, 8, `条目数应为 8，实际 ${report.items_total}`);
  assert.equal(report.by_state[STATES.SYNCED], 2, "Movie + Degraded（有 cloud_path 无 pickcode）");
  assert.equal(report.by_state[STATES.CLOUD_ONLY], 2, "E01 投影已删 + 已上传无投影");
  assert.equal(report.by_state[STATES.DELETE_INTENT], 1, "墓碑独立条目");
  assert.equal(report.by_state[STATES.UNRESOLVED], 3, "NoCoords + NoPick + snapshot");

  // 弱锚：Degraded(source) + NoCoords(local_rel) + NoPick(local_rel) + snapshot(local_rel) + 墓碑(pickcode→强)
  assert.equal(report.by_anchor.pickcode, 4);
  assert.equal(report.by_anchor.source, 1);
  assert.equal(report.by_anchor.local_rel, 3);
  assert.equal(report.weak_anchor.count, 4);
  assert.ok(report.weak_anchor.ratio > 0 && report.weak_anchor.ratio < 1);

  assert.equal(report.unresolved.count, 3);
  assert.equal(report.unresolved.by_reason[REASONS.NO_COORDS], 1);
  assert.equal(report.unresolved.by_reason[REASONS.UPLOAD_NO_PICKCODE], 1);
  assert.equal(report.unresolved.by_reason[REASONS.SNAPSHOT_UNRESOLVED], 1);

  assert.equal(report.written, true);
  assert.ok(fs.existsSync(path.join(dataDir, "shadow_report.json")));
  assert.ok(fs.existsSync(path.join(dataDir, "shadow_items.json")));
  assert.ok(report.duration_ms >= 0);
  assert.match(report.generated_at, /^\d{4}-\d{2}-\d{2}T/);
});

test("集成：影子账本对既有账本零写入（只读性）", () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);
  const before = snapshotDir(dataDir);
  for (const name of [
    "p115assistant_strm_records.json",
    "p115assistant_upload_records.json",
    "strm_delete_tombstones.json",
    "strm_watch_snapshot.json",
  ]) {
    assert.ok(name in before, `前置条件缺失：${name}`);
  }

  runShadow({ store, config: {} });

  const after = snapshotDir(dataDir);
  for (const [name, hash] of Object.entries(before)) {
    assert.equal(after[name], hash, `${name} 被影子账本改写了（违反只读约定）`);
  }
  // 新增文件只能是 shadow_* 两个
  const added = Object.keys(after).filter((n) => !(n in before));
  assert.deepEqual(added.sort(), ["shadow_items.json", "shadow_report.json"]);
});

test("集成：write=false 时不落盘（用于只读 GET 探测）", () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);
  const before = snapshotDir(dataDir);

  const report = runShadow({ store, config: {}, write: false });

  assert.equal(report.written, undefined);
  assert.deepEqual(snapshotDir(dataDir), before);
});

test("关闭态：_syncShadowLedger 不启动定时器、不写任何 shadow 文件", async () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);

  // 用真实原型方法 + 最小 stub，避免实例化 Server（其会 hook console）
  const fake = {
    store: { getConfig: () => ({ strm_shadow_ledger: false }) },
    recordLog: () => {},
    _shadowTimer: null,
    _shadowBusy: false,
    _shadowLastReport: null,
    _shadowFirstRunDone: false,
    _shadowWasRunning: true,
    _shadowEnabled: Server.prototype._shadowEnabled,
    _shadowIntervalMs: Server.prototype._shadowIntervalMs,
    _runShadowOnce: Server.prototype._runShadowOnce,
  };
  Server.prototype._syncShadowLedger.call(fake);

  assert.equal(fake._shadowTimer, null, "关闭态不得留下定时器");
  await new Promise((r) => setTimeout(r, 120));
  assert.equal(fs.existsSync(path.join(dataDir, "shadow_report.json")), false);
  assert.equal(fs.existsSync(path.join(dataDir, "shadow_items.json")), false);
});

test("开启态：_runShadowOnce 生成报告并缓存（只记一行日志）", async () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);
  const logs = [];
  const fake = {
    store,
    recordLog: (msg) => logs.push(msg),
    _shadowTimer: null,
    _shadowBusy: false,
    _shadowLastReport: null,
    _shadowFirstRunDone: false,
    _shadowWasRunning: false,
    _shadowEnabled: Server.prototype._shadowEnabled,
    _shadowIntervalMs: Server.prototype._shadowIntervalMs,
    _runShadowOnce: Server.prototype._runShadowOnce,
    // 2026-12-12：口径改为网盘实况。这里用种子台账的 pickcode 构造一个「网盘都在」的索引
    _cloudMediaIndex: async () => {
      const picks = new Set();
      for (const r of Object.values(store.getStrmRecords())) if (r && r.pickcode) picks.add(String(r.pickcode).toLowerCase());
      return { picks, paths: new Set(), files: [], complete: true, at: Date.now() };
    },
  };
  const report = await Server.prototype._runShadowOnce.call(fake);
  assert.ok(report && report.items_total === 4);
  assert.equal(report.by_state.CLOUD_ONLY, 0, "网盘实况里没有的上传记录不再误报为 CLOUD_ONLY");
  assert.equal(fake._shadowLastReport, report, "报告应被缓存");
  assert.equal(logs.length, 1, "每次观测只记一行日志");
  assert.match(logs[0], /文件同步检查完成/);
  assert.match(logs[0], /网盘和本地都有/);
  assert.match(logs[0], /网盘有但本地缺/);
  assert.equal(/SYNCED|CLOUD_ONLY|弱锚|shadow|pickcode|anchor/.test(logs[0]), false);
});

test("开启态：索引未完成时日志标注仅供参考（cloud_ready=false）", async () => {
  const { dataDir, tree } = makeEnv();
  const store = new Store(dataDir);
  seedLedgers(store, tree);
  const logs = [];
  const fake = {
    store,
    recordLog: (msg) => logs.push(msg),
    _shadowTimer: null,
    _shadowBusy: false,
    _shadowLastReport: null,
    _shadowFirstRunDone: false,
    _shadowWasRunning: false,
    _shadowEnabled: Server.prototype._shadowEnabled,
    _shadowIntervalMs: Server.prototype._shadowIntervalMs,
    _runShadowOnce: Server.prototype._runShadowOnce,
    // 索引还没扫完：complete=false → 传给 runShadow 的 ready=false
    _cloudMediaIndex: async () => ({ picks: new Set(), paths: new Set(), files: [], complete: false, at: Date.now() }),
  };
  const report = await Server.prototype._runShadowOnce.call(fake);
  assert.equal(report.cloud_ready, false, "索引未完成时报告应标记 cloud_ready=false");
  assert.equal(logs.length, 1);
  assert.match(logs[0], /网盘清单正在核对中/);
  assert.match(logs[0], /仅供参考/);
  assert.match(logs[0], /自动更正/);
});
