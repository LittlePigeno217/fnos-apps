
"use strict";

/**
 * 台账 -> cloud 状态映射（dup_cloud_status 用），以及 dup_audit 下线后的行为。
 *
 * 覆盖：
 *  A1 台账 deleted -> done
 *  A2 台账无该路径 + 原值 pending -> unknown（避免永久“处理中”）
 *  A3 台账 pending + 墓碑 pending_confirm -> 仍为 pending（带墓碑 reason）
 *  A4 台账无该路径 + 原值 n/a -> 保持原值（终态快照可信）
 *  A5 台账 pending 但无墓碑 -> unknown（开关关闭/未建任务）
 *  A6 dup_cloud_status 原有映射行为不变，且坏台账只读不改名
 *  A7 dup_audit 已下线：路由表无该条，Server 上也没有该 handler
 *
 * 运行：node --test tests/dup-audit-ledger.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store.js");
const { Server } = require("../fnos/app/server/server.js");

const MAIN_JS = path.join(__dirname, "..", "fnos", "app", "server", "main.js");

const DIRS = [];
test.after(() => {
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function fixture() {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-dupcloud-")));
  DIRS.push(dir);
  return { dir, server: new Server(new Store(dir)) };
}

function seedIntent(server, filePath, state, lastError) {
  server._intents().record(filePath, {}, { source: "watch" });
  if (state !== "pending") server._intents().mark(filePath, state, { last_error: lastError || "" });
}

function writeTombstone(dir, filePath, state, lastError) {
  fs.writeFileSync(path.join(dir, "strm_delete_tombstones.json"), JSON.stringify({
    [filePath]: { path: filePath, state, last_error: lastError || "" },
  }));
}

function mapWith(server, filePath, fallback) {
  const snap = server._dupIntentSnapshot();
  return server._dupCloudFromLedger(filePath, snap.intents, snap.tombstones, fallback);
}

test("A1 台账 deleted -> done 且不带 reason", () => {
  const { server } = fixture();
  const file = path.join(server.store.dir, "A.strm");
  seedIntent(server, file, "deleted");
  const row = mapWith(server, file, "pending");
  assert.equal(row.cloud, "done");
  assert.equal(row.reason, undefined, "done 不得残留 reason");
});

test("A2 台账无记录 + 原值 pending -> unknown", () => {
  const { server } = fixture();
  const file = path.join(server.store.dir, "B.strm");
  const row = mapWith(server, file, "pending");
  assert.equal(row.cloud, "unknown");
  assert.match(row.reason, /未找到删除意图/);
});

test("A3 台账 pending + 墓碑 pending_confirm -> 仍为 pending 并带墓碑原因", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "C.strm");
  seedIntent(server, file, "pending");
  writeTombstone(dir, file, "pending_confirm", "需人工确认");
  const row = mapWith(server, file, "pending");
  assert.equal(row.cloud, "pending");
  assert.equal(row.reason, "需人工确认");
});

test("A4 台账无记录 + 原值 n/a -> 保持原值（不误降级）", () => {
  const { server } = fixture();
  const file = path.join(server.store.dir, "D.strm");
  const row = mapWith(server, file, "n/a");
  assert.equal(row.cloud, "n/a");
});

test("A5 台账 pending 但无墓碑 -> unknown（说明原因）", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "E.strm");
  seedIntent(server, file, "pending");
  const row = mapWith(server, file, "pending");
  assert.equal(row.cloud, "unknown");
  assert.match(row.reason, /未建立网盘任务|没有网盘删除任务|联动删网盘已关闭/);
});

test("A6 dup_cloud_status 原有映射不变，坏台账只读不改名", () => {
  const { dir, server } = fixture();
  const a = path.join(dir, "a.strm"), b = path.join(dir, "b.strm");
  const c = path.join(dir, "c.strm"), d = path.join(dir, "d.strm");
  const intent = JSON.stringify({ entries: {
    [a]: { state: "deleted" }, [b]: { state: "pending" }, [c]: { state: "unresolved", last_error: "坐标不足" },
  } });
  const tomb = JSON.stringify({ [b]: { state: "pending_confirm", last_error: "需人工确认" } });
  fs.writeFileSync(path.join(dir, "strm_delete_intents.json"), intent);
  fs.writeFileSync(path.join(dir, "strm_delete_tombstones.json"), tomb);
  assert.deepEqual(server.dupCloudStatus({ paths: [a, b, c, d] }).data.items, [
    { path: a, cloud: "done" },
    { path: b, cloud: "pending", reason: "需人工确认" },
    { path: c, cloud: "failed", reason: "坐标不足" },
    { path: d, cloud: "unknown" },
  ]);
  fs.writeFileSync(path.join(dir, "strm_delete_intents.json"), "{bad");
  const entries = fs.readdirSync(dir).sort();
  assert.deepEqual(server.dupCloudStatus({ paths: [a] }).data.items, [{ path: a, cloud: "unknown" }]);
  assert.deepEqual(fs.readdirSync(dir).sort(), entries);
  assert.equal(fs.readFileSync(path.join(dir, "strm_delete_intents.json"), "utf8"), "{bad");
});

test("A7 dup_audit 已下线：路由表无该条，Server 无该 handler", () => {
  const main = fs.readFileSync(MAIN_JS, "utf8");
  assert.doesNotMatch(main, /"dup_audit"/, "main.js 路由表不得再注册 dup_audit");
  const { server } = fixture();
  assert.equal(typeof server.dupAudit, "undefined", "Server 上不得再有 dupAudit handler");
  assert.equal(typeof server._dupAuditEntries, "function", "审计读取仍保留给处理队列");
});
