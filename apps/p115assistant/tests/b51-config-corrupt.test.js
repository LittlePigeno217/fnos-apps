"use strict";

/**
 * 审查第 2 条：config.json 解析失败不能当「不存在」。
 * - 先备份 .corrupt-时间；
 * - 记 ERROR（可进日志页）；
 * - 坏文件存在期间禁止整份回写。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const SERVER = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b51-")); }

test("坏 config.json：备份 .corrupt-*、记 ERROR、读取回退默认值", () => {
  const dir = tmp();
  const broken = '{ this is not json';
  fs.writeFileSync(path.join(dir, "p115assistant_config.json"), broken);
  const logs = [];
  const store = new Store(dir);
  store.setLogHandler((msg, level) => logs.push([level, msg]));
  const cfg = store.getConfig();
  assert.ok(cfg && typeof cfg === "object", "读取失败也要返回默认配置");
  const backups = fs.readdirSync(dir).filter((n) => n.includes(".corrupt-"));
  assert.equal(backups.length, 1, "必须留一份 .corrupt-时间 备份");
  assert.equal(fs.readFileSync(path.join(dir, backups[0]), "utf8"), broken, "备份内容与原文件一致");
  assert.ok(logs.some(([lv, m]) => lv === "ERROR" && m.includes("解析失败")), "要记 ERROR");
  assert.deepEqual(store.corruptFiles(), ["p115assistant_config"], "标记为损坏");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("坏文件存在时禁止整份回写：saveConfig/updateConfig 返回 false 且文件不变", () => {
  const dir = tmp();
  const broken = '{ broken';
  fs.writeFileSync(path.join(dir, "p115assistant_config.json"), broken);
  const store = new Store(dir);
  const logs = [];
  store.setLogHandler((msg, level) => logs.push([level, msg]));
  store.getConfig();   // 触发备份与标记
  assert.equal(store.saveConfig({ enabled: false }), false, "坏文件存在时不允许保存");
  assert.equal(store.updateConfig({ enabled: false }), false, "updateConfig 也不允许写");
  assert.equal(fs.readFileSync(path.join(dir, "p115assistant_config.json"), "utf8"), broken, "原文件不能被洗掉");
  assert.ok(logs.some(([, m]) => m.includes("已阻止回写")), "要记阻止回写");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("正常配置照常读写（不误伤）", () => {
  const dir = tmp();
  const store = new Store(dir);
  assert.equal(store.saveConfig({ enabled: true }), true);
  assert.equal(store.getConfig().enabled, true);
  assert.deepEqual(store.corruptFiles(), []);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("保存动作遇到损坏文件时明确报错（不再静默成功）", () => {
  assert.match(SERVER, /const saved = this\.store\.updateConfig\(updates\);/);
  assert.match(SERVER, /config\.json 已损坏（已备份为 \.corrupt-时间）/);
  assert.match(SERVER, /store\.setLogHandler/);
});
