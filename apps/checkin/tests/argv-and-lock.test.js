"use strict";
/**
 * FC-3（retry_count 生效）/ FC-9（--socket/--data/--log）/ FC-10（单账号排队）单元测试。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const SERVER_DIR = path.join(__dirname, "..", "fnos", "app", "server");
const{  parseArgv, resolvePaths } = require(path.join(SERVER_DIR, "argv.js"));
const{  Server } = require(path.join(SERVER_DIR, "server.js"));

function fakeApi() {
  const api = Object.create(Server.prototype);
  api._log = () => {};
  api._running = false;
  return api;
}

test("A1 parseArgv 支持 --k=v 与 --k v 两种写法", () => {
  const a = parseArgv(["node", "main.js", "--data=/tmp/d", "--socket", "/tmp/s", "--log", "/tmp/l.log"]);
  assert.equal(a.data, "/tmp/d");
  assert.equal(a.socket, "/tmp/s");
  assert.equal(a.log, "/tmp/l.log");
});

test("A2 resolvePaths：CLI > 环境变量 > 默认；--log 解析为绝对路径", () => {
  const env ={ CHECKIN_DATA_DIR: "/env/data", CHECKIN_SOCKET: "/env/sock" };
  const r1 = resolvePaths(["node", "main.js"], env, "/app/server");
  assert.equal(r1.dataDir, "/env/data");
  assert.equal(r1.socketPath, "/env/sock");
  assert.equal(r1.logPath, path.join("/env/data", "app.log"));

  const r2 = resolvePaths(["node", "main.js", "--data", "/cli/data", "--socket=/cli/sock", "--log", "rel.log"], env, "/app/server");
  assert.equal(r2.dataDir, "/cli/data");
  assert.equal(r2.socketPath, "/cli/sock");
  assert.equal(r2.logPath, path.resolve("rel.log"));

  const r3 = resolvePaths(["node", "main.js"], {}, "/app/server");
  assert.equal(r3.dataDir, path.join("/app/server", "..", "..", "..", "@appdata", "checkin"));
  assert.equal(r3.socketPath, path.join("/app/server", "..", "app.sock"));
});

test("A3 运行锁：批量占用时单账号排队，释放后移交", async () => {
  const api = fakeApi();
  const first = await api._acquireRunLock(1000);
  assert.equal(first, true);
  assert.equal(api._running, true);

  let secondResult = null;
  const waiting = api._acquireRunLock(2000).then((v) =>{  secondResult = v; });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(secondResult, null, "占用期间应处于排队状态，而不是立刻拿到锁");

  api._releaseRunLock();
  await waiting;
  assert.equal(secondResult, true, "释放后应把锁移交给排队者");
  assert.equal(api._running, true, "移交后锁仍被视为占用");
  api._releaseRunLock();
  assert.equal(api._running, false);
});

test("A4 运行锁：排队超时返回 false（不无限等待）", async () => {
  const api = fakeApi();
  await api._acquireRunLock(1000);
  const got = await api._acquireRunLock(50);
  assert.equal(got, false);
  api._releaseRunLock();
});

test("A5 retry_count 生效：失败按次数重试，成功后返回结果", async () => {
  const api = fakeApi();
  let calls = 0;
  const adapter = {
    runCheckin: async () => {
      calls += 1;
      if (calls < 3) throw new Error("网络抖动");
      return{  status: "签到成功", message: "ok" };
    },
  };
  const r = await api._runCheckinWithRetry(adapter, {},{  retry_count: 3, retry_delays_ms: [1, 1, 1] });
  assert.equal(r.status, "签到成功");
  assert.equal(calls, 3);
});

test("A6 retry_count=0 不重试；人机验证类错误不重试（防限流）", async () => {
  const api = fakeApi();
  let calls = 0;
  const failing ={  runCheckin: async () =>{  calls += 1; throw new Error("boom"); } };
  await assert.rejects(() => api._runCheckinWithRetry(failing, {},{  retry_count: 0, retry_delays_ms: [1] }));
  assert.equal(calls, 1);

  calls = 0;
  const captcha ={  runCheckin: async () =>{  calls += 1; throw new Error("需要人机验证"); } };
  await assert.rejects(() => api._runCheckinWithRetry(captcha, {},{  retry_count: 3, retry_delays_ms: [1, 1, 1] }));
  assert.equal(calls, 1, "人机验证类错误必须一次就放弃");
});

test("A7 retry_count 上限钳到 3（避免把站点惹到限流）", async () => {
  const api = fakeApi();
  let calls = 0;
  const failing ={  runCheckin: async () =>{  calls += 1; throw new Error("boom"); } };
  await assert.rejects(() => api._runCheckinWithRetry(failing, {},{  retry_count: 99, retry_delays_ms: [1, 1, 1, 1, 1] }));
  assert.equal(calls, 4, "1 次首发 + 最多 3 次重试");
});
