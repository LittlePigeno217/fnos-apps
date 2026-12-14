"use strict";

/**
 * P1：四种应用自删来源统一打标签（上传删源 / 查重 / 同步清理 / 重传换身份），
 * 配置从 8 个减到 5 个；判定行为不变。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;
const { EDITABLE_CONFIG_FIELDS, PUBLIC_CONFIG_FIELDS } = require("../fnos/app/server/server");

const DIRS = [];
const SERVERS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p1tag-"));
  DIRS.push(d);
  return d;
}
function makeServer(root) {
  const store = new Store(root);
  const server = new Server(store);
  SERVERS.push(server);
  return { server, store };
}

test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher && s._strmDeleteWatcher.stop && s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher && s._fileWatcher.stop && s._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("四种自删来源都打同一个标签（事件 + 轮询两套登记都写上）", () => {
  const root = tmp();
  const { server } = makeServer(root);
  const watcher = server._strmDeleteWatcher;
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  const sources = {
    upload_delete_source: "上传后删源",
    dup: "查重清理",
    sync_cleanup: "同步清理",
    retransfer: "重传换身份",
  };
  for (const [source, label] of Object.entries(sources)) {
    const f = path.join(root, "out", source + ".strm");
    server._noteSelfDelete(f, source);
    assert.equal(watcher._selfUnlinks.has(f), true, source + " 要登记事件一侧");
    assert.equal(watcher._selfCleaned.has(f), true, source + " 要登记轮询一侧");
    assert.ok(logs.some((x) => x.includes("应用自删（" + label + "）")), source + " 要有一条来源可读的日志");
  }
});

test.skip("反向删除配置只剩 5 个键，另外 3 个已下线", () => {
  const root = tmp();
  const { store } = makeServer(root);
  const cfg = store.getConfig();
  const alive = ["strm_reverse_delete", "strm_auto_delete", "strm_delete_poll_seconds",
    "strm_intent_retention_days", "strm_retransfer_journal"];
  for (const k of alive) assert.ok(Object.prototype.hasOwnProperty.call(cfg, k), "缺少 " + k);
  for (const gone of ["strm_delete_intent_record", "strm_intent_poll_seconds", "strm_intent_max_entries"]) {
    assert.equal(Object.prototype.hasOwnProperty.call(cfg, gone), false, gone + " 应已下线");
    assert.equal(EDITABLE_CONFIG_FIELDS.has(gone), false, gone + " 不应再可编辑");
    assert.equal(PUBLIC_CONFIG_FIELDS.has(gone), false, gone + " 不应再对外暴露");
  }
});

test("判定行为不变：带标签的路径不被当成用户删除，没标签的照旧", () => {
  const root = tmp();
  const out = path.join(root, "out");
  fs.mkdirSync(out, { recursive: true });
  const { server } = makeServer(root);
  const tagged = path.join(out, "tagged.strm");
  fs.writeFileSync(tagged, "x");
  server._noteSelfDelete(tagged, "sync_cleanup");
  fs.unlinkSync(tagged);
  assert.equal(server._intents().get(tagged), null, "打了标签不应写删除意图");
  const plain = path.join(out, "plain.strm");
  fs.writeFileSync(plain, "http://127.0.0.1:3667/x?pickcode=pcP&file_name=p.mkv");
  server._getStrmRecords()["k:" + plain] = {
    mapping_id: "m1", path: plain, name: "p.mkv", pickcode: "pcP", size: 1, cloud_dir: "/m", };
  fs.unlinkSync(plain);
  server._strmDeleteWatcher._handleSettledPath(plain);
  assert.ok(server._intents().get(plain), "没标签的仍按用户删除留下记录");
});

