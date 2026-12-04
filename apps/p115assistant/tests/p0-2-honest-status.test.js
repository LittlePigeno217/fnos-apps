"use strict";

/**
 * P0-2 U3 + U4：把「errors>0 仍宣称完成 / 仍涂绿」「缺 ok 字段当成功」改成如实呈现。
 *
 *   H1  errors>0 时结果摘要不再以「生成完成」兜底（读 UI 源码 + 结构断言）
 *   H2  历史统计与明细徽标不再把缺 ok 字段计入成功
 *   H3  strmOnce 在 errors>0 时返回 success === false（后端真值层）
 *   H4  全成功路径的字段与文案与改动前逐字段等价（回归护栏）
 *
 * 运行：node --test tests/p0-2-honest-status.test.js
 * 约束：不联网、不连 NAS；上游由 stub 注入，历史只落临时目录。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

// 用例内的 Server 会写运行日志；静默输出，避免干扰测试报告。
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
  }
});

// 按函数名截取源码（花括号配对）。模板字符串里的 ${...} 花括号自平衡，不影响计数。
function sliceFunction(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "源码里找不到函数 " + name);
  const open = src.indexOf("{", m.index);
  assert.ok(open > 0, "函数 " + name + " 缺少函数体");
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数花括号不闭合：" + name);
}

test("H1 errors>0 时不再以「生成完成」作为结果摘要", () => {
  const fn = sliceFunction(html, "runStrmOnce");
  assert.match(fn, /r\.data\.errors/, "必须读取本轮 data.errors");
  assert.match(fn, /onceErrors\s*===\s*0/, "成功必须以 errors === 0 为前提");
  assert.doesNotMatch(fn, /r\.success\s*\?/, "不得再用裸 r.success 决定完成/失败文案");
  assert.doesNotMatch(fn, /tint\("strmOnceResult",\s*r\.success\)/, "不得只用 r.success 涂色");
  assert.match(fn, /tint\("strmOnceResult",\s*onceOk\)/, "涂色应以「success 且零错误」为准");
});

test("H2 缺 ok 字段不计为成功（统计与明细徽标）", () => {
  const stats = sliceFunction(html, "renderHistStats");
  assert.doesNotMatch(stats, /ok\s*!==\s*false/, "renderHistStats 不得把缺字段当成功");
  assert.equal(
    (stats.match(/filter\(x => x\.ok === true/g) || []).length,
    2,
    "总成功与今日成功都必须用 x.ok === true"
  );
  const item = sliceFunction(html, "timelineStatusText");
  assert.match(item, /h\.ok\s*===\s*true/, "任务行只认 ok === true");
  assert.doesNotMatch(item, /h\.ok\s*!==\s*false/, "任务行不得把缺字段当成功");
});

// ── strmOnce 真值层 ────────────────────────────────────────────
const ZERO_COUNTS = {
  added: 0, updated: 0, removed: 0, skipped: 0, errors: 0,
  cleanup_skipped: 0, sidecars_removed: 0, sidecars_errors: 0,
  fixed_scrapes_removed: 0, fixed_scrapes_errors: 0,
  subtitles: 0, subtitles_skipped: 0, subtitles_errors: 0,
  scrapes: 0, scrapes_skipped: 0, scrapes_errors: 0,
};

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-p02u34-" + tag + "-"));
}

// 只测 strmOnce 的「计数 → success/文案」判定：同步引擎本身由 _runStrmMapping stub 提供。
function onceHarness(counts) {
  const dir = tempDir("srv");
  const out = tempDir("out");
  const store = new Store(dir);
  store.updateConfig({
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  });
  const server = new Server(store);
  LIVE.push(server);
  server._authorizedLocalPath = () => [out, ""];
  server._resolveStrmBaseUrl = () => "http://127.0.0.1:3667";
  server._getClient = () => ({});
  server._runStrmMapping = async () => Object.assign({}, ZERO_COUNTS, counts);
  return server;
}

test("H3 strmOnce 在 errors>0 时返回 success === false", async () => {
  const server = onceHarness({ added: 2, errors: 1 });
  const res = await server.strmOnce({ source_cid: "1", source_name: "lab", target_dir: "/tmp/lab" });
  assert.equal(res.success, false, "有错误时不得宣称成功");
  assert.equal(res.data.errors, 1);
  assert.match(res.message, /错误 1/);
});

test("H4 全成功路径字段与文案保持不变", async () => {
  const server = onceHarness({ added: 1 });
  const res = await server.strmOnce({ source_cid: "1", source_name: "lab", target_dir: "/tmp/lab" });
  assert.equal(res.success, true);
  assert.equal(res.message, "一次性 STRM：新增 1，更新 0，删除 0，跳过 0，错误 0");
  assert.equal(res.data.added, 1);
  assert.equal(res.data.errors, 0);
});
