"use strict";

/**
 * D13：STRM 反向删除严格区分「事件级」与「扫描级」。
 *
 *   E1（origin=watch，实时 fs 事件）：用户删了 .strm → 自动删云端，恰好一次 deleteFile。
 *   E2（origin=snapshot，轮询扫到磁盘缺失）：**永不自动删云端**，只进待确认列表，
 *      必须用户显式确认（strm_delete_resolve action=confirm）才执行；
 *      或者「放弃并重建」（action=dismiss）撤销意图、下次同步重建 .strm。
 *
 * 运行：node --test tests/d13-e1-e2.test.js
 * 约束：不连 115、不读凭据、不启动服务；云端交互全部由 fake client 顶替。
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
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-d13-"));
}

/** 开启反向删除、映射 m1 输出到 outDir 的实例。云端目录 /Media 下有 a.mkv(pc1) 与 b.mkv(pc9)。 */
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
      // 云目录里同时留着两个媒体：删掉一个不会被判成「目录空」而级联删目录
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
  return { dir, outDir, store, server, watcher, calls };
}

/** 开启开关并建立基准（等价于用户把开关从关拨到开）。 */
function enableReverseDelete(server) {
  server._strmReverseDeleteLast = false;
  server.store.updateConfig({ strm_reverse_delete: true, strm_auto_delete: true, strm_auto_delete_migrated: true });
  server._syncStrmDeleteWatcher();
}

/** 在账本里登记一条"本应用同步出来过"的 .strm。 */
function seedRecord(server, filePath, extra) {
  const records = server._getStrmRecords();
  server._upsertStrmRecord(records, {
    mapping_id: "m1",
    mapping_name: "m1",
    rel: path.relative(path.dirname(filePath), filePath),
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

/** 造一条「基准之后仍在磁盘上出现过」的快照条目（文件随后被外部删掉）。 */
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

// ───────────────────── E2：扫描级缺失不自动删 ─────────────────────

test("D13-E2：扫描发现缺失不进自动队列，deleteFile 调用 0 次", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);

  // 第 1 轮：只累计 miss_count，不建墓碑
  await watcher._tick();
  assert.deepEqual(Object.keys(watcher._ensureTombstones()), [], "首轮缺失不得直接进待确认");
  assert.equal(calls.del, 0, "首轮缺失绝不允许动云端");

  // 第 2 轮：确认缺失 → 进待确认（pending_confirm），仍不执行
  await watcher._tick();
  const tombstones = watcher._ensureTombstones();
  const entry = tombstones[file];
  assert.ok(entry, "连续 2 轮缺失应生成待确认条目");
  assert.equal(entry.state, "pending_confirm");
  assert.equal(entry.origin, "snapshot");
  assert.equal(entry.armed, false, "扫描级条目永不 armed");

  // 再跑几轮自动流程，仍然一个字节都不动
  await watcher._tick();
  await watcher._tick();
  assert.equal(calls.del, 0, "E2 自动流程必须 0 次 deleteFile");
  assert.equal(calls.list, 0, "连云端列举都不该发生");

  const status = watcher.status();
  assert.equal(status.tombstones.pending_confirm, 1, "待确认要能被 status 看见");
  assert.equal(status.tombstones.pending, 0, "待确认不得混进待处理计数");
  assert.equal(status.confirm_queue.total, 1);
  assert.equal(status.confirm_queue.items[0].path, file);
  assert.equal(status.confirm_queue.items[0].reason.includes("扫描"), true);
});

test("D13-E2：瞬时缺失（文件回来）会清零累计，不会被误列入待确认", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);

  await watcher._tick();                       // miss_count = 1
  assert.equal(watcher._ensureSnapshot()[file].miss_count, 1);

  fs.writeFileSync(file, "x");                 // 挂载抖动结束，文件回来
  await watcher._tick();
  assert.equal(
    watcher._ensureSnapshot()[file].miss_count, undefined,
    "文件存在时必须清掉缺失累计（连续语义）"
  );

  fs.unlinkSync(file);                         // 再缺一轮
  await watcher._tick();
  assert.deepEqual(
    Object.keys(watcher._ensureTombstones()), [],
    "间歇缺失累计不得凑成「连续 2 轮」"
  );
  assert.equal(calls.del, 0);
});

test("D13-E2：未挂载/不可读的输出目录不做缺失推断（列表不刷屏）", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "gone.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);

  // 目录整体不可读：模拟挂载点掉线
  fs.rmSync(outDir, { recursive: true, force: true });

  await watcher._tick();
  await watcher._tick();
  assert.deepEqual(Object.keys(watcher._ensureTombstones()), [], "目录不可读时不得生成任何条目");
  assert.equal(watcher.status().confirm_queue.total, 0);
  assert.equal(calls.del, 0);
});

// ───────────────────── E1：事件级仍然自动删，且恰好一次 ─────────────────────

test("D13-E1：实时删除 .strm 仍自动删云端，恰好 1 次 deleteFile", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  fs.writeFileSync(file, "x");
  seedRecord(server, file);
  enableReverseDelete(server);

  await watcher._tick();                       // 建立快照（文件还在）
  fs.unlinkSync(file);                         // 用户在开启状态下删除
  watcher._handleSettledPath(file);
  await new Promise((resolve) => setTimeout(resolve, 150));
  await watcher._tick();                       // 兜底跑一轮（_ticking 时会直接返回）

  assert.equal(calls.del, 1, "事件级删除必须真正执行一次");
  assert.deepEqual(calls.deleted, [["9"]], "删的就是这个 .strm 对应的云端媒体");
  assert.equal(server._intents().get(file).state, "deleted");
  assert.equal(watcher.status().tombstones.pending_confirm, 0, "E1 不得落进待确认");
});

test("D13-E1：E1 与 E2 同时存在时，自动流程只执行 E1", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const e1 = path.join(outDir, "a.strm");
  const e2 = path.join(outDir, "b.strm");
  fs.writeFileSync(e1, "x");
  fs.writeFileSync(e2, "x");
  seedRecord(server, e1);
  seedRecord(server, e2, {
    pickcode: "pc2", name: "b.mkv",
    cloud_path: "/Media/b.mkv", rel: "b.strm",
  });
  enableReverseDelete(server);
  await watcher._tick();

  fs.unlinkSync(e1);
  watcher._handleSettledPath(e1);
  await new Promise((resolve) => setTimeout(resolve, 150));
  await watcher._tick();

  // E2 侧：先让 b.strm 从快照里"消失"两轮（模拟外部清理）
  fs.unlinkSync(e2);
  seedSnapshot(watcher, e2, {
    pickcode: "pc2", name: "b.mkv",
    cloud_path: "/Media/b.mkv", cloud_dir: "/Media",
  });
  await watcher._tick();
  await watcher._tick();

  const pending = watcher.status().tombstones.pending_confirm;
  assert.equal(pending, 1, "b.strm 应只用待确认表达");
  assert.equal(calls.del, 1, "自动流程只该删 E1 那一条");
  assert.equal(server._intents().get(e2).state, "pending", "E2 只记账，未执行");
});

// ───────────────────── 待确认列表的显式处理 ─────────────────────

test("D13-resolve：「立即处理」不碰待确认（不会一个按钮删光）", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);
  await watcher._tick();
  await watcher._tick();
  assert.equal(watcher.status().tombstones.pending_confirm, 1);

  const summary = await watcher.retryPending();   // 无参 = 立即处理
  assert.equal(calls.del, 0, "「立即处理」不得顺手删掉扫描级条目");
  assert.equal(summary.deleted, 0);
  assert.equal(
    watcher.status().tombstones.pending_confirm, 1,
    "待确认条目应原样留在列表里"
  );
});

test("D13-resolve：指名确认后执行，且只执行被确认的那一条", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const a = path.join(outDir, "a.strm");
  const b = path.join(outDir, "b.strm");
  seedRecord(server, a);
  seedRecord(server, b, { pickcode: "pc2", name: "b.mkv", cloud_path: "/Media/b.mkv", rel: "b.strm" });
  enableReverseDelete(server);
  seedSnapshot(watcher, a);
  seedSnapshot(watcher, b, { pickcode: "pc2", name: "b.mkv", cloud_path: "/Media/b.mkv" });
  await watcher._tick();
  await watcher._tick();
  assert.equal(watcher.status().tombstones.pending_confirm, 2);

  const summary = await watcher.retryPending([a]);
  assert.equal(summary.confirmed, 1, "只确认了一条");
  assert.equal(calls.del, 1, "只允许一次 deleteFile");
  assert.equal(watcher.status().tombstones.pending_confirm, 1, "另一条必须还在待确认");
  assert.ok(watcher.tombstoneFor(b), "b 的待确认条目不能被连带执行");
  assert.equal(server._intents().get(a).state, "deleted");
});

test("D13-resolve：放弃并重建 → 撤销意图与台账，deleteFile 仍为 0", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);
  await watcher._tick();
  await watcher._tick();

  assert.equal(server._projectionBlocked(file), true, "待确认期间必须拦住重建");

  const out = watcher.dismissPending([file]);
  assert.equal(out.dismissed, 1);
  assert.equal(watcher.tombstoneFor(file), null, "墓碑应被撤销");
  assert.equal(server._projectionBlocked(file), false, "撤销后才能重建投影");
  assert.equal(
    Object.values(server._getStrmRecords()).filter((r) => r && r.path === file).length,
    0,
    "账本记录应清掉，下次同步才会重新生成"
  );
  assert.equal(calls.del, 0, "放弃不得触碰云端");

  // 放弃之后再跑一轮自动流程，也不应该把它捡回来删掉
  await watcher._tick();
  await watcher._tick();
  assert.equal(calls.del, 0);
});

test("D13-resolve：POST 端点把 confirm/dismiss 正确路由（含参数校验）", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  seedSnapshot(watcher, file);
  await watcher._tick();
  await watcher._tick();

  assert.equal((await server.strmDeleteResolve({ action: "nope", paths: [file] })).success, false);
  assert.equal((await server.strmDeleteResolve({ action: "confirm", paths: [] })).success, false);

  const dismissed = await server.strmDeleteResolve({ action: "dismiss", paths: [file] });
  assert.equal(dismissed.success, true, dismissed.message);
  assert.equal(dismissed.data.dismissed, 1);
  assert.equal(calls.del, 0);

  // 再来一条，走 confirm 分支
  const second = path.join(outDir, "b.strm");
  seedRecord(server, second, { pickcode: "pc2", name: "b.mkv", cloud_path: "/Media/b.mkv", rel: "b.strm" });
  seedSnapshot(watcher, second, { pickcode: "pc2", name: "b.mkv", cloud_path: "/Media/b.mkv" });
  await watcher._tick();
  await watcher._tick();
  const confirmed = await server.strmDeleteResolve({ action: "confirm", paths: [second] });
  assert.equal(confirmed.success, true, confirmed.message);
  assert.equal(confirmed.data.deleted, 1);
  assert.equal(calls.del, 1, "确认后正好删一次");
});

test("D13-兼容：旧版落盘的 origin=snapshot 墓碑一律降级为待确认", async () => {
  const { outDir, server, watcher, calls } = makeServer();
  const file = path.join(outDir, "a.strm");
  seedRecord(server, file);
  enableReverseDelete(server);
  // 模拟旧版写入的可自动执行墓碑（armed=true, state=pending, origin=snapshot）
  watcher._tombstones = {
    [file]: {
      path: file, mapping_id: "m1", name: "a.mkv", pickcode: "pc1",
      cloud_dir: "/Media", cloud_path: "/Media/a.mkv", source_cid: "1",
      target_dir: outDir, ts: Date.now(), state: "pending",
      origin: "snapshot", armed: true, attempts: 0,
      baseline_at: watcher._baselineAt,
    },
  };

  await watcher._tick();
  assert.equal(calls.del, 0, "旧版可执行墓碑必须被降级，不再自动删");
  assert.equal(watcher.status().tombstones.pending_confirm, 1);
  assert.equal(watcher._ensureTombstones()[file].armed, true, "不擅自改字段，只靠判定降级");
});
