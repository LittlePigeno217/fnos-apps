"use strict";
/**
 * FC-14（空账号明确报错，不静默丢弃）+ FC-16①（纯 Cookie 账号可区分）测试。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SERVER_DIR = path.join(__dirname, "..", "fnos", "app", "server");
const{  Store } = require(path.join(SERVER_DIR, "store.js"));
const{  ADAPTERS } = require(path.join(SERVER_DIR, "sites.js"));

function fresh() {
  return new Store(fs.mkdtempSync(path.join(os.tmpdir(), "checkin-empty-")));
}

/** 账号对象（避开{  紧跟 ( 的写法） */
function accWith(fields) {
  const a = {};
  a.id = "";
  a.enabled = true;
  const f = fields || {};
  Object.keys(f).forEach(function (k) {
    a[k] = f[k];
  });
  return a;
}

/** 单站 patch 对象 */
function patchOf(accounts) {
  const site = {};
  site.enabled = true;
  site.accounts = accounts;
  const sites = {};
  sites.right_forum = site;
  const patch = {};
  patch.sites = sites;
  return patch;
}

function patchWithId(id, enabled) {
  const only = {};
  only.id = id;
  only.enabled = enabled;
  return patchOf([only]);
}

test("E1 新建空账号保存 → 明确报错，而不是静默写入/消失", () => {
  const store = fresh();
  assert.throws(function () {
    store.saveConfig(patchOf([accWith()]));
  }, /账号信息不能为空/);
  assert.equal((store.getConfig().sites.right_forum.accounts || []).length, 0, "不该写入空账号");
});

test("E2 有凭据的账号正常保存，并在配置里可见", () => {
  const store = fresh();
  const f = {};
  f.username = "u1";
  f.password = "p1";
  store.saveConfig(patchOf([accWith(f)]));
  const accs = store.getConfig().sites.right_forum.accounts;
  assert.equal(accs.length, 1);
  assert.equal(accs[0].username, "u1");
});

test("E3 已有账号的增量更新（只带 id/enabled）不会被判为空账号", () => {
  const store = fresh();
  const f = {};
  f.username = "u1";
  f.password = "p1";
  store.saveConfig(patchOf([accWith(f)]));
  const id = store.getConfig().sites.right_forum.accounts[0].id;
  store.saveConfig(patchWithId(id, false));
  const accs = store.getConfig().sites.right_forum.accounts;
  assert.equal(accs.length, 1);
  assert.equal(accs[0].username, "u1", "凭据保留");
  assert.equal(accs[0].enabled, false);
});

test("L1 纯 Cookie 账号标签按 cookie 指纹区分，且稳定", () => {
  const a = ADAPTERS.right_forum;
  const c1 = accWith();
  c1.cookie = "uid=1; token=aaa";
  const c1b = accWith();
  c1b.cookie = "uid=1; token=aaa";
  const c2 = accWith();
  c2.cookie = "uid=1; token=bbb";

  const l1 = a.getAccountLabel(c1);
  assert.equal(l1, a.getAccountLabel(c1b), "同一 cookie 标签稳定");
  assert.notEqual(l1, a.getAccountLabel(c2), "不同 cookie 必须可区分");
  assert.ok(l1.indexOf("Cookie·") === 0, l1);
  assert.equal(l1.length, "Cookie·".length + 4);
});

test("L2 备注优先，其次用户名脱敏；两个纯 Cookie 账号不再同名", () => {
  const a = ADAPTERS.right_forum;
  const r = accWith();
  r.remark = "小号A";
  r.cookie = "x";
  assert.equal(a.getAccountLabel(r), "小号A");

  const u = accWith();
  u.username = "abc@example.com";
  assert.equal(a.getAccountLabel(u), "a*c@example.com");

  const k1 = accWith();
  k1.cookie = "sid=1";
  const k2 = accWith();
  k2.cookie = "sid=2";
  assert.notEqual(a.getAccountLabel(k1), a.getAccountLabel(k2));
});

test("L3 ypojie（邮箱/密码）纯 Cookie 时也有可区分标签", () => {
  const y = ADAPTERS.ypojie;
  const a1 = accWith();
  a1.cookie = "sid=1";
  const a2 = accWith();
  a2.cookie = "sid=2";
  const l1 = y.getAccountLabel(a1);
  const l2 = y.getAccountLabel(a2);
  assert.ok(l1.indexOf("Cookie·") === 0, l1);
  assert.notEqual(l1, l2);
});

test("L4 页面保存前有兜底提示（空账号不发请求 / 空站点提示）", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.ok(html.indexOf("账号信息不能为空") > 0);
  assert.ok(html.indexOf("该站点还没有账号") > 0);
});
