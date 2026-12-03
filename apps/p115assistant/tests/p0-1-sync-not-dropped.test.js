"use strict";

/**
 * P0-1 补丁 C v2（冷却期兜底同步：WARN + 每轮冷却最多补跑 1 次）用例。
 *
 * 语义：
 * - 冷却期命中上传空闲触发的同步：记 WARN「未发起…延后补跑一次」，冷却结束点补跑一次；
 * - 补跑到点时仍在冷却（冷却被续期/未结束）：不再延后第二轮，只记 WARN 放弃；
 * - 进入新一轮冷却后额度重置，仍允许 1 次补跑。
 *
 * 约束：不联网、不连 NAS；仅用 fake strmSync 与 mock timers。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const quiet = () => {};
console.log = quiet;
console.warn = quiet;
console.error = quiet;

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._uploadStrmSyncTimer) clearTimeout(s._uploadStrmSyncTimer); } catch { /* 忽略 */ }
    try { if (s._uploadStrmRiskRetryTimer) clearTimeout(s._uploadStrmRiskRetryTimer); } catch { /* 忽略 */ }
  }
});

function makeServer() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p01c2-"));
  const store = new Store(dir);
  store.updateConfig({
    upload_generate_strm: true,
    strm_base_url: "http://127.0.0.1:3667",
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", target_dir: "/tmp/out" }],
  });
  const server = new Server(store);
  LIVE.push(server);
  let calls = 0;
  server.strmSync = async () => { calls += 1; return { success: true }; };
  return { server, calls: () => calls };
}

function hasWarn(server, needle) {
  return server._logTail.some((l) => l && l.l === "WARN" && String(l.x || "").includes(needle));
}

test("C1 冷却期命中：记 WARN，且冷却后确实延后补跑一次", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { server, calls } = makeServer();

  const t0 = Date.now();
  server._riskState.limited = true;
  server._riskState.limitedAt = t0;
  server._riskState.limitedUntil = t0 + 10000;
  server._riskState.limitedMessage = "模拟：上游限流";

  // 统计「延后补跑」对 _scheduleUploadStrmSync 的调用次数（初始触发之前先打桩，随后清零）。
  let scheduleCalls = 0;
  const origSchedule = server._scheduleUploadStrmSync.bind(server);
  server._scheduleUploadStrmSync = (...args) => { scheduleCalls += 1; return origSchedule(...args); };

  server._scheduleUploadStrmSync(); // 初始触发（防抖 5s）
  scheduleCalls = 0;

  t.mock.timers.tick(5000); // 防抖到点：冷却中 → WARN + 安排延后补跑
  assert.equal(calls(), 0, "冷却期内不应直接发起同步");
  assert.ok(hasWarn(server, "未发起"), "应 WARN 说明本轮未发起");
  assert.ok(hasWarn(server, "补跑一次"), "应 WARN 说明将延后补跑一次");
  assert.ok(server._uploadStrmRiskRetryTimer, "应已安排延后补跑定时器");
  assert.equal(scheduleCalls, 0, "此时尚未调用补跑调度");

  t.mock.timers.tick(5000); // 到达冷却结束点：补跑回调 → 复用 _scheduleUploadStrmSync（防抖 5s）
  assert.equal(scheduleCalls, 1, "补跑应且仅应调用一次 _scheduleUploadStrmSync");

  t.mock.timers.tick(5000); // 防抖到点，冷却已结束 → 真正发起
  assert.equal(calls(), 1, "冷却结束后应补跑一次同步");
});

test("C2 补跑时仍在冷却：不再延后第二轮，只 WARN 放弃", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { server, calls } = makeServer();

  const t0 = Date.now();
  server._riskState.limited = true;
  server._riskState.limitedAt = t0;
  server._riskState.limitedUntil = t0 + 60000;
  server._riskState.limitedMessage = "模拟：上游限流";

  let scheduleCalls = 0;
  const origSchedule = server._scheduleUploadStrmSync.bind(server);
  server._scheduleUploadStrmSync = (...args) => { scheduleCalls += 1; return origSchedule(...args); };

  server._scheduleUploadStrmSync();
  scheduleCalls = 0;

  t.mock.timers.tick(5000); // t=5000 → WARN，补跑定时器剩余 55s
  assert.ok(server._uploadStrmRiskRetryTimer, "第一轮应安排补跑");

  // 冷却被续期：原 60s 截止仍在生效，_riskPause 续到 t=75000，且不应重置额度
  server._riskPause("模拟：冷却续期");
  assert.equal(server._strmRiskRetryUsed, true, "续期不应重置补跑额度");

  t.mock.timers.tick(55000); // t=60000 → 补跑回调触发一次调度
  assert.equal(scheduleCalls, 1, "补跑应触发一次调度");
  t.mock.timers.tick(5000);  // t=65000 → 防抖到点仍在冷却 → 放弃，不再延后

  assert.equal(calls(), 0, "仍在冷却，不应发起同步");
  assert.equal(server._uploadStrmRiskRetryTimer, null, "不应再安排第二轮补跑");
  assert.ok(hasWarn(server, "已用尽"), "应 WARN 说明补跑额度已用尽");

  t.mock.timers.tick(300000); // 再推进很久：不得出现紧循环/额外调用
  assert.equal(calls(), 0, "放弃后不应自行发起同步");
  assert.equal(scheduleCalls, 1, "放弃后不应再触发调度");
  assert.equal(server._uploadStrmRiskRetryTimer, null, "放弃后不应再有补跑定时器");
});

test("C3 新一轮冷却重置额度：下个周期仍允许 1 次补跑", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { server, calls } = makeServer();

  const t0 = Date.now();
  server._riskState.limited = true;
  server._riskState.limitedAt = t0;
  server._riskState.limitedUntil = t0 + 10000;
  server._riskState.limitedMessage = "模拟：上游限流";

  server._scheduleUploadStrmSync();
  t.mock.timers.tick(5000);  // 冷却中 → WARN + 补跑 5s
  t.mock.timers.tick(5000);  // t=10000 重入调度
  t.mock.timers.tick(5000);  // t=15000 冷却结束 → 第一次补跑
  assert.equal(calls(), 1, "第一个冷却周期应补跑一次");

  // 进入新一轮冷却：_riskPause 应重置额度
  server._riskPause("模拟：再次触发限流");
  assert.equal(server._strmRiskRetryUsed, false, "新一轮冷却应重置补跑额度");

  server._scheduleUploadStrmSync();
  t.mock.timers.tick(5000); // t=20000 冷却中 → 再次 WARN + 安排补跑
  assert.ok(server._uploadStrmRiskRetryTimer, "新周期应允许再次安排补跑");
  t.mock.timers.tick(65000); // 到冷却结束点
  t.mock.timers.tick(5000);  // 防抖到点 → 第二次补跑
  assert.equal(calls(), 2, "第二个冷却周期应再补跑一次");
});
