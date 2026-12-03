"use strict";

/**
 * 夹具自检：证明 3 种注入场景按预期触发，且“不 preload 时不受影响”。
 *
 * 每个断言都在独立子进程里跑（父进程不加载 hook），避免原型补丁互相干扰：
 *   - 不带 --require、不带 P115_MOCK_MODE → 原型未被补丁；
 *   - 带 --require + 模式环境变量 → 场景按 mock115 脚本生效。
 *
 * 运行：node --test tests/fixtures/selftest.test.js
 * 约束：不联网（不 preload 的分支只查原型标记，不发起目录请求）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const CLIENT = path.resolve(__dirname, "..", "..", "fnos", "app", "server", "client.js");
const HOOK = path.resolve(__dirname, "hook.js");

// 子进程脚本：先取到真 client，再按 body 决定做什么；结果一律 JSON 打到 stdout。
function script(body, opts) {
  opts = opts || {};
  const lines = [
    "const CLIENT = " + JSON.stringify(CLIENT) + ";",
    "const c = require(CLIENT);",
    "const cl = new c.U115Client(" + JSON.stringify(opts.client || {}) + ");",
  ];
  for (const tune of opts.tune || []) lines.push(tune + ";");
  lines.push("(async () => {", body, "})().catch((e) => { console.error(e && e.stack || e); process.exitCode = 1; });");
  return lines.join("\n");
}

function run(body, opts) {
  opts = opts || {};
  const args = [];
  if (opts.preload) args.push("--require", HOOK);
  args.push("-e", script(body, opts));
  const env = Object.assign({}, process.env, opts.env || {});
  delete env.P115_MOCK_MODE;
  delete env.P115_MOCK_AFTER_N;
  delete env.P115_MOCK_LAYER;
  delete env.P115_CLIENT_PATH;
  Object.assign(env, opts.env || {});
  const res = spawnSync(process.execPath, args, { env, encoding: "utf8", timeout: 20000 });
  assert.equal(res.status, 0, "子进程应正常退出，stderr=" + res.stderr);
  return JSON.parse(String(res.stdout).trim());
}

const PROBE = "console.log(JSON.stringify({patched:c.U115Client.prototype.__p115FixturePatched===true}));";

test("S0 不 preload：原型未被补丁", () => {
  assert.deepEqual(run(PROBE, { preload: false }), { patched: false });
});

test("S1 preload + ok：目录列表返回 2 个文件", () => {
  const body = [
    "const x = await cl.getDirList('0');",
    "console.log(JSON.stringify({ patched: c.U115Client.prototype.__p115FixturePatched===true,",
    "  ok: true, count: Array.isArray(x) ? x.length : -1 }));",
  ].join("\n");
  const out = run(body, { preload: true, env: { P115_MOCK_MODE: "ok" } });
  assert.deepEqual(out, { patched: true, ok: true, count: 2 });
});

test("S2 preload + limit：抛真正的 U115AccessLimitError", () => {
  const body = [
    "try { await cl.getDirList('0'); console.log(JSON.stringify({ ok:true })); }",
    "catch (e) { console.log(JSON.stringify({ ok:false,",
    "  isLimit: e instanceof c.U115AccessLimitError, message: String(e.message) })); }",
  ].join("\n");
  const out = run(body, { preload: true, env: { P115_MOCK_MODE: "limit" } });
  assert.equal(out.ok, false);
  assert.equal(out.isLimit, true, "必须是 client.js 的真 U115AccessLimitError");
  assert.match(out.message, /已达到当前访问上限/);
});

test("S3 preload + limit_after N=1：第 1 次 ok，第 2 次限流", () => {
  const body = [
    "const out = [];",
    "for (let i = 0; i < 2; i++) {",
    "  try { const x = await cl.getDirList('0'); out.push({ ok:true, count:x.length }); }",
    "  catch (e) { out.push({ ok:false, isLimit: e instanceof c.U115AccessLimitError }); }",
    "}",
    "console.log(JSON.stringify(out));",
  ].join("\n");
  const out = run(body, {
    preload: true,
    env: { P115_MOCK_MODE: "limit_after", P115_MOCK_AFTER_N: "1" },
  });
  assert.deepEqual(out, [{ ok: true, count: 2 }, { ok: false, isLimit: true }]);
});

test("S4 preload + 429：限流文案走 429 变体", () => {
  const body = [
    "try { await cl.getDirList('0'); console.log(JSON.stringify({ ok:true })); }",
    "catch (e) { console.log(JSON.stringify({ ok:false,",
    "  isLimit: e instanceof c.U115AccessLimitError, message: String(e.message) })); }",
  ].join("\n");
  const out = run(body, { preload: true, env: { P115_MOCK_MODE: "429" } });
  assert.equal(out.ok, false);
  assert.equal(out.isLimit, true);
  assert.match(out.message, /429/);
});

// ── P115_MOCK_LAYER=http：只替换 _httpJson，走真实 client 栈 ──
const HTTP_CLIENT = { cookie: "lab", tokens: { access_token: "mock-access-token" } };
const AVOID_WAIT = [
  "cl.openAccessLimitAttempts = 1",
  "cl.openAccessLimitDelay = 0",
  "cl.readRetryAttempts = 2",
  "cl.rateLimitDefaultDelay = 0",
  "cl.rateLimitDelayPadding = 0",
];

test("S5 http 层 + ok：真实 client 分页返回 2 个文件", () => {
  const body = [
    "const x = await cl.getDirList('0');",
    "console.log(JSON.stringify({",
    "  httpPatched: c.U115Client.prototype.__p115FixtureHttpPatched===true,",
    "  methodsPatched: c.U115Client.prototype.__p115FixturePatched===true,",
    "  count: Array.isArray(x) ? x.length : -1 }));",
  ].join("\n");
  const out = run(body, {
    preload: true,
    client: HTTP_CLIENT,
    tune: AVOID_WAIT,
    env: { P115_MOCK_MODE: "ok", P115_MOCK_LAYER: "http" },
  });
  assert.deepEqual(out, { httpPatched: true, methodsPatched: false, count: 2 });
});

test("S6 http 层 + limit：真实 client 栈抛真正的 U115AccessLimitError", () => {
  const body = [
    "try { await cl.getDirList('0'); console.log(JSON.stringify({ ok:true })); }",
    "catch (e) { console.log(JSON.stringify({ ok:false,",
    "  isLimit: e instanceof c.U115AccessLimitError, message: String(e.message) })); }",
  ].join("\n");
  const out = run(body, {
    preload: true,
    client: HTTP_CLIENT,
    tune: AVOID_WAIT,
    env: { P115_MOCK_MODE: "limit", P115_MOCK_LAYER: "http" },
  });
  assert.equal(out.ok, false);
  assert.equal(out.isLimit, true);
  assert.match(out.message, /已达到当前访问上限/);
});
