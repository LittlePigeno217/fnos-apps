"use strict";

/**
 * 查重处理队列：状态映射与「台账为准」。
 *
 * 覆盖：
 *  Q1 台账 deleted → done_both（哪怕审计快照是 pending）
 *  Q2 台账 pending + 墓碑 pending → waiting_cloud（活跃）
 *  Q3 审计 pending 但台账无记录 → unknown（不得显示处理中/完成）
 *  Q4 仅删本地（cloud=n/a） → done_local
 *  Q5 审计失败 → failed + 原因
 *  Q6 内存打点：queued / deleting_local 为活跃，结束后失败进历史
 *
 * 运行：node --test tests/dup-queue.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store.js");
const { Server } = require("../fnos/app/server/server.js");

const DIRS = [];
test.after(() => {
  for (const dir of DIRS) { try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ } }
});

function fixture() {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-dupqueue-")));
  DIRS.push(dir);
  return { dir, server: new Server(new Store(dir)) };
}

function writeAudit(dir, entries) {
  fs.writeFileSync(
    path.join(dir, "dup_audit.ndjson"),
    entries.map((entry) => JSON.stringify({
      at: new Date().toISOString(), action: "execute", ok: true, deleted: "unlinked", ...entry,
    })).join("\n") + "\n"
  );
}

function seedIntent(server, filePath, state, lastError) {
  server._intents().record(filePath, {}, { source: "watch" });
  if (state !== "pending") server._intents().mark(filePath, state, { last_error: lastError || "" });
}

function writeTombstone(dir, filePath, state) {
  fs.writeFileSync(
    path.join(dir, "strm_delete_tombstones.json"),
    JSON.stringify({ [filePath]: { path: filePath, state } })
  );
}

test("Q1 台账 deleted 覆盖审计 pending：完成（本地+云端已删）", async () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "A.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  seedIntent(server, file, "deleted");
  const r = await server.dupQueue();
  assert.equal(r.success, true);
  assert.equal(r.data.active, false);
  assert.equal(r.data.items.length, 0);
  assert.equal(r.data.history[0].state, "done_both");
  assert.match(r.data.history[0].text, /完成（本地\+云端已删）/);
});

test("Q2 台账 pending + 墓碑 pending：活跃项「等待云端删除…」", async () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "B.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  seedIntent(server, file, "pending");
  writeTombstone(dir, file, "pending");
  const r = await server.dupQueue();
  assert.equal(r.data.active, true);
  assert.equal(r.data.items.length, 1);
  assert.equal(r.data.items[0].state, "waiting_cloud");
  assert.match(r.data.items[0].text, /等待云端删除/);
});

test("Q3 审计 pending 但台账无记录：unknown，绝不显示完成/处理中", async () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "C.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  const r = await server.dupQueue();
  assert.equal(r.data.active, false);
  assert.equal(r.data.items.length, 0);
  assert.equal(r.data.history[0].state, "unknown");
  assert.notEqual(r.data.history[0].state, "done_both");
  assert.match(r.data.history[0].text, /状态未知/);
});

test("Q4 仅删本地：完成（仅删本地）", async () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "D.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "n/a", reason: "缺少唯一的云端坐标，仅移除本地文件" }]);
  const r = await server.dupQueue();
  assert.equal(r.data.history[0].state, "done_local");
  assert.match(r.data.history[0].text, /完成（仅删本地）/);
});

test("Q5 审计失败：failed + 原因（并脱敏 URL）", async () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "E.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", ok: false, deleted: undefined, cloud: "n/a", error: "文件状态已变化 https://x/y" }]);
  const r = await server.dupQueue();
  assert.equal(r.data.history[0].state, "failed");
  assert.match(r.data.history[0].text, /失败：文件状态已变化/);
  assert.doesNotMatch(r.data.history[0].text, /https:\/\//);
});

test("Q6 内存打点：queued/deleting_local 活跃，结束后失败进历史", async () => {
  const { server } = fixture();
  const a = "/tmp/queue-a.strm", b = "/tmp/queue-b.strm";
  server._dupQueueBegin([{ path: a, groupKey: "g1" }, { path: b, groupKey: "g1" }]);
  let snap = await server.dupQueue();
  assert.equal(snap.data.active, true);
  assert.deepEqual(snap.data.items.map((x) => x.state), ["queued", "queued"]);
  server._dupQueueMark(a, "deleting_local");
  snap = await server.dupQueue();
  assert.equal(snap.data.items.find((x) => x.path === a).state, "deleting_local");
  server._dupQueueSettle({ path: a, ok: false, cloud: "n/a", reason: "文件状态已变化" });
  server._dupQueueEnd();
  snap = await server.dupQueue();
  assert.equal(snap.data.active, false);
  assert.equal(snap.data.history.find((x) => x.path === a).state, "failed");
  assert.match(snap.data.history.find((x) => x.path === a).text, /失败：文件状态已变化/);
});

test("Q7 历史最多 20 条，且同路径多次执行只保留最新", async () => {
  const { dir, server } = fixture();
  const entries = [];
  for (let i = 0; i < 30; i += 1) entries.push({ path: path.join(dir, `f${i}.strm`), groupKey: "g", cloud: "n/a" });
  entries.push({ path: path.join(dir, "f0.strm"), groupKey: "g", cloud: "n/a", reason: "第二次" });
  writeAudit(dir, entries);
  const r = await server.dupQueue();
  assert.equal(r.data.history.length, 20);
  const first = r.data.history.find((x) => x.path.endsWith("f0.strm"));
  assert.match(first.text, /第二次/);
});
