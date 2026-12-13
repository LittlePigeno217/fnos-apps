"use strict";

/** 第二批：A 类补 reason_code；B 类只加计数器（状态接口可见）。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const SRC = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");

test("A 类：删除判定链的 reason_code 都已接入", () => {
  for (const code of ["S_STATE_UNREADABLE", "S_SUPPRESS_UNREADABLE", "S_TOMBSTONE_UNREADABLE", "S_INTENT_UNREADABLE", "S_LEDGER_LOOKUP", "S_CLOUD_DELETED_CHECK", "S_SETTLED_HANDLE", "S_TOMBSTONE_SUPPRESS"]) {
    assert.ok(SRC.includes(code), "缺少 " + code);
  }
  assert.ok(SRC.includes('"REVERSE","删除判定"'), "删除判定链归到 REVERSE 类");
});

test("B 类：计数器自增并出现在状态接口", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b54-"));
  const server = new Server(new Store(dir));
  server._probe("snapshot_load");
  server._probe("snapshot_load");
  server._probe("status_config_read");
  const stats = server.probeStats();
  assert.equal(stats.snapshot_load, 2);
  assert.equal(stats.status_config_read, 1);
  const status = server.status();
  assert.ok(status && status.data && status.data.probes, "状态接口要带 probes");
  assert.equal(status.data.probes.snapshot_load, 2);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("探测型 catch 只加计数、不写日志", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b54b-"));
  const server = new Server(new Store(dir));
  const logs = [];
  server.recordLog = (m) => logs.push(String(m));
  server._probe("tombstone_load");
  assert.equal(logs.length, 0, "计数器不应产生日志");
  fs.rmSync(dir, { recursive: true, force: true });
});
