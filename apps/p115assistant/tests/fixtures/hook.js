"use strict";

/**
 * NAS 影子实例验证用的 preload 钩子（`node --require`）。
 *
 * 作用：把 client.js 的对外上游方法换成 mock115.js 的脚本化假实现，用于注入
 * 限流场景。只在**显式 preload 且设置了 P115_MOCK_MODE** 时生效；不 preload
 * 时本文件根本不会被加载，生产/普通测试行为完全不变。
 *
 * 注入的异常是真货：`client.U115AccessLimitError`（client.js:39 的类），
 * 由 client.js 自身模块导出，不是同名的本地假类。
 *
 * 环境变量：
 *   P115_MOCK_MODE=ok|limit|429|limit_after   见 mock115.js
 *   P115_MOCK_AFTER_N=N                        limit_after 的 N
 *   P115_MOCK_LAYER=http|methods               默认 methods（替换 5 个对外方法）；
 *                                              http 则只替换最底层 _httpJson，走真实 client 栈
 *   P115_CLIENT_PATH=<abs>                     可选，覆盖 client.js 路径
 *
 * 用法：NODE_OPTIONS="--require $APP/tests/fixtures/hook.js" \
 *       P115_MOCK_MODE=limit node $APP/server/main.js ...
 */

const path = require("node:path");

const mode = String(process.env.P115_MOCK_MODE || "").trim();
if (!mode) {
  // 未设模式即完全不动：即便被误 preload 也不产生任何副作用。
  module.exports = { enabled: false };
} else {
  const layer = String(process.env.P115_MOCK_LAYER || "").trim().toLowerCase() === "http"
    ? "http"
    : "methods";
  const clientPath = process.env.P115_CLIENT_PATH
    ? path.resolve(process.env.P115_CLIENT_PATH)
    : path.resolve(__dirname, "..", "..", "fnos", "app", "server", "client.js");
  const client = require(clientPath);
  const { createMock } = require("./mock115");

  const mock = createMock(process.env);
  const proto = client.U115Client.prototype;
  const LimitError = client.U115AccessLimitError;

  function call(kind) {
    const result = mock.respond(kind);
    if (!result.ok) throw new LimitError(result.message);
    return result.value;
  }

  if (layer === "http") {
    // 只替换最底层 HTTP：真实 client 的鉴权、分页、429 重试、共享限流状态全部生效。
    if (!proto.__p115FixtureHttpPatched) {
      const originals = { _httpJson: proto._httpJson };
      proto._httpJson = function (method, url) {
        const verdict = mock.respondHttp(String(method || "GET").toUpperCase(), String(url || ""));
        const record = mock.httpCalls[mock.httpCalls.length - 1];
        if (record) {
          record.inScope = this._limitState !== null && this._limitState !== undefined;
          record.clientId = this.__p1ClientId || null;
        }
        if (verdict.httpStatus) {
          const err = new Error(`HTTP ${verdict.httpStatus}: ${method} ${url}`);
          err.name = "HttpStatusError";
          err.status = verdict.httpStatus;
          err.statusCode = verdict.httpStatus;
          err.response = { status: verdict.httpStatus, headers: {} };
          return Promise.reject(err);
        }
        return Promise.resolve({ data: verdict.payload });
      };
      Object.defineProperty(proto, "__p115FixtureHttpPatched", { value: true, enumerable: false });
      Object.defineProperty(proto, "__p115FixtureHttpOriginals", { value: originals, enumerable: false });
    }
  } else if (!proto.__p115FixturePatched) {
    const originals = {
      getDirList: proto.getDirList,
      ensureRemoteDir: proto.ensureRemoteDir,
      uploadFile: proto.uploadFile,
      getItem: proto.getItem,
      getItemById: proto.getItemById,
    };
    proto.getDirList = function () { return Promise.resolve(call("dir")); };
    proto.ensureRemoteDir = function () { return Promise.resolve(call("ensureDir")); };
    proto.uploadFile = function () { return Promise.resolve(call("upload")); };
    proto.getItem = function () { return Promise.resolve(call("getItem")); };
    proto.getItemById = function () { return Promise.resolve(call("getItemById")); };
    Object.defineProperty(proto, "__p115FixturePatched", { value: true, enumerable: false });
    Object.defineProperty(proto, "__p115FixtureOriginals", { value: originals, enumerable: false });
  }
  Object.defineProperty(proto, "__p115FixtureMock", {
    value: mock, enumerable: false, configurable: true,
  });

  module.exports = { enabled: true, layer, client, mock, clientPath };
}
