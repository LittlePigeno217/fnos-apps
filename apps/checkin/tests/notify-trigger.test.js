"use strict";
/**
 * FC-15：只有自动签到（定时 / 补签）发通知；界面手动触发不发通知。
 * 用显式 trigger 标记区分来源，不依赖"是否有界面在调用"。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const SERVER_DIR = path.join(__dirname, "..", "fnos", "app", "server");
const{  Server } = require(path.join(SERVER_DIR, "server.js"));

function apiWith(notifier) {
  const api = Object.create(Server.prototype);
  api._log = () => {};
  api._running = false;
  api._notifier = notifier || null;
  return api;
}

const notifier ={  buildNotifyText: () => "x", sendText: async () => true };

test("N1 自动触发 + 通知开启 → 发通知", () => {
  const api = apiWith(notifier);
  assert.equal(api._shouldNotify({  notify_enabled: true }, "auto"), true);
});

test("N2 手动触发 → 一律不发（含单账号立即签到）", () => {
  const api = apiWith(notifier);
  assert.equal(api._shouldNotify({  notify_enabled: true }, "manual"), false);
  assert.equal(api._shouldNotify({  notify_enabled: true }, "whatever"), false);
});

test("N3 通知关闭 / 未配置 notifier → 不发", () => {
  const api = apiWith(notifier);
  assert.equal(api._shouldNotify({  notify_enabled: false }, "auto"), false);
  const noNotifier = apiWith(null);
  assert.equal(noNotifier._shouldNotify({  notify_enabled: true }, "auto"), false);
});

test("N4 触发来源归一化：缺省按自动（定时/补签不会漏发）", () => {
  const api = apiWith(notifier);
  assert.equal(api._triggerOf(undefined), "auto");
  assert.equal(api._triggerOf({}), "auto");
  assert.equal(api._triggerOf({  trigger: "manual" }), "manual");
  assert.equal(api._triggerOf({  trigger: "auto" }), "auto");
});

test("N5 界面路由显式标记 manual；定时/补签调用不带标记（= auto）", () => {
  const main = fs.readFileSync(path.join(SERVER_DIR, "main.js"), "utf8");
  assert.match(main, /runOnce: \(body\) => api\.runOnce\(body\.sites,{  trigger: "manual" \}\)/);
  assert.match(main, /runAccount: \(body\) => api\.runAccount\(body\.site, body\.account_id,{  trigger: "manual" \}\)/);
  assert.match(main, /const r = await api\.runOnce\(\);/, "定时全量调用应保持不带 trigger（auto）");
  assert.match(main, /const r = await api\.runAccount\(trg\.site, trg\.account_id\);/, "补签调用应保持不带 trigger（auto）");
});
