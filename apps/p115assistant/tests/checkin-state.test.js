"use strict";

/**
 * 签到的独立状态文件 checkin_state.json。
 *
 *   K1 文件不存在 → 未签到、不抛
 *   K2 lastDate=今天 → 已签到
 *   K3 lastDate=昨天 → 未签到
 *   K4 checkinNow 成功后原子写入三字段
 *   K5 清空日志/记录后仍判已签到
 *   K6 首次从旧 history 回填且只回填一次
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-checkin-state-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function dayKey(offset = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offset);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function makeServer(dir) {
  const store = new Store(dir);
  // H1：手动签到现在受总开关与签到开关约束
  store.updateConfig({ enabled: true, checkin_enabled: true });
  const server = new Server(store);
  LIVE.push(server);
  return server;
}

function statePath(dir) {
  return path.join(dir, "checkin_state.json");
}

test("K1 状态文件不存在 → 未签到且不抛", () => {
  const dir = tempDir("k1");
  const server = makeServer(dir);
  assert.equal(fs.existsSync(statePath(dir)), false);
  assert.doesNotThrow(() => assert.equal(server._checkinDoneToday(), false));
});

test("K2 lastDate=今天 → 已签到", () => {
  const dir = tempDir("k2");
  fs.writeFileSync(statePath(dir), JSON.stringify({ lastDate: dayKey(0), lastAt: new Date().toISOString(), source: "manual" }));
  const server = makeServer(dir);
  assert.equal(server._checkinDoneToday(), true);
});

test("K3 lastDate=昨天 → 未签到", () => {
  const dir = tempDir("k3");
  fs.writeFileSync(statePath(dir), JSON.stringify({ lastDate: dayKey(-1), lastAt: new Date().toISOString(), source: "manual" }));
  const server = makeServer(dir);
  assert.equal(server._checkinDoneToday(), false);
});

test("K4 签到成功后原子写入三字段", async () => {
  const dir = tempDir("k4");
  const server = makeServer(dir);
  server._getClient = () => ({ checkin: async () => ({ continuous_day: 1, points_num: 2 }) });
  const res = await server.checkinNow("manual");
  assert.equal(res.success, true);
  const state = JSON.parse(fs.readFileSync(statePath(dir), "utf8"));
  assert.equal(state.lastDate, dayKey(0));
  assert.equal(typeof state.lastAt, "string");
  assert.equal(Number.isNaN(Date.parse(state.lastAt)), false);
  assert.equal(state.source, "manual");
});

test("K5 清空日志/记录后仍判已签到（核心目标）", () => {
  const dir = tempDir("k5");
  fs.writeFileSync(statePath(dir), JSON.stringify({ lastDate: dayKey(0), lastAt: new Date().toISOString(), source: "auto" }));
  const server = makeServer(dir);
  server.recordsClear({ scope: "log" });
  try { fs.rmSync(new Store(dir).historyFilePath(), { force: true }); } catch { /* 忽略 */ }
  assert.equal(server._checkinDoneToday(), true);
});

test("K6 首次从旧 history 回填，且只回填一次", () => {
  const dir = tempDir("k6");
  const store = new Store(dir);
  const ts = Date.now();
  fs.writeFileSync(store.historyFilePath(), JSON.stringify([
    { ts, type: "checkin", title: "每日签到", detail: "签到成功", ok: true },
  ]));
  const server = makeServer(dir);
  assert.equal(server._checkinDoneToday(), true);
  const state = JSON.parse(fs.readFileSync(statePath(dir), "utf8"));
  assert.equal(state.lastDate, dayKey(0));
  assert.equal(state.source, "backfill");

  // 清掉旧 history 后再判断：只靠状态文件仍为已签到（不回填第二次）。
  fs.rmSync(store.historyFilePath(), { force: true });
  assert.equal(server._checkinDoneToday(), true);
});
