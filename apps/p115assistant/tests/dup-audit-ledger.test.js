"use strict";

/**
 * dup_audit 的 cloud 校正：一律以意图台账真实状态为准（不再沿用执行瞬间快照）。
 *
 * 覆盖：
 *  A1 台账 deleted → done，且清空 reason
 *  A2 台账无该路径 + 原值 pending → unknown（避免永久“处理中”）
 *  A3 台账 pending + 墓碑 pending_confirm → 仍为 pending（带墓碑 reason）
 *  A4 path 为空的历史条目（抑制清单清空）不受影响
 *  A5 台账 pending 但无墓碑 → unknown（开关关闭/未建任务）
 *  A6 dupCloudStatus 原有映射行为不变，且坏台账只读不改名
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

const DIRS = [];
test.after(() => {
  for (const dir of DIRS) { try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ } }
});

function fixture() {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-dupaudit-")));
  DIRS.push(dir);
  return { dir, server: new Server(new Store(dir)) };
}

function writeAudit(dir, entries) {
  fs.writeFileSync(path.join(dir, "dup_audit.ndjson"), entries.map((e) => JSON.stringify({
    at: new Date().toISOString(), action: "execute", deleted: "unlinked", ok: true, ...e,
  })).join("\n") + "\n");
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

test("A1 台账 deleted → done 且清空 reason", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "A.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending", reason: "本地已删除，未确认反向删除已排队" }]);
  seedIntent(server, file, "deleted");
  const [row] = server.dupAudit().data.items;
  assert.equal(row.cloud, "done");
  assert.equal(row.reason, undefined, "deleted 后不得残留旧的排队原因");
});

test("A2 台账无记录 + 原值 pending → unknown", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "B.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  const [row] = server.dupAudit().data.items;
  assert.equal(row.cloud, "unknown");
  assert.match(row.reason, /未找到删除意图/);
});

test("A3 台账 pending + 墓碑 pending_confirm → 仍为 pending 并带墓碑原因", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "C.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  seedIntent(server, file, "pending");
  writeTombstone(dir, file, "pending_confirm", "需人工确认");
  const [row] = server.dupAudit().data.items;
  assert.equal(row.cloud, "pending");
  assert.equal(row.reason, "需人工确认");
});

test("A4 path 为空的历史条目原样返回", () => {
  const { dir, server } = fixture();
  writeAudit(dir, [{ path: "", action: "suppress_clear", ok: true, deleted: undefined, cloud: "n/a", cloudDelete: "" }]);
  const [row] = server.dupAudit().data.items;
  assert.equal(row.path, "");
  assert.equal(row.cloud, "n/a");
  assert.equal(row.reason, undefined);
});

test("A5 台账 pending 但无墓碑 → unknown（说明原因）", () => {
  const { dir, server } = fixture();
  const file = path.join(dir, "D.strm");
  writeAudit(dir, [{ path: file, groupKey: "g1", cloud: "pending" }]);
  seedIntent(server, file, "pending");
  const [row] = server.dupAudit().data.items;
  assert.equal(row.cloud, "unknown");
  assert.match(row.reason, /未建立云端任务|没有云端删除任务|反向删除已关闭/);
});

test("A6 dupCloudStatus 原有映射不变，坏台账只读不改名", () => {
  const { dir, server } = fixture();
  const a = path.join(dir, "a.strm"), b = path.join(dir, "b.strm"), c = path.join(dir, "c.strm"), d = path.join(dir, "d.strm");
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
  // 坏文件：只读为 unknown，不得重命名或改写
  fs.writeFileSync(path.join(dir, "strm_delete_intents.json"), "{bad");
  const entries = fs.readdirSync(dir).sort();
  assert.deepEqual(server.dupCloudStatus({ paths: [a] }).data.items, [{ path: a, cloud: "unknown" }]);
  assert.deepEqual(fs.readdirSync(dir).sort(), entries);
  assert.equal(fs.readFileSync(path.join(dir, "strm_delete_intents.json"), "utf8"), "{bad");
});
