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
test("LOG2b 302 成功播放留痕：记文件名+编号、脱敏、节流防刷屏", () => {
  assert.match(main, /302 播放.*编号.*\*\*\*/, "成功播放要记录脱敏编号");
  assert.match(main, /file_name.*split/, "只记文件名、去路径");
  assert.match(main, /REDIRECT_PLAY_LOG/, "要有播放日志节流桶");
  assert.match(main, /60\s*\*\s*1000/, "节流窗口应为 60 秒");
  assert.doesNotMatch(main, /302 播放[^;]*sign=/, "日志不得记签名");
});

test("LOG2 配置变更记新旧值并脱敏", () => {
  assert.match(server, /const maskKeys = new Set\(\["cookie", "tokens", "fnos_password", "fnos_username", "feishu_webhook"]\)/);
  assert.match(server, /\[设置\] 已保存 \$\{Object\.keys\(updates\)\.length\} 项/);
  assert.match(server, /→ \$\{maskVal\(k, after\[k\]\)\}/);
});

test("LOG2 批次汇总与降噪", () => {
  assert.match(server, /\[上传\] 配对「\$\{mapping\.name\}」本轮：/, "上传汇总");
  assert.match(server, /\[STRM\] 失效清理：本轮删除/, "清理汇总");
  assert.match(server, /\[STRM\] 联动删网盘本轮：/, "反删汇总");
  assert.doesNotMatch(server, /console\.log\(`\[STRM\] 删除失效 STRM：\$\{relPart\}`\)/, "逐文件删除不再直打");
  assert.match(main, /统一由 \[系统\] 已启动 一条汇总/, "启动不再打后端已就绪");
  assert.doesNotMatch(main, /console\.log\("后端已就绪"\)/);
});
