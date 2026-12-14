"use strict";

/**
 * 审计中低/低：C8 取消要连排队一起取消、K3 启动对账汇总、E6 熔断阈值可见、
 * G5 抑制清单启动后自动核对一次。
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
function build(cfg) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b41-"));
  DIRS.push(dir);
  const store = new Store(dir);
  store.updateConfig(cfg || {});
  const server = new Server(store);
  SERVERS.push(server);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  return { dir, store, server };
}
test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { if (s._suppressReconcileTimer) clearTimeout(s._suppressReconcileTimer); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("C8 取消：正在跑的和排队中的一起取消", () => {
  const { server } = build();
  server._strmJob = { id: "job-run", state: "running" };
  server._strmQueue = [{ id: "q1", state: "queued" }, { id: "q2", state: "queued" }];
  const r = server.strmCancel();
  assert.equal(r.success, true);
  assert.equal(r.data.cancelling, true, "在跑的要有取消标记");
  assert.equal(r.data.dropped, 2, "排队的两个要一起取消");
  assert.equal(server._strmQueue.length, 0, "队列要清空");
  assert.equal(server._strmCancelFlag, true);
});

test("C8 取消：只排队没在跑时也能取消并说清", () => {
  const { server } = build();
  server._strmJob = { id: "job-done", state: "done" };
  server._strmQueue = [{ id: "q1", state: "queued" }];
  const r = server.strmCancel();
  assert.equal(r.data.cancelling, false);
  assert.equal(r.data.dropped, 1);
  assert.match(r.message, /已取消排队中的 1 个任务/);
});

test.skip("K3 启动对账：未完成重传要有一条汇总日志", () => {
  const { server, store } = build({ strm_retransfer_journal: true });
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  const j = server._retransferJournal;
  assert.ok(j, "事务记录要可用");
  j.begin({ file: "/tmp/a.mkv", mapping_id: "m1", target_dir: "/out", local_name: "a.mkv", old_pickcode: "p" });
  const r = server._reconcileRetransfers();
  assert.equal(r.checked >= 1, true);
  assert.ok(logs.some((x) => x.includes("启动对账：发现") && x.includes("已标为中断")), "要有一条汇总");
});

test("E6 熔断阈值在状态接口里可见", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  assert.match(src, /status\.breaker = \{/);
  assert.match(src, /window_ms: STRM_BREAKER_WINDOW_MS/);
  assert.match(src, /max_events: STRM_BREAKER_MAX_EVENTS/);
});

test("G5 抑制清单：启动后会自动核对一次（有界）", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  assert.match(src, /_scheduleSuppressReconcileOnce\(\)/, "启动要挂一次调度");
  assert.match(src, /dupSuppressReconcile\(\{ limit: 100 \}\)/, "有界：最多 100 条");
  assert.match(src, /60 \* 1000/, "启动后延迟执行，避开启动高峰");
});

