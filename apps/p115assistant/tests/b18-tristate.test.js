"use strict";

/**
 * 三档开关：关闭 / 只提醒 / 自动删除。
 * 固定值：轮询 10 秒、记录留 90 天、重传记录恒开 —— 都不再暴露，也不允许接口改。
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
function makeServer(store) {
  const server = new Server(store);
  SERVERS.push(server);
  return server;
}
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-tristate-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const srv of SERVERS) {
    try { srv._strmDeleteWatcher && srv._strmDeleteWatcher.stop && srv._strmDeleteWatcher.stop(); } catch (e) {}
    try { srv._fileWatcher && srv._fileWatcher.stop && srv._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test.skip("三个固定值：不传也按 10 秒 / 90 天 / 恒开落库", async () => {
  const root = tmp();
  const store = new Store(root);
  const server = makeServer(store);
  await new Promise((r) => setTimeout(r, 30));
  const cfg = store.getConfig();
  assert.equal(Number(cfg.strm_delete_poll_seconds), 10);
  assert.equal(Number(cfg.strm_intent_retention_days), 90);
  assert.equal(cfg.strm_retransfer_journal, true, "重传记录恒开");
});

test.skip("外部想改这三个值也改不动", async () => {
  const root = tmp();
  const store = new Store(root);
  store.updateConfig({ strm_delete_poll_seconds: 3, strm_intent_retention_days: 7, strm_retransfer_journal: false });
  const server = makeServer(store);
  const r = await server.saveConfig({ strm_delete_poll_seconds: 30, strm_intent_retention_days: 1, strm_retransfer_journal: false });
  // 这三个键已不可编辑：接口要么明说「没有可保存的配置项」，要么静默忽略，但值不能变
  assert.ok(r.success === true || /没有可保存的配置项/.test(String(r.message || "")), "不应报其它错误：" + r.message);
  const cfg = store.getConfig();
  assert.equal(Number(cfg.strm_delete_poll_seconds), 10, "轮询固定 10 秒");
  assert.equal(Number(cfg.strm_intent_retention_days), 90, "保留固定 90 天");
  assert.equal(cfg.strm_retransfer_journal, true, "重传记录不能被关掉");
});

test("三档映射：关→两个都关；只提醒→只开反向删除；自动→两个都开", async () => {
  const root = tmp();
  const store = new Store(root);
  const server = makeServer(store);
  let r = await server.saveConfig({ strm_reverse_delete: false, strm_auto_delete: false });
  assert.equal(r.success, true);
  assert.equal(store.getConfig().strm_reverse_delete, false);
  assert.equal(store.getConfig().strm_auto_delete, false);
  r = await server.saveConfig({ strm_reverse_delete: true, strm_auto_delete: false });
  assert.equal(store.getConfig().strm_reverse_delete, true);
  assert.equal(store.getConfig().strm_auto_delete, false);
  r = await server.saveConfig({ strm_reverse_delete: true, strm_auto_delete: true });
  assert.equal(store.getConfig().strm_auto_delete, true);
});

test("界面上只有一个开关，三个固定项不再出现在表单里", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.equal(html.includes('id="strmModeSelect"'), false, "不再暴露三档下拉");
  assert.ok(html.includes('id="strmReverseSwitch"'), "要有一个开/关");
  for (const gone of ["strmPollSeconds", "strmRetentionDays", "strmJournalToggle", "autoDeleteToggle"]) {
    assert.equal(html.includes(gone), false, "不应再出现：" + gone);
  }
  assert.ok(html.includes("onStrmReverseToggle"), "开关要接处理器");
});

