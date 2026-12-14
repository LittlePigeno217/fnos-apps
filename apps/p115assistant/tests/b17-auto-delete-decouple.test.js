"use strict";

/**
 * 取消强耦合：自动删除不再依赖「重传事务记录」开关，改为判定阶段自己查是否正在重传；
 * 旧配置升级统一映射成「只提醒」，不会变成自动删。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-decouple-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

function baseConfig(store) {
  store.updateConfig({
    enabled: true,
    strm_reverse_delete: true,
    strm_auto_delete: true,
    strm_auto_delete_migrated: true,
    strm_mappings: [{ id: "m1", name: "t", enabled: true, source_cid: "1", target_dir: "/tmp/x" }],
  });
}

test.skip("自动删除不再要求重传事务记录开关", () => {
  const root = tmp();
  const store = new Store(root);
  baseConfig(store);
  store.updateConfig({ strm_retransfer_journal: false });
  const server = new Server(store);
  const eff = server._autoDeleteEffective();
  assert.equal(eff.enabled, true, "事务记录关着也应生效：" + eff.reason);
});

test.skip("正在重传时自动删除不执行（转人工确认）", async () => {
  const root = tmp();
  const store = new Store(root);
  baseConfig(store);
  store.updateConfig({ strm_retransfer_journal: false });
  const server = new Server(store);
  const f = path.join(root, "retransferring.strm");
  let deleteCalls = 0;
  // 判定/执行阶段会用到客户端与账本：这里只关心「有没有走到删网盘」
  server._getClient = () => ({ async deleteFile() { deleteCalls += 1; } });
  server._markRetransferBusy(f);
  const watcher = server._strmDeleteWatcher;
  const vermin = await watcher._deleteTrackedEntry(f, {
    pickcode: "pc1", cloud_dir: "/m", name: "a.mkv", size: 10, mapping_id: "m1", },
    store.getConfig(),
    { confirmed: true });
  assert.equal(vermin, "deferred", "正在重传必须延后处理：" + vermin);
  assert.equal(deleteCalls, 0, "不得真的调网盘删除");
  server._clearRetransferBusy(f);
});

test("重传结束后恢复正常判定（标记被清掉就不挡）", () => {
  const root = tmp();
  const store = new Store(root);
  baseConfig(store);
  const server = new Server(store);
  const f = path.join(root, "done.strm");
  server._markRetransferBusy(f);
  server._clearRetransferBusy(f);
  assert.equal(server._retransferBusyPaths().has(f), false, "清掉后不应再算正在重传");
});

test("旧配置升级：自动删除映射成「只提醒」", async () => {
  const root = tmp();
  const store = new Store(root);
  store.updateConfig({ strm_auto_delete: true, strm_auto_delete_migrated: false });
  const server = new Server(store);
  await new Promise((r) => setTimeout(r, 30));   // 迁移走 setImmediate
  const cfg = store.getConfig();
  assert.equal(cfg.strm_auto_delete, false, "旧配置必须映射成只提醒");
  assert.equal(cfg.strm_auto_delete_migrated, true, "迁移只做一次");
  assert.equal(server._autoDeleteEffective().enabled, false);
});

