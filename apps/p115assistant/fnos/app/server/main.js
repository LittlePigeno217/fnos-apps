"use strict";

/**
 * 115网盘助手 FPK —— 后端入口（Node.js 版）。
 *
 * 职责：
 * - 读取 TRIM_* 环境变量，确认运行环境与身份。
 * - 在 TRIM_APPDEST/app.sock 上启动 Unix Socket HTTP 服务，处理 fnOS 统一
 *   网关转发的请求（X-Trim-* 携带网关用户身份，只做日志与可选 ACL）。
 * - 把 HTTP 请求按 /action/<name> 路由到 Server 的方法。
 * - 周期定时器驱动签到等定时任务；应用退出时清理 Socket 文件。
 *
 * 安全边界：
 * - 永不把 TRIM_API_TOKEN 写入文件/日志/前端；它只在本进程内存中使用。
 * - Unix Socket 由安装目录私有，网关同域转发；后端不做跨用户授权，身份只做审计。
 * - 所有请求路径视为不可信输入，仅接受已知 action 白名单。
 */

const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { URL } = require("node:url");

const { Server, ok, error, gatewayError } = require("./server");
const { Store } = require("./store");

// 把各模块的加载放到 Store/Server 之前，保证语法/依赖问题在启动即暴露。
require("./client");
require("./crypto");
require("./limiter");
require("./notify");
require("./records");

const APP_NAME = "p115assistant";

// stream 模式的 https 流代理端口（固定）：redirect 模式走 http relay_port（3667，默认），
// stream 模式 302 Location 指向本端口（TLS 终止，消除「intranet http 明文流被播放器拒绝」）。
const HTTPS_STREAM_PORT = 3668; // 1.4.6 回退：stream https 端口不再启用（保留常量定义避免外部引用报错）

/** 网关层错误信封（与 Server 方法返回结构一致）。 */
const _error = gatewayError;

// configureLogging 返回的日志控制句柄（退出前显式 flush）。
let _logHandle = null;

// /action/<name> -> [允许方法, Server 方法名]。只放与 UI 交互相关的安全暴露面。
const REDIRECT_LIMITER = new Map(); // 302 播放中转限流桶（进程级共享，跨请求生效）

const ACTIONS = new Map([
  ["get_config", ["GET", "getConfig"]],
  ["save_config", ["POST", "saveConfig"]],
  ["status", ["GET", "status"]],
  ["qrcode", ["GET", "qrcode"]],
  ["check_login", ["GET", "checkLogin"]],
  ["logout", ["POST", "logout"]],
  ["dirs_only", ["GET", "dirsOnly"]],
  ["disk_list", ["GET", "diskList"]],
  // 暂未接线 UI（FP-6）：后端并保留新建/重命名能力，磁盘浏览界面目前只接删除；未来 UI 可用
  ["disk_mkdir", ["POST", "diskMkdir"]],
  ["disk_rename", ["POST", "diskRename"]],
  ["disk_delete", ["POST", "diskDelete"]],
  ["upload_mappings", ["GET", "uploadMappings"]],
  ["save_upload_mapping", ["POST", "saveUploadMapping"]],
  ["delete_upload_mapping", ["POST", "deleteUploadMapping"]],
  ["upload_status", ["GET", "uploadStatus"]],
  ["upload_failures", ["GET", "uploadFailures"]],
  ["upload_failures_retry", ["POST", "retryUploadFailure"]],
  ["upload_failures_dismiss", ["POST", "dismissUploadFailure"]],
  ["upload_sweep", ["POST", "uploadSweep"]],
  ["watcher_start", ["POST", "watcherStart"]],
  ["watcher_stop", ["POST", "watcherStop"]],
  ["watcher_status", ["GET", "watcherStatus"]],
  ["strm_mappings", ["GET", "strmMappings"]],
  ["save_strm_mapping", ["POST", "saveStrmMapping"]],
  ["delete_strm_mapping", ["POST", "deleteStrmMapping"]],
  ["strm_status", ["GET", "strmStatus"]],
  ["strm_sync", ["POST", "strmSync"]],
  ["strm_cleanup_force", ["POST", "strmCleanupForce"]],   // 1.6.8：强制放行清理安全阀
  ["strm_job", ["GET", "strmJob"]],
  ["strm_cancel", ["POST", "strmCancel"]],
  ["strm_once", ["POST", "strmOnce"]],
  ["upload_once", ["POST", "uploadOnce"]],
  ["upload_conflicts", ["GET", "uploadConflicts"]],
  ["upload_conflicts_resolve", ["POST", "resolveUploadConflicts"]],
  ["strm_delete_status", ["GET", "strmDeleteStatus"]],
  ["strm_state_compare", ["GET", "strmStateCompare"]],
  ["strm_state_switch", ["POST", "strmStateSwitch"]],
  ["strm_state_rollback", ["POST", "strmStateRollback"]],
  ["retransfer_journal", ["GET", "retransferJournal"]],
  ["shadow_report", ["GET", "shadowReport"]],
  ["shadow_rebuild", ["POST", "shadowRebuild"]],
  ["logs_bundle", ["POST", "logsBundle"]],
  ["strm_reverse_retry", ["POST", "strmReverseRetry"]],
  ["strm_delete_resolve", ["POST", "strmDeleteResolve"]],
  ["task_cancel", ["POST", "taskCancel"]],
  ["checkin_now", ["POST", "checkinNow"]],
  ["check_hotfix", ["GET", "checkHotfix"]],
  ["apply_hotfix", ["POST", "applyHotfix"]],
  ["link", ["GET", "link"]],
  ["history", ["GET", "history"]],
  ["history_clear", ["POST", "clearHistory"]],
  ["browse_local", ["GET", "browseLocal"]],
  ["log_tail", ["GET", "logTail"]],
  ["records", ["GET", "records"]],
  ["records_clear", ["POST", "recordsClear"]],
  ["records_count", ["GET", "recordsCount"]],
  ["strm_mapping_stats", ["GET", "strmMappingStats"]],
  ["dup_scan", ["POST", "dupScan"]],
  ["dup_orphan_prune", ["POST", "dupPruneOrphans"]],
  ["dup_report", ["GET", "dupReport"]],
  ["dup_clear_preview", ["GET", "dupClearPreview"]],
  ["dup_clear_history", ["POST", "dupClearHistory"]],
  ["dup_execute", ["POST", "dupExecute"]],
  ["dup_restore", ["POST", "dupRestore"]],
  ["dup_queue", ["GET", "dupQueue"]],
  ["dup_cloud_status", ["POST", "dupCloudStatus"]],
  ["dup_purge", ["POST", "dupPurge"]],
  ["dup_suppress", ["GET", "dupSuppress"]],
  ["dup_suppress_remove", ["POST", "dupSuppressRemove"]],
  ["dup_suppress_clear", ["POST", "dupSuppressClear"]],
  ["dup_suppress_prune_test", ["POST", "dupSuppressPruneTest"]],
  ["dup_suppress_reconcile", ["POST", "dupSuppressReconcile"]],
  ["test_notify", ["POST", "testNotify"]],
]);

function maskValue(key, value) {
  if (["cookie", "tokens", "feishu_webhook", "fnos_password"].includes(String(key).toLowerCase())) {
    return "***";
  }
  return value;
}

/* ── 写端点安全防线（TOP2-B）───────────────────────────────────────────
 * 威胁：
 *   1) socket 直连绕过网关：本地进程可连 app.sock，绕过 fnOS 网关会话校验，直接触发
 *      apply_hotfix / save_config / run 等写操作。
 *   2) CSRF：用户浏览器访问恶意页面时，跨站 form POST 会携带 fnOS 会话 Cookie，
 *      经网关注入 X-Trim-Userid 后转发到本应用——仅靠网关头无法拦截，必须校验来源同源。
 * 防线（对齐 checkin 1.5.0 起的 B1 鉴权）：所有 POST（状态变更）端点要求
 *   a) X-Trim-Userid 非空（经网关，或本地直连显式带头）；
 *   b) Origin/Referer 与请求 Host 同源（无来源头的非浏览器/本地 socket 客户端放行，交由 a 把关）。
 * GET 只读端点不受影响（302 播放中转另有 HMAC 验签+限流）。 */
const GATEWAY_HEADER = "x-trim-userid";
const WRITE_DENY_GATEWAY = "未授权：写操作仅允许经 fnOS 网关访问（请从 fnOS 桌面打开应用）";
const WRITE_DENY_CSRF = "拒绝跨站请求：来源校验未通过";

/** fnOS 官方远程访问隧道域（fnconnect / fnOS 隧道 5ddd.com）。属于这些域的 Origin 视为用户自己的 NAS 可信入口。 */
const TRUSTED_TUNNEL_DOMAINS = ["fnconnect.net", "5ddd.com"];

/** Origin/Referer 与请求 Host 同源校验。无来源头（curl/本地 socket）返回 true，交由网关头把关。
 * 放行条件只有三种：官方远程隧道域、与请求 host 同源、无来源头（交网关头）。无用户白名单。 */
function sameOriginOk(headers, host) {
  const src = String(headers["origin"] || "").trim() || String(headers["referer"] || "").trim();
  if (!src) return true; // 非浏览器/本地直连无 Origin → 不在此拦，由 X-Trim-Userid 把关
  let srcHostname;
  try {
    srcHostname = new URL(src).hostname.toLowerCase();
  } catch {
    return false; // 畸形来源头直接拒
  }
  // fnOS 官方远程隧道（*.fnconnect.net / *.5ddd.com）→ 用户自己 NAS 的可信入口，直接放行。
  // 隧道转发后应用侧 host 是内网 IP、浏览器 Origin 是隧道域名，严格全等必然失败；
  // 恶意跨站页面的 Origin 无法伪装成官方隧道域，故此豁免不削弱 CSRF 防护。
  if (TRUSTED_TUNNEL_DOMAINS.some((dom) => srcHostname === dom || srcHostname.endsWith("." + dom))) {
    return true;
  }
  if (!host) return false; // 有来源头却无从比对自身 host → 保守拒绝
  let selfHostname;
  try {
    // host 可能带端口（含 IPv6 [::1]:port），用 URL 解析统一取 hostname，忽略端口差异。
    selfHostname = new URL("http://" + String(host)).hostname.toLowerCase();
  } catch {
    return false; // 自身 host 畸形无法比对 → 保守拒绝
  }
  // 忽略端口的主机名比较：网关/隧道常剥离或改写端口，跨主机仍严格拒绝。
  return srcHostname === selfHostname;
}

/** 来源校验失败时的响应文案：带上检测到的真实 origin host（排查用），并给出同源部署下的可行指引。
 * 无来源头 / 畸形来源头无法取出 host 时保持原文案。 */
function csrfDenyMessage(headers) {
  const src = String(headers["origin"] || "").trim() || String(headers["referer"] || "").trim();
  if (!src) return WRITE_DENY_CSRF;
  let originHost;
  try {
    originHost = new URL(src).hostname;
  } catch {
    return WRITE_DENY_CSRF;
  }
  if (!originHost) return WRITE_DENY_CSRF;
  return `${WRITE_DENY_CSRF}（检测到来源 ${originHost}；请从 fnOS 桌面打开本应用访问。若经自建反向代理，请确认已透传 Host / X-Forwarded-Host）`;
}

class TrimHandler {
  constructor(server, req, res) {
    this.server = server;
    this.req = req;
    this.res = res;
  }

  async handle() {
    const req = this.req;
    const res = this.res;
    const chunks = [];
    try {
      for await (const chunk of req) chunks.push(chunk);
    } catch (err) {
      this._respond(400, _error("请求读取失败"));
      return;
    }
    const raw = Buffer.concat(chunks);
    const method = String(req.method || "GET").toUpperCase();
    const target = String(req.url || "/");
    const headers = {};
    for (const [key, value] of Object.entries(req.headers)) {
      headers[String(key).toLowerCase()] = String(value);
    }
    try {
      await this.dispatch(method, target, headers, raw);
    } catch (err) {
      console.warn(`请求处理异常：${err.message}`);
      try {
        this._respond(400, _error("请求格式错误"));
      } catch {
        /* 忽略应答失败 */
      }
    }
  }

  dispatch(method, target, headers, body) {
    let parsed;
    try {
      parsed = new URL(target, "http://localhost");
    } catch {
      this._respond(400, _error("请求格式错误"));
      return Promise.resolve();
    }
    const pathname0 = parsed.pathname.replace(/\/+$/, "") || "/";
    // fnOS 网关把 /app/<appname> 前缀原样转发到 socket；先剥离再路由。
    let pathname = pathname0;
    const appPrefix = pathname0.match(/^\/app\/[^/]+/);
    if (appPrefix) {
      pathname = pathname0.slice(appPrefix[0].length) || "/";
    }
    // 请求上下文：供后端自动推导 STRM 基础地址（用户无需配置）。
    // Host 经 fnOS 网关 proxy_set_header Host $host 保留；X-Forwarded-Proto 记录协议。
    this._reqMeta = {
      proto: String(
        (headers["x-forwarded-proto"] || "http").split(",")[0].trim() || "http"
      ),
      host: String(headers["x-forwarded-host"] || headers["host"] || "").trim(),
      prefix: appPrefix ? appPrefix[0] : "",
    };
    if (this.server && this.server.api) {
      this.server.api._reqMeta = this._reqMeta;
    }
    // UI 静态托管：根路径与 /index.html 返回前端页面；/static/<file> 返回 ui 目录资源
    if (pathname === "/" || pathname === "/index.html") {
      this._uiRelPath = "index.html";
      return this._serveUI();
    }
    if (pathname.startsWith("/static/")) {
      this._uiRelPath = pathname.slice("/static/".length);
      if (!this._uiRelPath) {
        this._uiRelPath = "index.html";
      }
      return this._serveUI();
    }
    if (pathname.startsWith("/logs-bundle/")) {
      return this._serveBundleFile(pathname.slice("/logs-bundle/".length), res);
    }
    let actionName;
    // 匿名 302 跳转兼容路径：应用自身 /redirect 与插件同源格式
    //   /api/v1/plugin/P115LiteAssistant/redirect（对齐 MoviePilot 插件 115 轻量助手，
    //   使插件生成的 .strm 链接在本应用同样可播放）
    if (
      pathname === "/redirect" ||
      pathname === "/action/redirect" ||
      pathname === "/api/v1/plugin/P115LiteAssistant/redirect"
    ) {
      return this._handleRedirect(parsed, headers, method);
    }
    // 1.4.1 本地流代理：播放器跟随 redirect 302 后落到 stream 端点，由应用代理 115 流。
    // 根治「115 直链完整 GET 单次有效 → 飞牛影视首次播放 403」。
    if (
      pathname === "/stream" ||
      pathname === "/action/stream" ||
      pathname === "/api/v1/plugin/P115LiteAssistant/stream"
    ) {
      return this._handleStream(parsed, headers, method);
    }
    if (pathname.includes("/action/")) {
      actionName = pathname.split("/action/", 2)[1].split("/", 1)[0];
    } else {
      const segments = pathname.split("/").filter(Boolean);
      actionName = segments[segments.length - 1] || "";
    }
    if (!ACTIONS.has(actionName)) {
      this._respond(404, _error("未知动作"));
      return Promise.resolve();
    }
    const [allowedMethod, handlerName] = ACTIONS.get(actionName);
    if (method !== allowedMethod) {
      this._respond(405, _error("方法不允许"));
      return Promise.resolve();
    }
    const handler = this.server.api[handlerName];
    if (typeof handler !== "function") {
      this._respond(500, _error("动作执行异常: 未找到处理器"));
      return Promise.resolve();
    }
    const userid = String(headers["x-trim-userid"] || "");
    let resultPromise;
    if (method === "POST") {
      // 写端点安全防线（TOP2-B）：网关头非空 + 来源同源，二者缺一即拒。
      if (!userid.trim()) {
        this._respond(403, _error(WRITE_DENY_GATEWAY));
        return Promise.resolve();
      }
      if (!sameOriginOk(headers, this._reqMeta && this._reqMeta.host)) {
        this._respond(403, _error(csrfDenyMessage(headers)));
        return Promise.resolve();
      }
      let payload = null;
      if (body.length) {
        try {
          payload = JSON.parse(body.toString("utf8"));
        } catch {
          this._respond(400, _error("请求体不是 JSON"));
          return Promise.resolve();
        }
        if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
          payload = null;
        }
      }
      // Server 方法与 Python 版签名不同：全部接受 (payload) 形态；尝试直接调用，
      // 失败则回退到空载荷（Python 的 TypeError 分支语义）。
      resultPromise = payload !== null ? Promise.resolve(handler.call(this.server.api, payload)) : Promise.resolve(handler.call(this.server.api));
    } else {
      const query = {};
      for (const [key, value] of parsed.searchParams.entries()) {
        query[key] = value;
      }
      resultPromise = Promise.resolve().then(() => {
        if (Object.keys(query).length) {
          return handler.call(this.server.api, query);
        }
        return handler.call(this.server.api);
      });
    }
    return resultPromise.then(
      (result) => this._respond(200, result, userid),
      (err) => {
        console.warn(`动作执行异常：${err.message}`);
        this._respond(500, _error(`执行异常: ${err.message}`));
      }
    );
  }

  _respond(status, obj, userid) {
    const data = Buffer.from(JSON.stringify(obj), "utf8");
    const headers = {
      "Content-Type": "application/json; charset=utf-8",
      "Content-Length": data.length,
      "Cache-Control": "no-store",
      Connection: "close",
    };
    if (userid) headers["X-Trim-Userid"] = userid;
    const reason = status === 200 ? "OK" : "Error";
    const res = this.res;
    // 直接 res.write 会让 node 自动补发自己的状态行，导致 body 里出现重复的
    // HTTP 响应；必须用 writeHead 让 node 统一生成头部。
    res.writeHead(status, reason, headers);
    res.end(data);
  }

  // 匿名 302 跳转：播放器/浏览器无需带任何 cookie，凭 pickcode+HMAC 签名取链。
  // 限流：60 req/60s 滑动窗口（对齐 DDSRem/p115liteassistant 插件），按真实 IP 分桶。
  // 直连 3667 时无 x-forwarded-for/x-real-ip，必须用 socket.remoteAddress 兜底，
  // 否则所有直连客户端共享同一个 "unknown" 桶（媒体库转 m3u8 分片会高频请求 → 429）。
  _handleRedirect(parsed, headers, method) {
    const isHead = method === "HEAD";
    if (method !== "GET" && !isHead) {
      this._respond(405, _error("方法不允许"));
      return Promise.resolve();
    }
    const pickcode = parsed.searchParams.get("pickcode") || "";
    const sign = parsed.searchParams.get("sign") || "";
    const file_name = parsed.searchParams.get("file_name") || "";
    const expires = parsed.searchParams.get("expires") || ""; // v2 签名 TTL（可空=旧链接）
    const userAgent = String(headers["user-agent"] || "");
    const source = String(headers["x-forwarded-for"] || "").split(",")[0].trim()
      || String(headers["x-real-ip"] || "").trim()
      || String(this.req && this.req.socket && this.req.socket.remoteAddress || "").replace(/^::ffff:/, "")
      || "unknown";
    const limiter = this._redirectLimiter();
    const now = Date.now();
    const bucket = limiter.get(source) || { n: 0, start: now };
    if (now - bucket.start > 60000) {
      bucket.n = 0;
      bucket.start = now;
    }
    if (bucket.n >= 60) {
      this._respond(429, _error("请求过于频繁，请稍后再试"));
      return Promise.resolve();
    }
    bucket.n += 1;
    limiter.set(source, bucket);
    if (limiter.size > 4096) {
      for (const [key, b] of limiter) {
        if (now - b.start > 120000) limiter.delete(key);
      }
    }
    return this.server.api.redirectTarget(pickcode, sign, file_name, userAgent, expires).then((result) => {
      if (result.code === 302) {
        // 播放器 302 播放（1.4.6 回退至 1.3.9）：302 Location 恒为 115 CDN 直链（result.url），
        // 无 stream 本地代理/远程判定/播放器 UA 豁免——播放行为与 1.3.9 完全一致。
        const location = result.url;
        const bodyUrl = result.url;
        // Location 全量百分号编码（仿 DDSRem encode_url_fully）：CDN 路径段含空格/非 ASCII/
        // 括号等特殊字符时，严格客户端需编码后的 Location 才能跳转。
        const encodedUrl = location.split("#")[0].replace(/[^0-9A-Za-z\-._~:/?#@!$&'()*+,;=%]/g, (c) =>
          encodeURIComponent(c)
        );
        const headersOut = { Location: encodedUrl, Connection: "close", "Cache-Control": "no-store" };
        this.res.writeHead(302, "Found", headersOut);
        if (isHead) {
          this.res.end();
        } else {
          // 302 带 JSON body（与 DDSRem 一致），便于 curl/日志排障
          this.res.end(JSON.stringify({ status: "redirecting", url: bodyUrl }));
        }
        return;
      }
      this._respond(result.code || 502, _error(result.message || "取链失败"));
    }, (err) => {
      console.warn(`匿名取链异常：${err.message}`);
      this._respond(502, _error(`取链失败: ${err.message}`));
    });
  }

  // 1.4.1 stream 本地流代理：验签后由 server.js streamProxy 动态取链并向 115 转发。
  // 限流与 redirect 共用 60 req/60s 滑动窗口桶（同真实 IP 分桶）。
  _handleStream(parsed, headers, method) {
    const isHead = method === "HEAD";
    if (method !== "GET" && !isHead) {
      this._respond(405, _error("方法不允许"));
      return Promise.resolve();
    }
    const pickcode = parsed.searchParams.get("pickcode") || "";
    const sign = parsed.searchParams.get("sign") || "";
    const file_name = parsed.searchParams.get("file_name") || "";
    const expires = parsed.searchParams.get("expires") || "";
    const userAgent = String(headers["user-agent"] || "");
    const rangeHeader = String(headers["range"] || "");
    const source = String(headers["x-forwarded-for"] || "").split(",")[0].trim()
      || String(headers["x-real-ip"] || "").trim()
      || String(this.req && this.req.socket && this.req.socket.remoteAddress || "").replace(/^::ffff:/, "")
      || "unknown";
    const limiter = this._redirectLimiter();
    const now = Date.now();
    const bucket = limiter.get(source) || { n: 0, start: now };
    if (now - bucket.start > 60000) {
      bucket.n = 0;
      bucket.start = now;
    }
    if (bucket.n >= 60) {
      this._respond(429, _error("请求过于频繁，请稍后再试"));
      return Promise.resolve();
    }
    bucket.n += 1;
    limiter.set(source, bucket);
    if (limiter.size > 4096) {
      for (const [key, b] of limiter) {
        if (now - b.start > 120000) limiter.delete(key);
      }
    }
    return this.server.api.streamProxy(pickcode, sign, file_name, userAgent, expires, rangeHeader, isHead).then((result) => {
      if (result.code === 200) {
        const outHeaders = { Connection: "close", "Cache-Control": "no-store" };
        if (result.headers) Object.assign(outHeaders, result.headers);
        this.res.writeHead(result.status || 200, outHeaders);
        if (isHead) {
          this.res.end();
          return;
        }
        if (result.body && typeof result.body.pipe === "function") {
          result.body.on("error", () => {
            try { this.res.destroy(); } catch { /* 忽略 */ }
          });
          result.body.pipe(this.res);
        } else {
          this.res.end();
        }
        return;
      }
      this._respond(result.code || 502, _error(result.message || "取链失败"));
    }, (err) => {
      console.warn(`stream 代理异常：${err.message}`);
      this._respond(502, _error(`stream 代理失败: ${err.message}`));
    });
  }

  _redirectLimiter() {
    // 进程级共享限流桶：限流必须跨请求生效。
    // 不能挂在每请求新建的 TrimHandler 实例上（否则桶永远从 n=0 开始，
    // 60req/60s 形同虚设——claude 审查 P1-1 回归问题）。
    return REDIRECT_LIMITER;
  }

  // 托管前端页面：微应用在 fnOS 网关的根路径就是 /app/p115assistant，
  // 网关把页面请求原样转发到本 socket；这里直接返回自包含的 ui/index.html。
  // 也支持 ui 目录下的静态资源（qrcode.js 等），路径做白名单/防穿越处理。
  _serveBundleFile(name, res) {
    return new Promise((resolve) => {
      const safe = String(name || "").replace(/[^A-Za-z0-9._-]/g, "");
      const dir = path.join(this.server.api.store.dir, "exports");
      const fp = path.resolve(dir, safe);
      if (!safe.endsWith(".zip") || fp !== path.resolve(dir, safe) || !fp.startsWith(dir + path.sep)) {
        this._respond(404, _error("文件不存在或已过期"));
        resolve();
        return;
      }
      try {
        const st = fs.statSync(fp);
        if (Date.now() - st.mtimeMs > 30 * 60 * 1000) {
          try { fs.rmSync(fp, { force: true }); } catch { /* 忽略 */ }
          this._respond(410, _error("文件已过期，请重新生成"));
          resolve();
          return;
        }
        this.resWriteFile ? this.resWriteFile(res, fp, "application/zip") : (() => {
          res.writeHead(200, {
            "Content-Type": "application/zip",
            "Content-Length": st.size,
            "Content-Disposition": `attachment; filename="p115-logs-${safe}"`,
          });
          fs.createReadStream(fp).pipe(res);
        })();
      } catch {
        this._respond(404, _error("文件不存在或已过期"));
      }
      resolve();
    });
  }

  _serveUI() {
    return new Promise((resolve) => {
      const rel = this._uiRelPath;
      const uiDir = path.join(__dirname, "..", "www");
      const filePath = path.resolve(uiDir, rel);
      if (filePath !== uiDir && !filePath.startsWith(uiDir + path.sep)) {
        this._respond(403, _error("禁止访问"));
        resolve();
        return;
      }
      const contentType =
        rel.endsWith(".js") ? "application/javascript; charset=utf-8"
        : rel.endsWith(".css") ? "text/css; charset=utf-8"
        : rel.endsWith(".png") ? "image/png"
        : "text/html; charset=utf-8";
      fs.readFile(filePath, (err, data) => {
        if (err) {
          this._respond(404, _error("资源不存在"));
          resolve();
          return;
        }
        const res = this.res;
        res.writeHead(200, {
          "Content-Type": contentType,
          "Content-Length": data.length,
          "Cache-Control": "no-store",
          Connection: "close",
        });
        res.end(data);
        resolve();
      });
    });
  }
}

function startServer(sockPath, api) {
  if (fs.existsSync(sockPath)) {
    try {
      fs.unlinkSync(sockPath);
    } catch {
      /* 忽略 */
    }
  }
  fs.mkdirSync(path.dirname(sockPath) || ".", { recursive: true });
  const server = http.createServer((req, res) => {
    const handler = new TrimHandler({ api }, req, res);
    handler.handle().catch((err) => {
      console.warn(`请求处理异常：${err.message}`);
      try {
        res.writeHead(400, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ success: false, message: "请求格式错误", data: {} }));
      } catch {
        /* 忽略 */
      }
    });
  });
  return new Promise((resolve, reject) => {
    server.on("error", reject);
    server.listen(sockPath, () => {
      try {
        fs.chmodSync(sockPath, 0o660);
      } catch {
        /* 忽略 */
      }
      resolve(server);
    });
  });
}

function createRedirectServer(api) {
  // 独立 302 播放中转端口：绕开 fnOS 网关对 /app/* 的强制认证，
  // 播放器直连本端口即可匿名取链（HMAC 验签 + IP 限流仍生效）。
  // 只放行 redirect 路径，其余一律 404，不暴露 UI/API。
  return http.createServer(makeRedirectRequestHandler(api));
}

/** redirect 路径的中转请求处理器（1.4.6 回退：仅 redirect，无 stream）。 */
function makeRedirectRequestHandler(api) {
  return (req, res) => {
    let pathname = "/";
    try {
      pathname = new URL(req.url, "http://localhost").pathname.replace(/\/+$/, "") || "/";
    } catch { /* 保持根路径 */ }
    const isRedirectPath =
      pathname === "/redirect" ||
      pathname === "/action/redirect" ||
      pathname === "/api/v1/plugin/P115LiteAssistant/redirect";
    if (!isRedirectPath) {
      res.writeHead(404, { "Content-Type": "application/json; charset=utf-8", Connection: "close" });
      res.end(JSON.stringify({ success: false, message: "未知动作", data: {} }));
      return;
    }
    const handler = new TrimHandler({ api }, req, res);
    handler.handle().catch((err) => {
      console.warn(`中转端口请求处理异常：${err.message}`);
      try {
        res.writeHead(400, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ success: false, message: "请求格式错误", data: {} }));
      } catch { /* 忽略 */ }
    });
  };
}

/** 从中转 Host 头（如 "10.10.10.3:3667" 或 "nas.local:3667"）提取裸主机名。 */
function hostnameFromRelayHost(host) {
  const cleaned = String(host || "").split(",")[0].trim().replace(/^https?:\/\//i, "");
  try {
    return new URL("http://" + cleaned).hostname;
  } catch {
    return cleaned.split(":")[0] || "127.0.0.1";
  }
}

function listenRedirectServer(server, port) {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "0.0.0.0", () => {
      server.removeListener("error", reject);
      console.log(`302 播放中转端口已启动：0.0.0.0:${port}`);
      resolve(server);
    });
  });
}

function startRedirectPort(api, port) {
  return listenRedirectServer(createRedirectServer(api), port);
}

function configureLogging(logFile) {
  // 单一写入路径：所有 console.* 只写带时间戳的 app.log（fs.createWriteStream）。
  // 不再调用 original.apply(console, args) —— 平台启动器会把 stdout 重定向到
  // 同一个 app.log，此前双写导致每条日志落盘两次、统计失真。
  const MAX_LOG_BYTES = 5 * 1024 * 1024; // 5MB 轮转
  const KEEP_LOG_FILES = 2; // app.log + app.log.1
  let stream = fs.createWriteStream(logFile, { flags: "a" });
  let bytesSinceRotate = 0;
  let flushed = false;

  const maybeRotate = () => {
    try {
      const size = fs.statSync(logFile).size;
      if (size < MAX_LOG_BYTES) return;
      stream.end();
      for (let i = KEEP_LOG_FILES - 1; i >= 1; i--) {
        const from = i === 1 ? logFile : `${logFile}.${i - 1}`;
        const to = `${logFile}.${i}`;
        if (fs.existsSync(from)) fs.renameSync(from, to);
      }
      // stream.end() 后需要新建流继续写
      stream = fs.createWriteStream(logFile, { flags: "a" });
      bytesSinceRotate = 0;
    } catch (_e) {
      /* 轮转失败不阻断日志 */
    }
  };

  const log = (...args) => {
    const stamp = new Date().toISOString();
    const line = `${stamp} ${args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ")}\n`;
    try {
      bytesSinceRotate += Buffer.byteLength(line);
      if (bytesSinceRotate >= MAX_LOG_BYTES) maybeRotate();
      stream.write(line);
    } catch (_e) {
      /* 日志写入失败不影响业务 */
    }
  };
  console.log = log;
  console.info = log;
  console.warn = log;
  console.error = log;
  console.debug = log;

  // 退出前显式 flush，避免 process.exit 抢在异步缓冲刷新之前丢失最后一行。
  return {
    flush(callback) {
      if (flushed) {
        if (typeof callback === "function") callback();
        return;
      }
      flushed = true;
      stream.end(() => {
        if (typeof callback === "function") callback();
      });
    },
  };
}

function parseArgs(argv) {
  const args = {
    socket: "",
    data: "",
    log: "",
  };
  const list = argv.slice(2);
  for (let i = 0; i < list.length; i++) {
    const token = list[i];
    if (token === "--socket") args.socket = list[++i] || "";
    else if (token === "--data") args.data = list[++i] || "";
    else if (token === "--log") args.log = list[++i] || "";
    else if (String(token).startsWith("--socket=")) args.socket = token.split("=", 2)[1] || "";
    else if (String(token).startsWith("--data=")) args.data = token.split("=", 2)[1] || "";
    else if (String(token).startsWith("--log=")) args.log = token.split("=", 2)[1] || "";
  }
  return args;
}

async function main(argv) {
  const args = parseArgs(argv || process.argv);
  const appDest = process.env.TRIM_APPDEST || "";
  const sockPath =
    args.socket || (appDest ? path.join(appDest, "app.sock") : "/tmp/p115assistant.sock");
  const dataDir =
    args.data || process.env.TRIM_PKGVAR || "/tmp/p115assistant_data";
  const logPath = args.log || (dataDir ? path.join(dataDir, "app.log") : "/tmp/p115assistant.log");

  for (const varName of ["TRIM_APPDEST", "TRIM_PKGVAR"]) {
    if (!process.env[varName]) {
      console.warn(`未设置环境变量 ${varName}，功能可能受限`);
    }
  }

  // TRIM_API_TOKEN 只确认存在，绝不落盘、不打日志。
  if (!process.env.TRIM_API_TOKEN) {
    console.warn("未检测到 TRIM_API_TOKEN；开放 API 相关能力将不可用（本应用不需要调用开放 API）");
  }

  try {
    _logHandle = configureLogging(logPath);
  } catch (err) {
    console.warn(`日志初始化失败：${err.message}`);
  }
  console.log(`启动 115网盘助手后端，socket=${sockPath}，data=${dataDir}`);

  const store = new Store(dataDir);
  const api = new Server(store);

  let server;
  try {
    server = await startServer(sockPath, api);
  } catch (err) {
    console.error(`启动失败：${err.message}`);
    process.exit(2);
  }
  // 独立 302 播放中转端口（绕开 fnOS 网关认证，播放器直连）。
  // relay_port 唯一权威（FP-1）：启动读取 config.relay_port（env P115_RELAY_PORT 仅兜底），
  // save_config 改动后经 api._relistener 动态重绑，STRM URL 与监听端口永不双源分叉。
  let redirectServer = null;
  const relayPort = api.relayPort();
  try {
    redirectServer = await startRedirectPort(api, relayPort);
  } catch (err) {
    console.warn(`302 中转端口启动失败（不影响主服务）：${err.message}`);
  }
  // save_config 改动 relay_port → 立即重绑 302 监听；新端口绑定失败则回退「重启生效」提示。
  api._relistener = async (port) => {
    const p = parseInt(port, 10);
    if (!Number.isFinite(p) || p < 1 || p > 65535) throw new Error(`非法中转端口: ${port}`);
    const next = createRedirectServer(api);
    try {
      await listenRedirectServer(next, p);
    } catch (err) {
      try { next.close(); } catch { /* 忽略 */ }
      throw err;
    }
    const old = redirectServer;
    redirectServer = next;
    if (old) {
      old.close(() => console.log("旧 302 中转端口已关闭"));
    }
    console.log(`302 播放中转端口已切换：0.0.0.0:${p}`);
  };
  console.log("后端已就绪");
  // 日志降噪：启动只留一条汇总（端口 + 监听/自动检查状态），其余启动细节走进程日志。
  try {
    const addr = redirectServer && redirectServer.address ? redirectServer.address() : null;
    const port = addr && addr.port ? addr.port : null;
    api.recordLog(
      "[系统] 已启动 → " + (port ? "播放中转端口 " + port + "，" : "") +
        "文件监听与自动检查按设置恢复（版本 " + (api.store.getConfig().version || "") + "）",
      "INFO", "SYSTEM"
    );
  } catch (err) { /* 汇总日志失败不影响启动 */ }
  try { if (server && typeof server.resetLoopStats === "function") server.resetLoopStats(); } catch (err) {}

  // 启动时按配对驱动恢复文件监听：有可用配对即常开，否则空闲不轮询（1.2.9 常驻化）。
  try {
    api._syncWatcher();
  } catch (err) {
    console.warn(`恢复文件监听失败：${err.message}`);
  }

  // 启动时按配置恢复 STRM 反向删除监听（默认关闭；关闭时绝不起定时器）。
  try {
    api._syncStrmDeleteWatcher();
  } catch (err) {
    console.warn(`恢复 STRM 反向删除失败：${err.message}`);
  }

  // P0 影子账本（1.6.0，只读观测）：默认开启，仅读账本 + 写自有报告；关闭后不产生任何副作用。
  try {
    api._syncShadowLedger();
  } catch (err) {
    console.warn(`启动影子账本失败（不影响主流程）：${err.message}`);
  }

  // 周期调度：每分钟推动一次 Server.schedulerTick。
  const scheduler = setInterval(() => {
    api.schedulerTick().catch((err) => {
      console.warn(`调度异常：${err.message}`);
    });
  }, 60 * 1000);
  scheduler.unref();

  let shuttingDown = false;
  const exitNow = (code) => {
    try {
      if (fs.existsSync(sockPath)) fs.unlinkSync(sockPath);
    } catch {
      /* 忽略 */
    }
    console.log("已退出");
    if (_logHandle && typeof _logHandle.flush === "function") {
      _logHandle.flush(() => process.exit(code));
    } else {
      process.exit(code);
    }
  };
  const shutdown = () => {
    if (shuttingDown) return;
    shuttingDown = true;
    clearInterval(scheduler);
    try { api._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    console.log("收到退出信号，正在退出");
    server.close(() => exitNow(0));
    // 兜底：长连接或有请求处理中时强制退出
    setTimeout(() => exitNow(0), 5000).unref();
  };

  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);

  return new Promise(() => {}); // 常驻
}

if (require.main === module) {
  main().catch((err) => {
    console.error(`后端异常退出：${err.message}`);
    process.exit(2);
  });
}

module.exports = { main, TrimHandler, ACTIONS, maskValue, configureLogging, startServer, startRedirectPort, hostnameFromRelayHost, createRedirectServer, sameOriginOk, csrfDenyMessage };
