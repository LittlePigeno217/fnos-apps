"use strict";

/**
 * P1 方案 A：访问上限「接线」双向断言。
 *
 * 证明 2 处调用点（STRM 批处理 / 上传扫描）被 runWithAccessLimitState 包住：
 *   - 下层抛得出：hook 在 _httpJson 层注入 429，真实 client 栈抛 U115AccessLimitError；
 *   - 上层接得住：批次状态机把首个 429 落到 job.state="error" / 历史 ok:false；
 *   - 调用次数：未接线时 GET 会重试 readRetryAttempts 次（此处 2），接线后恰好 1；
 *   - 作用域还原：批次结束后 client._limitState 回到 null（同一实例）。
 *
 * 实现：父进程注册 node:test 用例；每个用例 spawn 一个 P1_CHILD=1 的子进程，
 * 子进程先 require("./fixtures/hook.js")（P115_MOCK_LAYER=http），再跑真实 Server，
 * 结果写 JSON 文件回传（子进程静音 console，避免 stdout 污染判定）。
 *
 * 运行：node --test tests/p1-access-limit-wiring.test.js
 * 约束：零网络（_httpJson 被内存 mock 替换，不监听端口、不连 NAS）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");

if (process.env.P1_CHILD === "1") {
  runChild();
} else {
  const fs = require("node:fs");
  const os = require("node:os");
  const path = require("node:path");
  const { spawnSync } = require("node:child_process");

  const TUNED_ID = "p1-tuned";
  const FIRST_EVENT_429 = "115 并发任务返回 HTTP 429，已停止本次任务";

  function runScenario(scenario, mockMode) {
    const outDir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p1-res-"));
    const resultFile = path.join(outDir, "result.json");
    const env = Object.assign({}, process.env, {
      P1_CHILD: "1",
      P1_SCENARIO: scenario,
      P1_RESULT: resultFile,
      P115_MOCK_MODE: mockMode,
      P115_MOCK_LAYER: "http",
    });
    delete env.P115_MOCK_AFTER_N;
    delete env.P115_CLIENT_PATH;
    delete env.TRIM_DATA_ACCESSIBLE_PATHS;
    delete env.TRIM_DATA_SHARE_PATHS;
    const res = spawnSync(process.execPath, [__filename], {
      env: env,
      encoding: "utf8",
      timeout: 30000,
    });
    assert.equal(res.status, 0, "子进程应正常退出，stderr=" + res.stderr);
    return JSON.parse(fs.readFileSync(resultFile, "utf8"));
  }

  test("V1 双向断言：注入 429 → 下层真抛 ∧ 上层 job.state=error", () => {
    const r = runScenario("strm429", "429");
    assert.equal(r.lower.threw, true, "下层直调应抛错");
    assert.equal(r.lower.isReal, true, "必须是 client.js 的真 U115AccessLimitError");
    assert.match(r.lower.message, /已达重试上限/, "未包状态的直调应走到重试上限文案");
    assert.equal(r.lower.inScope, false, "直调时 _limitState 应为 null");
    assert.equal(r.state, "error", "STRM 批次必须落 error，实际：" + r.state);
    assert.equal(r.message, FIRST_EVENT_429, "首个 429 应走共享状态文案，实际：" + r.message);
    assert.equal(r.errors, 1, "限流应计 1 次错误，实际：" + r.errors);
    assert.equal(r.historyOk, false, "限流中止的历史不能 ok:true");
    assert.match(r.historyDetail, /^限流中止（未完成），/);
    assert.equal(r.inScope, true, "批次内请求必须看到非 null 的 _limitState（同一 client 实例）");
    assert.equal(r.clientId, TUNED_ID, "批次请求应来自被调参的同一个 client 实例");
    assert.equal(r.stateAfter, null, "作用域结束后必须还原 _limitState");
  });

  test("V2 调用次数：整批恰好 1 次 HTTP（未接线直调为 2）", () => {
    const r = runScenario("strm429", "429");
    assert.equal(r.hits, 1, "接线后整批只发 1 次请求，实际：" + r.hits);
    assert.equal(r.lower.hits, 2, "未包状态的同一请求应重试 readRetryAttempts 次，实际：" + r.lower.hits);
  });

  test("V3 正常路径回归：无 429 时 job/历史逐字段不变", () => {
    const r = runScenario("strmok", "ok");
    assert.equal(r.state, "done");
    assert.equal(r.message, "");
    assert.equal(r.added, 2);
    assert.equal(r.updated, 0);
    assert.equal(r.removed, 0);
    assert.equal(r.skipped, 0);
    assert.equal(r.errors, 0);
    assert.equal(r.historyOk, true);
    assert.equal(
      r.historyDetail,
      "新增 2，更新 0，删除 0，跳过 0，错误 0；字幕 0/0/0，刮削 0/0/0"
    );
    assert.equal(r.hits, 1);
  });

  test("V4 上传扫描（配置映射）：首个 429 中止 → 历史 ok:false", () => {
    const r = runScenario("upload429", "429");
    assert.equal(r.hits, 1, "上传路径首次 429 即中止，实际：" + r.hits);
    assert.equal(r.inScope, true, "上传扫描必须在共享状态作用域内");
    assert.equal(r.clientId, TUNED_ID, "必须是同一个被调参的 client 实例");
    assert.match(r.result, /^上传扫描异常: /, "实际：" + r.result);
    assert.match(r.result, /已停止本次任务/);
    assert.equal(r.historyOk, false);
    assert.equal(r.historyDetail, FIRST_EVENT_429);
    assert.equal(r.stateAfter, null, "作用域结束后必须还原 _limitState");
  });

  test("V5 一次性上传（对象任务）：同一接线生效", () => {
    const r = runScenario("upload-once429", "429");
    assert.equal(r.hits, 1, "一次性上传首次 429 即中止，实际：" + r.hits);
    assert.equal(r.inScope, true);
    assert.equal(r.clientId, TUNED_ID);
    assert.match(r.result, /^上传扫描异常: /, "实际：" + r.result);
    assert.equal(r.historyOk, false);
    assert.equal(r.historyDetail, FIRST_EVENT_429);
    assert.equal(r.stateAfter, null);
  });
}

// ── 子进程：装夹具 → 真实 Server → 按场景跑一次 → 结果写文件 ──
async function runChild() {
  const fs = require("node:fs");
  const os = require("node:os");
  const path = require("node:path");

  const hook = require("./fixtures/hook.js");
  const { Store } = require("../fnos/app/server/store");
  const { Server } = require("../fnos/app/server/server");
  const { U115AccessLimitError } = require("../fnos/app/server/client");

  const quiet = () => {};
  console.log = quiet;
  console.warn = quiet;
  console.error = quiet;

  const scenario = String(process.env.P1_SCENARIO || "");
  const resultFile = process.env.P1_RESULT;

  function makeHarness(tag) {
    const base = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p1-" + tag + "-"));
    const dataDir = path.join(base, "data");
    const outDir = path.join(base, "out");
    const srcDir = path.join(base, "src");
    fs.mkdirSync(dataDir, { recursive: true });
    fs.mkdirSync(outDir, { recursive: true });
    fs.mkdirSync(srcDir, { recursive: true });
    const store = new Store(dataDir);
    const strmMapping = {
      id: "m1", name: "m1", enabled: true,
      source_cid: "1", source_path: "/Media", target_dir: outDir,
    };
    const uploadMapping = {
      id: "u1", name: "u1", enabled: true,
      source: srcDir, target_cid: "1", target_path: "/Media",
    };
    store.updateConfig({
      tokens: { access_token: "lab-token" },
      upload_media_extensions: ".mkv,.mp4",
      strm_base_url: "http://127.0.0.1:3667",
      strm_mappings: [strmMapping],
      upload_mappings: [uploadMapping],
    });
    const server = new Server(store);
    const ctx = {
      mappings: [strmMapping],
      baseUrl: "http://127.0.0.1:3667",
      incremental: true,
      mediaExts: new Set([".mkv", ".mp4"]),
      forceCleanup: false,
    };
    return { server: server, store: store, ctx: ctx, uploadMapping: uploadMapping };
  }

  function tune(server) {
    const c = server._getClient();
    c.readRetryAttempts = 2;
    c.rateLimitDefaultDelay = 0;
    c.rateLimitDelayPadding = 0;
    c.openAccessLimitAttempts = 1;
    c.openAccessLimitDelay = 0;
    c.__p1ClientId = "p1-tuned";
    return c;
  }

  function findHistory(store, match) {
    return store.getHistory().slice().reverse().find((it) => it && match(it)) || null;
  }

  async function runStrm(h) {
    const job = h.server._strmCreateJob(h.ctx.mappings);
    h.server._strmJobCtx.set(job.id, h.ctx);
    h.server._strmQueue.push(job);
    await h.server._strmRunLoop();
    return job;
  }

  async function run() {
    const h = makeHarness(scenario);
    const c = tune(h.server);

    if (scenario === "strm429") {
      // 未接线的下层证据：直接调真实 client（此时 _limitState 为 null，等同未包状态）
      const lower = { threw: false, isReal: false, message: "", hits: 0, inScope: false };
      try {
        await c.getDirList("0");
      } catch (e) {
        lower.threw = true;
        lower.isReal = e instanceof U115AccessLimitError;
        lower.message = String(e.message);
      }
      lower.hits = hook.mock.httpCalls.length;
      lower.inScope = hook.mock.httpCalls.some((x) => x.inScope === true);
      hook.mock.httpCalls.length = 0;   // 隔离：只统计批次内调用

      const job = await runStrm(h);
      const entry = findHistory(h.store, (it) => it.type === "strm");
      const rec = hook.mock.httpCalls[0] || {};
      return {
        lower: lower,
        hits: hook.mock.httpCalls.length,
        inScope: rec.inScope === true,
        clientId: rec.clientId || null,
        state: job.state,
        message: String(job.message || ""),
        added: Number(job.added) || 0,
        updated: Number(job.updated) || 0,
        removed: Number(job.removed) || 0,
        skipped: Number(job.skipped) || 0,
        errors: Number(job.errors) || 0,
        historyOk: entry ? entry.ok === true : null,
        historyDetail: entry ? String(entry.detail || "") : "",
        stateAfter: c._limitState === undefined ? "undefined" : c._limitState,
      };
    }

    if (scenario === "strmok") {
      const job = await runStrm(h);
      const entry = findHistory(h.store, (it) => it.type === "strm");
      const rec = hook.mock.httpCalls[0] || {};
      return {
        hits: hook.mock.httpCalls.length,
        inScope: rec.inScope === true,
        state: job.state,
        message: String(job.message || ""),
        added: Number(job.added) || 0,
        updated: Number(job.updated) || 0,
        removed: Number(job.removed) || 0,
        skipped: Number(job.skipped) || 0,
        errors: Number(job.errors) || 0,
        historyOk: entry ? entry.ok === true : null,
        historyDetail: entry ? String(entry.detail || "") : "",
      };
    }

    if (scenario === "upload429" || scenario === "upload-once429") {
      const job = scenario === "upload429"
        ? "u1"
        : { kind: "upload-once", mapping: h.uploadMapping };
      const result = await h.server._runWorkerJob(job);
      const entry = findHistory(
        h.store, (it) => it.type === "upload" && it.title === "上传扫描：u1"
      );
      const rec = hook.mock.httpCalls[0] || {};
      return {
        hits: hook.mock.httpCalls.length,
        inScope: rec.inScope === true,
        clientId: rec.clientId || null,
        result: String(result || ""),
        historyOk: entry ? entry.ok === true : null,
        historyDetail: entry ? String(entry.detail || "") : "",
        stateAfter: c._limitState === undefined ? "undefined" : c._limitState,
      };
    }

    throw new Error("未知场景: " + scenario);
  }

  run().then((result) => {
    fs.writeFileSync(resultFile, JSON.stringify(result));
    process.exit(0);
  }).catch((err) => {
    try {
      fs.writeFileSync(resultFile, JSON.stringify({ error: String((err && err.stack) || err) }));
    } catch {
      /* 结果文件写不了也只能退出 */
    }
    process.exit(1);
  });
}
