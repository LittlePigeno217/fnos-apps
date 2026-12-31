"""自用签到后端入口（FastAPI，Unix Socket 由 cmd/main 以 uvicorn --uds 启动）。

职责（骨架阶段）：
- 统一网关把 /app/checkin 前缀透传进来，中间件先剥掉；本地直连无前缀兼容。
- 写请求校验 Origin/Referer 同源；身份为可信 UDS 网关 x-trim-userid 或 Bearer 令牌；
  UI 标记头 x-checkin-ui 仅兼容只读 GET。
- 统一响应：成功 {ok:true,data}，失败 {ok:false,error:{code,message}}。
- 静态托管 app/ui（部署后 www/）下的页面，带目录穿越防护。
- 服务本身不监听 TCP，只接受 uvicorn --uds 传入的 Unix Socket。

安全边界：凭据加密后落盘，对外只回布尔标志，绝不回传明文密码/Cookie。
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import config_store
from backend.auth import authorized, same_origin_ok
from sites import right_forum
from version import VERSION

logger = logging.getLogger("checkin")

APP_NAME = "checkin"
APP_PREFIX = "/app/checkin"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def ok(data=None) -> JSONResponse:
    return JSONResponse(
        {"ok": True, "data": {} if data is None else data},
        headers={"Cache-Control": "no-store"},
    )


def err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def strip_app_prefix(path: str) -> str:
    raw = str(path or "/")
    if raw == APP_PREFIX:
        return "/"
    if raw.startswith(APP_PREFIX + "/"):
        return raw[len(APP_PREFIX):] or "/"
    return raw


def resolve_ui_dir() -> Path:
    base = Path(__file__).resolve().parent.parent
    for candidate in (base / "www", base / "ui"):
        if candidate.is_dir():
            return candidate
    return base / "www"


def resolve_static_file(ui_dir: Path, path: str) -> Path | None:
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


class GatewayMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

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
            await err(403, "cross_site_forbidden", "跨站请求被拒绝")(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _data_dir() -> Path:
    return Path(os.environ.get("CHECKIN_DATA_DIR") or "/tmp/checkin_data")


def _selected_account(cfg: dict, payload: dict) -> dict:
    slug = "right_forum"
    site = (cfg.get("sites") or {}).get(slug) or {}
    accounts = site.get("accounts") or []
    idx = payload.get("account_index")
    if idx is not None:
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            raise config_store.ConfigValidationError("account_index 必须是整数")
        if idx < 0 or idx >= len(accounts):
            raise config_store.ConfigValidationError("指定的恩山账号不存在")
        return accounts[idx]
    inline = payload.get("account")
    if isinstance(inline, dict):
        return inline
    for acc in accounts:
        if str(acc.get("username") or "").strip() or str(acc.get("cookie") or "").strip():
            return acc
    raise config_store.ConfigValidationError("请先填写恩山账号密码或 Cookie")


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="checkin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.data_dir = Path(data_dir) if data_dir is not None else _data_dir()
    app.add_middleware(GatewayMiddleware)

    @app.get("/api/health")
    async def health():
        return ok({"status": "ok", "version": VERSION})

    @app.get("/api/status")
    async def status():
        cfg, errors = config_store.load_config(app.state.data_dir)
        site = (cfg.get("sites") or {}).get("right_forum") or {}
        accounts = site.get("accounts") or []
        return ok({
            "version": VERSION,
            "stack": "python-fastapi + vue3",
            "stage": "骨架迁移（仅恩山每日登录送 1 积分）",
            "enabled": bool(cfg.get("enabled")),
            "cron": cfg.get("cron", "08:10"),
            "credential_errors": len(errors),
            "sites": {
                "right_forum": {
                    "configured": any(
                        str(a.get("username") or "").strip() or str(a.get("cookie") or "").strip()
                        for a in accounts if isinstance(a, dict)
                    ),
                    "enabled": bool(site.get("enabled")),
                    "account_count": len(accounts),
                }
            },
            "pending": ["易破解", "定时与补签", "签到历史", "飞书通知", "应用内热更新"],
        })

    @app.get("/api/config")
    async def get_config():
        cfg, _ = config_store.load_config(app.state.data_dir)
        return ok(config_store.public_config(cfg))

    @app.post("/api/config/right_forum")
    async def save_right_forum(request: Request):
        if not authorized(request, app.state.data_dir):
            return err(401, "unauthorized", "缺少访问令牌或网关身份")
        try:
            payload = await request.json()
            public = config_store.update_site_config(app.state.data_dir, "right_forum", payload)
        except (ValueError, config_store.ConfigValidationError) as exc:
            return err(400, "invalid_config", str(exc))
        return ok(public)

    @app.post("/api/checkin/test")
    async def test_site(request: Request):
        if not authorized(request, app.state.data_dir):
            return err(401, "unauthorized", "缺少访问令牌或网关身份")
        cfg, _ = config_store.load_config(app.state.data_dir)
        try:
            payload = await request.json()
            account = _selected_account(cfg, payload)
            result = right_forum.test_connection(account)
        except config_store.ConfigValidationError as exc:
            return err(400, "invalid_config", str(exc))
        except (ValueError, right_forum.SiteError) as exc:
            return ok({"site": "right_forum", "site_name": "恩山无线论坛",
                       "status": "执行失败", "message": str(exc), "hold_value": None})
        return ok(result)

    @app.post("/api/checkin/run")
    async def run_site(request: Request):
        if not authorized(request, app.state.data_dir):
            return err(401, "unauthorized", "缺少访问令牌或网关身份")
        cfg, _ = config_store.load_config(app.state.data_dir)
        try:
            payload = await request.json()
            account = _selected_account(cfg, payload)
        except config_store.ConfigValidationError as exc:
            return err(400, "invalid_config", str(exc))
        today = datetime.now().strftime("%Y-%m-%d")
        # 本地已领标记：今天已登录过则不碰站点（站点侧无可靠的「今日已领」信号）
        if str(account.get("last_login_date") or "") == today:
            return ok({
                "site": "right_forum",
                "site_name": "恩山无线论坛",
                "status": "今日已签到",
                "message": "今天已登录领取过积分（本地记录），无需重复操作",
                "reward": "+1 积分",
                "reward_value": 1,
                "reward_unit": "积分",
                "hold_value": None,
                "credit_log": "",
            })
        try:
            result = right_forum.run_checkin(account)
        except config_store.ConfigValidationError as exc:
            return err(400, "invalid_config", str(exc))
        except (ValueError, right_forum.SiteError) as exc:
            return ok({"site": "right_forum", "site_name": "恩山无线论坛",
                       "status": "执行失败", "message": str(exc), "reward_value": 0,
                       "reward_unit": "积分", "hold_value": None})
        # 登录成功（或 cookie 登录态确认）即视为已领取，写本地标记
        if result.get("status") in ("签到成功", "今日已签到", "执行成功"):
            config_store.mark_logged_in(
                app.state.data_dir, "right_forum", str(account.get("id") or ""), today)
        return ok(result)

    @app.get("/{full_path:path}")
    async def serve_ui(full_path: str):
        ui_dir = resolve_ui_dir()
        target = resolve_static_file(ui_dir, full_path)
        if target is None or not target.is_file():
            return err(404, "not_found", "页面不存在")
        media_type = MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
        return FileResponse(target, media_type=media_type,
                            headers={"Cache-Control": "no-store"})

    return app


app = create_app()
