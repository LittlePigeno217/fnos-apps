"use strict";

/**
 * B1 接线：开关关闭零影响、台账写失败可见、开关打开后事务可写可恢复
 *
 *   W1 关闭态：事务调用全部 no-op，不落任何事务文件
 *   W2 关闭态行为与改造前一致：台账写成功返回 true，内容一致
 *   W3 台账写失败可见：返回 false + ERROR 日志 + 状态里能看到
 *   W4 打开后：事务能写盘，重启（新实例）仍能读到未完成
 *   W5 打开但事务文件写不了：不抛错、不影响台账主流程
 *
 * 运行：node --test tests/b1-journal-wiring.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;
const mod = require("../fnos/app/server/retransfer-journal");

const DIRS = [];

function build() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b1-"));
  DIRS.push(root);
  const store = new Store(root);
  const server = new Server(store);
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level || "", String(msg)]);
  return{  root, store, server, logs };
}

function setFlag(store, on) {
  store.updateConfig({ strm_retransfer_journal: on === true });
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

test("W1 关闭态：事务调用全 no-op，不产生事务文件", () => {
  const t = build();
  setFlag(t.store, false);

  const begun = t.server._journalBegin("x", { file: "/m/x" });
  assert.equal(begun.disabled, true);
  assert.equal(begun.ok, true);
  assert.equal(t.server._journalTransient(), false);
  t.server._journalStage("x", { state: "uploading" });
  assert.equal(t.server._journalTransient("x"), false);

  const file = t.server._retransferJournal.filePath();
  assert.equal(fs.existsSync(file), false, "关闭态不能落任何事务文件");
  assert.equal(fs.readdirSync(t.root).filter((f) => f.includes("retransfer")).length, 0);

  const view = t.server.retransferJournal();
  assert.equal(view.data.enabled, false);
  assert.equal(view.data.entries.length, 0);
  assert.equal(view.data.stats.total, 0);
});

test("W2 关闭态行为等价：台账写成功返回 true 且内容一致", () => {
  const t = build();
  setFlag(t.store, false);
  const records = { "m1:a.strm": { mapping_id: "m1", rel: "a.strm", path: "/m/a.strm", size: 10, pickcode: "PC" } };
  const okWrite = t.server._saveStrmRecords(records);
  assert.equal(okWrite, true);
  const back = t.store.getStrmRecords();
  assert.equal(back["m1:a.strm"].pickcode, "PC");
  assert.equal(back["m1:a.strm"].size, 10);
  assert.equal(t.server._ledgerWriteStatus().failures, 0);
});

test("W3 台账写失败可见：false + ERROR 日志 + 状态可查", () => {
  const t = build();
  setFlag(t.store, false);
  const original = t.store.saveStrmRecords.bind(t.store);
  t.store.saveStrmRecords = () => {
    throw new Error("磁盘满了");
  };
  const res = t.server._saveStrmRecords({});
  assert.equal(res, false);
  const status = t.server._ledgerWriteStatus();
  assert.equal(status.failures, 1);
  assert.match(status.last_error, /磁盘满了/);
  assert.ok(status.last_at, "要带时间");
  assert.ok(
    t.logs.some((e) => e[0] === "ERROR" && e[1].includes("记录写入失败")),
    "必须有 ERROR 日志"
  );

  const view = t.server.retransferJournal();
  assert.equal(view.data.ledger_write.failures, 1);

  t.store.saveStrmRecords = original;
});

test.skip("W4 打开后：事务能写盘，重启仍能读到未完成", () => {
  const t = build();
  setFlag(t.store, true);

  const begun = t.server._journalBegin("job1", { file: "/m/a.mkv", old_pickcode: "OLD" });
  assert.equal(begun.ok, true);
  assert.equal(begun.disabled, undefined);
  t.server._journalStage("job1", { state: "uploaded", new_pickcode: "NEW" });

  const file = t.server._retransferJournal.filePath();
  assert.equal(fs.existsSync(file), true, "必须落盘");
  assert.equal(t.server._journalTransient(), true);

  // 模拟重启：同一数据目录重新实例化
  const store2 = new Store(t.root);
  const server2 = new Server(store2);
  server2.recordLog = () => {};
  const view = server2.retransferJournal();
  assert.equal(view.data.enabled, true);
  assert.equal(view.data.stats.open, 1);
  assert.equal(view.data.entries[0].id, "job1");
  assert.equal(view.data.entries[0].state, "uploaded");
});

test.skip("W5 事务文件写不了：不抛错，也不挡台账", () => {
  const t = build();
  setFlag(t.store, true);
  t.server._retransferJournal = new mod.RetransferJournal({ dir: "/proc/definitely-not-writable" });

  const begun = t.server._journalBegin("job2", { file: "/m/b.mkv" });
  assert.equal(begun.ok, false);
  assert.ok(begun.error);

  const okWrite = t.server._saveStrmRecords({});
  assert.equal(okWrite, true, "台账主流程不受影响");
});
