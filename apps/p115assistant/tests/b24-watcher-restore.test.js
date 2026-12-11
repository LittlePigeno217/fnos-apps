"use strict";

/**
 * 重启后上传监听自动恢复 + 界面只说真话。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
const SERVERS = [];

function makeServer(opts) {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-watchrestore-"));
  DIRS.push(d);
  const src = path.join(d, "link");
  fs.mkdirSync(src, { recursive: true });
  const store = new Store(d);
  store.updateConfig({
    enabled: (opts && opts.enabled) !== false,
    upload_mappings: [{ id: "u1", name: "库", enabled: true, source: src, target_cid: "42" }],
  });
  const server = new Server(store);
  SERVERS.push(server);
  // 用假 watcher：可控地「启动失败 / 启动成功 / 被外部停掉」
  const fake = {
    running: false,
    startCalls: 0,
    failNext: false,
    start() {
      this.startCalls += 1;
      if (this.failNext) { throw new Error("本地目录还没挂上"); }
      this.running = true;
    },
    stop() { this.running = false; },
    status() { return { running: this.running, mappings: [] }; },
  };
  server._fileWatcher = fake;
  return { server, store, fake, src };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._clearWatchRetry && s._clearWatchRetry(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("启动：总开关开着 + 有有效配对 → 自动恢复监听", () => {
  const { server, fake } = makeServer();
  server._syncWatcher();
  assert.equal(fake.startCalls, 1, "启动时应主动拉起监听");
  assert.equal(fake.running, true);
  assert.equal(server.store.getConfig().watch_enabled, true);
  server._clearWatchRetry();
});

test("启动失败（目录还没就绪）→ 记 WARN、排重试、状态如实显示未监听", () => {
  const { server, store, fake } = makeServer();
  fake.failNext = true;
  server._syncWatcher();
  assert.equal(fake.running, false, "启动失败就该是没跑");
  assert.equal(store.getConfig().watch_enabled, false, "配置里的兼容字段要写真实状态");
  assert.ok(server._watchRetryTimer, "要排一个重试定时器");
  const st = server.watcherStatus().data;
  assert.equal(st.enabled, false, "界面看的 enabled 必须是真实运行态");
  assert.equal(st.running, false);
  assert.equal(st.wanted, true, "想监听但没跑起来要能看出来");
  server._clearWatchRetry();
});

test("重试成功：恢复监听并写回真实状态", () => {
  const { server, store, fake } = makeServer();
  fake.failNext = true;
  server._syncWatcher();
  assert.equal(fake.running, false);
  fake.failNext = false;
  server._syncWatcher();   // 下一次同步（含重试定时器里的那一次）
  assert.equal(fake.running, true, "条件恢复后应自动起来");
  assert.equal(store.getConfig().watch_enabled, true);
  assert.equal(server._watchRetryTimer, null, "起来了就把定时器收掉");
});

test("被外部停掉：状态立刻变未监听，不被配置字段骗成「监听中」", () => {
  const { server, store, fake } = makeServer();
  server._syncWatcher();
  assert.equal(fake.running, true);
  fake.running = false;   // 模拟崩溃/被停
  const st = server.watcherStatus().data;
  assert.equal(st.running, false);
  assert.equal(st.enabled, false, "enabled 必须同源真实状态");
  server._clearWatchRetry();
});

test("总开关关掉 / 没有配对 → 不启动监听", () => {
  const offCase = makeServer({ enabled: false });
  offCase.server._syncWatcher();
  assert.equal(offCase.fake.startCalls, 0, "关着就不该启动");
  assert.ok(!offCase.server._watchRetryTimer, "不该排重试定时器");
  const store2 = new Store(offCase.server.store.dir);
  store2.updateConfig({ enabled: true, upload_mappings: [] });
  offCase.server._syncWatcher();
  assert.equal(offCase.fake.startCalls, 0, "没有有效配对也不启动");
  offCase.server._clearWatchRetry();
});

test("界面只读 running，不再用配置里的想监听与否", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.match(html, /watchRunning = !!d\.running/, "顶部状态读 running");
  assert.match(html, /watchRunning \? `● 监听中/, "文案由 running 决定");
});

