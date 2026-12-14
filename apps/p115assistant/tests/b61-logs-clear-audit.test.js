"use strict";

/** 清空日志审计：来源、清空前/后条数、时间，写入清空后的日志。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

function make() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-clear-"));
  const server = new Server(new Store(dir));
  return { dir, server };
}

test("清空审计：记来源/前后条数/时间，且审计行保留", () => {
  const { dir, server } = make();
  server.recordLog("第一条", "INFO", "SYSTEM");
  server.recordLog("第二条", "WARN", "UPLOAD");
  const before = server._logStore.entries.length;
  assert.ok(before >= 2);

  const res = server.logsClear({ from: "页面" });
  assert.equal(res.success, true);
  assert.equal(res.data.before, before);
  assert.equal(res.data.after, 0);
  assert.equal(res.data.from, "页面");

  const items = server._logStore.list({});
  assert.equal(items.length, 1, "清空后只留审计行");
  assert.match(items[0].message, /日志已清空：来源=页面/);
  assert.match(items[0].message, new RegExp(`清空前 ${before} 条`));
  assert.match(items[0].message, /清空后 0 条/);
  assert.match(items[0].message, /时间=\d{4}-\d{2}-\d{2}T/);

  // 不带来源 → 记为接口
  server.recordLog("再来一条", "INFO", "SYSTEM");
  const res2 = server.logsClear({});
  assert.equal(res2.data.from, "接口");
  const tail = server._logStore.list({}).map((x) => x.message).join("\n");
  assert.match(tail, /来源=接口/);
  fs.rmSync(dir, { recursive: true, force: true });
});
