"""115网盘助手 后端入口（FastAPI，Unix Socket 由 cmd/main 以 uvicorn --uds 启动）。

与 main.js 对齐：
- 网关前缀 /app/<appname> 剥离；静态资源 /、/index.html、/static/<file>；
- /action/<name> 白名单路由（method 校验、写端点身份头 + 同源校验、统一信封）；
- 匿名 302 播放中转路径（主监听 socket + 独立 relay TCP 端口，进程级共享限流桶）；
- 定时调度与文件监听后台任务；退出清理 socket（uvicorn 负责）。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from version import VERSION

logger = logging.getLogger("p115assistant")

APP_NAME = "p115assistant"
HTTPS_STREAM_PORT = 3668

ACTIONS = {
    "get_config": ("GET", "getConfig"),
    "save_config": ("POST", "saveConfig"),
    "status": ("GET", "status"),
    "qrcode": ("GET", "qrcode"),
    "check_login": ("GET", "checkLogin"),
    "logout": ("POST", "logout"),
    "dirs_only": ("GET", "dirsOnly"),
    "disk_list": ("GET", "diskList"),
    "disk_mkdir": ("POST", "diskMkdir"),
    "disk_rename": ("POST", "diskRename"),
    "disk_delete": ("POST", "diskDelete"),
    "upload_mappings": ("GET", "uploadMappings"),
    "save_upload_mapping": ("POST", "saveUploadMapping"),
    "delete_upload_mapping": ("POST", "deleteUploadMapping"),
    "upload_status": ("GET", "uploadStatus"),
    "upload_failures": ("GET", "uploadFailures"),
    "upload_failures_retry": ("POST", "retryUploadFailure"),
    "upload_failures_dismiss": ("POST", "dismissUploadFailure"),
    "upload_sweep": ("POST", "uploadSweep"),
    "watcher_start": ("POST", "watcherStart"),
    "watcher_stop": ("POST", "watcherStop"),
    "watcher_status": ("GET", "watcherStatus"),
    "cloud_index_rebuild": ("GET", "cloudIndexRebuildAll"),
    "strm_mappings": ("GET", "strmMappings"),
    "save_strm_mapping": ("POST", "saveStrmMapping"),
    "delete_strm_mapping": ("POST", "deleteStrmMapping"),
    "strm_status": ("GET", "strmStatus"),
    "strm_sync": ("POST", "strmSync"),
    "strm_cleanup_force": ("POST", "strmCleanupForce"),
    "strm_job": ("GET", "strmJob"),
    "strm_cancel": ("POST", "strmCancel"),
    "strm_once": ("POST", "strmOnce"),
    "upload_once": ("POST", "uploadOnce"),
    "upload_conflicts": ("GET", "uploadConflicts"),
    "upload_conflicts_resolve": ("POST", "resolveUploadConflicts"),
    "strm_delete_status": ("GET", "strmDeleteStatus"),
    "strm_state_compare": ("GET", "strmStateCompare"),
    "strm_state_switch": ("POST", "strmStateSwitch"),
    "strm_state_rollback": ("POST", "strmStateRollback"),
    "shadow_report": ("GET", "shadowReport"),
    "logs_list": ("GET", "logsList"),
    "logs_clear": ("POST", "logsClear"),
    "shadow_rebuild": ("POST", "shadowRebuild"),
    "strm_reverse_retry": ("POST", "strmReverseRetry"),
    "strm_delete_resolve": ("POST", "strmDeleteResolve"),
    "task_cancel": ("POST", "taskCancel"),
    "checkin_now": ("POST", "checkinNow"),
    "check_hotfix": ("GET", "checkHotfix"),
    "apply_hotfix": ("POST", "applyHotfix"),
    "restart_app": ("POST", "restartApp"),
    "fnos_inspect": ("POST", "fnosInspect"),
    "fnos_repair": ("POST", "fnosRepair"),
    "link": ("GET", "link"),
    "history": ("GET", "history"),
    "history_clear": ("POST", "clearHistory"),
    "browse_local": ("GET", "browseLocal"),
    "log_tail": ("GET", "logTail"),
    "records": ("GET", "records"),
    "records_clear": ("POST", "recordsClear"),
    "records_count": ("GET", "recordsCount"),
    "strm_mapping_stats": ("GET", "strmMappingStats"),
    "dup_scan": ("POST", "dupScan"),
    "dup_orphan_prune": ("POST", "dupPruneOrphans"),
    "dup_report": ("GET", "dupReport"),
    "dup_clear_preview": ("GET", "dupClearPreview"),
    "dup_clear_history": ("POST", "dupClearHistory"),
    "dup_execute": ("POST", "dupExecute"),
    "dup_restore": ("POST", "dupRestore"),
    "dup_queue": ("GET", "dupQueue"),
    "dup_cloud_status": ("POST", "dupCloudStatus"),
    "dup_purge": ("POST", "dupPurge"),
    "dup_suppress": ("GET", "dupSuppress"),
    "dup_suppress_remove": ("POST", "dupSuppressRemove"),
    "dup_suppress_clear": ("POST", "dupSuppressClear"),
    "dup_suppress_prune_test": ("POST", "dupSuppressPruneTest"),
    "dup_suppress_reconcile": ("POST", "dupSuppressReconcile"),
    "test_notify": ("POST", "testNotify"),
}

GATEWAY_HEADER = "x-trim-userid"
WRITE_DENY_GATEWAY = "未授权：写操作仅允许经 fnOS 网关访问（请从 fnOS 桌面打开应用）"
WRITE_DENY_CSRF = "拒绝跨站请求：来源校验未通过"
TRUSTED_TUNNEL_DOMAINS = ["fnconnect.net", "5ddd.com"]

# 进程级共享限流桶：302 播放中转与 stream 共用 60 req / 60s 滑动窗口
REDIRECT_LIMITER: dict[str, dict] = {}
REDIRECT_PLAY_LOG: dict[str, int] = {}


def error(message: str) -> dict:
    return {"success": False, "message": message, "data": {}}


gateway_error = error


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def json_response(status: int, obj, extra_headers: dict | None = None) -> Response:
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)
    return Response(content=_json_bytes(obj), status_code=status, headers=headers)


def _hostname_from_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text if "//" in text else "//" + text)
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _hostname_from_origin(value: str) -> str | None:
    """严格按 JS new URL(src).hostname；畸形返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        if not parsed.scheme and not parsed.netloc:
            # 相对 URL 在 JS 里解析会失败（无 base）
            return None
        return (parsed.hostname or "").lower()
    except ValueError:
        return None


def same_origin_ok(headers: dict, host: str | None) -> bool:
    src = str(headers.get("origin") or "").strip() or str(headers.get("referer") or "").strip()
    if not src:
        return True
    src_host = _hostname_from_origin(src)
    if src_host is None:
        return False
    for dom in TRUSTED_TUNNEL_DOMAINS:
        if src_host == dom or src_host.endswith("." + dom):
            return True
    if not host:
        return False
    self_host = _hostname_from_url("http://" + str(host))
    if not self_host:
        return False
    return src_host == self_host


def csrf_deny_message(headers: dict) -> str:
    src = str(headers.get("origin") or "").strip() or str(headers.get("referer") or "").strip()
    if not src:
        return WRITE_DENY_CSRF
    try:
        parsed = urlsplit(src)
        origin_host = parsed.hostname
    except ValueError:
        origin_host = None
    if not origin_host:
        return WRITE_DENY_CSRF
    return (
        f"{WRITE_DENY_CSRF}（检测到来源 {origin_host}；请从 fnOS 桌面打开本应用访问。"
        "若经自建反向代理，请确认已透传 Host / X-Forwarded-Host）"
    )


def strip_app_prefix(path: str) -> tuple[str, str]:
    """剥掉网关前缀 /app/<appname>，返回 (剥后路径, 前缀)。"""
    raw = str(path or "/")
    if raw.startswith("/app/"):
        rest = raw[len("/app/"):]
        if rest:
            slash = rest.find("/")
            if slash < 0:
                return "/", "/app/" + rest
            prefix = "/app/" + rest[:slash]
            stripped = rest[slash:] or "/"
            return stripped, prefix
    return raw, ""


def _normalize_path(path: str) -> str:
    p = str(path or "/").rstrip("/")
    return p or "/"


# ── 匿名 302 中转 / stream 请求处理（共享逻辑） ─────────────────────────────


def _client_source(headers: dict, remote_addr: str | None) -> str:
    xff = str(headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    real = str(headers.get("x-real-ip") or "").strip()
    if real:
        return real
    addr = str(remote_addr or "")
    if addr.startswith("::ffff:"):
        addr = addr[len("::ffff:"):]
    return addr or "unknown"


def _take_limit(source: str) -> bool:
    now = int(time.time() * 1000)
    bucket = REDIRECT_LIMITER.get(source) or {"n": 0, "start": now}
    if now - bucket["start"] > 60000:
        bucket["n"] = 0
        bucket["start"] = now
    if bucket["n"] >= 60:
        return False
    bucket["n"] += 1
    REDIRECT_LIMITER[source] = bucket
    if len(REDIRECT_LIMITER) > 4096:
        for key, b in list(REDIRECT_LIMITER.items()):
            if now - b["start"] > 120000:
                REDIRECT_LIMITER.pop(key, None)
    return True


def _encode_location(location: str) -> str:
    # 仿 DDSRem encode_url_fully：Location 全量百分号编码
    base = str(location).split("#")[0]
    safe = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-._~:/?#@!$&'()*+,;=%")
    out = []
    for ch in base:
        if ch in safe:
            out.append(ch)
        else:
            out.append("".join(f"%{b:02X}" for b in ch.encode("utf-8")))
    return "".join(out)


def _is_redirect_path(pathname: str) -> bool:
    return pathname in ("/redirect", "/action/redirect", "/api/v1/plugin/P115LiteAssistant/redirect")


def _is_stream_path(pathname: str) -> bool:
    return pathname in ("/stream", "/action/stream", "/api/v1/plugin/P115LiteAssistant/stream")


async def handle_redirect_request(api, method: str, pathname: str, query: dict, headers: dict,
                                 remote_addr: str | None) -> tuple[int, dict, bytes | None, str | None]:
    """返回 (status, response_headers, body_bytes, location_header)。"""
    is_head = method == "HEAD"
    if method != "GET" and not is_head:
        obj = error("方法不允许")
        return 405, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Connection": "close"}, _json_bytes(obj), None
    pickcode = str(query.get("pickcode") or "")
    sign = str(query.get("sign") or "")
    file_name = str(query.get("file_name") or "")
    expires = str(query.get("expires") or "")
    user_agent = str(headers.get("user-agent") or "")
    source = _client_source(headers, remote_addr)
    if not _take_limit(source):
        obj = error("请求过于频繁，请稍后再试")
        return 429, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Connection": "close"}, _json_bytes(obj), None
    try:
        result = await api.redirectTarget(pickcode, sign, file_name, user_agent, expires)
    except Exception as err:
        logger.warning("匿名取链异常：%s", err)
        obj = error(f"取链失败: {err}")
        return 502, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Connection": "close"}, _json_bytes(obj), None
    if isinstance(result, dict) and result.get("code") == 302:
        location = result.get("url") or ""
        body_url = result.get("url") or ""
        encoded = _encode_location(location)
        out_headers = {"Location": encoded, "Connection": "close", "Cache-Control": "no-store"}
        try:
            play_key = str(pickcode or "")[:32] or "unknown"
            now = int(time.time() * 1000)
            last_play = REDIRECT_PLAY_LOG.get(play_key) or 0
            if now - last_play > 60000:
                REDIRECT_PLAY_LOG[play_key] = now
                if len(REDIRECT_PLAY_LOG) > 4096:
                    for k, ts in list(REDIRECT_PLAY_LOG.items()):
                        if now - ts > 120000:
                            REDIRECT_PLAY_LOG.pop(k, None)
                base_name = str(file_name or "").replace("\\", "/").split("/")[-1][:60]
                label = ("：" + base_name) if base_name else ""
                api.recordLog(
                    "302 播放" + label + "（编号=" + str(pickcode or "")[:4] + "***）",
                    "INFO", "LINK",
                )
        except Exception:
            pass
        body = None if is_head else _json_bytes({"status": "redirecting", "url": body_url})
        return 302, out_headers, body, encoded
    code = int(result.get("code") or 502) if isinstance(result, dict) else 502
    msg = (result.get("message") if isinstance(result, dict) else None) or "取链失败"
    obj = error(msg)
    return code, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Connection": "close"}, _json_bytes(obj), None


async def handle_stream_request(api, method: str, pathname: str, query: dict, headers: dict,
                               remote_addr: str | None) -> tuple[int, dict, object]:
    is_head = method == "HEAD"
    if method != "GET" and not is_head:
        return 405, {"Content-Type": "application/json; charset=utf-8", "Connection": "close"}, _json_bytes(error("方法不允许"))
    pickcode = str(query.get("pickcode") or "")
    sign = str(query.get("sign") or "")
    file_name = str(query.get("file_name") or "")
    expires = str(query.get("expires") or "")
    user_agent = str(headers.get("user-agent") or "")
    range_header = str(headers.get("range") or "")
    source = _client_source(headers, remote_addr)
    if not _take_limit(source):
        return 429, {"Content-Type": "application/json; charset=utf-8", "Connection": "close"}, _json_bytes(error("请求过于频繁，请稍后再试"))
    try:
        result = await api.streamProxy(pickcode, sign, file_name, user_agent, expires, range_header, is_head)
    except Exception as err:
        logger.warning("stream 代理异常：%s", err)
        return 502, {"Content-Type": "application/json; charset=utf-8", "Connection": "close"}, _json_bytes(error(f"stream 代理失败: {err}"))
    if isinstance(result, dict) and result.get("code") == 200:
        out_headers = {"Connection": "close", "Cache-Control": "no-store"}
        if result.get("headers"):
            out_headers.update(result["headers"])
        status = int(result.get("status") or 200)
        if is_head:
            return status, out_headers, b""
        body = result.get("body")
        if body is None and result.get("body_iter") is not None:
            return status, out_headers, result["body_iter"]
        if body is None:
            body = b""
        return status, out_headers, body
    code = int(result.get("code") or 502) if isinstance(result, dict) else 502
    msg = (result.get("message") if isinstance(result, dict) else None) or "取链失败"
    return code, {"Content-Type": "application/json; charset=utf-8", "Connection": "close"}, _json_bytes(error(msg))


# ── 独立 302 relay TCP 监听（线程内 HTTPServer） ─────────────────────────────


class _RelayHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_relay_handler(api, loop: asyncio.AbstractEventLoop):
    class RelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            return

        def _run(self, method: str):
            try:
                parsed = urlsplit(self.path or "/")
                pathname = _normalize_path(parsed.path)
                if not _is_redirect_path(pathname):
                    body = _json_bytes(error("未知动作"))
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(body)
                    return
                query = {}
                if parsed.query:
                    from urllib.parse import parse_qsl
                    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
                        query[k] = v
                headers = {k.lower(): v for k, v in self.headers.items()}
                # 合并重复头（如 Cookie / X-Forwarded-For）
                for key in ("x-forwarded-for",):
                    vals = self.headers.get_all(key) or []
                    if len(vals) > 1:
                        headers[key] = ", ".join(vals)
                remote = self.client_address[0] if self.client_address else None
                fut = asyncio.run_coroutine_threadsafe(
                    handle_redirect_request(api, method, pathname, query, headers, remote), loop
                )
                status, out_headers, body, _loc = fut.result(timeout=120)
                self.send_response(status)
                for k, v in out_headers.items():
                    if k.lower() in ("connection", "content-length"):
                        continue
                    self.send_header(k, v)
                body_bytes = body or b""
                self.send_header("Content-Length", str(len(body_bytes)))
                self.send_header("Connection", "close")
                self.end_headers()
                if method != "HEAD" and body_bytes:
                    self.wfile.write(body_bytes)
            except Exception as err:  # noqa: BLE001
                logger.warning("中转端口请求处理异常：%s", err)
                try:
                    body = _json_bytes({"success": False, "message": "请求格式错误", "data": {}})
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception:
                    pass

        def do_GET(self):
            self._run("GET")

        def do_HEAD(self):
            self._run("HEAD")

        def do_POST(self):
            self._run("POST")

        def do_PUT(self):
            self._run("PUT")

        def do_DELETE(self):
            self._run("DELETE")

    return RelayHandler


class RelayManager:
    def __init__(self, api, loop: asyncio.AbstractEventLoop):
        self.api = api
        self.loop = loop
        self.server: _RelayHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int | None = None
        self._lock = threading.Lock()

    def start(self, port: int) -> None:
        with self._lock:
            if self.server is not None:
                return
            handler = _make_relay_handler(self.api, self.loop)
            srv = _RelayHTTPServer(("0.0.0.0", int(port)), handler)
            self.server = srv
            self.port = int(port)
            t = threading.Thread(target=srv.serve_forever, name="p115-relay", daemon=True)
            self.thread = t
            t.start()
            logger.info("302 播放中转端口已启动：0.0.0.0:%s", port)

    def stop(self) -> None:
        with self._lock:
            srv = self.server
            self.server = None
            self.thread = None
            if srv is not None:
                try:
                    srv.shutdown()
                except Exception:
                    pass
                try:
                    srv.server_close()
                except Exception:
                    pass

    async def rebind(self, port) -> None:
        p = int(port)
        if p < 1 or p > 65535:
            raise ValueError(f"非法中转端口: {port}")
        handler = _make_relay_handler(self.api, self.loop)
        try:
            nxt = _RelayHTTPServer(("0.0.0.0", p), handler)
        except OSError as err:
            raise RuntimeError(str(err)) from err
        old = None
        old_thread = None
        with self._lock:
            old = self.server
            old_thread = self.thread
            self.server = nxt
            self.port = p
            t = threading.Thread(target=nxt.serve_forever, name="p115-relay", daemon=True)
            self.thread = t
            t.start()
        if old is not None:
            try:
                old.shutdown()
                old.server_close()
                logger.info("旧 302 中转端口已关闭")
            except Exception:
                pass
        logger.info("302 播放中转端口已切换：0.0.0.0:%s", p)


# ── FastAPI 应用 ─────────────────────────────────────────────────────────────


class GatewayMiddleware:
    """剥掉网关前缀 /app/<name>，与旧 main.js 的 pathname 处理一致。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        stripped, prefix = strip_app_prefix(path)
        if stripped != path or prefix:
            scope = dict(scope)
            scope["path"] = stripped
            raw = scope.get("raw_path")
            if raw:
                scope["raw_path"] = stripped.encode("latin-1", errors="ignore")
            scope.setdefault("state", {})
            scope["state"]["app_prefix"] = prefix
        await self.app(scope, receive, send)


def resolve_ui_dir() -> Path:
    base = Path(__file__).resolve().parent.parent
    for candidate in (base / "www", base / "ui"):
        if candidate.is_dir():
            return candidate
    return base / "www"


def resolve_static_file(ui_dir: Path, rel: str) -> Path | None:
    if "\x00" in rel or "\\" in rel:
        return None
    try:
        target = (ui_dir.resolve() / rel.lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    base = ui_dir.resolve()
    if target != base and base not in target.parents:
        return None
    return target


def _mime_for(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".js"):
        return "application/javascript; charset=utf-8"
    if lower.endswith(".css"):
        return "text/css; charset=utf-8"
    if lower.endswith(".png"):
        return "image/png"
    return "text/html; charset=utf-8"


def _shutdown_components(api) -> None:
    """停机清理：停止 STRM 联动监听、文件监听与重试定时器，避免退出阶段继续扫描/写盘。"""
    try:
        watcher = getattr(api, "_strmDeleteWatcher", None)
        if watcher is not None and hasattr(watcher, "stop"):
            watcher.stop()
    except Exception:
        pass
    try:
        file_watcher = getattr(api, "_fileWatcher", None)
        if file_watcher is not None and hasattr(file_watcher, "stop"):
            file_watcher.stop()
    except Exception:
        pass
    try:
        clear_retry = getattr(api, "_clearWatchRetry", None)
        if callable(clear_retry):
            clear_retry()
    except Exception:
        pass
    try:
        retry_timer = getattr(api, "_watchRetryTimer", None)
        if retry_timer is not None:
            try:
                from server_common import clearTimeout
            except Exception:
                clearTimeout = None
            if clearTimeout is not None:
                clearTimeout(retry_timer)
            elif hasattr(retry_timer, "cancel"):
                retry_timer.cancel()
            api._watchRetryTimer = None
    except Exception:
        pass


def create_app(data_dir: str | os.PathLike | None = None, ui_dir: str | os.PathLike | None = None) -> FastAPI:
    from server import Server
    from store import Store

    data_path = Path(
        data_dir
        or os.environ.get("P115_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or "/tmp/p115assistant_data"
    )
    data_path.mkdir(parents=True, exist_ok=True)
    ui_path = Path(ui_dir) if ui_dir else resolve_ui_dir()
    store = Store(str(data_path))
    api = Server(store)

    state = {"loop": None, "relay": None, "scheduler": None, "tasks": []}

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        state["loop"] = loop
        try:
            import server_common
            server_common.set_event_loop(loop)
        except Exception:
            pass
        # P2-1：仅在真实服务（cmd/main 设置 P115_APP_LOG）时启用统一时间戳与日志轮转
        log_path = os.environ.get("P115_APP_LOG") or ""
        rotate_task = None
        if log_path:
            try:
                import log_rotate
                log_rotate.installTimestampStreams()
                log_rotate.configureLoggingFormat()
                max_bytes, interval = log_rotate.rotationSettings()

                async def _log_rotate_loop():
                    while True:
                        await asyncio.sleep(interval)
                        try:
                            await asyncio.to_thread(log_rotate.rotateLogIfNeeded, log_path, max_bytes)
                        except Exception:
                            pass

                rotate_task = asyncio.create_task(_log_rotate_loop())
            except Exception as err:  # noqa: BLE001
                logger.warning("日志轮转初始化失败：%s", err)
                rotate_task = None
        state["log_rotate"] = rotate_task
        relay = RelayManager(api, loop)
        state["relay"] = relay
        try:
            relay_port = api.relayPort()
        except Exception as err:  # noqa: BLE001
            logger.warning("读取中转端口失败：%s", err)
            relay_port = 3667
        try:
            relay.start(relay_port)
        except Exception as err:  # noqa: BLE001
            logger.warning("302 中转端口启动失败（不影响主服务）：%s", err)
        api._relistener = relay.rebind
        try:
            api.recordLog(
                "[系统] 已启动 → " + (f"播放中转端口 {relay_port}，" if relay.server else "") +
                "文件监听与自动检查按设置恢复（版本 " + str(api.store.getConfig().get("version") or "") + "）",
                "INFO", "SYSTEM",
            )
        except Exception:
            pass
        for starter in ("_syncWatcher", "_syncStrmDeleteWatcher", "_syncShadowLedger"):
            try:
                fn = getattr(api, starter, None)
                if callable(fn):
                    res = fn()
                    if inspect.isawaitable(res):
                        await res
            except Exception as err:  # noqa: BLE001
                logger.warning("启动同步失败（%s）：%s", starter, err)

        async def _scheduler_loop():
            while True:
                await asyncio.sleep(60)
                try:
                    res = api.schedulerTick()
                    if inspect.isawaitable(res):
                        await res
                except Exception as err:  # noqa: BLE001
                    logger.warning("调度异常：%s", err)

        sched_task = asyncio.create_task(_scheduler_loop())
        state["scheduler"] = sched_task
        try:
            yield
        finally:
            try:
                sched_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await sched_task
            except Exception:
                pass
            if rotate_task is not None:
                try:
                    rotate_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await rotate_task
                except Exception:
                    pass
            _shutdown_components(api)
            try:
                relay.stop()
            except Exception:
                pass
            try:
                api.recordLog("收到退出信号，正在退出", "INFO", "SYSTEM")
            except Exception:
                pass

    app = FastAPI(
        title="115网盘助手",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.add_middleware(GatewayMiddleware)
    app.state.store = store
    app.state.api = api

    async def _call_handler(handler, passed):
        try:
            sig = inspect.signature(handler)
            params = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        except (TypeError, ValueError):
            params = []
            has_varargs = True
        if passed is None:
            has_required = any(p.default is inspect.Parameter.empty for p in params)
            if has_required:
                result = handler(None)
            else:
                result = handler()
        elif params or has_varargs:
            result = handler(passed)
        else:
            result = handler()
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _dispatch(request: Request) -> Response:
        method = request.method.upper()
        pathname = _normalize_path(request.scope.get("path") or "/")
        # 请求上下文（供 STRM 基础地址推导）
        prefix = ""
        try:
            prefix = request.scope.get("state", {}).get("app_prefix", "")
        except Exception:
            prefix = ""
        api._reqMeta = {
            "proto": (request.headers.get("x-forwarded-proto") or "http").split(",")[0].strip() or "http",
            "host": (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip(),
            "prefix": prefix,
        }
        query = {}
        for k, v in request.query_params.multi_items():
            query[k] = v
        headers = {}
        for k, v in request.headers.items():
            headers[k.lower()] = v
        if "x-forwarded-for" in request.headers:
            vals = request.headers.getlist("x-forwarded-for")
            if len(vals) > 1:
                headers["x-forwarded-for"] = ", ".join(vals)
        remote = None
        try:
            client = request.client
            remote = client[0] if client else None
        except Exception:
            remote = None

        # UI 静态托管
        if pathname in ("/", "/index.html"):
            return _serve_ui(ui_path, "index.html")
        if pathname.startswith("/static/"):
            rel = pathname[len("/static/"):] or "index.html"
            return _serve_ui(ui_path, rel)
        if _is_redirect_path(pathname):
            status, out_headers, body, _loc = await handle_redirect_request(
                api, method, pathname, query, headers, remote
            )
            return Response(content=body or b"", status_code=status, headers=out_headers)
        if _is_stream_path(pathname):
            status, out_headers, body = await handle_stream_request(
                api, method, pathname, query, headers, remote
            )
            if hasattr(body, "__aiter__"):
                from fastapi.responses import StreamingResponse

                async def gen():
                    try:
                        async for chunk in body:
                            yield chunk
                    finally:
                        try:
                            await body.aclose()
                        except Exception:
                            pass

                media_headers = {k: v for k, v in out_headers.items() if k.lower() != "content-length"}
                return StreamingResponse(gen(), status_code=status, headers=media_headers)
            return Response(content=body if isinstance(body, (bytes, bytearray, memoryview)) else str(body).encode("utf-8"),
                            status_code=status, headers=out_headers)

        # action 解析
        action_name = ""
        if "/action/" in pathname:
            action_name = pathname.split("/action/", 1)[1].split("/", 1)[0]
        else:
            segs = [s for s in pathname.split("/") if s]
            action_name = segs[-1] if segs else ""
        if action_name not in ACTIONS:
            return json_response(404, error("未知动作"))
        allowed_method, handler_name = ACTIONS[action_name]
        if method != allowed_method:
            return json_response(405, error("方法不允许"))
        handler = getattr(api, handler_name, None)
        if not callable(handler):
            return json_response(500, error("动作执行异常: 未找到处理器"))
        userid = str(headers.get("x-trim-userid") or "")
        if method == "POST":
            if not userid.strip():
                return json_response(403, error(WRITE_DENY_GATEWAY), {"X-Trim-Userid": userid} if userid else None)
            if not same_origin_ok(headers, api._reqMeta.get("host")):
                return json_response(403, error(csrf_deny_message(headers)))
            raw = await request.body()
            payload = None
            if raw:
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    return json_response(400, error("请求体不是 JSON"))
                if payload is None or not isinstance(payload, dict):
                    payload = None
            passed = payload
        else:
            passed = query if len(query) else None
        try:
            result = await _call_handler(handler, passed)
        except Exception as err:  # noqa: BLE001
            logger.warning("动作执行异常：%s", err)
            return json_response(500, error(f"执行异常: {err}"), {"X-Trim-Userid": userid} if userid else None)
        extra = {"X-Trim-Userid": userid} if userid else None
        return json_response(200, result, extra)

    def _serve_ui(ui: Path, rel: str) -> Response:
        target = resolve_static_file(ui, rel)
        if target is None:
            return json_response(403, error("禁止访问"))
        if not target.is_file():
            return json_response(404, error("资源不存在"))
        try:
            data = target.read_bytes()
        except OSError:
            return json_response(404, error("资源不存在"))
        return Response(
            content=data,
            status_code=200,
            headers={
                "Content-Type": _mime_for(rel),
                "Cache-Control": "no-store",
                "Connection": "close",
            },
        )

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def catch_all(request: Request, full_path: str = ""):
        return await _dispatch(request)

    return app


def __getattr__(name: str):
    if name == "app":
        return create_app()
    raise AttributeError(name)
