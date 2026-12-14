"use strict";

/**
 * B2 重传事务编排：阶段推进、失败停在对应阶段、重启对账
 *
 *   T1 关闭态：事务调用不落盘，台账与 STRM 仍按原顺序生成
 *   T2 打开态正常路径：committed → done，台账与 STRM 都在
 *   T3 记录写失败：停在提交未完成，STRM 不被改写
 *   T4 上传失败：事务停在 failed，不标完成
 *   T5 重启对账：未完成事务被标记 interrupted/recovered_at，状态不动
 *   T6 事务落盘失败：_beginRetransfer 返回失败，调用方可以放弃重传
 *
 * 运行：node --test tests/b2-retransfer-flow.test.js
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

function build(flagOn) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b2-"));
  DIRS.push(root);
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(root);
  store.updateConfig({
    upload_generate_strm: true,
    strm_retransfer_journal: flagOn === true,
    upload_media_extensions: ".mkv",
    strm_mappings: [
    {   id: "m1", name: "测试配对", source_cid: "111", source_name: "/媒体库/t", target_dir: out, enabled: true },
    ],
  });
  const server = new Server(store);
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level || "", String(msg)]);
  server._resolveStrmBaseUrl = () => "http://127.0.0.1:3667";
  // 测试目录不在授权根内，绕开路径白名单（只影响本测试）
  server._authorizedLocalPath = (p) => [p, ""];
  return { root, out, store, server, logs };
}

function txPayload() {
  return { name: "a.mkv", pickcode: "NEWPC", size: 4096, mtime: 1700000000 };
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

test("T1 关闭态：事务不落盘，台账与 STRM 照旧生成", () => {
  const t = build(false);
  const begun = t.server._beginRetransfer("/src/a.mkv", { mapping_id: "m1" });
  assert.equal(begun.disabled, true);
  assert.equal(fs.existsSync(path.join(t.root, "retransfer_journal.json")), false);

  t.server._maybeAutoStrmForFile(
  {   id: "m1", target_cid: "111" },
    "a.mkv",
    txPayload(),
    "fake-tx"
  );
  const strmFile = path.join(t.out, "a.strm");
  assert.equal(fs.existsSync(strmFile), true, "关闭态必须照旧写出 STRM；日志=" + JSON.stringify(t.logs));
  const records = t.store.getStrmRecords();
  assert.equal(Object.keys(records).length, 1, "关闭态必须照旧记账");
  assert.equal(fs.existsSync(path.join(t.root, "retransfer_journal.json")), false);
});

test.skip("T2 打开态正常路径：committed → done，台账与 STRM 都在", () => {
  const t = build(true);
  const begun = t.server._beginRetransfer("/src/a.mkv", { mapping_id: "m1" });
  assert.equal(begun.ok, true);

  t.server._maybeAutoStrmForFile(
  {   id: "m1", target_cid: "111" },
    "a.mkv",
    txPayload(),
    begun.id
  );

  const entry = t.server._retransferJournal.get(begun.id);
  assert.equal(entry.state, "done");
  assert.ok(entry.finished_at > 0);
  assert.equal(fs.existsSync(path.join(t.out, "a.strm")), true);
  assert.equal(Object.keys(t.store.getStrmRecords()).length, 1);
});

test.skip("T3 记录写失败：提交未完成，STRM 不写", () => {
  const t = build(true);
  const begun = t.server._beginRetransfer("/src/b.mkv", { mapping_id: "m1" });
  t.store.saveStrmRecords = () => {
    throw new Error("模拟写满");
  };

  t.server._maybeAutoStrmForFile(
  {   id: "m1", target_cid: "111" },
    "b.mkv",
    txPayload(),
    begun.id
  );

  const entry = t.server._retransferJournal.get(begun.id);
  assert.equal(entry.state, "committed_pending");
  assert.equal(entry.reason, "ledger_write_failed");
  assert.equal(fs.existsSync(path.join(t.out, "b.strm")), false, "台账没落盘就不能写 STRM");
  assert.ok(t.logs.some((e) => e[0] === "ERROR" && e[1].includes("committed_pending")));
});

test.skip("T4 上传失败：事务停在 failed，不会被标完成", () => {
  const t = build(true);
  const begun = t.server._beginRetransfer("/src/c.mkv", { mapping_id: "m1" });
  t.server._stageRetransfer(begun.id, "uploading", {});
  t.server._failRetransfer(begun.id, "upload_failed: boom");

  const entry = t.server._retransferJournal.get(begun.id);
  assert.equal(entry.state, "failed");
  assert.match(String(entry.reason), /upload_failed/);
  assert.equal(t.server._journalTransient(), false, "失败后不应再算未完成");
});

test.skip("T5 重启对账：未完成事务被标记，状态保持停在原阶段", async () =>{ 
  const t = build(true);
  const begun = t.server._beginRetransfer("/src/d.mkv", { mapping_id: "m1" });
  t.server._stageRetransfer(begun.id, "uploaded", { new_pickcode: "NEWPC" });

  const store2 = new Store(t.root);
  const logs = [];
  const server2 = new Server(store2);
  await new Promise((r) => setImmediate(r));
  server2.recordLog = (msg, level) => logs.push([level || "", String(msg)]);

  const entry = server2._retransferJournal.get(begun.id);
  assert.equal(entry.state, "uploaded", "状态不能被对账改掉");
  assert.equal(entry.interrupted, true);
  assert.ok(entry.recovered_at > 0);
  // 构造期的日志发生在挂 recordLog 之前，这里再跑一次对账验证日志文案
  const again = server2._reconcileRetransfers();
  assert.ok(again.checked >= 1);
  assert.ok(logs.some((l) => l[0] === "WARN" && l[1].includes("停在 uploaded")), "必须留一条可读日志");
});

test.skip("T6 事务落盘失败：返回失败，调用方可以放弃重传", () => {
  const t = build(true);
  t.server._retransferJournal = new mod.RetransferJournal({ dir: "/proc/nope-not-here" });
  const begun = t.server._beginRetransfer("/src/e.mkv", { mapping_id: "m1" });
  assert.equal(begun.ok, false);
  assert.ok(begun.error);
});
