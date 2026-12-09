"use strict";

/**
 * B1 事务记录模块：落盘、重启可读、原子写、终态保留
 *
 *   J1 begin/stage/commit/finish 写入并能读回
 *   J2 新实例（模拟重启）能看到未完成事务
 *   J3 原子写：不留 .tmp，重复写文件始终是完整 JSON
 *   J4 终态超过 24 小时自动丢弃，未完成的不丢
 *   J5 transient 只对未完成状态为 true
 *
 * 运行：node --test tests/retransfer-journal.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const mod = require("../fnos/app/server/retransfer-journal");
const RetransferJournal = mod.RetransferJournal;

const DIRS = [];

function tempDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-journal-"));
  DIRS.push(dir);
  return dir;
}

test.after(() => {
  for (const dir of DIRS) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
    } catch (e) {
      /* 忽略 */
    }
  }
});

test("J1 写入与读回：状态一路推进到 done", () => {
  const dir = tempDir();
  const j = new RetransferJournal({ dir: dir });
  j.begin("t1", { file: "/media/a.mkv", old_pickcode: "OLD" });
  j.stage("t1", { state: "uploaded", new_pickcode: "NEW" });
  j.commit("t1", { ledger_updated: false });
  j.finish("t1", { ok: true });

  const entry = j.get("t1");
  assert.equal(entry.state, "done");
  assert.equal(entry.new_pickcode, "NEW");
  assert.equal(entry.file, "/media/a.mkv");
  assert.ok(entry.finished_at > 0);

  const raw = JSON.parse(fs.readFileSync(j.filePath(), "utf8"));
  assert.equal(raw.schema, 1);
  assert.equal(raw.entries.t1.state, "done");
});

test("J2 重启可读：新实例仍看得到未完成事务", () => {
  const dir = tempDir();
  const first = new RetransferJournal({ dir: dir });
  first.begin("a", { file: "/media/a.mkv" });
  first.stage("a", { state: "deleting" });
  first.begin("b", { file: "/media/b.mkv" });
  first.update("b", "failed", { reason: "boom" });

  const second = new RetransferJournal({ dir: dir });
  assert.equal(second.transient(), true, "还有未完成事务");
  const open = second.list({ open: true });
  assert.equal(open.length, 1);
  assert.equal(open[0].id, "a");
  assert.equal(open[0].state, "deleting");
  const stats = second.stats();
  assert.equal(stats.open, 1);
  assert.equal(stats.total, 2);
});

test("J3 原子写：不留 tmp，反复写后文件始终完整", () => {
  const dir = tempDir();
  const j = new RetransferJournal({ dir: dir });
  for (let i = 0; i < 20; i += 1) {
    j.begin("k" + i, { file: "/media/" + i });
    JSON.parse(fs.readFileSync(j.filePath(), "utf8"));
  }
  const leftovers = fs.readdirSync(dir).filter((f) => f.endsWith(".tmp"));
  assert.deepEqual(leftovers, [], "不能留 .tmp");
  const raw = JSON.parse(fs.readFileSync(j.filePath(), "utf8"));
  assert.equal(Object.keys(raw.entries).length, 20);
});

test("J4 终态 24 小时保留，未完成的不清理", () => {
  const dir = tempDir();
  const old = Date.now() - 25 * 60 * 60 * 1000;
  const j = new RetransferJournal({ dir: dir, now: () => old });
  j.begin("old-done", { file: "/m/old" });
  j.finish("old-done", {});
  j.begin("old-open", { file: "/m/open" });
  j.stage("old-open", { state: "uploading" });

  const later = new RetransferJournal({ dir: dir, now: () => Date.now() });
  const ids = later.list().map((e) => e.id);
  assert.ok(!ids.includes("old-done"), "超过 24 小时的终态应被丢弃");
  assert.ok(ids.includes("old-open"), "未完成事务必须保留");
});

test("J5 transient 只认未完成状态", () => {
  const dir = tempDir();
  const j = new RetransferJournal({ dir: dir });
  j.begin("x", { file: "/m/x" });
  assert.equal(j.transient("x"), true);
  j.fail("x", "nope");
  assert.equal(j.transient("x"), false);
  assert.equal(j.transient(), false);
  assert.equal(j.transient("不存在"), false);
});
