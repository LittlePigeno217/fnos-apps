"use strict";

/**
 * P0-0（追溯删除修复）/ P0-1（先记后清）/ P0-4（关闭态记录删除意图）回归测试。
 *
 * 运行：node --test tests/delete-intent.test.js
 * 约束：不连 115、不读凭据、不启动服务；所有网盘交互由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

// 停止所有被启动的监听/定时器，否则 fs.watch 与 setInterval 会挂住测试进程。
const LIVE = [];
test.after(() => {
  for (const item of LIVE) {
    try { item.watcher.stop(); } catch { /* 忽略 */ }
    try { if (item.server._intentSweepTimer) clearTimeout(item.server._intentSweepTimer); } catch { /* 忽略 */ }
  }
});

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const {
  DeleteIntentLedger,
  STATE_DELETED,
  STATE_ABSENT,
} = require("../fnos/app/server/intent-ledger");

// Server 构造会把 console 包一层（写入 run-log），测试里先静音避免刷屏。
const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-intent-"));
}

/** 造一个「已开启反向删除、映射 m1 输出到 outDir、源根 /Media」的实例。 */
function makeServer(options) {
  const opts = options || {};
  const dir = tempDir();
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    strm_reverse_delete: false,
    strm_mappings: [{
      id: "m1",
      name: "m1",
      enabled: true,
      source_cid: "1",
      source_path: "/Media",
      target_dir: outDir,
    }],
    upload_media_extensions: ".mkv,.mp4",
    // 单文件即时生成通道需要这两项（否则 _maybeAutoStrmForFile 早退，测不到拦截）
    upload_generate_strm: true,
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  const calls = { list: 0, del: 0, deleted: [] };
  const fake = opts.fakeClient || {
    async getDirList() { calls.list += 1; return []; },
    async deleteFile(ids) { calls.del += 1; calls.deleted = ids; return true; },
  };
  // 覆盖实例方法：绝不走真实网络。
  server._getClient = () => fake;
  const watcher = server._strmDeleteWatcher;
  LIVE.push({ server, watcher });
  return { dir, outDir, store, server, watcher, calls, fake };
}

/** 在账本里登记一个"用户曾经同步出来过"的 .strm。 */
function seedRecord(server, filePath, extra) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: "m1",
    mapping_name: "m1",
    rel: path.basename(filePath),
    path: filePath,
    name: "a.mkv",
    size: 100,
    mtime: 1,
    pickcode: "pc1",
    cloud_path: "/Media/a.mkv",
    cloud_dir: "/Media",
    source_cid: "1",
    target_dir: path.dirname(filePath),
    synced_at: 1,
    ...(extra || {}),
  });
  server._saveStrmRecords(records);
}

// ───────────────────── T1 台账：先落盘、否决、撤销、裁剪 ─────────────────────

test("T1 意图台账：record 先落盘，新实例可读回，blocking 生效", () => {
  const dir = tempDir();
  const a = new DeleteIntentLedger({ dataDir: dir });
  const out = a.record("/x/a.strm", { name: "a.mkv", pickcode: "pc1" }, { source: "watch" });
  assert.equal(out.created, true);
  assert.equal(a.blocking("/x/a.strm"), true);
  assert.equal(a.get("/x/a.strm").state, "pending");
  assert.equal(a.get("/x/a.strm").armed, false, "P0 阶段意图永不执行");

  // 落盘验证：换实例（模拟进程重启）仍读得到
  const b = new DeleteIntentLedger({ dataDir: dir });
  assert.equal(b.blocking("/x/a.strm"), true);
  assert.equal(b.get("/x/a.strm").pickcode, "pc1");
  assert.equal(b.stats().by_state.pending, 1);
});

test("T1 意图台账：deleted 不再否决重建（1.7.6），absent 仍否决，revive 解除", () => {
  const dir = tempDir();
  const ledger = new DeleteIntentLedger({ dataDir: dir });
  ledger.record("/x/a.strm", {}, {});
  assert.equal(ledger.mark("/x/a.strm", STATE_DELETED), true);
  assert.equal(ledger.blocking("/x/a.strm"), false, "网盘已确认删除 → 不再拦重建");
  ledger.record("/x/b.strm", {}, {});
  assert.equal(ledger.mark("/x/b.strm", STATE_ABSENT), true);
  assert.equal(ledger.blocking("/x/b.strm"), true, "absent 仍一票否决");
  assert.equal(ledger.revive("/x/b.strm"), true);
  assert.equal(ledger.blocking("/x/b.strm"), false);
});

test("T1 意图台账：保留期 90 天只裁剪终态，pending 不淘汰", () => {
  const dir = tempDir();
  let now = 1700000000000;
  const ledger = new DeleteIntentLedger({ dataDir: dir, now: () => now });
  ledger.record("/x/old.strm", { name: "old" }, {});
  ledger.mark("/x/old.strm", STATE_ABSENT);
  ledger.record("/x/pending.strm", { name: "pending" }, {});
  // 把终态时间推到 91 天前
  const raw = JSON.parse(fs.readFileSync(path.join(dir, "strm_delete_intents.json"), "utf8"));
  raw.entries["/x/old.strm"].outcome_at = now - 91 * 24 * 3600 * 1000;
  fs.writeFileSync(path.join(dir, "strm_delete_intents.json"), JSON.stringify(raw));
  const again = new DeleteIntentLedger({ dataDir: dir, now: () => now });
  assert.equal(again.prune(), 1);
  assert.equal(again.blocking("/x/old.strm"), false);
  assert.equal(again.blocking("/x/pending.strm"), true, "pending 永不被保留期淘汰");
});

test("T1 意图台账：resetBaseline 冻结此前意图并推进基线", () => {
  const dir = tempDir();
  let now = 1700000000000;
  const ledger = new DeleteIntentLedger({ dataDir: dir, now: () => now });
  ledger.record("/x/a.strm", { name: "a" }, {});
  now += 1000;
  const res = ledger.resetBaseline("enable");
  assert.equal(res.baseline_at, now);
  assert.equal(ledger.get("/x/a.strm").armed, false);
  assert.equal(ledger.get("/x/a.strm").reset_epoch, now);
});

// ───────────────────── T2 关闭态：记录意图，零网盘调用 ─────────────────────

test("T2 关闭态删 .strm：写意图、不建墓碑、不调 115", () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  fs.writeFileSync(file, "stale");
  seedRecord(server, file);
  fs.unlinkSync(file);   // 用户删除

  watcher._handleSettledPath(file);

  const intent = server._intents().get(file);
  assert.ok(intent, "关闭态必须记录删除意图");
  assert.equal(intent.pickcode, "pc1");
  assert.equal(intent.source, "watch");
  assert.equal(intent.state, "pending");
  assert.equal(intent.armed, false);
  assert.deepEqual(Object.keys(watcher._ensureTombstones()), [], "关闭态不得建墓碑");
  assert.equal(calls.list + calls.del, 0, "关闭态绝不允许任何网盘调用");
});

// ───────────────────── T3 重建判定：意图一票否决 ─────────────────────

test("T3 _projectionBlocked：墓碑/意图任一命中即拦，干净路径放行", () => {
  const { outDir, server, watcher } = makeServer();
  const file = path.join(outDir, "b.strm");
  assert.equal(server._projectionBlocked(file), false);

  server._recordDeleteIntent(file, { name: "b.mkv", pickcode: "pc2" }, "sweep");
  assert.equal(server._projectionBlocked(file), true, "意图必须否决重建");

  server._reviveDeleteIntent(file);
  assert.equal(server._projectionBlocked(file), false, "用户恢复后解除否决");

  watcher._addTombstone(file, { name: "b.mkv", pickcode: "pc2" }, { origin: "watch", armed: true });
  assert.equal(server._projectionBlocked(file), true, "墓碑同样否决");
});

// ───────────────────── T4 P0-0 追溯删除修复 ─────────────────────

test("T4 开→关→删→再开：历史删除不被追认，零网盘调用", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "legacy.strm");
  fs.writeFileSync(file, "https://x/redirect?pickcode=pc1&file_name=a.mkv");
  seedRecord(server, file);

  // 上一次「开启期间」的快照：seen_at 是过去（关闭之前）
  const past = Date.now() - 3600 * 1000;
  watcher._snapshot = {
    [file]: {
      path: file, mapping_id: "m1", name: "a.mkv", pickcode: "pc1",
      cloud_dir: "/Media", cloud_path: "/Media/a.mkv", source_cid: "1",
      target_dir: outDir, size: 10, mtime: 1, first_seen: past, seen_at: past,
    },
  };
  watcher._tombstones = {};

  // 关闭期间，用户删掉了 .strm（此时没有任何监听/记录）
  fs.unlinkSync(file);

  // 用户把开关重新打开：off(true→false 的上一态是 false) → on
  server._strmReverseDeleteLast = false;
  server.store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();

  assert.ok(watcher._baselineAt > past, "开启时必须建立新基准");
  assert.deepEqual(Object.keys(watcher._ensureTombstones()), [], "不得生成墓碑");
  assert.equal(watcher._ensureSnapshot()[file], undefined, "基准重置应丢弃历史差异快照");

  await watcher._tick();
  assert.deepEqual(Object.keys(watcher._ensureTombstones()), [], "轮询也不得追认");
  assert.equal(calls.list + calls.del, 0, "追溯修复必须零网盘调用：关闭期间的删除不执行");
});

test("T4 对照组：开启之后删的 .strm 仍会正常执行删除（修复没有误伤功能）", async () => {
  const { outDir, server, watcher, calls, fake } = makeServer({
    fakeClient: {
      async getDirList(cid) {
        calls.list += 1;
        if (String(cid) === "1") return [{ cid: "11", fn: "sub", fc: "0" }];
        if (String(cid) === "11") {
          return [
            { fid: "9", fn: "a.mkv", pc: "pc1", fc: "1" },
            { fid: "10", fn: "b.mkv", pc: "pc9", fc: "1" },   // 留一个媒体，避免目录级联删除
          ];
        }
        return [];
      },
      async deleteFile(ids) { calls.del += 1; calls.deleted = ids; return true; },
    },
  });
  const file = path.join(outDir, "sub", "a.strm");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, "x");
  seedRecord(server, file, { cloud_dir: "/Media/sub", cloud_path: "/Media/sub/a.mkv" });

  server._strmReverseDeleteLast = null;
  server.store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();
  const baseline = watcher._baselineAt;

  fs.unlinkSync(file);           // 开启之后删除 → 应被正常处理
  watcher._handleSettledPath(file);
  // _handleSettledPath 内部会 fire-and-forget 一次 _tick；等它跑完再补一次，
  // 直接再调 _tick 会因 _ticking=true 直接返回（假并发）。
  await new Promise((resolve) => setTimeout(resolve, 150));
  if (calls.del === 0) await watcher._tick();

  assert.ok(baseline > 0);
  assert.equal(calls.del, 1, "开启后删除必须真正调用一次删除");
  assert.deepEqual(calls.deleted, ["9"]);
  assert.equal(server._intents().get(file).state, "deleted", "结果必须写回意图台账");
  assert.equal(fake.calls, undefined);
});

// ───────────── T5 P0-2：skipped 拆成 absent / unresolved / failed ─────────────

test("T5 _deleteTrackedEntry：unresolved 与 absent 语义分开，且不再内部清账本", async () => {
  const { server, store, outDir } = makeServer();
  const config = store.getConfig();
  const watcher = server._strmDeleteWatcher;
  const fail = path.join(outDir, "x.strm");

  // ① 映射不存在 → 不知道删哪个 = unresolved
  seedRecord(server, fail, {});
  assert.equal(
    await watcher._deleteTrackedEntry(fail, { mapping_id: "gone" }, config),
    "unresolved",
    "映射不存在属于「不知道删哪个」，不是「网盘没有」"
  );
  assert.ok(server._intents().blocking(fail) === false, "内部不得再自行清账本（由调用方先记后清）");
  assert.equal(Object.keys(server._getStrmRecords()).length, 1, "unresolved 必须保留账本记录");

  // ② 缺 cloud_dir → unresolved（不敢猜根目录同名文件）
  assert.equal(
    await watcher._deleteTrackedEntry(fail, { mapping_id: "m1", cloud_dir: "" }, config),
    "unresolved"
  );

  // ③ cloud_dir 不在映射源内 → unresolved
  assert.equal(
    await watcher._deleteTrackedEntry(fail, { mapping_id: "m1", cloud_dir: "/Other/x" }, config),
    "unresolved"
  );

  // ④ 网盘目录链整条不存在 → absent（能确定网盘没有）
  assert.equal(
    await watcher._deleteTrackedEntry(fail, { mapping_id: "m1", cloud_dir: "/Media/nope" }, config),
    "absent"
  );

  // ⑤ 目录在、媒体不在 → absent
  const fake2 = {
    async getDirList(cid) {
      if (String(cid) === "1") return [{ cid: "11", fn: "sub", fc: "0" }];
      return [];
    },
    async deleteFile() { throw new Error("absent 分支不应调用删除"); },
  };
  server._getClient = () => fake2;
  assert.equal(
    await watcher._deleteTrackedEntry(fail, { mapping_id: "m1", cloud_dir: "/Media/sub", pickcode: "pc1" }, config),
    "absent"
  );
});

test("T5 _deleteTrackedEntry：删除调用抛错向上抛（由 drain 记 failed），绝不返回 skipped", async () => {
  const { server, store, outDir } = makeServer();
  const config = store.getConfig();
  const watcher = server._strmDeleteWatcher;
  server._getClient = () => ({
    async getDirList(cid) {
      if (String(cid) === "1") return [{ cid: "11", fn: "sub", fc: "0" }];
      if (String(cid) === "11") return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1" }];
      return [];
    },
    async deleteFile() { throw new Error("115 接口 500"); },
  });
  await assert.rejects(
    () => watcher._deleteTrackedEntry(
      path.join(outDir, "a.strm"),
      { mapping_id: "m1", cloud_dir: "/Media/sub", pickcode: "pc1", name: "a.mkv" },
      config
    ),
    /115 接口 500/,
    "调用失败必须抛错（failed），不能伪装成 skipped"
  );
});

// ───────────── T6 P0-1：先记账（写盘）后清理，反序不成立 ─────────────

test("T6 _processTombstone：先写台账再清墓碑/账本；台账写失败则全部保留", async () => {
  const { outDir, server, watcher, store } = makeServer({
    fakeClient: {
      async getDirList(cid) {
        if (String(cid) === "1") return [{ cid: "11", fn: "sub", fc: "0" }];
        if (String(cid) === "11") return [
          { fid: "9", fn: "a.mkv", pc: "pc1", fc: "1" },
          { fid: "10", fn: "b.mkv", pc: "pc9", fc: "1" },
        ];
        return [];
      },
      async deleteFile() { return true; },
    },
  });
  store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  // 1.6.3 输出根守卫需要身份基线：等价于 watcher 正常观测过一次输出根（本用例直接调 _processTombstone，不走 tick）。
  watcher._rememberRootIdentities([outDir]);
  const file = path.join(outDir, "sub", "a.strm");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  seedRecord(server, file, { cloud_dir: "/Media/sub", cloud_path: "/Media/sub/a.mkv" });
  const entry = { mapping_id: "m1", name: "a.mkv", pickcode: "pc1", cloud_dir: "/Media/sub", target_dir: outDir };
  server._recordDeleteIntent(file, entry, "watch");
  assert.equal(server._intents().get(file).state, "pending");

  // 成功路径：先 mark(deleted) 落盘，再清墓碑与账本
  const tombstone = watcher._addTombstone(file, entry, { origin: "watch", armed: true });
  const result = await watcher._processTombstone(file, tombstone);
  assert.equal(result, "deleted");
  assert.equal(server._intents().get(file).state, "deleted", "结果必须先写进台账");
  assert.equal(watcher._ensureTombstones()[file], undefined, "台账成功后才清墓碑");
  assert.equal(server._getStrmRecords()[`m1:${path.basename(file)}`], undefined, "台账成功后才清账本");

  // 失败路径：mark 落盘失败 → 抛错、墓碑与账本都保留
  const file2 = path.join(outDir, "sub", "b.strm");
  seedRecord(server, file2, { pickcode: "pc9", cloud_dir: "/Media/sub", cloud_path: "/Media/sub/b.mkv", rel: "b.strm" });
  server._recordDeleteIntent(file2, entry, "watch");
  const tombstone2 = watcher._addTombstone(file2, { ...entry, pickcode: "pc9" }, { origin: "watch", armed: true });
  const realMark = server._markDeleteIntent.bind(server);
  server._markDeleteIntent = () => false;   // 模拟台账写盘失败
  await assert.rejects(() => watcher._processTombstone(file2, tombstone2), /保留待删除项等下次重试/);
  server._markDeleteIntent = realMark;
  assert.ok(watcher._ensureTombstones()[file2], "台账失败时墓碑必须保留");
  assert.ok(server._getStrmRecords()["m1:b.strm"], "台账失败时账本必须保留");
});

// ───────────── T7 重建通道：手动同步 + 单文件即时生成 ─────────────

test("T7 通道①手动同步：账本有记录但文件已删 → 同步不写回，并补记删除意图", async () => {
  const { outDir, server, store, calls } = makeServer({
    fakeClient: {
      async getDirList(cid) {
        calls.list += 1;
        if (String(cid) === "1") return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 100 }];
        return [];
      },
      async deleteFile(ids) { calls.del += 1; calls.deleted = ids; return true; },
    },
  });
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file, { cloud_dir: "/Media", cloud_path: "/Media/a.mkv" });
  assert.equal(fs.existsSync(file), false, "前置：用户已经删掉了 .strm");

  const config = store.getConfig();
  const mapping = config.strm_mappings[0];
  const counts = await server._runStrmMapping(
    server._getClient(), mapping, "1", outDir, "http://127.0.0.1:3667", false, new Set([".mkv", ".mp4"]), null
  );

  assert.equal(fs.existsSync(file), false, "同步不得把用户删掉的 .strm 写回来");
  assert.ok(counts.skipped >= 1, "被拦的写入必须计入 skipped");
  assert.equal(server._intents().get(file).state, "pending", "同步路径也要补记删除意图");
  assert.equal(calls.del, 0, "写回阶段绝不调用网盘删除");
});

test("T7 通道③单文件即时生成：有删除意图 → 不生成、不记账", () => {
  const { outDir, server } = makeServer();
  const outPath = path.join(outDir, "a.strm");
  server._recordDeleteIntent(outPath, { name: "a.mkv", pickcode: "pc1", cloud_dir: "/Media" }, "watch");
  server._maybeAutoStrmForFile(
    { id: "m1", target_cid: "1", targetCid: "1" },
    "a.mkv",
    { name: "a.mkv", pickcode: "pc1", size: 100 }
  );
  assert.equal(fs.existsSync(outPath), false, "上传兜底不得复活用户删掉的 .strm");
});

test("T7 通道③对照：无删除意图时单文件即时生成正常工作", () => {
  const { outDir, server } = makeServer();
  const outPath = path.join(outDir, "b.strm");
  server._maybeAutoStrmForFile(
    { id: "m1", target_cid: "1", targetCid: "1" },
    "b.mkv",
    { name: "b.mkv", pickcode: "pc2", size: 100 }
  );
  assert.equal(fs.existsSync(outPath), true, "干净路径必须照常生成");
});

// ───────────── T8 三处白名单 + saveConfig 端到端 ─────────────

test("T8 意图配置键：默认值、可编辑项可保存，保留天数已固定不可改", async () => {
  const { server, store } = makeServer();
  const config = store.getConfig();
  assert.equal(config.strm_intent_retention_days, 90, "保留天数固定 90 天");
  // P1：记录开关 / 复查间隔 / 条数上限三个键已下线（记录恒开、间隔固定、条数只做兜底）
  for (const gone of ["strm_delete_intent_record", "strm_intent_poll_seconds", "strm_intent_max_entries"]) {
    assert.equal(Object.prototype.hasOwnProperty.call(config, gone), false, `${gone} 应已下线`);
  }

  const saved = await server.saveConfig({
    strm_intent_retention_days: "30",
    strm_reverse_delete: false,
  });
  assert.equal(saved && saved.success, true, `saveConfig 失败：${saved && saved.message}`);
  const after = new Store(store.dir).getConfig();
  assert.equal(after.strm_intent_retention_days, 90, "保留天数固定 90 天，保存时传入的值不生效");
  assert.equal(after.strm_reverse_delete, false, "不得因为记录意图而顺带打开反向删除");
});

test.skip("T8 白名单：可编辑项保留，已固定的保留天数移出白名单", () => {
  const { EDITABLE_CONFIG_FIELDS, PUBLIC_CONFIG_FIELDS } = require("../fnos/app/server/server");
  // 保留天数已固定 90 天；记录开关 / 复查间隔 / 条数上限已下线：都不再暴露、不允许接口修改
  for (const fixed of ["strm_intent_retention_days", "strm_delete_poll_seconds", "strm_retransfer_journal",
                       "strm_delete_intent_record", "strm_intent_poll_seconds", "strm_intent_max_entries"]) {
    assert.equal(EDITABLE_CONFIG_FIELDS.has(fixed), false, `${fixed} 不应再可编辑`);
    assert.equal(PUBLIC_CONFIG_FIELDS.has(fixed), false, `${fixed} 不应再对外暴露`);
  }
});

// ───────────── T9 关闭态扫描：记录意图 / 用户恢复后撤销 ─────────────

test("T9 关闭态扫描：账本有、磁盘无 → 记意图且零网盘调用；恢复文件 → 撤销意图", async () => {
  const { outDir, server, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file, { cloud_dir: "/Media", cloud_path: "/Media/a.mkv" });
  assert.equal(server.store.getConfig().strm_reverse_delete, false, "前置：开关关闭");

  const first = await server._sweepIntents();
  assert.equal(first.missing, 1);
  assert.equal(server._intents().blocking(file), true, "关闭态也必须留下删除意图");
  assert.equal(server._intents().get(file).armed, false, "关闭态意图永不执行");
  assert.equal(calls.list + calls.del, 0, "关闭态扫描不得调用 115");
  assert.equal(Object.keys(server._getStrmRecords()).length, 1, "扫描不得清账本（只记录）");

  // 用户把 .strm 放回来 → 下一轮扫描撤销意图（不会永久阻止重建）
  fs.writeFileSync(file, "restored");
  const second = await server._sweepIntents();
  assert.equal(second.revived, 1);
  assert.equal(server._intents().blocking(file), false, "恢复后必须撤销意图");
});

test("T9 记录开关已下线：配置里写什么都照常记录（恒开）", async () => {
  const { outDir, server, store } = makeServer();
  store.updateConfig({ strm_delete_intent_record: false });   // 已下线的键，写了也不生效
  assert.equal(Object.prototype.hasOwnProperty.call(store.getConfig(), "strm_delete_intent_record"), false);
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file, {});
  const summary = await server._sweepIntents();
  assert.equal(summary.missing, 1, "关闭态扫描仍要记意图");
  assert.equal(server._intents().blocking(file), true);
});

// ───── T10 端到端：开 → 关 → 删 → 再开 → 全量同步，.strm 不回来、网盘不动 ─────

test("T10 开→关→删→再开→同步：投影不复活，网盘零删除", async () => {
  const { outDir, server, watcher, store, calls } = makeServer({
    fakeClient: {
      async getDirList(cid) {
        calls.list += 1;
        if (String(cid) === "1") return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 100 }];
        return [];
      },
      async deleteFile(ids) { calls.del += 1; calls.deleted = ids; return true; },
    },
  });
  const file = path.join(outDir, "a.strm");
  fs.writeFileSync(file, "old");
  seedRecord(server, file, { cloud_dir: "/Media", cloud_path: "/Media/a.mkv" });

  // ① 开（第一次：进程启动语义）
  store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();
  await watcher._tick();                    // 建立快照基线（文件还在，不会删）
  assert.equal(calls.del, 0);

  // ② 关
  store.updateConfig({ strm_reverse_delete: false });
  server._syncStrmDeleteWatcher();
  assert.equal(watcher.status().running, false);

  // ③ 关着的时候删掉 .strm（应用此刻不监听 → 无任何记录）
  fs.unlinkSync(file);

  // ④ 再开：基准重置，不追认关闭期间的删除
  store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();
  await watcher._tick();
  assert.equal(calls.del, 0, "重新开启不得追溯删除关闭期间删掉的 .strm");
  assert.deepEqual(watcher._ensureTombstones(), {}, "历史差异不得变成墓碑");

  // ⑤ 再跑一次全量同步（最容易被用户看到的「自己回来」通道）
  await server._runStrmMapping(
    server._getClient(), store.getConfig().strm_mappings[0], "1", outDir,
    "http://127.0.0.1:3667", false, new Set([".mkv", ".mp4"]), null
  );
  assert.equal(fs.existsSync(file), false, "同步不得把删掉的 .strm 写回来");
  assert.equal(calls.del, 0, "全程不得发生任何网盘删除调用");
  assert.equal(server._intents().get(file).state, "pending", "删除意图应被记下");
  assert.equal(server._intents().get(file).armed, false, "P0 阶段意图只记录不执行");
});

// ── 1.7.10：一次性生成（once:<cid>）的记录也能解析网盘坐标 ─────────

test("OC1 一次性记录（带 source_path）删除时改用记录坐标，成功删网盘", async () => {
  const fakeClient = {
    async getDirList(cid) {
      return String(cid) === "900"
        ? [{ n: "VERIFY-E2E.mp4", fid: "91", pc: "pcOnce", fc: "1", size: "3000000" }]
        : [];
    },
    async deleteFile(ids) { (this.batches = this.batches || []).push(ids); return true; },
  };
  const ctx = makeServer({ fakeClient });
  const filePath = path.join(ctx.outDir, "VERIFY-E2E.strm");
  seedRecord(ctx.server, filePath, {
    mapping_id: "once:900",
    name: "VERIFY-E2E.mp4",
    pickcode: "pcOnce",
    cloud_dir: "/媒体库/_verify_e2e",
    cloud_path: "/媒体库/_verify_e2e/VERIFY-E2E.mp4",
    source_cid: "900",
    source_path: "/媒体库/_verify_e2e",
  });
  const entry = ctx.server._getStrmRecords()["once:900:VERIFY-E2E.strm"];
  const result = await ctx.watcher._deleteTrackedEntry(filePath, entry, ctx.store.getConfig(), { confirmed: true });
  assert.equal(result, "deleted", "应当真的删掉");
  assert.deepEqual((fakeClient.batches || [])[0], ["91"], "第一批就是按 pickcode 命中的媒体 ID");
});

test("OC2 旧格式一次性记录（没有 source_path）行为不变：unresolved 且零删除", async () => {
  const fakeClient = {
    async getDirList() { return [{ n: "VERIFY-E2E.mp4", fid: "91", pc: "pcOnce", fc: "1" }]; },
    async deleteFile(ids) { (this.batches = this.batches || []).push(ids); return true; },
  };
  const ctx = makeServer({ fakeClient });
  const filePath = path.join(ctx.outDir, "legacy.strm");
  seedRecord(ctx.server, filePath, {
    mapping_id: "once:900",
    name: "VERIFY-E2E.mp4",
    pickcode: "pcOnce",
    cloud_dir: "/媒体库/_verify_e2e",
    cloud_path: "/媒体库/_verify_e2e/VERIFY-E2E.mp4",
    source_cid: "900",
  });
  const entry = ctx.server._getStrmRecords()["once:900:legacy.strm"];
  const result = await ctx.watcher._deleteTrackedEntry(filePath, entry, ctx.store.getConfig(), { confirmed: true });
  assert.equal(result, "unresolved", "缺坐标时按原逻辑只记录、不删");
  assert.equal(fakeClient.batches, undefined, "绝不调用 deleteFile");
});

test("OC3 正常映射仍优先走映射（记录里的坐标即使错也不影响）", async () => {
  const fakeClient = {
    async getDirList(cid) {
      if (String(cid) === "1") return [{ n: "D1", fid: "2", fc: "0" }];
      if (String(cid) === "2") return [{ n: "a.mkv", fid: "9", pc: "pc1", fc: "1" }];
      return [];
    },
    async deleteFile(ids) { (this.batches = this.batches || []).push(ids); return true; },
  };
  const ctx = makeServer({ fakeClient });
  const filePath = path.join(ctx.outDir, "a.strm");
  seedRecord(ctx.server, filePath, {
    cloud_dir: "/Media/D1",
    cloud_path: "/Media/D1/a.mkv",
    source_cid: "999",                  // 故意错：映射存在时应被忽略
    source_path: "/Wrong/Path",         // 故意错：映射存在时应被忽略
  });
  const entry = ctx.server._getStrmRecords()["m1:a.strm"];
  const result = await ctx.watcher._deleteTrackedEntry(filePath, entry, ctx.store.getConfig(), { confirmed: true });
  assert.equal(result, "deleted");
  assert.deepEqual((fakeClient.batches || [])[0], ["9"], "映射解析出的媒体 ID");
});

test("P115-2 陈旧 pending（试过、未 armed）超保留期会被清掉，armed 的保留", () => {
  const { DeleteIntentLedger } = require("../fnos/app/server/intent-ledger");
  const fs2 = require("node:fs");
  const os2 = require("node:os");
  const path2 = require("node:path");
  const dir = fs2.mkdtempSync(path2.join(os2.tmpdir(), "p115-p1152-"));
  const old = Date.now() - 3 * 24 * 3600 * 1000;
  const file = path2.join(dir, "strm_delete_intents.json");
  fs2.writeFileSync(file, JSON.stringify({ entries: {
    "k:stale": { path: "/tmp/stale.mkv", state: "pending", attempts: 2, armed: false, recorded_at: old, updated_at: old },
    "k:armed": { path: "/tmp/armed.mkv", state: "pending", attempts: 2, armed: true, recorded_at: old, updated_at: old },
  } }));
  const ledger = new DeleteIntentLedger({ dataDir: dir, retentionDays: 1, maxEntries: 100 });
  ledger.prune();
  const after = JSON.parse(fs2.readFileSync(file, "utf8"));
  const keys = Object.keys(after.entries || {});
  assert.equal(keys.some((k) => k.includes("stale")), false, "陈旧 pending 应被清掉");
  assert.equal(keys.some((k) => k.includes("armed")), true, "armed 的不能被清");
  fs2.rmSync(dir, { recursive: true, force: true });
});
