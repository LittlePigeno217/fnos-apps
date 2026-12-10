"use strict";

/**
 * records 兼容：不带 scope 按 log 处理；过期 taskId 过滤成空时回退全部。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function build() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-records-"));
  DIRS.push(root);
  const store = new Store(root);
  const server = new Server(store);
  server.recordLog("第一条测试日志", "INFO", "SYSTEM");
  server.recordLog("第二条测试日志", "WARN", "SYSTEM");
  return { root, server };
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("不带 scope：按运行日志返回，不再硬报错", () => {
  const t = build();
  const r = t.server.records({ limit: 50 });
  assert.equal(r.success, true, r.message);
  assert.ok(Array.isArray(r.data.items), "要返回 items");
  assert.ok(r.data.items.length >= 2, "至少带回刚写的两条");
  assert.ok("prev_cursor" in r.data, "按 log 处理才会返回 prev_cursor");
});

test("非法 scope 仍然报错", () => {
  const t = build();
  const r = t.server.records({ scope: "both" });
  assert.equal(r.success, false);
  assert.match(String(r.message), /记录范围不合法/);
});

test("过期 taskId 把日志筛空时，回退为全部并给出标记", () => {
  const t = build();
  const r = t.server.records({ scope: "log", limit: 50, taskId: "task-does-not-exist" });
  assert.equal(r.success, true, r.message);
  assert.ok(r.data.items.length >= 2, "不能因为 taskId 过期就返回空");
  assert.equal(r.data.task_id_fallback, true, "要标记已回退");
});

test("task scope 不受 taskId 回退影响", () => {
  const t = build();
  const r = t.server.records({ scope: "task", limit: 50, taskId: "task-does-not-exist" });
  assert.equal(r.success, true, r.message);
  assert.equal(r.data.items.length, 0, "任务视图按任务过滤，筛不到就是空");
  assert.equal(r.data.task_id_fallback, undefined);
});

