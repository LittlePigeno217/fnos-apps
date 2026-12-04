"use strict";

/**
 * 记录模型开关配置化：env 或 config 任一为 true 即开启。
 *
 *   S1 默认配置 → 关闭，records 回落旧源
 *   S2 config=true → 开启
 *   S3 env=true + config=false → 仍开启（env 优先）
 *   S4 非法值（"yes"/1/null）→ 关闭且不抛
 *
 * 运行：node --test tests/records-sink-config.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const recordModel = require("../fnos/app/server/record-model");

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-sink-cfg-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function withEnv(value, fn) {
  const old = process.env.P115_RECORDS_SINK;
  if (value === undefined) delete process.env.P115_RECORDS_SINK;
  else process.env.P115_RECORDS_SINK = value;
  try {
    return fn();
  } finally {
    if (old === undefined) delete process.env.P115_RECORDS_SINK;
    else process.env.P115_RECORDS_SINK = old;
  }
}

function makeServer(dir) {
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

test("S1 默认配置关闭，records 回落旧源", () => {
  withEnv(undefined, () => {
    const dir = tempDir("s1");
    const store = new Store(dir);
    fs.writeFileSync(store.historyFilePath(), JSON.stringify([
      { ts: Date.now(), type: "upload", title: "旧记录", detail: "旧源", ok: true },
    ]));
    const server = makeServer(dir);
    assert.equal(server._recordsSink, null);
    assert.equal(server._recordsSinkEnabled, false);
    const res = server.records({ scope: "task" });
    assert.equal(res.success, true);
    assert.equal(res.data.items.length, 1);
    assert.equal(res.data.items[0].id, "legacy-h-0");
  });
});

test("S2 config records_sink_enabled=true 时开启", () => {
  withEnv(undefined, () => {
    const dir = tempDir("s2");
    const store = new Store(dir);
    store.updateConfig({ records_sink_enabled: true });
    const server = makeServer(dir);
    assert.ok(server._recordsSink, "config=true 必须初始化 sink");
    assert.equal(server._recordsSinkEnabled, true);
    assert.equal(server._ensureRecordsMigrated(), true);
    assert.equal(fs.existsSync(path.join(dir, "records.ndjson")), true);
  });
});

test("S3 env=true + config=false 仍开启（env 优先）", () => {
  withEnv("1", () => {
    const dir = tempDir("s3");
    const store = new Store(dir);
    store.updateConfig({ records_sink_enabled: false });
    const server = makeServer(dir);
    assert.ok(server._recordsSink, "env=true 必须开启");
    assert.equal(server._recordsSinkEnabled, true);
  });
});

test("S4 非法配置值视为关闭且不抛", () => {
  withEnv(undefined, () => {
    for (const [i, value] of ["yes", 1, null, "true"].entries()) {
      const dir = tempDir("s4-" + i);
      const store = new Store(dir);
      store.updateConfig({ records_sink_enabled: value });
      let server;
      assert.doesNotThrow(() => { server = makeServer(dir); });
      assert.equal(server._recordsSink, null, "value=" + String(value));
      assert.equal(server._recordsSinkEnabled, false);
      assert.equal(recordModel.isSinkEnabled(process.env), false);
    }
  });
});

test("S5 getConfig 抛异常：启动不中断，sink 关闭并回落旧源", () => {
  withEnv(undefined, () => {
    const dir = tempDir("s5");
    const store = new Store(dir);
    fs.writeFileSync(store.historyFilePath(), JSON.stringify([
      { ts: Date.now(), type: "upload", title: "旧记录", detail: "旧源", ok: true },
    ]));
    store.getConfig = () => { throw new Error("config boom"); };

    let server;
    assert.doesNotThrow(() => { server = new Server(store); });
    LIVE.push(server);
    assert.equal(server._recordsSink, null);
    assert.equal(server._recordsSinkEnabled, false);
    const res = server.records({ scope: "task" });
    assert.equal(res.success, true);
    assert.equal(res.data.items[0].id, "legacy-h-0");
  });
});
