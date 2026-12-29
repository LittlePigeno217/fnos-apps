"""教材管理 后端入口（FastAPI，Unix Socket 由 cmd/main 以 uvicorn --uds 启动）。

职责：
- 统一网关把 /app/teaching 前缀透传进来，中间件先剥掉；无前缀的本地直连兼容。
- 身份：可信 Unix Socket 来源的规范 UID 或有效 Bearer；UI 只兼容只读。
  全局管理写接口需管理员或应用访问令牌。
- 写请求（POST/PUT/PATCH/DELETE）校验 Origin/Referer 与 Host 同源；无来源头
  （本地 socket 直连）放行，由身份头把关；跨站 403。
- 统一响应：成功 {ok:true,data}，失败 {ok:false,error:{code,message}}。
- 静态托管 app/ui（部署后 www/）下的页面与资源，带目录穿越防护。
- 服务本身不监听 TCP，只接受 uvicorn --uds 传入的 Unix Socket。

安全边界：凭据只在加密后落盘，对外只回布尔标志；下载器密码只用于登录请求，
绝不回传、不写日志。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import platform
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from backend.core.site_budget import BudgetBlocked
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import config_store
import hotfix
import ptsearch
import qbclient
from version import VERSION

logger = logging.getLogger("teaching")

APP_NAME = "teaching"
APP_PREFIX = "/app/teaching"
AUTH_HEADER = "x-trim-userid"
DOWNLOADER_TIMEOUT = 8.0
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


# ── 响应封装 ──────────────────────────────────────────────────────────────

def ok(data=None, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"ok": True, "data": {} if data is None else data},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


# ── 路径 ──────────────────────────────────────────────────────────────────

def strip_app_prefix(path: str) -> str:
    """剥掉网关前缀 /app/teaching，只剥一层且要求后接 / 或结尾。"""
    raw = str(path or "/")
    if raw == APP_PREFIX:
        return "/"
    if raw.startswith(APP_PREFIX + "/"):
        return raw[len(APP_PREFIX):] or "/"
    return raw


def resolve_ui_dir() -> Path:
    """部署后是 ../www，源码树里是 ../ui。"""
    base = Path(__file__).resolve().parent.parent
    for candidate in (base / "www", base / "ui"):
        if candidate.is_dir():
            return candidate
    return base / "www"


def resolve_static_file(ui_dir: Path, path: str) -> Path | None:
    """把请求路径映射到 ui 目录内的文件；越界或非法返回 None。"""
    if "\x00" in path or "\\" in path:
        return None
    try:
        rel = path.lstrip("/") or "index.html"
        base = ui_dir.resolve()
        target = (base / rel).resolve()
    except (OSError, ValueError):
        return None
    if target != base and base not in target.parents:
        return None
    return target


# ── 中间件：前缀剥离 + 鉴权 + 同源写校验 ──────────────────────────────────

class GatewayMiddleware:
    """纯 ASGI 中间件：先剥前缀，再校验写请求同源。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    @staticmethod
    def log_cross_site(scope: Scope) -> None:
        """记录被拒来源（仅主机名类头，不含令牌/Cookie）；uvicorn 自定义格式化器
        对普通 logger 记录会报 ValueError，故直接写独立诊断文件。"""
        try:
            import os as _os
            from pathlib import Path as _Path
            _h = lambda k: _header(scope, k)
            _line = (
                f"path={scope.get('path','')} host={_h(b'host')!r} origin={_h(b'origin')!r} "
                f"referer={_h(b'referer')!r} x_forwarded_host={_h(b'x-forwarded-host')!r} "
                f"x_forwarded_proto={_h(b'x-forwarded-proto')!r} "
                f"client={scope.get('client')!r} server={scope.get('server')!r}\n"
            )
            _root = _os.environ.get('TEACHING_DATA_DIR') or _os.environ.get('DATA_DIR') or '/app/data'
            with (_Path(_root) / 'cross-site-debug.log').open('a', encoding='utf-8') as _f:
                _f.write(_line)
        except Exception:
            pass

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        stripped = strip_app_prefix(path)
        if stripped != path:
            scope = dict(scope)
            scope["path"] = stripped
            raw = scope.get("raw_path")
            if raw:
                scope["raw_path"] = stripped.encode("latin-1")

        if scope["method"].upper() in WRITE_METHODS and not same_origin_ok(scope):
            GatewayMiddleware.log_cross_site(scope)
            response = err(403, "cross_site_forbidden", "跨站请求被拒绝")
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


def _hostname(value: str) -> str:
    """取 URL 的 hostname（忽略端口/协议）。"""
    value = value.strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value if "//" in value else "//" + value)
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def same_origin_ok(scope: Scope) -> bool:
    """统一同源校验，不信任 UI 标记。"""
    from backend.auth import same_origin_ok as check
    return check(scope)


# ── 应用工厂 ──────────────────────────────────────────────────────────────

def _load_auth_token(data_dir: Path) -> str:
    """所有入口共用安全令牌读写函数，含旧 auth_token.txt。"""
    from backend.config import ensure_auth_token
    return ensure_auth_token(data_dir)


def _provided_token(request: Request) -> str:
    from backend.auth import provided_token
    return provided_token(request)


def _token_matches(provided: str, token: str) -> bool:
    from backend.auth import token_matches
    return token_matches(provided, token)


def _authorized(request: Request, token: str) -> bool:
    from backend.auth import is_gateway_authenticated
    return is_gateway_authenticated(request) or _token_matches(_provided_token(request), token)


def _same_origin_ui(request: Request) -> bool:
    from backend.auth import is_same_origin_ui
    return is_same_origin_ui(request)


def _downloader_base(host: str, port) -> str:
    text = str(host or "").strip().rstrip("/")
    if not text:
        return ""
    if text.lower().startswith(("http://", "https://")):
        try:
            parsed = urlsplit(text)
            if parsed.port is None and port:
                return f"{parsed.scheme}://{parsed.netloc}:{port}"
            return f"{parsed.scheme}://{parsed.netloc}"
        except ValueError:
            return ""
    return f"http://{text}{':' + str(port) if port else ''}"


async def _test_downloader(overrides: dict, config: dict) -> dict:
    dl = config.get("downloader") or {}
    host = overrides.get("host", dl.get("host", ""))
    port = overrides.get("port", dl.get("port", 8080))
    username = overrides.get("username", dl.get("username", ""))
    # ⚠️ 不把已保存的密码发往调用方指定的任意 host（凭据外泄 / SSRF）。
    # 只有目标 host 与已配置 host 一致、且调用方没显式给密码时，才附带存储的密码。
    configured_host = str(dl.get("host") or "").strip()
    req_host = str(overrides.get("host", "")).strip()
    if "password" in overrides:
        password = str(overrides.get("password") or "")
    elif req_host and req_host != configured_host:
        password = ""
    else:
        password = config_store.downloader_password(config)
    base = _downloader_base(host, port)
    if not base:
        raise config_store.ConfigValidationError("请先填写下载器地址（host）")
    try:
        async with httpx.AsyncClient(timeout=DOWNLOADER_TIMEOUT) as client:
            resp = await client.post(
                f"{base}/api/v2/auth/login",
                data={"username": str(username or ""), "password": str(password or "")},
            )
    except httpx.HTTPError:
        return {"reachable": False, "loginOk": False, "statusCode": 0, "message": "无法连接下载器（网络错误或超时）"}
    text = (resp.text or "").strip()
    login_ok = resp.status_code == 200 and text.lower().rstrip(".") == "ok"
    return {
        "reachable": True,
        "loginOk": login_ok,
        "statusCode": resp.status_code,
        "message": "连接成功，登录通过"
        if login_ok
        else ("下载器拒绝了请求（可能是 IP 封禁或 WebUI 未开启）" if resp.status_code == 403 else "已连通，但登录失败（账号或密码不正确）"),
    }


def create_app(data_dir: str | os.PathLike | None = None, ui_dir: str | os.PathLike | None = None) -> FastAPI:
    from backend.services.siteconfig import install_proxy_log_redaction
    install_proxy_log_redaction()
    data_path = Path(
        data_dir
        or os.environ.get("TEACHING_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or "/tmp/teaching_data"
    )
    # 目录已由 fnOS 应用框架建好并带 ACL（teaching 用户需访问）；
    # 仅在目录不存在时补建，且不动已有目录的权限/ACL（GW-03：不强制 0700）。
    data_path.mkdir(parents=True, exist_ok=True)
    # ⚠️ 必须在导入 backend 之前设置：原版后端的 config.py 在导入时读取该变量，
    # 决定数据库 / 图片缓存 / token / 刮削状态的落盘位置（fnOS 下即 @appdata）。
    os.environ["TEACHING_DATA_DIR"] = str(data_path)
    ui_path = Path(ui_dir) if ui_dir else resolve_ui_dir()
    app_dir = Path(__file__).resolve().parent.parent
    store = config_store.ConfigStore(str(data_path))
    store.load()  # 启动即触发缺失/损坏自愈
    auth_token = _load_auth_token(data_path)

    # 原版 standalone 后端的全局实例与契约路由（不创建第二个 FastAPI app）。
    # 导入失败只告警：不能让历史业务接口（健康检查/配置/热更）一起起不来。
    legacy_runtime = None
    legacy_compat = None
    try:
        import backend.runtime as legacy_runtime  # noqa: F811 - 供 lifespan 使用
        import backend.api.compat as legacy_compat

        # 首次导入时 backend.config 已按 TEACHING_DATA_DIR 初始化；若调用方传了
        # 不同的 data_dir（测试/多实例），把全局实例重新绑定过去。
        legacy_runtime.rebind(str(data_path))
    except Exception:  # noqa: BLE001
        logger.exception("原版后端模块导入失败，兼容路由不可用")

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI):
        if legacy_runtime is not None:
            try:
                legacy_runtime.start_background()
            except Exception:  # noqa: BLE001
                logger.warning("原版后台任务启动失败（忽略）", exc_info=True)
        try:
            yield
        finally:
            if legacy_runtime is not None:
                try:
                    legacy_runtime.stop_background()
                except Exception:  # noqa: BLE001
                    logger.warning("原版后台任务停止失败（忽略）", exc_info=True)

    app = FastAPI(
        title="教材管理",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.add_middleware(GatewayMiddleware)

    @app.exception_handler(HTTPException)
    async def _on_http_exception(_request: Request, exc: HTTPException):
        codes = {400: "bad_request", 401: "unauthorized", 403: "forbidden",
                 404: "not_found", 405: "method_not_allowed", 422: "validation_error",
                 429: "rate_limited"}
        detail = exc.detail
        payload = dict(detail) if isinstance(detail, dict) else {}
        code = str(payload.get("code") or codes.get(exc.status_code, "http_error"))
        message = str(payload.get("message") or (detail if isinstance(detail, str) else "请求被拒绝"))
        # 保留 reason/budget、兼容信封字段和 Retry-After；BudgetRoute 的429不改写。
        payload.update(ok=False, error={"code": code, "message": message})
        headers = dict(exc.headers or {})
        headers["Cache-Control"] = "no-store"
        return JSONResponse(payload, status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _on_request_validation(_request: Request, _exc: RequestValidationError):
        # 不回显校验输入，避免请求凭据出现在错误体中。
        return err(422, "validation_error", "请求参数格式不正确")

    @app.exception_handler(config_store.ConfigValidationError)
    async def _on_validation(_request: Request, exc: config_store.ConfigValidationError):
        return err(400, "invalid_config", str(exc))

    @app.exception_handler(hotfix.HotfixError)
    async def _on_hotfix(_request: Request, exc: hotfix.HotfixError):
        if isinstance(exc, hotfix.HotfixFilesPendingError):
            return err(502, "hotfix_files_pending", str(exc))
        return err(502, "hotfix_failed", str(exc))

    @app.exception_handler(Exception)
    async def _on_unhandled(_request: Request, _exc: Exception):
        logger.exception("未处理异常")
        return err(500, "internal_error", "服务内部错误，请稍后重试")

    @app.exception_handler(BudgetBlocked)
    async def _on_budget_blocked(_request: Request, exc: BudgetBlocked):
        return err(429, exc.reason, exc.message or "站点预算受限，请稍后重试")


    @app.middleware("http")
    async def _auth_gate(request: Request, call_next):
        from backend.auth import is_admin_write, is_gateway_admin
        # 本中间件比 GatewayMiddleware 更外层，路径可能仍带网关前缀
        path = strip_app_prefix(request.url.path).rstrip("/") or "/"
        if path == "/api/health":
            return await call_next(request)
        # ⚠️ 匿名图片端点豁免：/api/img、/api/actor-img、/api/library/image 挂在 public_router（无鉴权），
        # <img> 标签无法带 Authorization 头。安全性由 imgproxy 的 host 白名单 / 刮削目录白名单 /
        # library_link 的后端 Emby 配置限制保证。
        if path in ("/api/img", "/api/actor-img", "/api/library/image"):
            return await call_next(request)
        # 手动令牌校验独立端点：自己校验 Bearer，不允许被 UI 头/网关头绕过。
        if path == "/api/auth/verify":
            return await call_next(request)
        # UI 只兼容只读；来源校验不被 UI/Bearer 豁免。
        if request.method.upper() in WRITE_METHODS and not same_origin_ok(request.scope):
            GatewayMiddleware.log_cross_site(request.scope)
            return err(403, "cross_site_forbidden", "跨站请求被拒绝")
        if path.startswith("/api/") and not (
            _authorized(request, auth_token) or _same_origin_ui(request)
        ):
            return err(401, "unauthorized", "未登录：请从 fnOS 桌面打开应用，或提供有效令牌")
        if path.startswith("/api/") and is_admin_write(request) and not (
            _token_matches(_provided_token(request), auth_token) or is_gateway_admin(request)
        ):
            return err(403, "admin_required", "此操作需要管理员身份")
        return await call_next(request)

    @app.get("/api/health")
    async def health():
        applied = hotfix._local_version(str(data_path))
        return ok(
            {
                "service": APP_NAME,
                # version 反映当前运行代码（前端重启轮询看它），
                # applied_version 反映磁盘上已落地的清单版本。
                "version": VERSION if hotfix.is_version(VERSION) else applied,
                "applied_version": applied if hotfix.is_version(applied) else VERSION,
                "node": None,
                "python": platform.python_version(),
            }
        )

    _ui_ver: dict = {"key": None, "hash": ""}

    @app.get("/api/ui-version")
    async def ui_version():
        """前端包指纹（www/index.html 内容 sha256 前 16 位）。

        前端在切回应用 / 切页签时比对，发现变了就自动刷新页面拿新前端。
        按 (mtime, size) 缓存，文件没变不重复读盘。
        """
        target = ui_path / "index.html"
        try:
            st = target.stat()
        except OSError:
            return ok({"hash": ""})
        key = (st.st_mtime_ns, st.st_size)
        if _ui_ver["key"] != key:
            try:
                h = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
            except OSError:
                return ok({"hash": ""})
            _ui_ver["key"] = key
            _ui_ver["hash"] = h
        return ok({"hash": _ui_ver["hash"]})

    @app.get("/api/auth/verify")
    async def auth_verify(request: Request):
        """手动令牌登录校验：只认 Bearer / X-Auth-Token，不被 UI 头或网关头豁免。"""
        if not _token_matches(_provided_token(request), auth_token):
            return err(401, "unauthorized", "令牌无效")
        return ok({"valid": True})

    # DEPRECATED(P2-6)：与 compat 的 /config 并行的第二套入口，前端未使用，保留兼容，勿新增依赖。
    @app.get("/api/config")
    async def get_config():
        return ok(config_store.public_config(store.load()))

    # DEPRECATED(P2-6)：与 compat 的 /config 并行的第二套入口，前端未使用，保留兼容，勿新增依赖。
    @app.put("/api/config")
    async def put_config(request: Request):
        try:
            patch = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return err(400, "bad_request", "请求体不是合法 JSON")
        if not isinstance(patch, dict):
            return err(400, "invalid_config", "请求体必须是 JSON 对象")
        saved = await asyncio.to_thread(store.update, patch)
        return ok(config_store.public_config(saved))

    @app.post("/api/config/test-downloader")
    async def test_downloader(request: Request):
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return err(400, "bad_request", "请求体不是合法 JSON")
        if not isinstance(body, dict):
            return err(400, "invalid_config", "请求体必须是 JSON 对象")
        picked = {k: body[k] for k in ("host", "port", "username", "password") if k in body}
        if "port" in picked:
            port = picked["port"]
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                return err(400, "invalid_config", "端口必须是 1~65535 的整数")
        result = await _test_downloader(picked, store.load())
        return ok(result)

    def _inject_hotfix_proxy() -> None:
        """把应用「网络代理」设置注入热更模块，让热更优先走代理。

        读配置失败一律静默降级为空（不阻断检查/更新）。代理 URL 可能含凭据，
        全程不打印、不写日志。
        """
        url = ""
        try:
            if legacy_runtime is not None:
                raw = legacy_runtime.db.get_setting("proxy") or {}
                if isinstance(raw, str):
                    import json as _json

                    raw = _json.loads(raw)
                if isinstance(raw, dict):
                    url = str(raw.get("url") or "").strip()
        except Exception:  # noqa: BLE001
            url = ""
        hotfix.set_proxy(url)

    @app.get("/api/update/check")
    async def update_check():
        token = config_store.github_token(store.load())
        _inject_hotfix_proxy()
        # 热更检查要拉远端清单（urllib 同步），丢线程池；
        # 缓存 + 串行化避免外网变慢时并发请求堆满线程池；超时直接返回，不长期挂起。
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    hotfix.check_hotfix,
                    str(app_dir),
                    str(data_path),
                    token=token,
                    use_cache=True,
                ),
                timeout=30,
            )
        except asyncio.TimeoutError:
            return err(504, "hotfix_check_timeout", "检查更新超时，请稍后重试")
        return ok(result)

    @app.get("/api/update/applied-notes")
    async def update_applied_notes():
        """本地只读：读取已应用清单里的更新说明，不访问网络。"""
        try:
            result = await asyncio.to_thread(hotfix.applied_notes, str(data_path))
        except Exception:  # noqa: BLE001 - 本地读取失败只降级为无说明
            result = {
                "version": VERSION,
                "available": False,
                "notes": [],
                "notes_url": hotfix.NOTES_URL,
            }
        return ok(result)

    @app.post("/api/update/apply")
    async def update_apply(request: Request):
        creds = None
        raw = await request.body()
        if raw.strip():
            try:
                body = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                return err(400, "bad_request", "请求体不是合法 JSON")
            if isinstance(body, dict):
                creds = {"username": body.get("username", ""), "password": body.get("password", "")}
        token = config_store.github_token(store.load())
        _inject_hotfix_proxy()
        # 下载 + 落盘 + 重启（子进程）都是阻塞操作，丢线程池
        result = await asyncio.to_thread(
            hotfix.apply_hotfix, str(app_dir), str(data_path), creds, token=token
        )
        # apply_hotfix 用 success 字段表达失败（如锁冲突），不能一律包成 ok:true，
        # 否则前端会把失败/无变更当成待重启状态。
        if isinstance(result, dict) and result.get("success") is False:
            msg = str(result.get("message") or "热更失败")
            if "已有热更任务" in msg:
                return err(409, "hotfix_busy", msg)
            return err(502, "hotfix_failed", msg)
        return ok(result)

    @app.post("/api/update/restart")
    async def update_restart(request: Request):
        creds = None
        raw = await request.body()
        if raw.strip():
            try:
                body = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                return err(400, "bad_request", "请求体不是合法 JSON")
            if isinstance(body, dict):
                creds = {"username": body.get("username", ""), "password": body.get("password", "")}
        result = await asyncio.to_thread(
            hotfix.restart_apply, str(data_path), creds, app_dir=str(app_dir)
        )
        if isinstance(result, dict) and result.get("success") is False:
            msg = str(result.get("message") or "重启失败")
            status = 409 if "已有热更任务" in msg else 400
            return err(status, "hotfix_restart_failed", msg)
        return ok(result)

    # ── 业务：PT 搜索 / 推送下载 / 任务列表 / 刮削归档 ────────────────────

    def _qb_client(config: dict):
        """按配置构造 qB 客户端；未启用或缺 host 返回 None。密码只在构造时使用。"""
        dl = config.get("downloader") if isinstance(config.get("downloader"), dict) else {}
        host = str(dl.get("host") or "").strip()
        if not host or not dl.get("enabled"):
            return None
        port = dl.get("port", 8080)
        return qbclient.QBClient(
            f"http://{host}:{port}",
            username=str(dl.get("username") or ""),
            password=config_store.downloader_password(config),
        )

    def _close_quietly(client) -> None:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响响应
                pass

    async def _read_json(request: Request):
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return body if isinstance(body, dict) else None

    # DEPRECATED(P2-6)：前端未调用的历史搜索入口，保留兼容，勿新增依赖。
    @app.post("/api/search")
    async def api_search(request: Request):
        body = await _read_json(request)
        if body is None:
            return err(400, "bad_request", "请求体不是合法 JSON 对象")
        keyword = body.get("keyword")
        if not isinstance(keyword, str) or not keyword.strip():
            return err(400, "bad_request", "keyword 不能为空")
        page = body.get("page", 0)
        if isinstance(page, bool) or not isinstance(page, int) or not 0 <= page <= 10000:
            return err(400, "bad_request", "page 必须是 0~10000 的整数")
        items, messages = await asyncio.to_thread(ptsearch.search, store.load(), keyword.strip(), page)
        return ok({"items": items, "messages": messages})

    # DEPRECATED(P2-6)：前端未调用的并行推送入口，保留兼容，勿新增依赖。
    @app.post("/api/download/push")
    async def api_download_push(request: Request):
        body = await _read_json(request)
        if body is None:
            return err(400, "bad_request", "请求体不是合法 JSON 对象")
        site_id = body.get("siteId")
        torrent_id = body.get("torrentId")
        if not isinstance(site_id, str) or not site_id.strip():
            return err(400, "bad_request", "siteId 不能为空")
        if not isinstance(torrent_id, str) or not torrent_id.strip():
            return err(400, "bad_request", "torrentId 不能为空")
        title = body.get("title") if isinstance(body.get("title"), str) else ""
        download_url = body.get("downloadUrl") if isinstance(body.get("downloadUrl"), str) else ""
        save_path = body.get("savePath") if isinstance(body.get("savePath"), str) else ""
        category = body.get("category") if isinstance(body.get("category"), str) else ""

        config = store.load()
        url = download_url.strip()
        if not url:
            url, dl_err = await asyncio.to_thread(
                ptsearch.download_url, config, site_id.strip(), torrent_id.strip()
            )
            if dl_err or not url:
                return err(502, "download_url_failed", dl_err or "获取下载地址失败")

        client = _qb_client(config)
        if client is None:
            return err(400, "downloader_disabled", "未启用下载器或未填写下载器地址")

        try:
            login_ok, login_msg = await asyncio.to_thread(client.login)
            if not login_ok:
                return err(502, "downloader_login_failed", login_msg)
            added, add_msg, torrent_hash = await asyncio.to_thread(
                client.add_url,
                url,
                save_path=save_path or None,
                category=category or None,
            )
            if not added:
                return err(502, "download_push_failed", add_msg)
            return ok({"hash": torrent_hash, "message": add_msg, "title": title})
        finally:
            _close_quietly(client)

    # DEPRECATED(P2-6)：前端未调用的历史任务查询入口，保留兼容，勿新增依赖。
    @app.get("/api/download/tasks")
    async def api_download_tasks():
        client = _qb_client(store.load())
        if client is None:
            return ok({"tasks": []})
        try:
            login_ok, login_msg = await asyncio.to_thread(client.login)
            if not login_ok:
                return err(502, "downloader_tasks_failed", login_msg)
            tasks = await asyncio.to_thread(client.tasks)
            return ok({"tasks": tasks})
        finally:
            _close_quietly(client)

    # 原版 standalone 的契约路由（前端 Console 那套 {success,data,message} 信封）。
    # 必须放在静态 catch-all 之前注册，否则 /api/* 会被静态路由吃掉。
    # public_router 是匿名端点（图片代理等 <img>/<video> 直接访问）。
    if legacy_compat is not None:
        try:
            app.include_router(legacy_compat.public_router)
            app.include_router(legacy_compat.router)
        except Exception:  # noqa: BLE001
            logger.exception("原版契约路由挂载失败，仅保留 fnOS 原生接口")

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    async def static(full_path: str):
        target = resolve_static_file(ui_path, "/" + full_path if full_path else "/")
        if target is None:
            return err(403, "forbidden", "禁止访问")
        if not target.is_file():
            return err(404, "not_found", "资源不存在")
        media_type = MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            # fnOS 桌面端把应用页放进 /appview 的 iframe；X-Frame-Options: DENY
            # 会让 Chromium 拒帧并显示「10.10.10.3 拒绝连接」，故不设 XFO
            # （与同机正常运行的 p115assistant 一致）。
        }
        if target.name == "index.html":
            headers["Cache-Control"] = "no-store"
            headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'"
        else:
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return FileResponse(target, media_type=media_type, headers=headers)

    @app.api_route("/{full_path:path}", methods=["POST", "PUT", "PATCH", "DELETE"])
    async def method_not_allowed(full_path: str):
        return err(405, "method_not_allowed", "方法不允许")

    return app


def __getattr__(name: str):
    """uvicorn 以 `main:app` 取属性；延迟创建，导入模块本身不产生任何磁盘副作用。"""
    if name == "app":
        return create_app()
    raise AttributeError(name)
