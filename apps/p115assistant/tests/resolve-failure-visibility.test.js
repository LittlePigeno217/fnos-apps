"use strict";

/**
 * P0-5：网盘坐标解析失败必须「可见」且「能拦住重建」。
 *
 * 1.5.0 的现场故障：用户删了 .strm → 反向删除 watcher 解析不出网盘坐标 →
 * 只打一条 WARN 就 return → 于是同时出现三个现象：
 *   a) 网盘文件没删（根本没走到删除）；
 *   b) strm_delete_tombstones.json 是空对象（跳过时不写墓碑）；
 *   c) 过了一会儿同步把 .strm 又建回来（重建判定不知道用户删过）。
 *
 * 本文件守住修复后的三条契约：
 *   ① 不产生网盘删除调用（解析不出就绝不猜）；
 *   ② 不重建 .strm（解析失败也落一条 unresolved 意图，重建判定一票否决）；
 *   ③ 状态可查可见（resolve_failures 计数 + by_reason + recents + 日志）。
 *
 * 运行：node --test tests/resolve-failure-visibility.test.js
 * 约束：不连 115、不读凭据、不启动服务；网盘交互全部由 fake client 顶替。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const LIVE = [];
test.after(() => {
  for (const item of LIVE) {
    try { item.watcher.stop(); } catch { /* 忽略 */ }
    try { if (item.server._intentSweepTimer) clearTimeout(item.server._intentSweepTimer); } catch { /* 忽略 */ }
  }
});

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p05-"));
}

/** 网盘 /Media 下有 a.mkv(pc1)；输出目录 outDir。 */
function makeServer() {
  const dir = tempDir();
  const outDir = path.join(dir, "out");
  fs.mkdirSync(outDir, { recursive: true });
  const store = new Store(dir);
  store.updateConfig({
    strm_reverse_delete: false,
    strm_mappings: [{
      id: "m1", name: "m1", enabled: true,
      source_cid: "1", source_path: "/Media", target_dir: outDir,
    }],
    upload_media_extensions: ".mkv,.mp4",
    upload_generate_strm: true,
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  const calls = { list: 0, del: 0, deleted: [] };
  const fake = {
    async getDirList() {
      calls.list += 1;
      return [
        { fid: "9", fn: "a.mkv", pc: "pc1", fc: "1" },
        { fid: "10", fn: "b.mkv", pc: "pc9", fc: "1" },
      ];
    },
    async deleteFile(ids) {
      calls.del += 1;
      calls.deleted.push(ids);
      return true;
    },
  };
  server._getClient = () => fake;
  const watcher = server._strmDeleteWatcher;
  LIVE.push({ server, watcher });
  return { dir, outDir, store, server, watcher, calls, fake };
}

function enableReverseDelete(server) {
  server._strmReverseDeleteLast = false;
  server.store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();
}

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

function seedSnapshot(watcher, filePath, extra) {
  const snapshot = watcher._ensureSnapshot();
  const seenAt = (watcher._baselineAt || 0) + 1;
  snapshot[filePath] = {
    path: filePath,
    mapping_id: "m1",
    name: "a.mkv",
    pickcode: "pc1",
    cloud_dir: "/Media",
    cloud_path: "/Media/a.mkv",
    source_cid: "1",
    target_dir: path.dirname(filePath),
    size: 100,
    mtime: 1,
    first_seen: seenAt,
    seen_at: seenAt,
    ...(extra || {}),
  };
  watcher._saveSnapshot();
  return snapshot;
}

// ───────────────────── ① 事件级：本地无任何记录 ─────────────────────

test("P0-5-E1：无本地记录（no_local_record）→ 不调网盘、落 unresolved 意图、阻止重建", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "orphan.strm");
  // 内容缺 pickcode/file_name：连内容解析也失败，等价于 1.5.0 现场里的「无账本老文件」
  fs.writeFileSync(file, "http://127.0.0.1:3667/play?file_name=orphan.mkv\n");
  enableReverseDelete(server);

  fs.unlinkSync(file);
  watcher._handleSettledPath(file);

  // ① 不产生网盘删除调用（连列表都不查）
  assert.equal(calls.del, 0, "解析失败绝不能调用 deleteFile");
  assert.equal(calls.list, 0, "解析失败不应去云上猜目录");

  // ③ 状态可查可见
  const status = watcher.status();
  const failures = status.intents.resolve_failures;
  assert.equal(failures.total, 1);
  assert.equal(failures.by_reason.no_local_record, 1);
  assert.equal(failures.recent.length, 1);
  assert.equal(failures.recent[0].path, path.resolve(file));
  assert.equal(failures.recent[0].source, "watch");

  // 台账留的是 unresolved（不是 deleted/absent），并且被保留而不是被清掉
  const entry = server._intents().get(file);
  assert.ok(entry, "解析失败必须落一条意图");
  assert.equal(entry.state, "unresolved");

  // ② 阻止重建
  assert.equal(server._projectionBlocked(file), true);
});

// ───────────────────── ② 扫描级：快照条目本身就是 unresolved ─────────────────────

test("P0-5-E2：扫描级 unresolved → 不自动删、落 unresolved 意图、阻止重建", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file, { pickcode: "", name: "", cloud_dir: "", cloud_path: "" });
  enableReverseDelete(server);
  seedSnapshot(watcher, file, { pickcode: "", name: "", cloud_dir: "", cloud_path: "", unresolved: true });
  fs.writeFileSync(file, "http://127.0.0.1:3667/play?file_name=a.mkv\n");
  fs.unlinkSync(file);

  await watcher._tick();
  await watcher._tick();

  assert.equal(calls.del, 0, "扫描级解析失败不得删除网盘");

  const entry = server._intents().get(file);
  assert.ok(entry, "扫描级解析失败也要落意图");
  assert.equal(entry.state, "unresolved");
  assert.equal(server._projectionBlocked(file), true);

  const failures = watcher.status().intents.resolve_failures;
  assert.ok(failures.total >= 1);
  assert.ok(
    failures.by_reason.scan_unresolved >= 1 || failures.by_reason.missing_coords >= 1,
    `原因应可分类，实际：${JSON.stringify(failures.by_reason)}`
  );
  // 解析失败不产生墓碑（墓碑只给能执行的删除），但状态必须可查
  const tombstones = watcher._ensureTombstones();
  assert.equal(Object.keys(tombstones).length, 0);
});

// ───────────────────── ③ 执行阶段：坐标不全 → unresolved ─────────────────────

test("P0-5-delete：缺 cloud_dir 的坐标 → deleteFile 0 次、状态 unresolved 且原因可见", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  // 有 pickcode/name 但没有 cloud_dir：扫描能确认缺失，执行阶段解析不出云上位置
  seedRecord(server, file, { cloud_dir: "", cloud_path: "" });
  enableReverseDelete(server);
  seedSnapshot(watcher, file, { cloud_dir: "", cloud_path: "" });
  fs.writeFileSync(file, "http://127.0.0.1:3667/play?pickcode=pc1&file_name=a.mkv\n");
  fs.unlinkSync(file);

  await watcher._tick();
  await watcher._tick();

  // 扫描级缺失 → 进待确认（不自动执行）
  const pending = watcher.pendingConfirmList(50);
  assert.equal(pending.items.length, 1, "扫描级缺失应进待确认列表");

  // 用户指名确认 → 走到执行阶段，解析不出坐标
  const summary = await watcher.retryPending([file]);
  assert.equal(calls.del, 0, "缺 cloud_dir 绝不能调用 deleteFile");
  assert.equal(summary.deleted, 0);

  const entry = server._intents().get(file);
  assert.ok(entry);
  assert.equal(entry.state, "unresolved");

  const failures = watcher.status().intents.resolve_failures;
  assert.equal(failures.by_reason.cloud_dir_missing, 1);
  assert.equal(server._projectionBlocked(file), true);

  // 失败不静默：日志页签能看到（recordLog 进内存环，scope=STRM）
  const logs = server.getLogs ? server.getLogs() : null;
  if (Array.isArray(logs)) {
    const hit = logs.some((item) => String((item && item.message) || "").includes("网盘坐标解析失败"));
    assert.ok(hit, "解析失败必须写进日志页签");
  }
});

// ───────────────────── ④ 阻止重建的对照实验 ─────────────────────

test("P0-5-rebuild：有 unresolved 意图 → 同步不重建；撤销意图后同一路径正常生成", async () => {
  const { outDir, server, watcher, fake } = makeServer();
  const file = path.join(outDir, "a.strm");
  const mapping = server.store.getConfig().strm_mappings[0];

  // 先制造一条解析失败意图（等价于用户删过、但坐标没解析出来）
  server._recordDeleteIntent(file, { path: file }, "watch-unresolved");
  server._markDeleteIntent(file, "unresolved", { last_error: "网盘坐标解析失败：no_local_record" });
  assert.equal(server._projectionBlocked(file), true);

  await server._runStrmMapping(fake, mapping, "1", outDir, "http://127.0.0.1:3667", false, new Set([".mkv"]), null);
  assert.equal(fs.existsSync(file), false, "有意图时不得重建 .strm");

  // 撤销意图 → 同一路径必须能正常生成（证明拦截来自意图，而不是同步本身坏了）
  server._reviveDeleteIntent(file);
  assert.equal(server._projectionBlocked(file), false);
  await server._runStrmMapping(fake, mapping, "1", outDir, "http://127.0.0.1:3667", false, new Set([".mkv"]), null);
  assert.equal(fs.existsSync(file), true, "撤销意图后应恢复生成");
});

// ───────────────────── ⑤ 恢复：文件放回即撤销意图 ─────────────────────

test("P0-5-revive：unresolved 意图在文件放回后被撤销，不会永久否决重建", async () => {
  const { outDir, server, watcher } = makeServer();
  const file = path.join(outDir, "orphan.strm");
  enableReverseDelete(server);

  fs.writeFileSync(file, "http://127.0.0.1:3667/play?file_name=orphan.mkv\n");
  fs.unlinkSync(file);
  watcher._handleSettledPath(file);
  assert.equal(server._intents().get(file).state, "unresolved");

  // 用户把 .strm 放回来
  fs.writeFileSync(file, "http://127.0.0.1:3667/play?file_name=orphan.mkv\n");
  const revived = server._reviveResolveFailedIfRestored();
  assert.equal(revived, 1);
  assert.equal(server._intents().get(file), null);
  assert.equal(server._projectionBlocked(file), false);
});

// ───────────────────── ⑥ 去重：同一路径不刷屏 ─────────────────────

test("P0-5-dedupe：同一路径同一原因只计一条，occurrences 累加", () => {
  const { outDir, server } = makeServer();
  const file = path.join(outDir, "dup.strm");
  for (let i = 0; i < 5; i += 1) {
    server._noteResolveFailure(file, "no_local_record", null, "watch");
  }
  const failures = server._resolveFailureStatus();
  assert.equal(failures.total, 1, "去重后的路径数应为 1");
  assert.equal(failures.by_reason.no_local_record, 1);
  assert.equal(failures.recent[0].occurrences, 5);
});
