"use strict";

/**
 * 零网络、纯内存的 115 上游 mock。
 *
 * 不监听端口、不发任何请求，只按环境变量给出脚本化“响应”。hook.js 把它的
 * 结果喂给 client.js 的对外方法；限流时由 hook.js 抛**真正的**
 * `U115AccessLimitError`（client.js:39 的类），不是同名假货。
 *
 * 场景（环境变量）：
 *   P115_MOCK_MODE=ok          （默认）正常目录列表 / 正常上传
 *   P115_MOCK_MODE=limit       每次调用都限流（"已达到当前访问上限"）
 *   P115_MOCK_MODE=429        每次调用都限流（HTTP 429 文案）
 *   P115_MOCK_MODE=limit_after 前 N 次成功，第 N+1 次起限流
 *   P115_MOCK_AFTER_N=1        limit_after 的 N（默认 1；按“方法”各自计数）
 *
 * 也可直接运行看当前生效模式：`node tests/fixtures/mock115.js`
 */

function toInt(value, fallback) {
  const n = parseInt(value, 10);
  return Number.isFinite(n) ? n : fallback;
}

function normalizeMode(raw) {
  const mode = String(raw === undefined ? "ok" : raw).trim().toLowerCase();
  if (mode === "" || mode === "ok") return "ok";
  if (mode === "limit" || mode === "limit_all") return "limit";
  if (mode === "429") return "429";
  if (mode === "after" || mode === "limit_after") return "limit_after";
  return mode;
}

function normalizeLayer(raw) {
  const layer = String(raw === undefined || raw === null ? "" : raw).trim().toLowerCase();
  return layer === "http" ? "http" : "methods";
}

const LIMIT_MESSAGE = "已达到当前访问上限";
const LIMIT_429_MESSAGE = "115 并发任务返回 HTTP 429，已停止本次任务";

// HTTP 层 mock 的最小目录信息（getItemById 用）：fc=0 表目录，file_id + path 足以过
// _parseOpenItem(strict=false)。用于验证 P1 接线（真实 client 栈，只换最底层 HTTP）。
const HTTP_DIR_INFO = { file_id: "42", fc: 0, n: "Media", path: "/Media" };

// 115 Open 目录项形状：n=名称、pc=preid、s=大小、fid=文件 id。缺 fc 即视为文件。
const DIR_ITEMS = [
  { fid: 1, cid: "0", n: "lab-a.mkv", s: 1048576, pc: "labpc1", sha: "x" },
  { fid: 2, cid: "0", n: "lab-b.mkv", s: 1048576, pc: "labpc2", sha: "x" },
];

function createMock(env) {
  env = env || process.env;
  const mode = normalizeMode(env.P115_MOCK_MODE);
  const layer = normalizeLayer(env.P115_MOCK_LAYER);
  const afterN = toInt(env.P115_MOCK_AFTER_N, 1);
  const calls = Object.create(null);
  const httpCalls = [];

  function decide(kind) {
    const n = (calls[kind] = (calls[kind] || 0) + 1);
    if (mode === "limit") return { limited: true, message: LIMIT_MESSAGE };
    if (mode === "429") return { limited: true, message: LIMIT_429_MESSAGE };
    if (mode === "limit_after" && n > afterN) return { limited: true, message: LIMIT_MESSAGE };
    return { limited: false };
  }

  function respond(kind) {
    const verdict = decide(kind);
    if (verdict.limited) return { ok: false, message: verdict.message };
    switch (kind) {
      case "dir": return { ok: true, value: DIR_ITEMS.map((x) => Object.assign({}, x)) };
      case "ensureDir": return { ok: true, value: "0" };
      case "upload": return {
        ok: true,
        value: { success: true, reused: false, fileItem: { pickcode: "labpc" } },
      };
      case "getItem": return { ok: true, value: null };
      case "getItemById": return { ok: true, value: { type: "dir", fileid: "0", path: "/Media" } };
      default: return { ok: true, value: null };
    }
  }

  // HTTP 层：mock 的是 client._httpJson 的返回/抛错，走真实 client 栈。
  // 返回 { payload } 由 hook 包成 { data: payload }；返回 { httpStatus } 由 hook 抛
  // HttpStatusError（name="HttpStatusError"），触发 client 自身 429 处理链。
  function respondHttp(method, url) {
    const n = httpCalls.push({ method, url, mode, layer }) ? httpCalls.length : 0;
    let limited = false;
    let message = LIMIT_MESSAGE;
    if (mode === "limit") limited = true;
    else if (mode === "429") { limited = true; message = LIMIT_429_MESSAGE; }
    else if (mode === "limit_after" && n > afterN) limited = true;

    if (limited && mode === "429") return { httpStatus: 429, message };

    if (limited) {
      // 上游 Open 接口用 state:false + message 表达“访问上限”，走 client 的 payload 限流路径。
      return { payload: { state: false, code: 0, message } };
    }

    const path = String(url).split("?")[0];
    if (path.indexOf("/open/folder/get_info") >= 0) {
      return { payload: { state: true, code: 0, data: Object.assign({}, HTTP_DIR_INFO) } };
    }
    if (path.indexOf("/open/ufile/files") >= 0) {
      return {
        payload: {
          state: true,
          code: 0,
          data: DIR_ITEMS.map((x) => Object.assign({}, x)),
          count: DIR_ITEMS.length,
        },
      };
    }
    return { payload: { state: true, code: 0, data: null } };
  }

  return { mode, layer, afterN, calls, httpCalls, respond, respondHttp };
}

module.exports = {
  createMock,
  normalizeMode,
  normalizeLayer,
  DIR_ITEMS,
  HTTP_DIR_INFO,
  LIMIT_MESSAGE,
  LIMIT_429_MESSAGE,
};

if (require.main === module) {
  const mock = createMock(process.env);
  console.log(JSON.stringify({ mode: mock.mode, layer: mock.layer, afterN: mock.afterN }));
}
