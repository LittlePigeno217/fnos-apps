"use strict";

/**
 * 配置兼容性回归测试。
 *
 * 守住三处白名单（任何一处漏加，新配置键都会被静默丢弃）：
 *   1) fnos/app/server/store.js#DEFAULT_CONFIG   —— getConfig / updateConfig 的合并过滤
 *   2) fnos/app/server/server.js#EDITABLE_CONFIG_FIELDS —— saveConfig 的入参过滤
 *   3) fnos/app/server/server.js#PUBLIC_CONFIG_FIELDS   —— getConfig 的输出过滤
 *
 * 这三处是本项目已有的坑（见设计文档 §3.1.1），此测试用于防止再次发生。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const {
  Server,
  EDITABLE_CONFIG_FIELDS,
  PUBLIC_CONFIG_FIELDS,
} = require("../fnos/app/server/server");

const SHADOW_KEYS = [
  "strm_shadow_ledger",
  "strm_shadow_interval_seconds",
  "strm_shadow_max_items",
];

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-config-"));
}

test("白名单：三个影子账本键在 EDITABLE / PUBLIC 集合中", () => {
  for (const key of SHADOW_KEYS) {
    assert.ok(EDITABLE_CONFIG_FIELDS.has(key), `EDITABLE_CONFIG_FIELDS 缺少 ${key}`);
    assert.ok(PUBLIC_CONFIG_FIELDS.has(key), `PUBLIC_CONFIG_FIELDS 缺少 ${key}`);
  }
});

test("默认值：未配置过时影子账本开启、间隔 3600、上限 20000", () => {
  const store = new Store(tempDir());
  const config = store.getConfig();
  assert.equal(config.strm_shadow_ledger, true);
  assert.equal(config.strm_shadow_interval_seconds, 3600);
  assert.equal(config.strm_shadow_max_items, 20000);
  // 旧键语义不变（升级不得改变默认删除性行为）
  assert.equal(config.strm_reverse_delete, false);
  assert.equal(config.upload_generate_strm, false);
});

test("持久化：updateConfig 写入 false/120/5000 后重启仍在（含 falsy 值）", () => {
  const dir = tempDir();
  const store = new Store(dir);
  store.updateConfig({
    strm_shadow_ledger: false,
    strm_shadow_interval_seconds: 120,
    strm_shadow_max_items: 5000,
  });

  const reopened = new Store(dir);
  const config = reopened.getConfig();
  assert.equal(config.strm_shadow_ledger, false, "false 不得被默认值覆盖");
  assert.equal(config.strm_shadow_interval_seconds, 120);
  assert.equal(config.strm_shadow_max_items, 5000);

  // 再改回 true 也必须存住
  reopened.updateConfig({ strm_shadow_ledger: true });
  assert.equal(new Store(dir).getConfig().strm_shadow_ledger, true);
});

test("saveConfig 端到端：界面提交的键不被过滤（走真实 Server.saveConfig）", async () => {
  const dir = tempDir();
  const store = new Store(dir);
  // Server 构造会 hook console（日志进 run-log）；测试内保存并恢复，避免污染后续输出。
  const saved = { log: console.log, warn: console.warn, error: console.error };
  let server;
  try {
    server = new Server(store);
  } finally {
    console.log = saved.log;
    console.warn = saved.warn;
    console.error = saved.error;
  }

  await server.saveConfig({
    strm_shadow_ledger: false,
    strm_shadow_interval_seconds: 0,
    strm_shadow_max_items: 3000,
  });

  const config = new Store(dir).getConfig();
  assert.equal(config.strm_shadow_ledger, false, "saveConfig 静默丢弃了 strm_shadow_ledger");
  assert.equal(config.strm_shadow_interval_seconds, 0, "0（仅启动跑一次）必须能存住");
  assert.equal(config.strm_shadow_max_items, 3000);

  // 关闭后定时器必须归零
  assert.equal(server._shadowTimer, null);
});

test("旧配置文件（无新键）升级：读到默认值且旧键原样保留", () => {
  const dir = tempDir();
  fs.writeFileSync(
    path.join(dir, "p115assistant_config.json"),
    JSON.stringify({ strm_reverse_delete: true, strm_base_url: "http://nas:3667" })
  );
  const config = new Store(dir).getConfig();
  assert.equal(config.strm_reverse_delete, true, "旧键不得被默认值覆盖");
  assert.equal(config.strm_base_url, "http://nas:3667");
  assert.equal(config.strm_shadow_ledger, true, "旧配置升级后应得到新键默认值");
});
