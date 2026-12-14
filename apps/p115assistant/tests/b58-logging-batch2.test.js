"use strict";

/** 日志第二批：登录/取链/配置脱敏/批次汇总/降噪 的静态契约。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const server = fs.readFileSync(path.join(__dirname, "../fnos/app/server/server.js"), "utf8");
const main = fs.readFileSync(path.join(__dirname, "../fnos/app/server/main.js"), "utf8");

test("LOG2 登录与取链留痕", () => {
  assert.match(server, /115 登录成功（扫码确认/, "登录成功要记");
  assert.match(server, /115 登录状态检查失败：/, "登录检查失败要记一次");
  assert.match(server, /获取 115 二维码失败/, "二维码失败要记");
  assert.match(server, /已退出 115 登录/, "退出要记");
  assert.match(server, /302 取链失败/, "取链失败要记");
});

test("LOG2 配置变更记新旧值并脱敏", () => {
  assert.match(server, /const maskKeys = new Set\(\["cookie", "tokens", "fnos_password", "fnos_username", "feishu_webhook", "emby_api_key"\]\)/);
  assert.match(server, /\[设置\] 已保存 \$\{Object\.keys\(updates\)\.length\} 项/);
  assert.match(server, /→ \$\{maskVal\(k, after\[k\]\)\}/);
});

test("LOG2 批次汇总与降噪", () => {
  assert.match(server, /\[上传\] 配对「\$\{mapping\.name\}」本轮：/, "上传汇总");
  assert.match(server, /\[STRM\] 失效清理：本轮删除/, "清理汇总");
  assert.match(server, /\[STRM\] 反向删除本轮：/, "反删汇总");
  assert.doesNotMatch(server, /console\.log\(`\[STRM\] 删除失效 STRM：\$\{relPart\}`\)/, "逐文件删除不再直打");
  assert.match(main, /统一由 \[系统\] 已启动 一条汇总/, "启动不再打后端已就绪");
  assert.doesNotMatch(main, /console\.log\("后端已就绪"\)/);
});
