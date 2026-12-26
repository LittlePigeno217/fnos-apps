"""
原插件 API 契约复刻层。

目标：让移植过来的原插件前端（Console.vue + 9 视图 + 6 设置面板）
不改一行代码就能工作。

统一响应信封（前端 usePluginApi.ts 的 unwrap 认这两种都行）：
    {"success": true,  "data": ..., "message": ""}
    {"success": false, "data": null, "message": "..."}

端点对照（前端实际调用的 30 个）：
    bootstrap / rankings / actors / actor / detail / search
    tasks / tasks/search / tasks/download / tasks/acquire / tasks/cancel
    queue / queue/cancel / queue/discard / queue/return
    downloads / subs / favs / memory / library / library/refresh
    pt-square / media-libraries / bt-sources / remotes
    rule / sites / notices / notify / notify/test
    img / longimage / cache/clean / check / auth
"""

from functools import wraps
from ..core.site_budget import (get_budget, current_priority, Priority, BudgetBlocked,
                                request_denial, record_denial, request_timeout, default_risk_alerts, MODES)
from ..core import catalog
import asyncio
import base64
import hashlib
import json
import logging
import re
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote
from typing import Annotated, Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from ..auth import require_auth
from .. import fnos_api
from ..clients import javdb
from ..services import pt_square
from ..services import actor_rank
from ..services import cache as cache_service

logger = logging.getLogger(__name__)

class BudgetRoute(APIRoute):
    """捕获所有兼容路由（包括线程内已吞异常）的请求级拒绝。"""
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def call(request):
            scope = {}
            token = request_denial.set(scope)
            try:
                try:
                    response = await handler(request)
                except BudgetBlocked as error:
                    record_denial(error)
                    response = None
                if scope.get('error'):
                    return _deny(scope['error'])
                return response
            finally:
                request_denial.reset(token)
        return call


router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)], route_class=BudgetRoute)

#: 匿名路由：图片代理等浏览器 <img>/<video> 直接访问的端点。
#: 这些标签无法带 Authorization 头，必须独立挂载且不校验 token。
#: 安全性由 imgproxy 的 host 白名单保证（防 SSRF）。
public_router = APIRouter(prefix="/api", route_class=BudgetRoute)

#: 已经代理过的图片地址（相对 / 带应用前缀 / 完整同源）。
#: 用于 _proxy_url 的幂等判断，防止重复包一层导致 404。
_PROXIED_RE = re.compile(r"^(?:[a-z]+://[^/]+)?(?:/app/teaching)?/api/img\?url=", re.I)


def _parse_size_to_mb(text: str) -> float:
    """
    把 "8.11GB" / "512MB" / "1.2 TB" 这类可读串解析成 MB 数。

    网页兜底（javdb_web.py）给的是 size_text，cli 给的是数字 MB；
    两条链路要归一化才能一起排序/展示。解析不出来就当 0。
    """
    import re as _re

    s = str(text or "").strip().upper().replace(" ", "")
    if not s:
        return 0.0
    m = _re.match(r"^([\d.]+)\s*(TB|GB|MB|KB|B)$", s)
    if not m:
        # 没单位但像数字，按 MB 处理
        try:
            return float(s)
        except ValueError:
            return 0.0
    try:
        val = float(m.group(1))
    except ValueError:
        return 0.0
    unit = m.group(2)
    factor = {"TB": 1024 * 1024, "GB": 1024, "MB": 1, "KB": 1 / 1024, "B": 1 / (1024 * 1024)}
    return val * factor.get(unit, 1)


def _human_size(n: float) -> str:
    """字节数 → 人类可读（照抄原插件 scoring.human_size 的档位）。"""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def _web_status() -> Dict[str, Any]:
    """网页兜底通道的运行状态（额度、间隔）。"""
    try:
        from ..clients import javdb_web

        return javdb_web.status()
    except Exception:
        return {}


def _ban_text(sec: int) -> str:
    """
    封禁剩余时长 → 人类可读（秒进制的唯一换算点）。

    按量级切档，避免出现「1440 小时」这种荒唐数字：
      < 1 分钟  → 不到 1 分钟
      < 1 小时  → N 分钟
      < 1 天    → N 小时 M 分钟
      >= 1 天   → N 天 M 小时
    """
    if sec <= 0:
        return ""
    if sec < 60:
        return "不到 1 分钟"
    if sec < 3600:
        return f"{sec // 60} 分钟"
    if sec < 86400:
        h, m = divmod(sec, 3600)
        return f"{h} 小时 {m // 60} 分钟" if m >= 60 else f"{h} 小时"
    d, rest = divmod(sec, 86400)
    h = rest // 3600
    return f"{d} 天 {h} 小时" if h else f"{d} 天"


def ok(data: Any = None, message: str = "") -> Dict[str, Any]:
    """成功信封。"""
    return {"ok": True, "success": True, "data": data, "message": message}


def fail(message: str, data: Any = None, *, code: str = "request_failed") -> Dict[str, Any]:
    """失败信封。"""
    from ..services import siteconfig

    message = siteconfig.redact_proxy_text(message)
    if 'JavDB' in message or 'javdb' in message:
        snap = get_budget().snapshot()
        if snap['blocked']:
            record_denial(BudgetBlocked(snap['reason'], snap['left_sec']))
            data = dict(data if isinstance(data, dict) else {}, **{k: snap[k] for k in ('reason', 'left_sec', 'until', 'until_text')})
            message = snap['reason_text']
    return {"ok": False, "error": {"code": code, "message": message},
            "success": False, "data": data, "message": message}


def _deny(error: BudgetBlocked) -> JSONResponse:
    """网关无关统一拒绝信封：429 + Retry-After + reason/left_sec/until。"""
    body = {'ok': False, 'error': {'code': 'rate_limited', 'message': error.message},
            'success': False, 'message': error.message,
            'data': dict(error.to_dict(), budget=get_budget().snapshot())}
    return JSONResponse(body, status_code=429, headers={'Retry-After': str(error.left_sec)})


def _cache_meta(data):
    return {key: data[key] for key in ('stale', 'stale_since', 'refresh_deferred', 'negative') if key in data}


def _risk_route(default=Priority.USER):
    def decorate(fn):
        @wraps(fn)
        async def call(*args, **kw):
            priority = default
            if kw.get('priority') == 'prefetch':
                priority = Priority.PREFETCH
            token = current_priority.set(priority)
            try:
                return await fn(*args, **kw)
            finally:
                current_priority.reset(token)
        return call
    return decorate


def _local_auth(jc):
    """状态查询只读取本地保存状态，不隐式探测源站或执行 CLI。"""
    web = _web_status()
    cached = getattr(jc, '_cli_auth_checked', None)
    return {'ok': bool(web.get('has_session') or (cached and cached[1])),
            'account': web.get('username') or '', 'source': 'local',
            'message': '本地保存状态；点击重新检测才验证登录是否有效'}



# ---------------------------------------------------------------- bootstrap

@router.get("/bootstrap")
async def api_bootstrap() -> Dict[str, Any]:
    """首屏数据：版本、配置、统计、账号状态。"""
    from .. import config
    from ..runtime import db

    rule = db.get_rule()
    jc = javdb.get_client()

    # auth_check 会调 javdb-cli 子进程（同步阻塞），丢线程池别卡事件循环。
    auth = _local_auth(jc)

    return ok(
        {
            "version": config.VERSION,
            "rule": rule,
            "javdb": {
                "available": jc.available(),
                "budget": get_budget().snapshot(),
                "auth": auth,
                # 封禁状态让前端能提示，不再让用户对着 404 猜
                #
                # ⚠️ 单位陷阱（2026-12-06 修）：
                #    ban_seconds_left() 返回的是**秒**，但前端曾把它当分钟，
                #    又除以 60 换算成小时 —— 86340 秒被显示成「1440 小时」。
                #    现在后端直接给出三档，前端不再做任何单位换算。
                "banned": javdb.is_banned(),
                "ban_left_sec": javdb.ban_seconds_left(),
                "ban_left_min": javdb.ban_seconds_left() // 60,
                "ban_text": _ban_text(javdb.ban_seconds_left()),
                "ban_until": javdb.ban_until_text(),
            },
            "stats": {
                "downloads": db.count_downloads(),
                "tasks": db.count_tasks(),
                "queue": 0,
            },
        }
    )


# ---------------------------------------------------------------- JavDB 登录凭据暂存
#
# 为什么需要：cli 的 `auth login --challenge` 阶段是独立进程，不保留上一阶段的
# 密码，必须再给一次。但前端已经提交过密码了，不该让它在浏览器里多存一份。
# 所以这里把凭据暂存在服务端内存，用一个随机 ticket 关联 5 分钟。
#
# 约束：
#   · 只在内存，不落盘、不写日志
#   · 一次性：取走即删（不管后续成功还是失败）
#   · 5 分钟过期，后台不会自己清（取的时候顺便清过期项，量极小无所谓）
_CRED_STASH: Dict[str, Any] = {}
_CRED_TTL = 300


def _stash_cred(username: str, password: str, challenge: str) -> str:
    """暂存凭据，返回不透明 ticket。"""
    import secrets
    import time as _t

    now = _t.time()
    # 顺手清过期的（正常并发很低，不值得单独开线程）
    for k in [k for k, v in _CRED_STASH.items() if now - v["at"] > _CRED_TTL]:
        _CRED_STASH.pop(k, None)

    ticket = secrets.token_urlsafe(24)
    _CRED_STASH[ticket] = {
        "username": username,
        "password": password,
        "challenge": challenge,
        "at": now,
    }
    return ticket


def _take_cred(ticket: str) -> Dict[str, str]:
    """取出并销毁凭据。过期或不存在返回空 dict。"""
    import time as _t

    if not ticket:
        return {}
    item = _CRED_STASH.pop(ticket, None)   # 一次性，取走即删
    if not item:
        return {}
    if _t.time() - item["at"] > _CRED_TTL:
        return {}
    return item


@router.post("/javdb/captcha")
async def api_javdb_captcha(body: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """
    取一张登录验证码（官网 Web 通道）。

    前端只取图、不带请求体；旧前端会传一个空 JSON。
    两种都必须接受，否则 FastAPI 会直接吐 422（没有 success/data），
    前端解包拿到 undefined 后会在读 d.ok 时崩溃。

    ⚠️ 2026-12-15 最终方案：
    javdb-cli v0.9.0 的 App 协议已失效 —— 它内部硬编码 AppVersion="1.9.28"，
    而 JavDB 服务端对 1.9.28 的 /startup 一律返回 UpgradeRequired，导致
    `auto select host` 四个镜像全部探测失败，走不到登录步骤。
    （上游 bug：auth.go 用 1.9.43，types.go 却还是 1.9.28）

    所以现在走**官网 Web 会话**：不需要 cli、不需要 App API。

    返回 {ok, captchaKey, image: "data:image/gif;base64,...", expiresIn}
    验证码 5 分钟有效、一次性使用；不 OCR、不缓存、不自动猜。
    """
    try:
        from ..clients import javdb_web

        # 取验证码含 2 次 HTTP + 4 秒限速间隔，同步调用会冻结事件循环 → 丢线程池
        res = await asyncio.to_thread(javdb_web.captcha)
    except Exception as e:
        logger.warning("取 JavDB 验证码失败：%s", e)
        return ok({"ok": False, "message": "取验证码失败：%s" % type(e).__name__})

    if not res.get("ok"):
        logger.warning("取 JavDB 验证码失败：%s", res.get("message"))
    return ok(res)


@router.post("/javdb/web-login")
async def api_javdb_login_captcha(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    用验证码完成 JavDB 官网登录。

    body: {username, password, captchaKey, code}

    ⚠️ 密码只在本次请求里传给登录函数，不写日志、不落库、不回传。
    成功后只保存 {username, cookies} 到 data/javdb-web.json（0600）。
    """
    try:
        from ..clients import javdb_web

        # 登录含多次 HTTP + 4 秒限速间隔，最坏十几秒；同步调用会冻结全站 → 丢线程池
        res = await asyncio.to_thread(
            javdb_web.login,
            str(body.get("username") or ""),
            str(body.get("password") or ""),
            str(body.get("captchaKey") or body.get("ticket") or ""),
            str(body.get("code") or ""),
        )
    except Exception as e:
        logger.warning("JavDB 网页登录异常：%s", e)
        return ok({"ok": False, "logged_in": False,
                   "message": "登录失败：%s" % type(e).__name__})

    if res.get("ok"):
        javdb.reset_client()
        logger.info("JavDB 网页登录成功")
    else:
        logger.warning("JavDB 网页登录失败：%s", res.get("message") or res.get("reason"))
    return ok(res)


@router.post("/javdb/cli-login")
async def api_javdb_cli_login(
    body: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """
    顺带登录 JavDB CLI 备用通道（App API + 本地 OCR 自动识别验证码）。

    body: {username, password}

    ⚠️ 密码只在本次请求里传给 auth_login_ocr（内部用临时 0600 凭据文件，用完即删），
       不写日志、不落库、不回传。CLI 与网页登录态分开保存（独立 auth.json）。
    """
    body = body or {}
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return ok({"ok": False, "logged_in": False, "message": "请填写账号和密码"})
    try:
        res = await asyncio.to_thread(
            javdb.get_client().auth_login_ocr, username, password
        )
    except Exception as e:
        logger.warning("JavDB CLI 登录异常：%s", type(e).__name__)
        return ok({"ok": False, "logged_in": False,
                   "message": "备用通道登录异常：%s" % type(e).__name__})

    if res.get("ok"):
        logger.info("JavDB CLI 备用通道登录成功")
    else:
        logger.info("JavDB CLI 备用通道登录未成功：%s", res.get("reason") or "failed")
    return ok(res)


@router.post("/javdb/logout")
async def api_javdb_logout() -> Dict[str, Any]:
    """清除本地 JavDB 网页会话（不请求官网）。"""
    try:
        from ..clients import javdb_web

        res = javdb_web.logout()
        javdb.reset_client()
        return ok(res)
    except Exception as e:
        logger.warning("清除 JavDB 会话失败：%s", e)
        return ok({"ok": False, "message": "清除失败：%s" % type(e).__name__})


@router.post("/javdb/login")
async def api_javdb_login(body: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """
    JavDB 账号登录（旧接口）。

    现在等价于 /javdb/captcha 的阶段 1（会返回验证码图）。
    保留是为了不破坏旧前端；新前端走 /javdb/captcha + /javdb/web-login。
    """
    return await api_javdb_captcha(body)


@router.post("/javdb/clear-ban")
async def api_javdb_clear_ban() -> Dict[str, Any]:
    """手动清除封禁熔断（用户确认账号已恢复时用）。"""
    javdb.clear_ban()
    return ok({"cleared": True})


# ---------------------------------------------------------------- 榜单

@router.get("/rankings")
@_risk_route(Priority.DISCOVER)
async def api_rankings(
    period: str = "week",
    kind: str = "censored",
) -> Dict[str, Any]:
    """
    榜单。period=day/week/month，kind=censored/uncensored/western/fc2

    数据源：javdb-cli（约 760ms，缓存 10 分钟）
    """
    jc = javdb.get_client()
    # 榜单抓取会打网络（网页/cli），同步阻塞 → 丢线程池
    data = await asyncio.to_thread(jc.rankings, period=period, kind=kind)
    if data is None:
        return fail(f"榜单抓取失败：{jc.last_error or '站点超时或代理不可达'}", {"movies": []})

    # 一次读入 num2thumb，整页海报地址都先走本地缓存
    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    movies = await asyncio.to_thread(_proxy_movies, data.get("movies") or [], thumbs, avatar_writes)
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))

    # ⚠️ 2026-12-13 用户要求：发现页卡片也加「无码」标识（和广场页的中字标一样）。
    #
    # 判定依据是**榜单分类本身**，不是逐条推断：
    #   javdb 的 rank kind=uncensored 抓的就是无码榜，这一榜里的每一条都是无码片
    #   （实测番号形如 120826_100 / 120526-001，是日期型天然无码番号）。
    #
    # 为什么不用 crack_model 判断：crack_model 是 **LTX（AI 破解去马赛克）**，
    #   在有码榜里出现（实测 censored 榜 60 条里 8 条 crack_model=LTX）。
    #   「AI 破解」和「原生无码」是两回事，混在一起标「无码」会误导。
    #   LTX 已经由前端 crack 字段单独显示。
    if kind == "uncensored":
        for m in movies:
            m["is_uncensored"] = True

    # ⚠️ 2026-12-12 用户要求：发现页和广场页的下载标识要统一。
    #    原来这里不查台账，发现页完全看不到「已下载/曾下载」。
    #    复用广场页同一个函数，保证两边判定口径完全一致
    #    （番号归一化匹配 + completed/paused/downloading/deleted 四态）。
    try:
        from ..services.pt_square import _mark_downloaded

        await asyncio.to_thread(_mark_downloaded, movies)
    except Exception:                                        # noqa: BLE001
        # 台账读不到不该让榜单整个失败，静默降级为「无标识」
        logger.warning("[rankings] 补下载状态失败，榜单照常返回", exc_info=True)

    return ok({"movies": movies, "period": period, "kind": kind, **_cache_meta(data)})


@router.get("/discover")
@_risk_route(Priority.DISCOVER)
async def api_discover(
    kind: str = "censored",
    page: int = 1,
    year: str = "",
    month: str = "",
    has_magnets: bool = False,
    sort: str = "",
    main: Annotated[Optional[List[str]], Query()] = None,
    order: str = "",
    tag: Annotated[Optional[List[str]], Query()] = None,
) -> Any:
    """
    发现页分类最新（按源站翻页）：javdb 官网 /tags(/<kind>)?c10=1，每页约 40 部。

    与 /rankings 的差别：榜单固定 60 部、源站无翻页；分类列表支持官网 page 参数，
    供发现页「加载更多」继续向后取源站下一页。未登录 javdb 网页时会失败。

    筛选参数均可选，非法值直接 400 拒绝；官网网页会话可用时优先按 /tags 源站参数
    （c10/c11/cN）取数，网页不可用/不支持的筛选回退命令行通道。
    kind: censored / uncensored / western / fc2 / anime
    main: 可重复，p/z/k/m/c/s/i/v；order: asc/desc（仅 release 排序生效）；tag: 可重复，内容标签 id
    """
    y = str(year or "").strip()
    m_raw = str(month or "").strip()
    s = str(sort or "").strip().lower()
    if y and not javdb.BROWSE_YEAR_RE.match(y):
        return _search_bad_request("年份格式无效（需四位数字，如 2025）")
    m = 0
    if m_raw:
        try:
            m = int(m_raw)
        except (TypeError, ValueError):
            return _search_bad_request("月份无效（需 1-12）")
        if m < 1 or m > 12:
            return _search_bad_request("月份无效（需 1-12）")
    if s and s not in javdb.BROWSE_SORTS:
        return _search_bad_request(f"不支持的排序方式：{s}")

    def _as_list(v: Any) -> List[str]:
        if v is None:
            return []
        if isinstance(v, (list, tuple)):
            return list(v)
        return [v]

    mains: List[str] = []
    for raw in _as_list(main):
        v = str(raw or "").strip().lower()
        if v not in javdb.BROWSE_MAINS:
            return _search_bad_request(f"不支持的主分类：{raw}")
        if v not in mains:
            mains.append(v)
    ord_v = str(order or "").strip().lower()
    if ord_v and ord_v not in javdb.BROWSE_ORDERS:
        return _search_bad_request(f"不支持的排序方向：{order}")
    tags: List[str] = []
    for raw in _as_list(tag):
        v = str(raw or "").strip()
        if not v:
            return _search_bad_request("标签不能为空")
        if len(v) > javdb.BROWSE_TAG_MAX_LEN:
            return _search_bad_request("标签参数过长")
        if v not in tags:
            tags.append(v)
    if page < 1:
        return _search_bad_request("页码必须从 1 开始")

    jc = javdb.get_client()
    extra = {}
    if mains:
        extra["main"] = mains
    if ord_v:
        extra["order"] = ord_v
    if tags:
        extra["tags"] = tags
    if extra:
        data = await asyncio.to_thread(
            jc.category_latest, kind, page, y, m, bool(has_magnets), s, **extra
        )
    else:
        data = await asyncio.to_thread(
            jc.category_latest, kind, page, y, m, bool(has_magnets), s
        )
    if data is None:
        return fail(
            f"分类列表抓取失败：{jc.last_error or '站点超时或未登录 javdb 网页'}",
            {"movies": [], "page": page, "has_more": False},
        )
    # 一次读入 num2thumb，整页海报地址都先走本地缓存
    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    movies = await asyncio.to_thread(_proxy_movies, data.get("movies") or [], thumbs, avatar_writes)
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
    if str(kind or "").strip().lower() == "uncensored":
        for m in movies:
            m["is_uncensored"] = True
    try:
        from ..services.pt_square import _mark_downloaded

        await asyncio.to_thread(_mark_downloaded, movies)
    except Exception:                                        # noqa: BLE001
        logger.warning("[discover] 补下载状态失败", exc_info=True)
    return ok(
        {
            "movies": movies,
            "kind": kind,
            "page": int(data.get("page") or page),
            "has_more": bool(data.get("has_more")),
            "total_pages": int(data.get("total_pages") or page),
            **_cache_meta(data),
        }
    )


def _proxy_url(url: str, number: str = "", slot: str = "") -> str:
    """
    把图床地址转成本服务代理地址（前端直接当 img src 用）。

    ⚠️ 幂等：已经是 /api/img?url=... 的直接返回，不再套一层。
       2026-12-06 事故：收藏演员时把**已代理**的地址存进了 actor_fav.avatar，
       读取时又代理一次，得到
         /api/img?url=%2Fapi%2Fimg%3Furl%3Dhttps...
       内层 url 参数被当成了相对路径，图片 404 ——
       表现为「演员 TAB 的头像全是空的，但点进作品史头像却正常」。

    ⚠️ 2026-12-16 补：带应用前缀的代理地址（/app/teaching/api/img?...）
       也算已代理。前端 mediaUrl() 会补前缀，而补过前缀的地址
       如果被写回库（收藏演员），原来的判断认不出来，又套了一层。

    ⚠️ 2026-12-15 新增 number / slot
    --------------------------------
    图片磁盘缓存按番号分目录存（<cache>/images/SSIS-001/poster.jpg），
    所以代理 URL 要把番号和「这张图是干嘛的」一起带上，
    否则缓存层不知道往哪个目录写，只能退回 sha1 命名（无法按番号找图）。
    """
    if not url:
        return ""
    text = str(url).strip()
    if not text:
        return ""
    # 已经代理过（相对路径、带应用前缀、或完整同源地址）就别重复包
    if text.startswith("/api/img?url="):
        return text
    if _PROXIED_RE.match(text):
        return text
    out = "/api/img?url=" + quote(text, safe="")
    if number:
        out += "&number=" + quote(str(number), safe="")
    if slot:
        out += "&slot=" + quote(str(slot), safe="")
    return out


def _poster_url(number: str, upstream: str, thumb_cache: Optional[Dict[str, str]] = None,
                slot: str = "poster") -> str:
    """
    海报/缩略图地址：先查本地 num2thumb 缓存，没命中再用源站地址包代理。

    ⚠️ 2026-12-18 P1-4：封面与竖版缩略图必须用不同 slot（poster / thumb）。
      磁盘缓存按 number+slot 定位文件，之前两者都是 poster —— 先请求的那张
      会占据缓存位，后请求的直接拿到错尺寸的图。
      命中 num2thumb 时两者统一复用缓存里的封面地址（同一张图，不重复取）。
    """
    if number and thumb_cache:
        hit = thumb_cache.get(pt_square._norm_for_thumb(number))
        if isinstance(hit, str) and hit.strip():
            return hit.strip()
    return _proxy_url(upstream, number=number, slot=slot)


def _avatar_url(name: str, upstream: str, thumb_cache: Optional[Dict[str, str]] = None,
                writes: Optional[Dict[str, str]] = None) -> str:
    """演员头像地址：先查同一份 num2thumb 缓存，键用 actor:<名字>。"""
    key = ("actor:" + str(name).strip()) if str(name or "").strip() else ""
    norm = pt_square._norm_for_thumb(key) if key else ""
    if norm and thumb_cache:
        hit = thumb_cache.get(norm)
        if isinstance(hit, str) and hit.strip():
            return hit.strip()
    url = _proxy_url(upstream, number=key, slot="avatar")
    if url and norm and thumb_cache is not None:
        thumb_cache[norm] = url
        if writes is not None:
            writes[norm] = url
    return url



def _cached_movie_titles(movies: List[Dict[str, Any]]) -> Dict[str, str]:
    from ..services import title_translate

    return title_translate.cache_titles_map([
        str(m.get("number") or m.get("code") or "")
        for m in movies if isinstance(m, dict) and m.get("has_number") is not False
    ])


_RELEASE_NAME_RE = re.compile(
    r"(?:web[- ]?dl|webrip|bdrip|bluray|h\.?26[45]|x26[45]|aac|flac|dts|"
    r"1080p|2160p|720p|4k|uhd|dmm|mteam|chd|frds|ntb|"
    r"中字|字幕组|压制|合集)", re.I,
)


def _looks_like_release_name(text: str) -> bool:
    """种子/发布名（如「JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam」）不是真实片名。"""
    s = str(text or "").strip()
    if not s:
        return True
    s = re.sub(r"^[A-Za-z]{2,6}[- ]?\d{2,7}\b", "", s)
    s = re.sub(r"\b(?:19|20)\d{2}\b", "", s)
    s = _RELEASE_NAME_RE.sub(" ", s)
    s = re.sub(r"[\s\-_.·|/\[\]()]+", "", s)
    return len(s) <= 2


def _fill_torrent_titles(movies: List[Dict[str, Any]]) -> None:
    """订阅/下载台账：按番号补一次已缓存的中文片名，避免只显示种子发布名。

    只读 translate 表（一次批量查询），零上游请求；已有真实片名时不覆盖。
    """
    from ..services import title_translate

    nums = [str(m.get("number") or "") for m in movies if isinstance(m, dict)]
    titles = title_translate.cache_titles_map(nums)
    if not titles:
        return
    for m in movies:
        if not isinstance(m, dict):
            continue
        num = title_translate.normalize_number(str(m.get("number") or ""))
        zh = titles.get(num)
        if not zh:
            continue
        cur_zh = str(m.get("title_zh") or "").strip()
        if cur_zh and not _looks_like_release_name(cur_zh) and not title_translate._refusal_reason("", cur_zh):
            continue
        cur_title = str(m.get("title") or "").strip()
        if cur_title and not _looks_like_release_name(cur_title) and not cur_zh:
            continue
        m["title_zh"] = zh


def _hydrate_title(out: Dict[str, Any], raw: Dict[str, Any], titles: Dict[str, str]) -> None:
    from ..services import title_translate

    number = "" if raw.get("has_number") is False else str(raw.get("number") or raw.get("code") or "")
    out["title_ja"] = raw.get("origin_title") or raw.get("title") or ""
    out["title_zh"] = titles.get(title_translate.normalize_number(number)) or raw.get("title") or raw.get("origin_title") or raw.get("title_zh") or ""


def _proxy_movies(movies: List[Dict[str, Any]], thumb_cache=None, avatar_writes=None) -> List[Dict[str, Any]]:
    """整页仅批量读取一次已缓存译文，所有列表入口共用。"""
    titles = _cached_movie_titles(movies)
    return [_proxy_images(m, thumb_cache, avatar_writes, titles) for m in movies if isinstance(m, dict)]

def _proxy_images(m: Dict[str, Any], thumb_cache: Optional[Dict[str, str]] = None,
                  avatar_writes: Optional[Dict[str, str]] = None,
                  title_cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    把 javdb 原始对象转成原插件前端的契约字段。

    `thumb_cache` 是调用方一次读好的 num2thumb 字典：同一页 40 部只查一次 kv。
    命中缓存时直接复用已代理的封面地址，避免页面刷新后仍拿源站地址重新回源。

    字段映射（前端 NumCard/DetailDrawer 读的是这些名字）：
        cover_url   → cover     封面（大图，封套展开）
        thumb_url   → thumb     小竖图（列表兜底）
        origin_title→ title_ja  日文原标题
        num 缓存    → title_zh  有缓存用中文，无缓存保持原文回退
        actors      → actors    演员列表
        magnets_count → magnets 磁力数
        has_cnsub   → cnsub     中字
        crack_model → crack     破解信息
    """
    out = dict(m)

    # 图片：转代理地址
    #
    # ⚠️ 2026-12-15：带上番号和用途名，让图片磁盘缓存能按
    #    <cache>/images/SSIS-001/poster.jpg 存 —— 这样刮削时能直接复用，
    #    不用重新回源。没番号的（演员头像等）退回 sha1 命名。
    _num = str(m.get("number") or m.get("code") or "").strip()
    cover = m.get("cover_url") or ""
    thumb = m.get("thumb_url") or ""
    out["cover"] = _poster_url(_num, cover, thumb_cache)
    out["thumb"] = _poster_url(_num, thumb, thumb_cache, slot="thumb")

    # 标题：列表传整页只读 map，详情单条读取；日文原文和 title 保持不变。
    titles = title_cache if title_cache is not None else _cached_movie_titles([m])
    _hydrate_title(out, m, titles)

    # 关联实体（片商/龍? /系列/导演）：统一字段，前端可点击跳转
    maker_name = str(m.get("maker_name") or m.get("studio") or m.get("maker") or "").strip()
    series_name = str(m.get("series_name") or m.get("series") or "").strip()
    director_name = str(m.get("director_name") or m.get("director") or "").strip()
    out["maker_name"] = maker_name
    out["series_name"] = series_name
    out["director_name"] = director_name
    out["maker_id"] = str(m.get("maker_id") or "").strip()
    out["series_id"] = str(m.get("series_id") or "").strip()
    out["director_id"] = str(m.get("director_id") or "").strip()
    out["studio"] = maker_name
    out["series"] = series_name
    out["director"] = director_name
    out.setdefault("code", str(m.get("code") or "").strip())

    # 演员
    actors = m.get("actors") or m.get("actress") or []
    if isinstance(actors, str):
        actors = [actors]
    # 演员头像也要走代理。
    #
    # ⚠️ 2026-12-06 修：之前这里直接 `out["actors"] = actors` 原样透传，
    #    avatar_url 是 javdb 的原始地址（tp.mllsh.com），
    #    浏览器直连这个域名经常不通（被墙/超时），于是所有演员 chip
    #    都只剩名字、没有头像 —— 用户看到的就是「都没有演员头像」。
    #    封面/剧照/缩略图都走了 _proxy_url，唯独这里漏了。
    # ⚠️ 2026-12-15：头像按**演员名**归目录，不用番号
    #    同一个演员出现在几十部片里，用番号存会重复下载几十份同样的头像。
    #    目录名用 actor:<名字> 前缀，和番号目录（纯大写字母数字）区分开。
    out["actors"] = [
        {
            **a,
            "avatar_url": _avatar_url(
                a.get("name"),
                a.get("avatar_url") or a.get("avatar") or "",
                thumb_cache,
                avatar_writes,
            ),
        }
        if isinstance(a, dict)
        else a
        for a in actors
    ]

    # 磁力数
    #
    # ⚠️ 两种来源语义不同：
    #    cli  → detail 返回的 magnets 是**数量**（int），真实列表要另调 magnets()
    #    web  → 兜底直接返回**列表**（已含完整信息），不需要再调
    #    这里不能无脑覆盖，否则网页兜底拿到的列表会被数量顶掉。
    if "magnets_count" in m:
        mc = m.get("magnets_count")
        if isinstance(mc, int):
            # cli 语义：数量。但**网页兜底同时给了真列表**（m["magnets"]），
            # 这时要保留列表，让下游直接可用，而不是退化成数量。
            real = m.get("magnets")
            if isinstance(real, list) and real:
                out["magnets"] = real
            else:
                out["magnets"] = mc
        elif isinstance(mc, list):
            out["magnets"] = len(mc)

    # 中字
    if "has_cnsub" in m:
        out["cnsub"] = bool(m.get("has_cnsub"))

    # 破解
    if m.get("crack_model"):
        cm = m["crack_model"]
        out["crack"] = cm.get("name") if isinstance(cm, dict) else str(cm)

    # 时长
    if "duration" in m:
        out["duration"] = m.get("duration")

    # 发行日
    if m.get("release_date"):
        out["date"] = m.get("release_date")

    # 预览图
    previews = out.get("preview_images")
    if isinstance(previews, list):
        fixed = []
        for _i, p in enumerate(previews):
            if isinstance(p, dict):
                q = dict(p)
                # ⚠️ 2026-12-18：缩略图与大图必须用不同 slot。
                # 磁盘缓存按「番号 + slot」定位文件，不分 URL；之前两者都是
                # sample-N，网格先缓存了小图，灯箱点开大图仍命中这份小图。
                _tslot = "sample-%d" % (_i + 1)
                _lslot = "sample-%d-large" % (_i + 1)
                if q.get("thumb_url"):
                    q["thumb_url"] = _proxy_url(
                        q["thumb_url"], number=_num, slot=_tslot)
                if q.get("large_url"):
                    q["large_url"] = _proxy_url(
                        q["large_url"], number=_num, slot=_lslot)
                fixed.append(q)
            else:
                fixed.append(p)
        out["preview_images"] = fixed

    if out.get("avatar_url"):
        out["avatar_url"] = _proxy_url(out["avatar_url"])

    return out


@router.get("/actors")
async def api_actors(
    page: int = Query(1, ge=1, le=500),
    kind: str = Query("censored"),
) -> Dict[str, Any]:
    """
    演员库分页榜（用于「从演员榜挑选」弹窗，按源站 /actors/<kind>?page=N 翻页）。

    这**不是**收藏列表（收藏走 /api/favs）。返回演员 + 分页信息，
    前端据此渲染「上一页/下一页」。kind 为 censored/uncensored/western。

    2026-12-26：优先读本地日更缓存（services/actor_rank.py，每天自动更新一次），
    命中当天数据直接返回零源站请求；页超出缓存范围或无缓存才走源站，
    并顺手触发后台日更。
    """
    local = await asyncio.to_thread(actor_rank.get_local_page, kind, page)
    if local is not None:
        thumbs = await asyncio.to_thread(pt_square._thumbs_load)
        actors, avatar_writes = [], {}
        for a in local["actors"]:
            actors.append({
                "name": a.get("name") or "",
                "zh": a.get("zh") or a.get("name_zht") or a.get("name") or "",
                "avatar": _avatar_url(
                    a.get("name") or "", a.get("avatar_url") or "", thumbs, avatar_writes
                ),
                "id": str(a.get("id") or ""),
            })
        if avatar_writes:
            await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
        return ok({**local, "actors": actors})

    # 本地没有这页：懒触发当天日更（后台线程，不阻塞），然后回落源站
    await asyncio.to_thread(actor_rank.trigger_daily_refresh)
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.actors_library, page, kind)
    if data is None:
        # 源站失败时兜底返回过期的本地缓存（哪怕不是今天抓的），
        # 有总比空榜好；完全没有缓存才报错。
        stale = await asyncio.to_thread(actor_rank.get_local_page, kind, page)
        if stale is not None:
            thumbs = await asyncio.to_thread(pt_square._thumbs_load)
            actors, avatar_writes = [], {}
            for a in stale["actors"]:
                actors.append({
                    "name": a.get("name") or "",
                    "zh": a.get("zh") or a.get("name_zht") or a.get("name") or "",
                    "avatar": _avatar_url(
                        a.get("name") or "", a.get("avatar_url") or "", thumbs, avatar_writes
                    ),
                    "id": str(a.get("id") or ""),
                })
            if avatar_writes:
                await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
            return ok({**stale, "actors": actors, "stale": True})
        return fail(f"演员榜抓取失败：{jc.last_error or '未知错误'}", {"actors": []})

    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    actors = [
        {
            "name": a.get("name") or "",
            "zh": a.get("name_zht") or a.get("name") or "",
            # 头像按演员名归目录缓存（actor:<名字>），先读同一份 num2thumb
            "avatar": _avatar_url(
                a.get("name") or "", a.get("avatar_url") or "", thumbs, avatar_writes
            ),
            "id": str(a.get("id") or ""),
        }
        for a in (data.get("actors") or [])
        if isinstance(a, dict)
    ]
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
    return ok({
        "actors": actors,
        "page": int(data.get("page") or page),
        "kind": kind,
        "has_more": bool(data.get("has_more")),
        "total_pages": int(data.get("total_pages") or page),
    })


@router.get("/accessible-dirs")
async def api_accessible_dirs(
    request: Request,
) -> Dict[str, Any]:
    """当前用户已授权给本应用的目录（只列已授权，不扫盘）。

    uid 只取飞牛统一网关注入的 x-trim-userid；网关头缺失或非法时用 1000 兜底。
    ⚠️ 不再信任 query 里的 uid —— 否则任何调用方都能枚举其他用户的目录。
    返回 paths 列表；查询失败返回空列表并给出 reason，前端可提示手动填写。
    """
    raw_uid = (request.headers.get("x-trim-userid") or "").strip()
    if raw_uid.isdigit():
        use_uid = int(raw_uid)
        source = "gateway"
    else:
        use_uid = 1000
        source = "default"

    paths = await asyncio.to_thread(fnos_api.get_user_accessible_folders, use_uid)
    return ok({"paths": paths, "uid": use_uid, "uid_source": source})


# ---------------------------------------------------------------- 收藏演员
#
# 照原插件 __init__.py::api_favs + store.py::fav_* 的实现：
#   GET    列表
#   POST   新增（body: name / zh / avatar）
#   DELETE 取消（query: name）
#
# 与演员榜的区别：榜是「外面有哪些人」，收藏是「我选了哪些人」。
# 两者数据源完全不同，不能混用一个接口。


def _enriched_favs() -> List[Dict[str, Any]]:
    """
    收藏列表 + 头像代理化。

    zh 为空时用演员榜的中文名回填（原插件 _enriched_favs 同一思路）。
    纯内存查找，不写库。
    """
    from ..runtime import db

    favs = db.fav_list()
    if not favs:
        return []

    # 中文名映射：只对 zh 为空的条目查一次榜
    need = [f for f in favs if not str(f.get("zh") or "").strip()]
    zh_map: Dict[str, str] = {}
    if need:
        try:
            jc = javdb.get_client()
            rank = jc.actors_rank() or {}
            for a in rank.get("actors") or []:
                if not isinstance(a, dict):
                    continue
                nm = str(a.get("name") or "")
                if nm:
                    zh_map[nm] = str(a.get("name_zht") or "")
        except Exception:
            logger.debug("收藏中文名回填失败", exc_info=True)

    out = []
    for f in favs:
        item = dict(f)
        if not str(item.get("zh") or "").strip():
            item["zh"] = zh_map.get(item["name"], "")
        item["avatar"] = _proxy_url(item.get("avatar") or "")
        try:
            wt = int(item.get("works_total") or 0)
        except (TypeError, ValueError):
            wt = 0
        item["works_total"] = wt if wt > 0 else 0
        out.append(item)
    return out


@router.get("/favs")
async def api_favs_list() -> Dict[str, Any]:
    """收藏演员列表。"""
    # _enriched_favs 可能查演员榜（网络），丢线程池
    favs = await asyncio.to_thread(_enriched_favs)
    return ok({"favs": favs, "count": len(favs)})


@router.post("/favs")
async def api_favs_add(payload: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    """
    收藏一位演员。

    ⚠️ zh 为空时要先兜底再落库 —— actor_fav 的冲突更新是
       `zh=excluded.zh`，空串会把已存的中文名一起清掉（原插件注释里的坑）。
    """
    from ..runtime import db

    name = str(payload.get("name") or "").strip()
    if not name:
        return fail("缺少演员名")

    zh = str(payload.get("zh") or "").strip()
    if not zh:
        # 兜底：先看库里有没有，再查榜
        try:
            for f in db.fav_list():
                if f["name"] == name and f.get("zh"):
                    zh = f["zh"]
                    break
        except Exception:
            pass
    if not zh:
        try:
            jc = javdb.get_client()
            rank = await asyncio.to_thread(jc.actors_rank) or {}
            for a in rank.get("actors") or []:
                if isinstance(a, dict) and str(a.get("name") or "") == name:
                    zh = str(a.get("name_zht") or "")
                    break
        except Exception:
            pass

    db.fav_add(
        name,
        zh,
        str(payload.get("avatar") or ""),
        str(payload.get("jid") or payload.get("id") or ""),
    )
    favs = await asyncio.to_thread(_enriched_favs)
    return ok({"favs": favs, "count": len(favs)}, f"已收藏 {name}")


@router.delete("/favs")
async def api_favs_del(name: str = "") -> Dict[str, Any]:
    """取消收藏。"""
    from ..runtime import db

    key = str(name or "").strip()
    if not key:
        return fail("缺少演员名")
    db.fav_del(key)
    favs = await asyncio.to_thread(_enriched_favs)
    return ok({"favs": favs, "count": len(favs)}, f"已取消收藏 {key}")


@router.get("/actor")
async def api_actor(
    name: str = "", page: int = 1, limit: int = 30, tag: str = "", jid: str = ""
) -> Dict[str, Any]:
    """演员档案 + 作品史。tag 为题材筛选码，jid 为源站演员 id。"""
    name = str(name or "").strip()
    jid = str(jid or "").strip()
    if not name and not jid:
        return fail("缺少演员名", {"movies": []})

    jc = javdb.get_client()
    data = await asyncio.to_thread(
        lambda: jc.actor(
            name,
            page=max(1, page),
            limit=min(max(1, limit), 60),
            tag=tag,
            jid=jid,
        )
    )
    if data is None:
        return fail(f"演员数据抓取失败：{jc.last_error or '未知错误'}", {"movies": []})
    if isinstance(data, dict) and data.get("error"):
        return fail(str(data.get("error")), {"movies": []})

    # ---------------------------------------------------------------
    # 图片代理化
    # ---------------------------------------------------------------
    # ⚠️ 2026-12-06 修：之前这里 `return ok(data)` 原样透传，
    #    entity.avatar_url 和 movies[].cover_url 都是 javdb 原始地址
    #    （tp.mllsh.com），浏览器直连这个域名不通 ——
    #    表现为「演员页的脸是空的、点进去作品封面也全是空框」。
    #    和演员头像那次是同一类问题：漏了 _proxy_url。
    out = dict(data)

    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}

    ent = out.get("entity")
    if isinstance(ent, dict):
        out["entity"] = {
            **ent,
            "avatar_url": _avatar_url(
                str(ent.get("name") or ent.get("id") or name or jid or ""),
                ent.get("avatar_url") or "",
                thumbs,
                avatar_writes,
            ),
        }

    movies = out.get("movies")
    if isinstance(movies, list):
        titles = await asyncio.to_thread(_cached_movie_titles, movies)
        fixed = []
        for m in movies:
            if not isinstance(m, dict):
                fixed.append(m)
                continue
            item = dict(m)

            # -----------------------------------------------------------
            # 字段归一 —— 前端契约名 vs javdb 原始名
            # -----------------------------------------------------------
            # ⚠️ 2026-12-06 修：之前原样透传，前端读 m.magnets / m.cnsub /
            #    m.date / m.title 全是 undefined，所以作品行只有番号和封面，
            #    日期、中字、磁力数一个都不显示。
            #
            #    javdb 实际给的是：
            #      magnets_count → 前端 m.magnets
            #      has_cnsub     → 前端 m.cnsub
            #      release_date  → 前端 m.date
            #      origin_title  → 前端 m.title
            if "magnets" not in item:
                item["magnets"] = m.get("magnets_count") or 0
            if "cnsub" not in item:
                item["cnsub"] = bool(m.get("has_cnsub"))
            if not item.get("date"):
                item["date"] = m.get("release_date") or ""
            if not item.get("title"):
                item["title"] = m.get("origin_title") or ""

            # 番号用于图片缓存分目录（<cache>/images/SSIS-001/...）
            _num = str(m.get("number") or item.get("number") or "").strip()
            item["cover_url"] = _poster_url(_num, m.get("cover_url") or "", thumbs)
            item["thumb_url"] = _poster_url(
                _num, m.get("thumb_url") or "", thumbs, slot="thumb")
            # 作品卡片也可能带预览图，一并代理（详情页复用同一份数据时不再重复转）
            pi = m.get("preview_images")
            if isinstance(pi, list):
                item["preview_images"] = [
                    {
                        **p,
                        # 缩略图与大图各用独立缓存位，避免灯箱拿到小图
                        "large_url": _proxy_url(
                            p.get("large_url") or "", number=_num,
                            slot="sample-%d-large" % (i + 1)),
                        "thumb_url": _proxy_url(
                            p.get("thumb_url") or "", number=_num,
                            slot="sample-%d" % (i + 1)),
                    }
                    if isinstance(p, dict)
                    else p
                    for i, p in enumerate(pi)
                ]
            _hydrate_title(item, item, titles)
            fixed.append(item)
        out["movies"] = fixed
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))

    # ---------------------------------------------------------------
    # 分页信息 —— javdb-cli 不返回 total / hasMore，只能按「满页」推断
    # ---------------------------------------------------------------
    # ⚠️ 2026-12-12 用户反馈「演员作品为啥总是 30 部，我觉得不应该」。
    #   根因：前端读 d.hasMore 决定要不要显示「加载更多」按钮，
    #   但 javdb-cli 的 actor 输出只有 entity / entity_id / movies 三个字段，
    #   既没有 total 也没有 hasMore —— 前端 d.hasMore 永远是 undefined，
    #   按钮永远不出现，所以只能看到第一页 30 部。
    #
    #   修法：按「本页是否取满」推断还有没有下一页。
    #   返回满 30 条（等于请求的 limit）= 大概率还有；不足 = 到底了。
    #   这是唯一能从 javdb-cli 拿到的信号，多翻一页最多多一次空请求。
    page_size = min(max(1, limit), 60)
    page_no = max(1, page)
    got = len(out.get("movies") or [])
    out["page"] = page_no
    out["limit"] = page_size
    # 数据源（网页通道）已按源站总数/下一页链接给出 has_more 时以它为准；
    # 只有老命令行通道没给时才按「本页是否取满」推断。
    raw_has_more = out.get("has_more")
    if raw_has_more is None:
        raw_has_more = out.get("hasMore")
    if raw_has_more is None:
        raw_has_more = got >= page_size
    out["hasMore"] = bool(raw_has_more)
    out["has_more"] = out["hasMore"]        # 兼容两种写法

    # 源站作品总数（javdb_web 从演员页解析）；拿不到时为 None，
    # 前端显示占位，不拿标签云数字或已显示条数冒充总数。
    total = None
    for _tk in ("total", "total_works"):
        try:
            n = int(out.get(_tk))
            if n > 0:
                total = n
                break
        except (TypeError, ValueError):
            pass
    out["total"] = total                     # 源站总数（无则为 None）
    out["total_works"] = total               # 语义化别名

    # 无筛选第 1 页拿到源站总数时回填收藏表（零额外请求）；
    # 筛选与翻页不改写总数，避免污染。
    if total and not str(tag or "").strip() and page_no == 1:
        ent_name = ""
        _ent = out.get("entity")
        if isinstance(_ent, dict):
            ent_name = str(_ent.get("name") or "").strip()
        _fav_name = ent_name or name
        if _fav_name:
            try:
                from ..runtime import db as _runtime_db

                # 实体名可能是源站规范名（如「希島愛裏」），收藏表存的是原收藏名
                # （如「希島あいり」）；先按实体名匹配，再按 jid 兜底。
                _runtime_db.fav_set_works_total(ent_name, total)
                _ent_jid = str(_ent.get("id") or jid or "").strip() if isinstance(_ent, dict) else str(jid or "").strip()
                if _ent_jid:
                    _runtime_db.execute(
                        "UPDATE actor_fav SET works_total=? WHERE jid=? AND works_total<=0",
                        (int(total), _ent_jid),
                    )
            except Exception:
                logger.debug("收藏作品数回填失败", exc_info=True)

    return ok(out)


# ---------------------------------------------------------------- 详情 / 搜索

def _dz_states(db: Any, number: str) -> Dict[str, Any]:
    """
    详情页需要的两个状态标记（2026-12-14）。

    返回：
      dl_state   下载台账状态（completed/paused/deleted/downloading/空）
      downloaded True 表示已下完
      subscribed 该番号是否已订阅
      sub_id     已订阅时的订阅 id（前端取消订阅用）

    ⚠️ 下载状态走 pt_square._mark_downloaded，和广场同一个口径。
       自己再写一套归一化比对，会出现「广场显示已下载、详情显示一键下载」。
    """
    out: Dict[str, Any] = {
        "dl_state": "",
        "downloaded": False,
        "subscribed": False,
        "sub_id": "",
    }

    try:
        from ..services import pt_square as _ps

        probe = [{"number": number}]
        _ps._mark_downloaded(probe)
        out["dl_state"] = probe[0].get("dl_state") or ""
        out["downloaded"] = bool(probe[0].get("downloaded"))
    except Exception:
        logger.debug("详情页下载状态查询失败", exc_info=True)

    try:
        kw = str(number or "").strip()
        if kw:
            row = db.query_one(
                "SELECT id FROM sub WHERE keyword = ?", (kw,)
            )
            if row:
                out["subscribed"] = True
                out["sub_id"] = str(row.get("id") or "")
    except Exception:
        logger.debug("详情页订阅状态查询失败", exc_info=True)

    return out


def _detail_pt_only(
    number: str, with_magnets: bool, reason: str
) -> Dict[str, Any]:
    """
    javdb 查不到番号时的降级详情：只用 PT 站信息构一份结果。

    返回结构与正常详情一致（前端 DetailSheet 不用改），
    额外带 `degraded=True` 和 `degraded_reason`，前端据此显示提示条。
    """
    from ..services import pt_square

    pt_rows: List[Dict[str, Any]] = []
    try:
        # ⚠️ 2026-12-07：allow_search=False。
        #   降级详情也在 /api/detail 的同步路径里，实时搜站会把
        #   「javdb 查不到」的片子拖成 8-14 秒（实测），照样撞反代窗口。
        #   这里只查广场缓存；真正的按番号搜索由前端 /api/detail/pt 补。
        pt_rows = pt_square.find_by_number(number, allow_search=False)
    except Exception:
        logger.warning(f"降级详情搜 PT 失败：{number}", exc_info=True)

    if not pt_rows:
        # ---------------------------------------------------------------
        # ⚠️ 2026-12-07：原来这里直接 fail()，等于告诉前端「这片没有」。
        #   但 javdb 没有 ≠ PT 没有 —— 只是我们没实时搜。
        #   现在返回一个「空但可用」的降级详情，前端照常渲染，
        #   再靠 /api/detail/pt 把 PT 种子补进来。
        #   否则用户点进一部只在 PT 有的片，会被判成「详情抓取失败」。
        # ---------------------------------------------------------------
        logger.info(f"[详情降级] {number!r} 缓存无 PT 种子，返回空壳等前端补搜")
        from ..runtime import db as _db

        return ok(
            {
                "number": number,
                "title": number,
                "origin_title": "",
                "cover": "",
                "thumb": "",
                "tags": [],
                "actors": [],
                "preview_images": [],
                "magnets": [],
                "magnets_count": 0,
                "pt_torrents": [],
                "degraded": True,
                "degraded_reason": f"javdb 无此条目（{reason}），PT 种子加载中",
                **_dz_states(_db, number),
            },
            "javdb 查不到，正在从 PT 站搜索",
        )

    # 用第一颗种子的标题当片名；番号用用户传的
    from ..runtime import db as _db_pt

    first = pt_rows[0]
    cover = ""
    try:
        cache = pt_square._thumbs_load()
        cover = cache.get(pt_square._norm_for_thumb(number)) or ""
    except Exception:
        pass

    return ok(
        {
            "number": number,
            "title": first.get("title") or number,
            "origin_title": first.get("title") or "",
            "cover": cover,
            "thumb": cover,
            "tags": [],
            "actors": [],
            "preview_images": [],
            "magnets": [],
            "magnets_count": 0,
            "pt_torrents": pt_rows,
            "degraded": True,
            "degraded_reason": f"javdb 无此条目（{reason}）",
            **_dz_states(_db_pt, number),
        },
        "javdb 查不到，已改用 PT 站信息",
    )


_DETAIL_QUICK_TTL = getattr(javdb, "TTL_DETAIL", 3600)

# ---------------------------------------------------------------------------
# 详情 quick 缓存落盘（2026-12-20）
#   内存 quick 缓存进程重启即清空，冷启动后第一次点开详情要等 javdb 回源 4-8 秒。
#   把「已加工成前端契约」的详情落盘，重启后 /detail/quick 仍能命中，首屏秒开；
#   完整 /detail 照常在后台并发回源刷新，动态状态（下载/订阅）以它为准。
#   放在缓存根 detailcache/quick 分区：随缓存目录迁移、随「清理缓存」一起清。
# ---------------------------------------------------------------------------
_DETAIL_DISK_DIR = "detailcache/quick"


def _detail_disk_dir() -> Path:
    return cache_service.configured_root() / _DETAIL_DISK_DIR


def _detail_disk_path(key: str) -> Path:
    return _detail_disk_dir() / (hashlib.sha256(key.encode("utf-8")).hexdigest() + ".json")


def _detail_disk_put(keys: List[str], data: Dict[str, Any]) -> None:
    """把加工后的详情写盘（同名 key 的多个别名都写，命中任一个即可秒开）。"""
    if not isinstance(data, dict) or not keys:
        return
    try:
        d = _detail_disk_dir()
        d.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"t": time.time(), "data": data}, ensure_ascii=False
        )
        for key in keys:
            tmp: Optional[Path] = None
            try:
                p = _detail_disk_path(key)
                # 并发写同一 key 时不能共用固定 .tmp 名，否则会互相覆盖出半截文件
                tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(p)
            except Exception:
                logger.debug("详情落盘写别名失败", exc_info=True)
                if tmp is not None:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
    except Exception:
        logger.debug("详情落盘缓存写入失败", exc_info=True)


def _detail_disk_get(keys: List[str]) -> Optional[Dict[str, Any]]:
    """只读最近七天的落盘详情；超出 stale 可用期不无限返回旧数据。"""
    for key in keys:
        try:
            p = _detail_disk_path(key)
            if not p.is_file():
                continue
            payload = json.loads(p.read_text(encoding="utf-8"))
            saved_at = payload.get("t", p.stat().st_mtime) if isinstance(payload, dict) else 0
            if time.time() - float(saved_at) > 7 * 86400:
                continue
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                return data
        except Exception:
            logger.debug("详情落盘缓存读取失败", exc_info=True)
    return None


def _detail_cache_keys(number: str, mid: str, with_magnets: bool) -> List[str]:
    """
    详情缓存键：与 javdb.JavDBClient.detail 的 key 公式保持一致，
    番号存在时额外给一个不带 mid 的别名 —— 列表页按 javdb id 查、下载页/订阅页
    按番号查，访问的是同一部片，quick 命中不该因为 mid 不同而落空。
    """
    flag = int(bool(with_magnets))
    num = str(number or "").strip()
    mid_s = str(mid or "").strip()
    keys: List[str] = []
    if num:
        keys.append(f"detail:{num}:{mid_s}:{flag}")
        if mid_s:
            keys.append(f"detail:{num}::{flag}")
    elif mid_s:
        keys.append(f"detail::{mid_s}:{flag}")
    return keys


async def _remember_quick_detail(
    jc: Any, number: str, mid: str, with_magnets: bool, data: Any
) -> None:
    """把已经过 _proxy_images / 状态补全的详情结果放进 quick 缓存。"""
    if not isinstance(data, dict):
        return
    qc = getattr(jc, "detail_quick_cache", None)
    if qc is None:
        return
    keys = _detail_cache_keys(number, mid, with_magnets)
    for key in keys:
        try:
            qc.set(key, data, _DETAIL_QUICK_TTL)
        except Exception:
            logger.debug("写详情 quick 缓存失败", exc_info=True)
    # 同时落盘：进程重启后内存清空，首屏仍能命中；写盘丢线程池，不占事件循环
    await asyncio.to_thread(_detail_disk_put, keys, data)


def _quick_detail_from_raw(raw: Dict[str, Any], number: str) -> Dict[str, Any]:
    """
    旧缓存里只有 javdb 原始字段时的兜底转换：
    补成前端契约（cover / thumb / title_ja / title_zh / actors / date 等），
    只做本地映射，不触发 javdb 网络请求。
    """
    if not isinstance(raw, dict):
        return {}
    movie = dict(raw)
    if number and not movie.get("number"):
        movie["number"] = number
    # 加工后的内存/落盘缓存也补最新译文，不重复转换图片。
    if "cover" in movie and "title_zh" in movie and "cover_url" not in movie:
        titles = _cached_movie_titles([movie])
        if titles:
            _hydrate_title(movie, movie, titles)
        return movie
    out = _proxy_images(movie, None, None)
    return out


@router.get("/detail/quick")
async def api_detail_quick(
    number: str = "",
    mid: str = "",
    with_magnets: bool = False,
) -> Dict[str, Any]:
    """
    分段读取第一段：只读后端本地缓存（内存 → 落盘，含过期旧值），绝不走 javdb 网络。

    1. 优先返回 `/api/detail` 加工后的结果缓存（字段与完整详情一致，
       含封面代理、演员头像、下载/订阅状态等），前端可直接渲染首屏；
    2. 如果只有 javdb 原始缓存，做一次本地字段转换后返回；
    3. 内存都没有时回退到落盘缓存（stale=true，完整详情并发刷新）；
    4. 都没有则返回 hit=false，由前端继续等完整 /detail。
    """
    if not number and not mid:
        return fail("缺少番号")
    keys = _detail_cache_keys(number, mid, with_magnets)
    jc = javdb.get_client()

    stale = False
    qc = getattr(jc, "detail_quick_cache", None)
    if qc is not None:
        hit = None
        for key in keys:
            try:
                hit = qc.get(key)
            except Exception:
                hit = None
            if hit is not None:
                break
        if hit is None:
            for key in keys:
                try:
                    hit = qc.get_stale(key)
                except Exception:
                    hit = None
                if hit is not None:
                    stale = True
                    break
        if hit is not None:
            return ok({"hit": True, "data": await asyncio.to_thread(
                _quick_detail_from_raw, hit, number), "stale": stale or bool(hit.get("stale"))})

    raw = None
    for key in keys:
        try:
            raw = jc.cache.get(key)
        except Exception:
            raw = None
        if raw is not None:
            break
    if raw is None:
        for key in keys:
            try:
                raw = jc.cache.get_stale(key)
            except Exception:
                raw = None
            if raw is not None:
                stale = True
                break
    if raw is None:
        # 进程刚重启、内存全空时回退到落盘缓存：首屏先画，完整详情并发刷新。
        disk = await asyncio.to_thread(_detail_disk_get, keys)
        if disk is not None:
            return ok({"hit": True, "data": await asyncio.to_thread(
                _quick_detail_from_raw, disk, number), "stale": True})
        return ok({"hit": False, "data": None, "stale": False})

    try:
        data = await asyncio.to_thread(
            _quick_detail_from_raw, raw, number or str(raw.get("number") or "")
        )
    except Exception:
        logger.debug("详情 quick 原始缓存转换失败", exc_info=True)
        data = raw
    return ok({"hit": True, "data": data, "stale": stale or bool(raw.get("stale"))})


@router.get("/detail")
async def api_detail(
    number: str = "",
    mid: str = "",
    with_magnets: bool = False,
    priority: str = "user",
) -> Dict[str, Any]:
    """番号详情（可选带磁力）。"""
    if not number:
        return fail("缺少番号")

    jc = javdb.get_client()

    # ---------------------------------------------------------------
    # ⚠️ javdb.detail 是**同步阻塞**的（subprocess 调 cli + 网页兜底，
    #   单次最长 40 秒）。这个路由是 async def，直接调会把 uvicorn 的
    #   事件循环堵死 —— 单 worker 下等于全站串行。
    #   实测：详情页并发 8 个时，后面的请求排队到 73 秒。
    #   必须丢线程池。
    # ---------------------------------------------------------------
    data = await asyncio.to_thread(jc.detail, number, mid=mid, with_magnets=with_magnets,
                    priority=Priority.PREFETCH if priority == "prefetch" else Priority.USER)
    scope = request_denial.get()
    if scope and scope.get('error'):
        return _deny(scope['error'])

    # ---------------------------------------------------------------
    # javdb 查不到 → 降级成「只用 PT 站信息」
    # ---------------------------------------------------------------
    # ⚠️ 2026-12-06 用户反馈：合集包番号（如 "Collection of maoxiansheng pack"）
    #    javdb 会直接报「找不到番号」，整个详情页变成一行错误，PT 种子也看不到 ——
    #    但 PT 站明明有这颗种子，用户要的正是它。
    #
    #    原则：javdb 是**补全信息**的来源，不是详情的唯一来源。
    #    查不到就退回纯 PT 视图：番号、封面、标题、种子列表照常显示，
    #    演员/剧照/磁力留空，并在 strip 上标一句「javdb 无此条目」。
    if data is None and get_budget().is_blocked():
        snap = get_budget().snapshot()
        return fail(snap['reason_text'], {k: snap[k] for k in ('reason', 'left_sec', 'until', 'until_text')})
    if data is None:
        logger.warning(f"[详情降级] javdb 查不到 {number}，尝试 PT 兜底")
        # _detail_pt_only 内含同步查缓存/磁盘，丢线程池
        res = await asyncio.to_thread(
            _detail_pt_only, number, with_magnets, jc.last_error or '未知错误'
        )
        if isinstance(res, dict) and res.get("success") and isinstance(res.get("data"), dict):
            _hydrate_title(res["data"], res["data"], await asyncio.to_thread(
                _cached_movie_titles, [res["data"]]))
            await _remember_quick_detail(jc, number, mid, with_magnets, res["data"])
        return res

    # 影片本体走字段映射；actor_movies 只转图片
    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    out = await asyncio.to_thread(
        _proxy_images, {**data, "number": data.get("number") or number}, thumbs, avatar_writes
    )
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
    am = out.get("actor_movies")
    if isinstance(am, list):
        out["actor_movies"] = [
            {
                **x,
                "cover": _poster_url(
                    str(x.get("number") or x.get("code") or ""),
                    x.get("cover_url") or x.get("thumb_url") or "", thumbs),
                "thumb": _poster_url(
                    str(x.get("number") or x.get("code") or ""),
                    x.get("thumb_url") or "", thumbs, slot="thumb"),
            }
            if isinstance(x, dict)
            else x
            for x in am
        ]
        titles = await asyncio.to_thread(_cached_movie_titles, out["actor_movies"])
        for item in out["actor_movies"]:
            if isinstance(item, dict):
                _hydrate_title(item, item, titles)

    # 顺手把封面写进 num2thumb 缓存。
    # 用户点开详情 = 这张封面已经被 javdb 查过了，记下来，
    # 下次广场直接命中，不用再花限流额度。
    try:
        pt_square._thumbs_put(number, out.get("cover") or "")
    except Exception:
        logger.debug("详情封面写缓存失败", exc_info=True)

    # ---------------------------------------------------------------
    # 磁力链接
    # ---------------------------------------------------------------
    # ⚠️ detail 接口返回的 `magnets` 是**数量**（int），不是列表。
    #    原插件 api_detail 的做法：再调一次 cli().magnets() 拿真实列表，
    #    然后用 hash 自己拼 magnet: 链接（服务端只给 hash，不给完整 URI）。
    #    这里照抄同一套，否则前端永远拿不到可点的磁力。
    raw_count = out.get("magnets")
    out["magnets_count"] = raw_count if isinstance(raw_count, int) else len(
        raw_count or []
    ) if isinstance(raw_count, list) else 0

    magnet_list: List[Dict[str, Any]] = []
    if with_magnets:
        # 网页兜底已经在 out["magnets"] 里放好列表了，直接用，不再调 cli。
        # ⚠️ 之前无条件调 jc.magnets() 并覆盖 —— cli 封禁期返回 None，
        #    网页兜底刚拿到的 18 条被清成 []。这是「有数据但前端看不到」的原因。
        existing = out.get("magnets")
        if isinstance(existing, list):
            # 网页兜底路径：javdb_web.py 已经给了接近成品的条目，
            # 但字段口径和 cli 不同（它用 size=数字MB、size_text=可读串，
            # 没有 size_mb）。这里统一归一化，否则下游 sort 直接 KeyError。
            #
            # ⚠️ 2026-12-06 事故：只过滤了 hash 就塞进 magnet_list，
            #    排序时 `x["size_mb"]` → KeyError → /api/detail 500。
            #    SMBD-005 能开是因为它走 cli 路径（有 size_mb）；
            #    SSIS-334/START-048/FC2-5017839/IPZZ-008 走网页兜底全 500。
            for m in existing:
                if not isinstance(m, dict) or not m.get("hash"):
                    continue
                # size 可能是数字（MB）或可读串，统一算出 size_mb
                raw_size = m.get("size")
                size_mb = 0.0
                if isinstance(raw_size, (int, float)):
                    size_mb = float(raw_size)
                elif isinstance(raw_size, str) and raw_size.strip():
                    size_mb = _parse_size_to_mb(raw_size)
                magnet_list.append(
                    {
                        "hash": m.get("hash"),
                        "name": m.get("name") or "",
                        "size": m.get("size_text")
                        or (_human_size(size_mb * 1024 * 1024) if size_mb else ""),
                        "size_mb": size_mb,
                        "cnsub": bool(m.get("cnsub")),
                        "hd": bool(m.get("hd")),
                        "magnet": m.get("magnet")
                        or f"magnet:?xt=urn:btih:{m.get('hash')}&dn={quote(str(m.get('name') or number))}",
                    }
                )
            md = None
        elif out.get("stale"):
            md = None
        else:
            md = await asyncio.to_thread(jc.magnets, number, cnsub=False)
        items = (md or {}).get("magnets") or []
        for it in items:
            if not isinstance(it, dict):
                continue
            h = str(it.get("hash") or "").strip()
            if not h:
                continue
            size_mb = float(it.get("size") or 0)
            magnet_list.append(
                {
                    "hash": h,
                    "name": it.get("name") or "",
                    "size": _human_size(size_mb * 1024 * 1024) if size_mb else "",
                    "size_mb": size_mb,
                    "cnsub": bool(it.get("cnsub")),
                    "hd": bool(it.get("hd")),
                    # 服务端不给完整 magnet，按 BTIH 标准拼
                    "magnet": f"magnet:?xt=urn:btih:{h}&dn={quote(str(it.get('name') or number))}",
                }
            )
        # 高清优先、中字优先，和原插件展示顺序一致
        # 排序前再兜一层：任何一条缺字段都不该让整个详情 500
        magnet_list.sort(
            key=lambda x: (
                not x.get("hd"),
                not x.get("cnsub"),
                -float(x.get("size_mb") or 0),
            )
        )

    out["magnets"] = magnet_list

    # ---------------------------------------------------------------
    # PT 种子：统一走独立的 /api/detail/pt（前端并发二次请求补齐），
    # 不再在 /api/detail 里做任何广场缓存/磁盘查询，保证首屏路径最短。
    # ---------------------------------------------------------------

    # ---------------------------------------------------------------
    # 详情页的两个状态标记（2026-12-14 新增）
    # ---------------------------------------------------------------
    # dl_state    下载台账状态 -> 一键下载按钮显示「已下载」并置灰
    # subscribed  该番号是否已订阅 -> 订阅按钮显示「已订阅」并置灰
    from ..runtime import db

    # 台账/订阅查询走本地库，丢线程池，避免阻塞事件循环
    out.update(await asyncio.to_thread(_dz_states, db, number))

    # 加工后的完整结果写入 quick 内存缓存：下一次打开首屏直接拿契约字段
    await _remember_quick_detail(jc, number, mid, with_magnets, out)

    return ok(out)


@router.get("/detail/pt")
async def api_detail_pt(number: str = "") -> Dict[str, Any]:
    """
    详情页的 **PT 种子**补充查询（异步二次请求）。

    ⚠️ 2026-12-07 为什么从 /api/detail 里拆出来
    ------------------------------------------------
    /api/detail 原来同步调用 pt_square.find_by_number()，缓存没命中时会
    **实时向各 PT 站按番号搜索**。实测 Rousi 读超时能卡满 46 秒，
    馒头 + Rousi 串行最坏 30 秒以上 —— 直接拖穿反代窗口，
    用户看到的就是「详情页弹 502」。

    拆成两步后：
      * /api/detail 只返回 javdb 数据 + 广场缓存命中的 PT 种子，毫秒级；
      * 前端再发这一个请求补「按番号实时搜到的 PT 种子」。
    搜索内部已有 12 秒总预算 + 并行，单站卡死不会拖累整页。

    行为约束
    --------
    * 结果与 /api/detail 的 pt_torrents 结构完全一致，前端可直接拼接；
    * 10 分钟缓存，同一部片反复开关详情不会重复扫站；
    * 任何异常都返回空列表 + messages，不抛 500。
    """
    num = str(number or "").strip()
    if not num:
        return ok({"items": [], "messages": ["缺少番号"], "total": 0})

    try:
        from ..services import pt_square

        # ---------------------------------------------------------------
        # ⚠️ 必须丢线程池，不能直接调。
        # ---------------------------------------------------------------
        # find_by_number 是**同步阻塞**的（urllib 打馒头/Rousi，最长 12 秒）。
        # 这个路由是 async def，直接在事件循环里调会把整个 uvicorn 堵死 ——
        # 实测 8 个详情页并发时请求变成串行排队，最后一个等了 73 秒。
        # （uvicorn 单 worker，事件循环只有一个，阻塞它就是阻塞全站。）
        # 丢进 run_in_executor 后，各请求的搜索真正并发，互不排队。
        loop = asyncio.get_running_loop()
        items = await loop.run_in_executor(
            None, lambda: pt_square.find_by_number(num, allow_search=True)
        )
    except Exception:
        logger.debug("PT 按番号搜索失败", exc_info=True)
        return ok({"items": [], "messages": ["PT 搜索失败"], "total": 0})

    return ok(
        {
            "items": items or [],
            "messages": [],
            "total": len(items or []),
        }
    )


@router.get("/detail/bt")
async def api_detail_bt(number: str = "") -> Dict[str, Any]:
    """
    详情页的**外部 BT 源**补充查询（异步二次请求）。

    为什么不塞进 /api/detail
    ------------------------
    外部 BT 源（Prowlarr/Jackett）单次检索要 2-6 秒，而且要看几个源。
    塞进 /api/detail 会让详情页从「秒开」变成「转圈好几秒」——
    用户只是想看一眼封面和演员。

    所以拆成两步：详情页先用缓存秒开（javdb 磁力 + PT 种子），
    前端再发这一个请求把 BT 源结果补进去。

    行为约束
    --------
    * ``btMode == 'off'`` 时直接返回空，不发任何外部请求；
    * 单源失败不影响其他源，失败信息进 ``messages``；
    * 结果结构与 PT 种子行对齐，前端可以复用同一套渲染。
    """
    from ..core import scoring
    from ..runtime import db
    from ..services import btsources
    from ..services import siteconfig

    num = str(number or "").strip()
    if not num:
        return ok({"items": [], "messages": ["缺少番号"], "total": 0})

    # 用户在「下载设置 → BT 兜底」里关掉 BT，就一次外部请求都不该发。
    # 详情页是高频入口，漏了这个判断等于每次开详情都去打几个站点。
    rule = {**scoring.DEFAULT_RULE, **(db.kv_get("rule") or {})}
    if str(rule.get("btMode") or "fallback").lower() == "off":
        return ok({"items": [], "messages": [], "total": 0, "skipped": "btMode=off"})

    sources = btsources.enabled_sources(btsources.load_sources(db))
    if not sources:
        return ok({"items": [], "messages": [], "total": 0})

    proxy = ""
    try:
        proxy = str(siteconfig.global_proxy().get("url") or "")
    except Exception:
        pass

    import asyncio

    loop = asyncio.get_running_loop()

    def _collect() -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        messages: List[str] = []
        for src in sources:
            name = str(src.get("name") or "")
            try:
                # verify_number=True：外部源是模糊搜索，不按番号过滤会把
                # 整个系列（OFJE-506/191…）当成 OFJE-714 返回
                res = btsources.search_source(src, num, proxy=proxy, verify_number=True)
            except Exception as e:
                messages.append(f"BT·{name} 异常：{e}")
                continue
            if not res.get("ok"):
                messages.append(f"BT·{name}：{res.get('message') or '失败'}")
                continue
            rows = res.get("items") or []
            messages.append(f"BT·{name} 命中 {len(rows)} 条")
            for it in rows:
                enclosure = str(it.get("_enclosure") or "")
                digest = str(it.get("hash") or "")
                if not enclosure and not digest:
                    continue
                items.append(
                    {
                        # 与 /api/detail 的 pt_torrents 同口径，前端一套渲染
                        "site_id": f"bt:{src.get('id') or name}",
                        "site_name": f"BT·{name}",
                        "torrent_id": digest or enclosure,
                        "title": str(it.get("title") or ""),
                        "size": int(it.get("size") or 0),
                        "seeders": int(it.get("seeders") or 0),
                        "page_url": str(it.get("page_url") or ""),
                        "download_url": enclosure,
                        "magnet": enclosure if enclosure.startswith("magnet:") else "",
                        "is_bt": True,
                    }
                )
        # 做种多的排前面
        items.sort(key=lambda x: -int(x.get("seeders") or 0))
        return {"items": items, "messages": messages, "total": len(items)}

    # 检索是同步阻塞的（urllib），必须丢线程池，否则卡住整个事件循环
    data = await loop.run_in_executor(None, _collect)
    return ok(data)


def _search_bad_request(message: str) -> JSONResponse:
    """搜索/评论参数非法：400 + 统一信封。"""
    return JSONResponse(
        status_code=400,
        content=fail(message, code="bad_request"),
    )


@router.get("/search")
async def api_search(
    keyword: str = "",
    type: str = "",
    zone: str = "",
    cnsub: bool = False,
    hd: bool = False,
    min_size: str = "",
    sort: str = "",
    page: int = 1,
) -> Any:
    """
    JavDB 番号搜索（元数据）。

    筛选参数均可选（与 javdb-cli v0.9.1 实测枚举一致），非法值直接 400 拒绝；
    不传筛选时行为与旧版完全一致。

    注意：这不是 PT 站点搜索。要下载种子请用 /api/pt-square。
    """
    if not keyword:
        return fail("缺少关键词")

    t = str(type or "").strip().lower()
    z = str(zone or "").strip().lower()
    s = str(sort or "").strip().lower()
    ms = re.sub(r"\s+", "", str(min_size or "").strip())
    if t and t not in javdb.SEARCH_TYPES:
        return _search_bad_request(f"不支持的搜索类型：{t}")
    if z and z not in javdb.SEARCH_ZONES:
        return _search_bad_request(f"不支持的搜索区域：{z}")
    if s and s not in javdb.SEARCH_SORTS:
        return _search_bad_request(f"不支持的排序方式：{s}")
    if ms and not javdb.SEARCH_MIN_SIZE_RE.match(ms):
        return _search_bad_request("最小体积格式无效（示例：2000、500MB、4GB）")
    if page < 1:
        return _search_bad_request("页码必须从 1 开始")

    jc = javdb.get_client()
    data = await asyncio.to_thread(
        jc.search, keyword, t, z, bool(cnsub), bool(hd), ms, s, page
    )
    if data is None:
        return fail(f"搜索失败：{jc.last_error or '未知错误'}", {"movies": []})

    # 一次读入 num2thumb，整页海报地址都先走本地缓存
    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    movies = await asyncio.to_thread(_proxy_movies, data.get("movies") or [], thumbs, avatar_writes)
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
    payload: Dict[str, Any] = {"movies": movies, "keyword": keyword, "page": page}
    if isinstance(data, dict):
        for k in ("total", "pages", "total_pages", "has_more", "totalPages"):
            v = data.get(k)
            if v is not None and isinstance(v, (int, float, bool, str)):
                payload[k] = v
    payload.update(_cache_meta(data))
    return ok(payload)


@router.get("/comments")
async def api_comments(
    number: str = "",
    id: str = "",
    page: int = 1,
    limit: int = 20,
) -> Any:
    """
    影片评论（仅命令行通道，按需加载）。number=番号，id=站内影片 id。

    命令行通道不可用/未登录/封禁时返回 fail + 明确原因，不抛异常。
    """
    num = str(number or "").strip()
    mid = str(id or "").strip()
    if not num and not mid:
        return fail("缺少番号或影片 id")
    if page < 1:
        return _search_bad_request("页码必须从 1 开始")
    if limit < 1 or limit > 50:
        return _search_bad_request("每页条数需在 1-50 之间")

    target = num or mid
    use_id = not num and bool(mid)
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.comments, target, page, limit, use_id)
    if data is None:
        return fail(
            f"评论读取失败：{jc.last_error or '未知错误'}",
            {"comments": [], "page": page},
        )
    return ok(data)


def _javdb_proxy_movie_list(jc, movies):
    """把 javdb-cli 返回的影片列表转成前端契约（封面代理 + 下载态）。"""
    if not isinstance(movies, list):
        return []
    thumbs = pt_square._thumbs_load()
    avatar_writes = {}
    out = _proxy_movies(movies, thumbs, avatar_writes)
    if avatar_writes:
        pt_square._thumbs_save(thumbs)
    try:
        from ..services.pt_square import _mark_downloaded
        _mark_downloaded(out)
    except Exception:
        logger.debug("实体影片下载态标记失败", exc_info=True)
    return out


@router.get("/javdb/entity")
async def api_javdb_entity(
    kind: str = "",
    ref: str = "",
    page: int = 1,
    limit: int = 30,
    zone: str = "",
    sort: str = "",
    order: str = "",
    has_magnets: bool = False,
) -> Any:
    """番号前缀 / 系列 / 片商 / 导演 / 清单的影片列表（CLI 独有维度）。"""
    kind = str(kind or "").strip().lower()
    ref = str(ref or "").strip()
    if kind not in javdb.ENTITY_KINDS:
        return _search_bad_request("不支持的维度类型")
    if not ref:
        return _search_bad_request("缺少维度名称")
    if page < 1 or limit < 1 or limit > 100:
        return _search_bad_request("分页参数不合法")
    jc = javdb.get_client()
    data = await asyncio.to_thread(
        jc._entity_movies, kind, ref, page, limit, zone, sort, order, has_magnets
    )
    if data is None:
        return fail(f"读取失败：{jc.last_error or '未知错误'}")
    movies = await asyncio.to_thread(_javdb_proxy_movie_list, jc, data.get("movies") or [])
    payload = dict(data)
    payload["movies"] = movies
    return ok(payload)


@router.get("/javdb/collections")
async def api_javdb_collections(kind: str = "makers") -> Any:
    """实体索引（actors|series|codes|makers|directors），需要 CLI 登录。"""
    kind = str(kind or "").strip().lower()
    if kind not in javdb.COLLECTION_KINDS:
        return _search_bad_request("不支持的索引类型")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.collections, kind)
    if data is None:
        return fail(f"索引读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/top250")
async def api_javdb_top250(
    page: int = 1,
    limit: int = 40,
    zone: str = "",
    year: str = "",
    from_: int = Query(1, alias="from"),
    ignore_watched: bool = False,
    has_magnets: bool = False,
) -> Any:
    """TOP250 榜单（需要 CLI 登录）。"""
    if page < 1 or limit < 1 or limit > 100:
        return _search_bad_request("分页参数不合法")
    jc = javdb.get_client()
    data = await asyncio.to_thread(
        jc.top250, page, limit, zone, year, from_, ignore_watched, has_magnets
    )
    if data is None:
        return fail(f"TOP250 读取失败：{jc.last_error or '未知错误'}")
    movies = await asyncio.to_thread(_javdb_proxy_movie_list, jc, data.get("movies") or [])
    payload = dict(data)
    payload["movies"] = movies
    return ok(payload)

@router.get("/javdb/personal")
async def api_javdb_personal(kind: str = "want", has_magnets: bool = False) -> Any:
    """个人片单只读：want / watched / recent（需要 CLI 登录）。"""
    kind = str(kind or "").strip().lower()
    if kind not in javdb.PERSONAL_KINDS:
        return _search_bad_request("不支持的片单类型")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.personal_list, kind, has_magnets)
    if data is None:
        return fail(f"片单读取失败：{jc.last_error or '未知错误'}")
    movies = await asyncio.to_thread(_javdb_proxy_movie_list, jc, data.get("movies") or [])
    payload = dict(data)
    payload["movies"] = movies
    return ok(payload)


@router.get("/javdb/lists")
async def api_javdb_lists(page: int = 1, limit: int = 20, sort_by: str = "") -> Any:
    """用户清单列表（只读，需要 CLI 登录）。"""
    if page < 1 or limit < 1 or limit > 100:
        return _search_bad_request("分页参数不合法")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.lists, page, limit, sort_by)
    if data is None:
        return fail(f"用户清单读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/lists/show")
async def api_javdb_list_show(ref: str = "") -> Any:
    """清单详情（只读，需要 CLI 登录）。"""
    ref = str(ref or "").strip()
    if not ref:
        return _search_bad_request("缺少清单标识")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.list_show, ref)
    if data is None:
        return fail(f"清单详情读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/lists/search")
async def api_javdb_lists_search(
    keyword: str = "", page: int = 1, limit: int = 20, zone: str = "all"
) -> Any:
    """搜索用户清单（只读，需要 CLI 登录）。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        return _search_bad_request("请输入清单关键词")
    if page < 1 or limit < 1 or limit > 100:
        return _search_bad_request("分页参数不合法")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.lists_search, keyword, page, limit, zone)
    if data is None:
        return fail(f"搜索清单失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/lists/related")
async def api_javdb_lists_related(
    number: str = "", page: int = 1, limit: int = 20, use_id: bool = False
) -> Any:
    """相关清单（只读，需要 CLI 登录）。"""
    number = str(number or "").strip()
    if not number:
        return _search_bad_request("缺少番号或影片 id")
    if page < 1 or limit < 1 or limit > 100:
        return _search_bad_request("分页参数不合法")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.lists_related, number, page, limit, use_id)
    if data is None:
        return fail(f"相关清单读取失败：{jc.last_error or '未知错误'}")
    return ok(data)

@router.get("/javdb/assets")
async def api_javdb_assets(
    number: str = "", type: str = "", selector: str = ""
) -> Any:
    """影片素材 URL 清单（assets list，只读）。"""
    number = str(number or "").strip()
    if not number:
        return _search_bad_request("缺少番号或影片 id")
    t = str(type or "").strip().lower()
    if t not in javdb.ASSET_TYPES:
        return _search_bad_request("不支持的素材类型")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.assets, number, t, selector)
    if data is None:
        return fail(f"素材读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


def _decode_image_payload(raw: str):
    """解析前端上传的 data URL / base64 图片，返回 (bytes, 后缀)。"""
    s = str(raw or "").strip()
    if not s:
        raise ValueError("缺少图片内容")
    ext = ".img"
    if s.startswith("data:"):
        header, _, data = s.partition(",")
        if not header.startswith("data:image/") or "base64" not in header:
            raise ValueError("只支持 base64 图片")
        m = re.search(r"image/([A-Za-z0-9.+-]+)", header)
        if m:
            ext = "." + m.group(1).split("+")[0].lower()
        s = data
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".img"):
        ext = ".img"
    try:
        payload = base64.b64decode(s, validate=False)
    except Exception:
        raise ValueError("图片数据解码失败")
    if not payload:
        raise ValueError("图片内容为空")
    if len(payload) > 8 * 1024 * 1024:
        raise ValueError("图片太大（上限 8MB）")
    return payload, ext


@router.post("/javdb/image-search")
async def api_javdb_image_search(
    payload: Dict[str, Any] = Body(default={}),
) -> Any:
    """以图搜片：把图片交给 CLI 上传到第三方反搜服务（前端已做隐私确认）。"""
    try:
        data, ext = _decode_image_payload(
            payload.get("image") or payload.get("image_base64") or ""
        )
    except ValueError as e:
        return _search_bad_request(str(e))
    # 文件名后缀来自白名单，内容只写临时目录，用完即删
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as fh:
            fh.write(data)
            tmp_path = fh.name
        jc = javdb.get_client()
        result = await asyncio.to_thread(jc.image_search, tmp_path)
        if result is None:
            return fail(f"以图搜片失败：{jc.last_error or '未知错误'}")
        movies = await asyncio.to_thread(
            _javdb_proxy_movie_list, jc, result.get("movies") or []
        )
        out = dict(result)
        out["movies"] = movies
        return ok(out)
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:
                logger.debug("以图搜片临时文件清理失败", exc_info=True)


@router.get("/javdb/models")
async def api_javdb_models() -> Any:
    """OCR 模型清单（只读）。"""
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.models_list)
    if data is None:
        return fail(f"模型清单读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.post("/javdb/models/install")
async def api_javdb_model_install(
    payload: Dict[str, Any] = Body(default={}),
) -> Any:
    """安装 OCR 模型（格式 MODEL@REVISION）。"""
    ref = str((payload or {}).get("ref") or "").strip()
    if not ref:
        return _search_bad_request("缺少模型标识（格式 MODEL@REVISION）")
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.model_install, ref)
    if data is None:
        return fail(f"模型安装失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/cli-update")
async def api_javdb_cli_update() -> Any:
    """只检查 CLI 自身是否有新版本，不自动安装。"""
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.cli_update_check)
    if data is None:
        return fail(f"检查更新失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/javdb/accounts")
async def api_javdb_accounts() -> Any:
    """只读列出 CLI 已登录账号（不返回任何 token）。"""
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.auth_accounts)
    if data is None:
        return fail(f"账号列表读取失败：{jc.last_error or '未知错误'}")
    return ok(data)


@router.get("/tags")
@_risk_route(Priority.DISCOVER)
async def api_tags(refresh: int = 0) -> Dict[str, Any]:
    """类别标签清单（只读内置快照/本地常量，不请求源站同步，失败也回内置清单）。"""
    snap = catalog.account_catalog()
    if snap['available']:
        return ok({'tags': snap['tags'], 'source': 'cli-snapshot'})
    return ok({'tags': [dict(t) for t in catalog.HOT_TAGS], 'source': 'builtin'})


@router.get('/tags-cli')
async def api_tags_cli():
    return ok(catalog.account_catalog())


@router.get('/tags-anon')
async def api_tags_anon():
    return ok(catalog.anon_catalog())


@router.get('/discover-cli')
@_risk_route(Priority.DISCOVER)
async def api_discover_cli(
    kind: str = 'censored', page: int = 1, year: str = '', month: str = '',
    has_magnets: bool = False, sort: str = '', order: str = '',
    main: Annotated[Optional[List[str]], Query()] = None,
    tag: Annotated[Optional[List[str]], Query()] = None,
):
    if kind not in ('censored', 'uncensored', 'western', 'fc2', 'anime') or month:
        return _search_bad_request('分类参数无效，不支持月份筛选')
    if page < 1 or (year and not javdb.BROWSE_YEAR_RE.fullmatch(year)):
        return _search_bad_request('年份或页码无效')
    if sort and sort not in javdb.BROWSE_SORTS or order and order not in javdb.BROWSE_ORDERS:
        return _search_bad_request('排序参数无效')
    if any(v not in javdb.BROWSE_MAINS for v in main or []):
        return _search_bad_request('主分类参数无效')
    snap = catalog.account_catalog()
    if not snap['available']:
        return fail(snap['reason_text'], {'movies': [], 'anonymous': False,
                    'reason': snap['reason'], 'available': False})
    allowed = {t['id'] for t in snap['tags'] if t['category_id'] not in ('main', 'year')}
    if any(v not in allowed for v in tag or []):
        return _search_bad_request('内容标签无效')
    params = javdb._norm_discover_filters(year=year, month=0, has_magnets=has_magnets,
                                        sort=sort, main=main, order=order, tags=tag)
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.category_latest, kind=kind, page=page, **params)
    if data is None:
        return fail('分类列表读取失败：' + (jc.last_error or '请稍后再试'),
                    {'movies': [], 'anonymous': False})
    movies = _proxy_movies(data.get('movies') or [])
    await asyncio.to_thread(pt_square._mark_downloaded, movies)
    return ok(dict(data, movies=movies, anonymous=False, params=params))


@router.get('/discover-anon')
@_risk_route(Priority.DISCOVER)
async def api_discover_anon(request: Request, kind: str = 'censored', page: int = 1, filter: str = ''):
    from ..services import anon_source
    if set(request.query_params) - {'kind', 'page', 'filter', 'per_source'}:
        return _search_bad_request('匿名分类不支持账号筛选')
    try:
        anon_source.discover_url(kind, page, filter)
    except ValueError:
        return _search_bad_request('匿名分类参数无效')
    data = await anon_source.discover_page(kind, page, filter)
    scope = request_denial.get()
    if scope and scope.get('error'):
        return _deny(scope['error'])
    if data is None:
        return fail('匿名分类暂时未能读取，请稍后再试', {'movies': [], 'anonymous': True})
    movies = _proxy_movies(data.get('movies') or [])
    await asyncio.to_thread(pt_square._mark_downloaded, movies)
    return ok(dict(data, movies=movies, anonymous=True))


@router.get("/tag-search")
@_risk_route(Priority.DISCOVER)
async def api_tag_search(tag: str = "", page: int = 1, kind: str = "censored") -> Dict[str, Any]:
    """
    按类别标签搜影片（真·标签搜索）。tag 形如「c2:158」，kind 叠加分类
    （censored/uncensored/fc2/western，默认 censored）。
    返回与 /search 同构的 movies，供搜索页结果网格复用。
    """
    tag_id = str(tag or "").strip()
    if not tag_id:
        return fail("缺少标签参数", {"movies": []})
    jc = javdb.get_client()
    data = await asyncio.to_thread(jc.tag_search, tag_id, page, kind)
    if data is None:
        return fail(f"标签搜索失败：{jc.last_error or '站点超时或标签无效'}", {"movies": []})
    # 一次读入 num2thumb，整页海报地址都先走本地缓存
    thumbs = await asyncio.to_thread(pt_square._thumbs_load)
    avatar_writes = {}
    movies = await asyncio.to_thread(_proxy_movies, data.get("movies") or [], thumbs, avatar_writes)
    if avatar_writes:
        await asyncio.to_thread(pt_square._thumbs_put_many, list(avatar_writes.items()))
    try:
        from ..services.pt_square import _mark_downloaded

        await asyncio.to_thread(_mark_downloaded, movies)
    except Exception:
        logger.warning("[tag-search] 补下载状态失败", exc_info=True)
    return ok({"movies": movies, "tag": tag_id, "page": page, "kind": data.get("kind") or kind, **_cache_meta(data)})


# ---------------------------------------------------------------- PT 广场

@router.get("/pt-square")
async def api_pt_square(
    page: int = 1,
    kind: str = "all",
    keyword: str = "",
    sites: str = "",
    fresh: int = 0,
    ai_only: int = 0,
    free_only: int = 0,
    cnsub_only: int = 0,
    res4k: int = 0,
    limit: int = 0,
    tag: str = "",
) -> Dict[str, Any]:
    """
    PT 广场：跨站浏览成人区最新发布，按番号聚合。

    这是「浏览」不是「搜索」：
      - 不填 keyword → 最新发布（原插件的行为）
      - 填 keyword   → 在最新列表里过滤

    kind: all / censored / uncensored
    sites: 逗号分隔的站点名，空表示全部
    fresh: 1 = 跳过缓存
    tag: 题材稳定键（如 role:158）；兼容旧 cN 别名 c2:158 与快照内唯一裸 id 158。
         只读本地分类快照解析，仅接受 6 个题材组；题材名用作 PT 站标题关键词（PT 没有题材字段）
    ai_only: 1 = 只看 AI 破解（馒头加 labels、肉丝用 LTX 提纯）
    free_only: 1 = 只看免费种（聚合后按 discount_label == FREE 过滤）
    cnsub_only: 1 = 只看中字（馒头服务端 labels、肉丝本地补筛）
    res4k: 1 = 只看 4K（馒头服务端 labels="4k"、肉丝本地补筛）
    limit: 最多返回几组（0 = 全部）。搜索页传 40。
    """
    site_list = [s.strip() for s in str(sites or "").split(",") if s.strip()]
    # 题材筛选：只读本地快照解析，校验必须在 pt_square.fetch 之前，非法值绝不打源站。
    # ⚠️ PT 站（馒头/Rousi）没有题材字段：用题材名去 PT 站搜标题。
    tag_raw = str(tag or "").strip()
    tag_info = None
    if tag_raw:
        tag_info, tag_err = catalog.resolve_pt_square_tag(tag_raw)
        if tag_err:
            return fail(tag_err, {"items": [], "tag": tag_raw})
        keyword = f"{str(keyword or '').strip()} {tag_info['name']}".strip()
    # pt_square.fetch 会打各 PT 站（同步 urllib），丢线程池
    result = await asyncio.to_thread(
        pt_square.fetch,
        page=page,
        kind=kind,
        keyword=keyword,
        sites=site_list or None,
        fresh=bool(fresh),
        ai_only=bool(ai_only),
        free_only=bool(free_only),
        cnsub_only=bool(cnsub_only),
        res4k=bool(res4k),
        limit=int(limit or 0),
        tag_key=tag_info["key"] if tag_info else "",
    )
    if tag_info:
        result = dict(result)
        result["tag"] = tag_info["key"]
        result["tag_name"] = tag_info["name"]
        result["tag_group"] = tag_info["group"]
        result["tag_mode"] = "title_keyword"
    return ok(result)


@router.get("/pt-square/cover")
async def api_pt_square_cover(number: str = "") -> Dict[str, Any]:
    """
    单番号补封面，供前端串行队列调用。

    为什么要单独一个接口（而不是在 /pt-square 里同步补完）
    ------------------------------------------------------
    原插件 PtSquareView 的补图策略是：列表接口只返回站点自带封面，
    缺图的番号由前端 `queueMissingThumbs` 串行补，每轮最多 3 个，
    补到就更新那一项 —— 列表刷新是亚秒级，补图在后台慢慢做完。

    我们之前把「javdb 16 次串行 + DMM 40 次串行」全塞进接口返回前，
    实测首屏 11 秒。拆出来之后列表只花 1~2 秒，缺图由这个接口按需补。

    补不到返回空串，前端保持占位，不打扰用户（原插件同样是静默失败）。
    """
    from ..services import pt_square

    url = await asyncio.to_thread(pt_square.fill_cover_for, number)
    return ok({"number": number, "cover": url or ""})


@router.post("/pt-square/download")
async def api_pt_square_download(body: dict) -> Dict[str, Any]:
    """
    PT 广场选种直下。

    body: {"site_id": ..., "torrent_id": "...", "title": "...", "number": "...", "size": 0}
    也支持 {"torrent": {完整种子对象}}
    """
    from ..runtime import downloader

    t = body.get("torrent") or body
    site_id = t.get("site_id") or body.get("site_id")
    torrent_id = t.get("torrent_id") or t.get("id") or body.get("torrent_id")

    if not site_id or not torrent_id:
        return fail("缺少 site_id 或 torrent_id")

    # ---------------------------------------------------------------
    # 改成「入队即返回」，不再同步等取种
    # ---------------------------------------------------------------
    # 原实现同步换票 + 取种子 + 推 qB，实测 4.7~17.5s，慢的时候
    # 撞穿反向代理 → 用户看到 502，但种子其实已经进 qB。
    #
    # 现在：记账 → 立即返回「已排队」→ 后台线程推送。
    # 好处：
    #   * 用户点完就能关详情页，推送不受前端退出影响；
    #   * 不会再有「报错但其实成功了」这种状态；
    #   * 推失败会自动重试（5 分钟一轮，最多 3 次，先查 qB 再决定）。
    from ..runtime import push_queue

    num = t.get("number") or (t.get("parsed") or {}).get("number") or ""
    queued = push_queue.enqueue(
        number=str(num or ""),
        title=str(t.get("title") or ""),
        site_id=site_id,
        torrent_id=str(torrent_id),
        size=int(t.get("size") or 0),
        source="pt",
    )

    if not queued.get("ok"):
        # 已存在时给明确文案，避免用户重复点消耗站点额度
        return fail(queued.get("message") or "该种子已在队列中", queued)

    # 立刻推一次（后台线程），不等结果
    import threading

    def _kick():
        try:
            push_queue.push_now(queued["key"])
        except Exception as e:
            logger.warning(f"首次推送失败（交给巡检重试）：{e}")

    threading.Thread(target=_kick, daemon=True).start()

    # ⚠️ 2026-12-08：重新下载要给出区别于「首次推送」的文案。
    #   用户看到「已推送」会以为系统认为它已经下过了，实际是重新开始。
    if queued.get("reactivated"):
        prev = queued.get("previous_state") or ""
        prev_label = {
            "deleted": "已删除",
            "error": "出错",
            "cancelled": "已取消",
        }.get(prev, prev)
        msg = f"重新开始下载（之前{prev_label}）"
    else:
        msg = "已加入下载队列，可关闭页面"

    return ok(
        {
            "queued": True,
            "key": queued["key"],
            "number": str(num or ""),
            "title": str(t.get("title") or ""),
            "reactivated": bool(queued.get("reactivated")),
        },
        msg,
    )


@router.post("/downloads/retry")
async def api_downloads_retry(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """手动重试一条排队/失败的下载。

    body: ``{"key": "番号|站点|种子id"}``

    会重置尝试计数并立刻推一次 —— 用户看到「失败」想再试时用，
    不用回详情页重新点（那样会新建一条记录）。
    """
    from ..runtime import db, push_queue

    key = str((body or {}).get("key") or "").strip()
    if not key:
        return fail("缺少 key")

    row = db.query_one("SELECT key, state FROM downloads WHERE key = ?", (key,))
    if not row:
        return fail("记录不存在")

    # 只允许重试「推送失败/排队/出错」的记录；下载中、已暂停、已完成（以及
    # 用户已删除）的任务不能从这里重新推送，避免重复消耗站点额度或复活已删任务。
    state = str(row.get("state") or "")
    if state in ("downloading", "paused"):
        return fail("任务正在下载/暂停中，不能重试", {"state": state})
    if state == "completed":
        return fail("任务已下载完成，不能重试", {"state": state})
    if state == "deleted":
        return fail("任务已删除，如需重新下载请回到详情页操作", {"state": state})
    if state not in ("failed", "queued", "pushing", "error"):
        return fail("当前状态不能重试", {"state": state})

    db.execute(
        "UPDATE downloads SET attempts = 0, next_try_at = '', failed_reason = '', "
        "state = 'queued', updated_at = ? WHERE key = ?",
        (
            __import__("datetime").datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            key,
        ),
    )
    res = await asyncio.to_thread(push_queue.push_now, key)
    if res.get("skipped"):
        return fail(res.get("error") or "当前状态不能重试", res)
    return ok(res, "已重新推送" if res.get("ok") else "推送失败，稍后自动重试")


# ---------------------------------------------------------------------------
# 磁力 tracker 补全（2026-12-20）
#   javdb 页面给的磁力只有 xt=btih + dn，没有 &tr=。qB 拿到后只靠 DHT 找 peer，
#   很多冷门片连不上、一直卡在「元数据下载」。推给 qB 前补一组公共 tracker，
#   DHT + tracker 双通道，命中率明显提高。已有 tracker 的磁链不重复加。
# ---------------------------------------------------------------------------
_PUBLIC_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.theoks.net:6969/announce",
    "udp://exodus.desync.com:6969/announce",
    "wss://tracker.openwebtorrent.com",
)


def _magnet_with_trackers(magnet: str) -> str:
    """给没有 tracker 的磁力补公共 tracker；已有则原样返回。"""
    magnet = str(magnet or "").strip()
    if not magnet.startswith("magnet:?"):
        return magnet
    if re.search(r"[?&]tr=", magnet, re.I):
        return magnet
    sep = "&" if "?" in magnet else "?"
    return magnet + sep + "&".join(f"tr={quote(t, safe='')}" for t in _PUBLIC_TRACKERS)


@router.post("/magnet/download")
async def api_magnet_download(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """
    磁力下载（统一走推送队列）。

    和 /pt-square/download 的区别：那个要 site_id + torrent_id 去站点取种子，
    这个直接用 magnet URI 让 qB 自己下载 —— 磁力本来就是完整信息，不用回源。

    现在与 /pt-square/download 走同一条 push_queue 状态机：
    记账（state=queued）→ 后台线程推送 → 推失败由巡检重试，不再在请求里
    直接操作 qB 并手写台账。

    body: {"magnet": "magnet:?xt=urn:btih:...", "title": "...", "number": "...", "size_mb": 5560}
    """
    from ..runtime import push_queue

    magnet = str((body or {}).get("magnet") or "").strip()
    if not magnet:
        return fail("缺少磁力链接")
    if not magnet.startswith("magnet:?"):
        return fail("磁力链接格式不对")
    # javdb 磁力不带 tracker，补公共 tracker 让 qB 能找到 peer（DHT + tracker 双通道）
    magnet = _magnet_with_trackers(magnet)

    title = str(body.get("title") or "").strip()
    number = str(body.get("number") or "").strip()
    try:
        size = int(float(body.get("size_mb") or 0) * 1024 * 1024)
    except (TypeError, ValueError):
        size = 0

    t_hash = str(body.get("hash") or "").strip().lower()
    if not t_hash:
        m = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
        if m:
            t_hash = m.group(1).lower()

    queued = push_queue.enqueue(
        number=number,
        title=title or number or "磁力任务",
        site_id="bt:javdb",
        torrent_id=magnet,
        size=size,
        source="javdb",
        need_magnet=True,
        hash=t_hash,
    )
    if not queued.get("ok"):
        return fail(queued.get("message") or "该磁力已在队列中", queued)

    # 后台立刻推一次（不阻塞请求），失败交给巡检重试
    import threading

    def _kick():
        try:
            push_queue.push_now(queued["key"])
        except Exception as e:
            logger.warning(f"磁力任务首次推送失败（交给巡检重试）：{e}")

    threading.Thread(target=_kick, daemon=True).start()

    msg = "重新开始下载" if queued.get("reactivated") else "已加入下载队列，正在推送"
    return ok(
        {
            "queued": True,
            "key": queued["key"],
            "pushed": False,
            "title": title,
            "reactivated": bool(queued.get("reactivated")),
        },
        msg,
    )


# ---------------------------------------------------------------- 任务 / 队列

@router.get("/tasks")
async def api_tasks() -> Dict[str, Any]:
    """任务列表。"""
    from ..runtime import db

    items = db.list_tasks(limit=100)
    return ok({"tasks": items})


# DEPRECATED(P2-6)：审计确认无前端调用的历史兼容路由，保留给旧客户端，勿新增依赖。
@router.post("/tasks/search")
async def api_tasks_search(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    任务搜索：番号 → 候选列表（含评分与选种理由）。

    ⚠️ 2026-12-08 修复：原来调 `search_service.search_all(...)`，
    这个方法不存在（SearchService 只有 `search`）。接口一直是 500。
    同一批「重构漏改」，靠启动自检扫出来的。
    """
    keyword = str(body.get("keyword") or "").strip()
    if not keyword:
        return fail("缺少关键词")

    from ..runtime import searcher

    try:
        rule = {}
        try:
            rule = db.kv_get("rule") or {}
        except Exception:
            logger.debug("读评分规则失败，用默认", exc_info=True)

        r = await asyncio.to_thread(searcher.search, keyword, rule=rule)
        if not r.get("ok"):
            return fail(r.get("error") or "搜索失败", {"items": []})
        return ok(r)
    except Exception as e:
        logger.exception("tasks/search 失败")
        return fail(f"搜索失败：{e}")


@router.post("/tasks/download")
async def api_tasks_download(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    任务下载：推送选中种子到 qB（入队，立即返回）。

    ⚠️ 2026-12-08 修复：原来调 `dl_service.push(...)`，这个方法不存在
    （DownloadService 只有 `download`）。接口一直是 500。
    现在统一走 push_queue.enqueue —— 和 /pt-square/download、
    /tasks/acquire 同一条路，行为一致（含 deleted 可重下、短时凭证不重试）。
    """
    from ..runtime import push_queue

    site_id = body.get("site_id")
    torrent_id = str(body.get("torrent_id") or "")
    if not site_id or not torrent_id:
        return fail("缺少 site_id 或 torrent_id")

    try:
        queued = push_queue.enqueue(
            number=str(body.get("number") or ""),
            title=str(body.get("title") or ""),
            site_id=site_id,
            torrent_id=torrent_id,
            size=int(body.get("size") or 0),
            source="pt",
        )
        if not queued.get("ok"):
            return fail(queued.get("message") or "该种子已在队列中", queued)

        import threading

        def _kick():
            try:
                push_queue.push_now(queued["key"])
            except Exception as e:
                logger.warning(f"tasks/download 首次推送失败（交给巡检重试）：{e}")

        threading.Thread(target=_kick, daemon=True).start()

        msg = (
            f"重新开始下载（之前{(queued.get('previous_state') or '')}）"
            if queued.get("reactivated")
            else "已加入下载队列，可关闭页面"
        )
        return ok({
            "queued": True,
            "key": queued["key"],
            "reactivated": bool(queued.get("reactivated")),
        }, msg)
    except Exception as e:
        logger.exception("tasks/download 失败")
        return fail(f"下载失败：{e}")


@router.post("/tasks/acquire")
async def api_tasks_acquire(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    一键最优：搜索 → 按规则选最优 → 入队推送。

    ⚠️ 2026-12-08 修复：这个接口之前**完全是坏的**。
    ------------------------------------------------------------
    原实现调用了两个不存在的方法：
        s = await search_service.search_all(keyword)   # 不存在（只有 SearchService.search）
        r = await dl_service.push(...)                 # 不存在（只有 DownloadService.download）

    所以详情页那个「⚡ 一键下载」按钮，点了必然返回
    「自动下载失败：module 'backend.services.search' has no attribute 'search_all'」。

    根因：接口按旧版服务的 API 写，服务重构成 class 后没同步改。
    这是死代码 —— 但前端还在调它（DetailSheet.vue 的主操作按钮），
    所以不能删，必须修。

    修复思路：复用已经在用的链路，不写新逻辑。
        ① searcher.search()      —— 跨站搜索 + 去重 + 评分排序（现成）
        ② items[0]               —— 已按 scoring 规则排好序，就是最优（现成）
        ③ push_queue.enqueue()   —— 入队（现成，含 deleted 可重下逻辑）
        ④ 后台线程 push_now()     —— 立即推（现成）

    选种规则由 core/scoring.py 决定（2026-12-08 已按用户要求调整为
    **免费 > 做种人数 > 其它**）。
    """
    keyword = str(body.get("keyword") or "").strip()
    if not keyword:
        return fail("缺少关键词")

    from ..runtime import push_queue, searcher
    from ..core import scoring

    try:
        # ① 搜索（内部已完成：跨站搜 → 去重 → 按规则评分排序）
        rule = {}
        try:
            rule = db.kv_get("rule") or {}
        except Exception:
            logger.debug("读评分规则失败，用默认规则", exc_info=True)

        s = await asyncio.to_thread(searcher.search, keyword, rule=rule)
        if not s.get("ok"):
            return fail(s.get("error") or "搜索失败")

        items = s.get("items") or []
        if not items:
            msgs = "；".join(s.get("messages") or [])
            return fail(f"没有找到可用种子{('：' + msgs) if msgs else ''}")

        # ② 取最优（items 已按评分降序，第一个就是）
        pick = items[0]

        # 防御：万一 rank 没生效，这里再兜一次（免费优先 → 做种多）
        if len(items) > 1:
            try:
                pick = max(
                    items,
                    key=lambda x: (
                        1 if scoring.is_free(x) else 0,
                        int(x.get("seeders") or 0),
                        int(x.get("score") or 0),
                    ),
                )
            except Exception:
                pick = items[0]

        # ③ 入队（和 /pt-square/download 同一条路，含可重下逻辑）
        num = s.get("number") or keyword
        queued = push_queue.enqueue(
            number=str(num or ""),
            title=str(pick.get("title") or ""),
            site_id=pick.get("site_id"),
            torrent_id=str(pick.get("torrent_id") or ""),
            size=int(pick.get("size") or 0),
            source="pt",
        )

        if not queued.get("ok"):
            # 已在队列/已下载等 —— 把真实原因告诉用户，不要假装成功
            return fail(queued.get("message") or "该种子已在队列中", {
                "picked": pick,
                "duplicates": queued,
            })

        # ④ 立刻推一次（后台线程，不等结果）
        import threading

        def _kick():
            try:
                push_queue.push_now(queued["key"])
            except Exception as e:
                logger.warning(f"一键下载首次推送失败（交给巡检重试）：{e}")

        threading.Thread(target=_kick, daemon=True).start()

        # 把选种理由回给前端，用户能知道为什么选了这颗
        reasons = pick.get("reasons") or []
        msg = f"已选：{pick.get('site_name') or ''} {pick.get('title', '')[:28]}"
        if reasons:
            msg += f"（{reasons[0]}）"

        return ok({
            "picked": {
                "site_id": pick.get("site_id"),
                "site_name": pick.get("site_name"),
                "torrent_id": pick.get("torrent_id"),
                "title": pick.get("title"),
                "size": pick.get("size"),
                "seeders": pick.get("seeders"),
                "free": scoring.is_free(pick),
                "score": pick.get("score"),
                "reasons": reasons,
            },
            "candidates": len(items),
            "key": queued["key"],
            "reactivated": bool(queued.get("reactivated")),
        }, msg)

    except Exception as e:
        logger.exception("tasks/acquire 失败")
        return fail(f"自动下载失败：{e}")


# DEPRECATED(P2-6)：以下 /tasks/cancel 与 /queue/* 均无前端调用，
# 历史兼容路由，保留给旧客户端，勿新增依赖。
@router.post("/tasks/cancel")
async def api_tasks_cancel(body: Dict[str, Any]) -> Dict[str, Any]:
    """取消任务。"""
    return ok({"cancelled": False, "message": "任务队列暂未启用"})


@router.get("/queue")
async def api_queue() -> Dict[str, Any]:
    """下载队列（当前复用任务列表）。"""
    from ..runtime import db

    return ok({"queue": db.list_tasks(limit=50), "size": 0, "busy": False})


@router.post("/queue/cancel")
async def api_queue_cancel(body: Dict[str, Any]) -> Dict[str, Any]:
    return ok({"ok": False, "message": "队列暂未启用"})


@router.post("/queue/discard")
async def api_queue_discard(body: Dict[str, Any]) -> Dict[str, Any]:
    return ok({"ok": False, "message": "队列暂未启用"})


@router.post("/queue/return")
async def api_queue_return(body: Dict[str, Any]) -> Dict[str, Any]:
    return ok({"ok": False, "message": "队列暂未启用"})


# ---------------------------------------------------------------- 台账

@router.post("/downloads/pause")
async def api_downloads_pause(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    暂停任务。

    ⚠️ 2026-12-10 新增（用户要求下载页可暂停/继续/删除）
    body: {"key": "台账 key"}
    """
    from ..runtime import downloader

    key = str((body or {}).get("key") or "").strip()
    if not key:
        return fail("缺少 key")
    res = await asyncio.to_thread(downloader.pause_task, key)
    if not res.get("ok"):
        return fail(res.get("error") or "暂停失败")
    return ok(res, res.get("message") or "已暂停")


@router.post("/downloads/resume")
async def api_downloads_resume(body: Dict[str, Any]) -> Dict[str, Any]:
    """继续任务。body: {"key": "台账 key"}"""
    from ..runtime import downloader

    key = str((body or {}).get("key") or "").strip()
    if not key:
        return fail("缺少 key")
    res = await asyncio.to_thread(downloader.resume_task, key)
    if not res.get("ok"):
        return fail(res.get("error") or "继续失败")
    return ok(res, res.get("message") or "已开始")


@router.post("/downloads/remove")
async def api_downloads_remove(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    删除任务。

    body: {"key": "...", "delete_files": false}
    delete_files 默认 false —— 只移除种子，文件保留（不影响已归档的硬链接）。
    """
    from ..runtime import downloader

    key = str((body or {}).get("key") or "").strip()
    if not key:
        return fail("缺少 key")
    delete_files = bool((body or {}).get("delete_files"))
    res = await asyncio.to_thread(downloader.remove_task, key, delete_files=delete_files)
    if not res.get("ok"):
        return fail(res.get("error") or "删除失败")
    return ok(res, res.get("message") or "已删除")


@router.post("/downloads/clear-deleted")
async def api_downloads_clear_deleted() -> Dict[str, Any]:
    """清空台账里的「已删除」记录（只清台账，不动 qB、不动文件）。"""
    from ..runtime import downloader

    res = downloader.clear_deleted()
    return ok(res, res.get("message") or "已清空")


@router.get("/downloads")
async def api_downloads(limit: int = 100, fresh: int = 0) -> Dict[str, Any]:
    """
    下载台账。

    ⚠️ 必须顺手同步 qB 状态，否则台账永远停在提交下载时写的 `downloading`。
       前端用的是这个端点（不是 main.py 的 /api/downloads），
       两处都要同步，否则「在 qB 删了种子这里还显示下载中」。

    同步失败不影响返回：用户至少要看到台账。
    """
    from ..runtime import db, downloader

    try:
        await asyncio.to_thread(downloader.sync_states)
    except Exception as e:                                  # noqa: BLE001
        logger.warning(f"下载状态同步失败（忽略，照常返回台账）：{e}")

    items = db.list_downloads(limit=min(max(1, limit), 500))

    # ⚠️ 2026-12-10 补封面
    # ------------------------------------------------------------
    # 台账的 thumb 字段一直是空的（从来没写过），但 pt_square 维护的
    # 封面缓存（kv: pt_thumbs）里有番号→图片代理 URL 的映射，实测 19/21 命中。
    # 前端要做卡片式列表，必须有封面，所以这里把缓存合并进返回体。
    #
    # 用 pt_square._norm_for_thumb 归一化番号（去掉 - 和大小写差异），
    # 和缓存写入时口径一致，否则 RKI-607-UC 这种带后缀的会查不到。
    try:
        from ..services import pt_square, scrape

        thumbs = pt_square._thumbs_load()
        if thumbs:
            for it in items:
                if it.get("thumb"):
                    continue          # 台账里已有就不用缓存
                num = str(it.get("number") or "")
                if not num:
                    continue
                # 先用原番号查；查不到再用清洗后的（RKI-607-UC → RKI-607）。
                # 台账里存的是下载时的原始番号，可能带 -UC/-4K/-U 版本后缀，
                # 而封面缓存是按纯番号索引的。
                url = thumbs.get(pt_square._norm_for_thumb(num)) or ""
                if not url:
                    clean = scrape.extract_code(num)
                    if clean and clean != num:
                        url = thumbs.get(pt_square._norm_for_thumb(clean)) or ""
                if url:
                    it["thumb"] = url
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"下载列表补封面失败（忽略）：{e}")

    # 实时上下行速度（字节/秒）：复用本轮 sync_states 已拉到的 qB 列表，
    # 不额外请求 qB；只给活跃状态附加，终态不展示。失败静默不影响台账。
    try:
        speeds = downloader.speeds() or {}
        for it in items:
            if str(it.get("state") or "") not in (
                "downloading", "paused", "queued", "pushing"
            ):
                continue
            dl, up = speeds.get(it.get("key"), (0.0, 0.0))
            it["dl_speed"] = float(dl or 0)
            it["up_speed"] = float(up or 0)
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"下载列表附加速度失败（忽略）：{e}")

    # 台账 title 可能是种子发布名（如「JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam」），
    # 按番号补一次已缓存的中文片名（只读 translate 表，零上游请求）
    try:
        _fill_torrent_titles(items)
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"下载列表补片名失败（忽略）：{e}")

    return ok({"downloads": items, "items": items})


@router.get("/downloads/resource-dir")
async def api_download_resource_dir(key: str = "", number: str = "") -> Dict[str, Any]:
    """
    解析下载任务对应的资源目录，给下载页「打开资源目录」按钮用。

    台账里的 path 在部分历史记录上是空的；这些任务的资源实际在归档目录里，
    目录名以番号开头（见 scrape.folder_name）。所以优先查归档根下同番号目录，
    再退回台账 path / 下载目录，找不到才返回失败。
    """
    from ..runtime import db
    from ..services import scrape

    row = None
    if key:
        row = db.query_one("SELECT key, number, path FROM downloads WHERE key=?", (key,))
    if not row and number:
        row = db.query_one("SELECT key, number, path FROM downloads WHERE number=?", (number,))
    num = str((row or {}).get("number") or number or "").strip()
    if not num:
        return fail("这条记录没有番号")

    code = str(scrape.extract_code(num) or num).strip().upper()
    candidates: List[str] = []

    # 首选刮削记录里的实际落盘位置：按演员命名时目录名不含番号，
    # 只靠归档根扫「番号开头」会漏掉；recent() 里有 archived_to。
    try:
        from ..runtime import scrape_monitor

        for rec in scrape_monitor.recent(200):
            rec_code = str(rec.get("code") or "").strip().upper()
            rec_key = str(rec.get("key") or "")
            if rec_key != key and rec_code != code:
                continue
            for field in ("archived_to", "path"):
                p = str(rec.get(field) or "").strip()
                if not p:
                    continue
                pp = Path(p)
                if pp.is_dir():
                    candidates.append(str(pp))
                    break
                if field == "path" and pp.is_file():
                    candidates.append(str(pp.parent))
                    break
            if candidates:
                break
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"查刮削记录定位资源目录失败（忽略）：{e}")

    try:
        conf = scrape.get_conf() or {}
        archive = str(conf.get("archive_dir") or "").strip()
        if archive:
            root = Path(archive)
            if root.is_dir():
                for d in root.iterdir():
                    if not d.is_dir():
                        continue
                    name = d.name.upper()
                    if name == code or name.startswith(code + " ") or name.startswith(code + "_"):
                        candidates.append(str(d))
                        break
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"查归档目录失败（忽略，继续退回台账路径）：{e}")

    ledger_path = str((row or {}).get("path") or "").strip()
    if ledger_path:
        candidates.append(ledger_path)

    for p in candidates:
        try:
            if Path(p).is_dir():
                return ok({"path": p, "number": num, "source": "archive" if p in candidates[:1] else "ledger"})
        except Exception:
            continue
    return fail("没找到这条任务的资源目录")


_LOG_AUTH_RE = re.compile(
    r"(?i)\b(authorization)\b(\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?[^\s,;]+"
)
_LOG_SECRET_RE = re.compile(
    r"(?i)\b(apikey|api_key|access_token|refresh_token|token|password|passwd|secret)\b"
    r"(\s*[=:]\s*)[^\s&,]+"
)


def redact_log_secrets(msg: str) -> str:
    """脱敏日志文本中的 Authorization 整值与常见凭据键值。"""
    msg = _LOG_AUTH_RE.sub(r"\1\2***", str(msg or ""))
    return _LOG_SECRET_RE.sub(r"\1\2***", msg)


@router.get("/logs")
async def api_logs(limit: int = 1000) -> Dict[str, Any]:
    """
    运行日志（只读，供设置页「运行日志」展示与导出）。

    只读取应用数据目录下的 app.log 尾部，不返回密钥：
    uvicorn 访问日志可能带 query，统一把 apikey/token/password 等抹成 ***。
    """
    import re
    from .. import config

    log_file = config.DATA_DIR / "app.log"
    if not log_file.exists():
        return ok({"lines": [], "total": 0, "file": str(log_file)})

    cap = 2_000_000
    with log_file.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        start = max(0, size - cap)
        f.seek(start)
        chunk = f.read().decode("utf-8", "replace")
    raw = chunk.splitlines()
    if start:
        raw = raw[1:]  # 丢掉被截断的首行

    level_re = re.compile(
        r"^(TRACE|DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\s*:\s*(.*)$", re.I
    )
    time_re = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")

    def source_of(msg: str) -> str:
        if re.search(r'"(GET|POST|PUT|DELETE)\s', msg):
            return "接口"
        if "订阅" in msg or "[sub" in msg.lower():
            return "订阅"
        if "刮削" in msg or "[scrape" in msg.lower():
            return "刮削"
        if "下载" in msg or "qb" in msg.lower():
            return "下载"
        if "javdb" in msg.lower():
            return "JavDB"
        return "系统"

    out = []
    for line in raw[-min(max(1, limit), 5000):]:
        line = line.strip()
        if not line:
            continue
        m = level_re.match(line)
        level = (m.group(1).upper() if m else "INFO")
        msg = (m.group(2) if m else line)
        tm = time_re.search(msg)
        at = tm.group(1).replace("T", " ") if tm else ""
        msg = redact_log_secrets(msg)
        out.append({"level": level, "source": source_of(msg), "message": msg[:1000], "at": at})

    return ok({"lines": out, "total": len(out), "file": str(log_file)})


def _fill_sub_terminal_fields(
    db: Any, entries: List[Dict[str, Any]]
) -> None:
    """
    批量给订阅/快照补 downloaded / dl_state / in_library（原地改）。

    一次查 downloads、一次查 media_item 只读缓存，避免逐条订阅 N+1。
    entries: [{"row": 订阅dict, "items": [快照dict, ...]}, ...]
    """
    from ..services.pt_square import _mark_downloaded
    from ..services import library_link

    groups: List[Dict[str, Any]] = []
    raws: List[str] = []
    for entry in entries or []:
        row = entry.get("row") or {}
        kw = str(row.get("keyword") or "").strip()
        probe = {"number": kw}
        entry["_probe"] = probe
        groups.append(probe)
        if kw:
            raws.append(kw)
        for it in entry.get("items") or []:
            if not isinstance(it, dict):
                continue
            groups.append(it)
            num = str(it.get("number") or "").strip()
            if num:
                raws.append(num)

    try:
        _mark_downloaded(groups)
    except Exception:
        logger.debug("批量补下载状态失败", exc_info=True)

    lib_map: Dict[str, Dict[str, Any]] = {}
    if raws:
        try:
            lib_map = library_link.get_cached_status(raws) or {}
        except Exception:
            logger.debug("批量读入库缓存失败", exc_info=True)
            lib_map = {}

    def _in_lib(raw: Any) -> bool:
        if not raw:
            return False
        try:
            key = library_link._norm_code(raw)
            return bool((lib_map.get(key) or {}).get("in_library"))
        except Exception:
            return False

    for entry in entries or []:
        probe = entry.pop("_probe", {}) or {}
        row = entry.get("row") or {}
        row["downloaded"] = bool(probe.get("downloaded"))
        row["dl_state"] = str(probe.get("dl_state") or "")
        row["in_library"] = _in_lib(row.get("keyword") or "")
        for it in entry.get("items") or []:
            if isinstance(it, dict):
                it["in_library"] = _in_lib(it.get("number") or "")


@router.get("/subs")
async def api_subs() -> Dict[str, Any]:
    """
    订阅列表（含卡片快照）。

    2026-12-14 卡片化：每条带上 items（命中影片快照）和 new_count，
    前端才能画封面卡片。payload_json 的解析交给 db.get_sub_payload，
    它兼容老的纯 ID 数组格式。
    """
    from ..runtime import db

    subs = db.list_subs()
    # 老快照里可能存的是裸图床地址（浏览器直连 403），读出来时统一补代理
    from ..services import sub_scheduler as sub_mod

    out = []
    entries = []
    for s in subs:
        payload = db.get_sub_payload(s)
        row = dict(s)
        row.pop("payload_json", None)   # 内部存储格式，不给前端
        items = payload.get("items") or []
        for it in items:
            if isinstance(it, dict) and it.get("cover"):
                it["cover"] = sub_mod.proxy_cover_url(it["cover"], it.get("number") or "")
        row["items"] = items
        row["new_count"] = int(s.get("new_count") or 0)
        out.append(row)
        entries.append({"row": row, "items": items})

    _fill_sub_terminal_fields(db, entries)
    # 订阅卡片快照的 title 可能是种子发布名，按番号补一次已缓存的中文片名
    try:
        _fill_torrent_titles([it for e in entries for it in e["items"] if isinstance(it, dict)])
    except Exception as e:                                  # noqa: BLE001
        logger.debug(f"订阅列表补片名失败（忽略）：{e}")
    return ok({"subs": out, "categories": db.get_categories()})


def _subs_bad_request(message: str, errors: List[Dict[str, str]]) -> JSONResponse:
    """订阅分类相关参数错误：400 + errors[]。"""
    return JSONResponse(
        status_code=400,
        content={**fail(message, code="bad_request"), "errors": errors},
    )


@router.post("/subs/add")
async def api_subs_add(body: Dict[str, Any]) -> Any:
    """
    新增订阅。

    ⚠️ 只支持 http 路由能拿到 db 的写法：从 ..main 导入。
    关键词必填，重复添加返回已存在的那条（不报错，前端提示即可）。
    category 可选：空串=未分类；重复添加不覆盖原备注/分类。
    """
    from ..runtime import db
    from ..db.conn import clean_sub_category

    kw = str(body.get("keyword") or "").strip()
    if not kw:
        return fail("关键词不能为空")
    if len(kw) > 100:
        return fail("关键词过长（最多 100 字符）")

    try:
        category = clean_sub_category(body.get("category"))
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "category", "message": str(exc)}]
        )

    note = str(body.get("note") or "").strip()
    row = db.add_sub(kw, note=note, category=category)
    if not row:
        return fail("添加失败")
    sub = dict(row)
    existed = bool(sub.pop("existed", False))
    _fill_sub_terminal_fields(db, [{"row": sub, "items": []}])
    msg = f"{kw} 已订阅过" if existed else f"已订阅 {kw}"
    return ok({"sub": sub, "existed": existed}, msg)


@router.post("/subs/update")
async def api_subs_update(body: Dict[str, Any]) -> Any:
    """更新订阅备注/分类（至少一项）。"""
    from ..runtime import db
    from ..db.conn import clean_sub_category

    sid = str(body.get("id") or "").strip()
    if not sid:
        return fail("缺少订阅 id")

    note = body.get("note")
    category = body.get("category")
    if note is None and category is None:
        return fail("至少提供备注或分类之一")

    cat: Optional[str] = None
    if category is not None:
        try:
            cat = clean_sub_category(category)
        except ValueError as exc:
            return _subs_bad_request(
                str(exc), [{"field": "category", "message": str(exc)}]
            )

    note_val = str(note).strip() if note is not None else None
    row = db.update_sub(sid, note=note_val, category=cat)
    if not row:
        return fail("订阅不存在")
    return ok({"sub": row}, "订阅已更新")


@router.post("/subs/batch")
async def api_subs_batch(body: Dict[str, Any]) -> Any:
    """批量处理订阅：action ∈ category / auto / delete；ids 上限 500。"""
    from ..runtime import db
    from ..db.conn import clean_sub_category

    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list):
        return fail("缺少订阅 id 列表")
    ids = [str(x).strip() for x in raw_ids if str(x or "").strip()]
    if len(ids) > 500:
        return _subs_bad_request(
            "一次最多处理 500 条订阅",
            [{"field": "ids", "message": "一次最多处理 500 条订阅"}],
        )
    if not ids:
        return fail("缺少订阅 id 列表")

    action = str(body.get("action") or "").strip()
    if action not in ("category", "auto", "delete"):
        return _subs_bad_request(
            "不支持的批量操作",
            [{"field": "action", "message": "action 仅支持 category / auto / delete"}],
        )

    cat = ""
    auto: Optional[bool] = None
    if action == "category":
        try:
            cat = clean_sub_category(body.get("category"))
        except ValueError as exc:
            return _subs_bad_request(
                str(exc), [{"field": "category", "message": str(exc)}]
            )
    elif action == "auto":
        if body.get("auto") is None:
            return _subs_bad_request(
                "缺少 auto",
                [{"field": "auto", "message": "auto 必填（true / false）"}],
            )
        auto = bool(body.get("auto"))

    res = db.batch_sub(ids, action, category=cat, auto=auto)
    return ok(res, f"已处理 {res.get('affected', 0)} 条，失败 {res.get('failed', 0)} 条")


@router.post("/subs/category/add")
async def api_subs_category_add(body: Dict[str, Any]) -> Any:
    """新增订阅分类。"""
    from ..runtime import db
    from ..db.conn import clean_sub_category

    try:
        name = clean_sub_category(body.get("name"))
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "name", "message": str(exc)}]
        )
    if not name:
        return _subs_bad_request(
            "分类名不能为空", [{"field": "name", "message": "分类名不能为空"}]
        )
    names = db.add_category(name)
    return ok({"categories": names}, f"已新增分类 {name}")


@router.post("/subs/category/rename")
async def api_subs_category_rename(body: Dict[str, Any]) -> Any:
    """重命名订阅分类（分类下订阅同步改名）。"""
    from ..runtime import db
    from ..db.conn import clean_sub_category

    try:
        old = clean_sub_category(body.get("name"))
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "name", "message": str(exc)}]
        )
    try:
        new = clean_sub_category(body.get("new_name"))
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "new_name", "message": str(exc)}]
        )
    if not old:
        return _subs_bad_request(
            "原分类名不能为空", [{"field": "name", "message": "原分类名不能为空"}]
        )
    if not new:
        return _subs_bad_request(
            "新分类名不能为空",
            [{"field": "new_name", "message": "新分类名不能为空"}],
        )
    try:
        names = db.rename_category(old, new)
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "name", "message": str(exc)}]
        )
    return ok({"categories": names}, f"分类已改名为 {new}")


@router.post("/subs/category/del")
async def api_subs_category_del(body: Dict[str, Any]) -> Any:
    """删除订阅分类（该分类下订阅保留并回到未分类）。"""
    from ..runtime import db
    from ..db.conn import clean_sub_category

    try:
        name = clean_sub_category(body.get("name"))
    except ValueError as exc:
        return _subs_bad_request(
            str(exc), [{"field": "name", "message": str(exc)}]
        )
    if not name:
        return _subs_bad_request(
            "分类名不能为空", [{"field": "name", "message": "分类名不能为空"}]
        )
    names = db.delete_category(name)
    return ok({"categories": names}, f"已删除分类 {name}")


@router.post("/subs/del")
async def api_subs_del(body: Dict[str, Any]) -> Dict[str, Any]:
    """删除订阅（按 id）。"""
    from ..runtime import db

    sid = str(body.get("id") or "").strip()
    if not sid:
        return fail("缺少订阅 id")

    row = db.query_one("SELECT * FROM sub WHERE id = ?", (sid,))
    if not row:
        return fail("订阅不存在")
    db.del_sub(sid)
    return ok({}, f"已删除订阅 {row.get('keyword') or sid}")


@router.post("/subs/auto")
async def api_subs_auto(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    开关单个订阅的「参与定时检查」（半自动开关）。

    关掉后调度器跳过它，但订阅本身还在、手动检查仍可用。
    """
    from ..runtime import db

    sid = str(body.get("id") or "").strip()
    if not sid:
        return fail("缺少订阅 id")
    auto = bool(body.get("auto"))
    db.set_sub_auto(sid, auto)
    return ok({"id": sid, "auto": auto}, "已开启定时检查" if auto else "已关闭定时检查")


@router.post("/subs/mark-read")
async def api_subs_mark_read(body: Dict[str, Any]) -> Dict[str, Any]:
    """新命中已读：只把该订阅的 new_count 清零，不推进检查计数/快照/时间。"""
    from ..runtime import db

    sid = str(body.get("id") or "").strip()
    if not sid:
        return fail("缺少订阅 id")
    if not db.mark_sub_read(sid):
        return fail("订阅不存在")
    return ok({"id": sid, "new_count": 0}, "已读")


@router.post("/subs/check")
async def api_subs_check(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    立即检查。

    不传 id = 检查全部（受 max_per_round 限制）；
    传 id  = 只检查这一个（不受开关限制，用户主动点的）。
    """
    from ..runtime import db, sub_scheduler

    sid = str(body.get("id") or "").strip()
    force = bool(body.get("force"))

    if sid:
        row = db.query_one("SELECT * FROM sub WHERE id = ?", (sid,))
        if not row:
            return fail("订阅不存在")
        # 检查是同步网络调用（逐站点 urllib），丢线程池且走运行时单例的串行入口
        res = await asyncio.to_thread(sub_scheduler.check_sub, sid, force=force)
        if not res.get("ok"):
            err = res.get("error") or "搜索失败"
            if err == "订阅不存在":
                return fail("订阅不存在")
            return fail(f"检查失败：{err}")
        kw = row.get("keyword") or ""
        skipped = bool(res.get("skipped"))
        reason = str(res.get("reason") or "") if skipped else ""
        payload = {
            "id": sid,
            "total": res.get("total") or 0,
            "new": len(res.get("new_ids") or []),
            "first": bool(res.get("first")),
            "skipped": skipped,
            "reason": reason,
            "auto_queued": bool(res.get("auto_queued")),
        }
        if skipped:
            reason_text = {
                "downloaded": "已下载，跳过检查",
                "in_library": "已入库，跳过检查",
                "active": "正在下载，跳过检查",
            }.get(reason, "已处理，跳过检查")
            return ok(payload, f"{kw}：{reason_text}")
        return ok(payload, f"{kw}：命中 {res.get('total') or 0} 条")

    # 全部检查
    try:
        stats = await asyncio.to_thread(sub_scheduler.check_once, force=True)
    except Exception as e:
        logger.exception("订阅批量检查失败")
        return fail(f"检查失败：{e}")
    return ok(stats, f"检查 {stats.get('checked', 0)} 个，命中 {stats.get('hit', 0)} 个")


@router.get("/subs/status")
async def api_subs_status() -> Dict[str, Any]:
    """调度器状态（含配置与上次运行结果）。"""
    from ..runtime import sub_scheduler

    # 实例方法，直接用
    return ok(sub_scheduler.status())


@router.post("/subs/conf")
async def api_subs_conf(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存订阅调度配置（总开关 / 间隔 / 每轮上限）。"""
    from ..runtime import db

    # ⚠️ main.sub_scheduler 是 SubScheduler 实例，模块级函数要经模块取
    from ..services import sub_scheduler as sub_mod

    conf = sub_mod.set_conf(db, body or {})
    return ok({"conf": conf}, "订阅配置已保存")


def _get_searcher():
    """取搜索服务实例（延迟导入，避免循环依赖）。"""
    from ..services.search import SearchService

    return SearchService()


@router.get("/memory")
async def api_memory() -> Dict[str, Any]:
    """观看记忆。"""
    from ..runtime import db

    return ok({"memory": db.list_memory()})


# ---------------------------------------------------------------- 缓存


def _displayed_cache_roots() -> list[str]:
    """展示用缓存路径：过滤掉空的遗留目录（如 data/images 空壳）。

    只影响展示，purge/stats 仍走 cache_roots() 全量白名单。
    """
    out: list[str] = []
    img_root = cache_service.image_root()
    for p in cache_service.cache_roots():
        try:
            empty = not any(p.iterdir())
        except OSError:
            empty = True
        if empty and p != img_root:
            continue
        out.append(str(p))
    return out


@router.get("/cache")
async def api_cache() -> Dict[str, Any]:
    """
    缓存状态 + 上限配置 + 当前缓存目录。

    size 是**上次扫描的值**（不阻塞），force=1 时才同步扫盘。
    前端首屏拿旧值显示，后台线程会重算，下次轮询就准了。
    """
    from ..runtime import db

    rule = db.get_rule()
    max_gb = rule.get("cache_max_gb")

    # 规则里若存了路径（比如刚保存还没重启），补应用一次，
    # 保证 roots 展示的就是下次图片会写进去的位置。
    saved_root = str(rule.get("cache_root") or "").strip()
    if saved_root:
        try:
            cache_service.set_configured_root(saved_root)
        except Exception:  # noqa: BLE001 - 坏路径不阻断读取，展示当前生效值即可
            logger.warning("缓存目录设置无法应用", exc_info=True)

    return ok(
        {
            "max_gb": cache_service.limit_gb(max_gb),
            "status": cache_service.stats(max_gb),
            "roots": _displayed_cache_roots(),
            # 留空 = 用应用内默认目录；返回空串让输入框显示"留空"，实际路径放 default_cache_root
            "cache_root": cache_service.configured_text(),
            "default_cache_root": str(cache_service.default_root()),
            "default_gb": cache_service.DEFAULT_MAX_GB,
            "min_gb": cache_service.MIN_MAX_GB,
            # 目录迁移进度（保存新目录后后台搬迁，面板轮询显示）
            "migrate": cache_service.migrate_state(),
        }
    )


@router.post("/cache")
async def api_cache_save(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存缓存上限（GB）与图片缓存目录。"""
    from ..runtime import db

    patch: Dict[str, Any] = {}
    messages: List[str] = []

    if "max_gb" in body or "cache_max_gb" in body:
        raw = body.get("max_gb", body.get("cache_max_gb"))
        gb = cache_service.limit_gb(raw)
        patch["cache_max_gb"] = gb
        messages.append(f"缓存上限已设为 {gb:g} GB")

    if "cache_root" in body:
        try:
            root = cache_service.validate_cache_root(body.get("cache_root"))
        except ValueError as exc:
            return fail(str(exc))
        # 换目录：先把旧位置的缓存内容记住，切完后台搬过去（不阻塞保存）
        old_root = cache_service.configured_root()
        # 空值 = 恢复部署默认：set_configured_root 会还原启动时的 CACHE_ROOT
        # （没有部署环境值时回落到 default_root），再按实际生效目录判断是否迁移。
        patch["cache_root"] = root
        effective = cache_service.set_configured_root(root)
        new_root = cache_service.configured_root()
        dir_changed = new_root != old_root
        messages.append(f"缓存目录已设为 {effective}")
        if dir_changed:
            # 旧目录里只要有任一缓存分区有内容，就后台整组搬过去
            # （images / detailcache / meta 一起走，不只搬图片）
            try:
                need_migrate = any(
                    (old_root / name).is_dir() and any((old_root / name).iterdir())
                    for name in cache_service.CACHE_SUBDIR_NAMES
                )
                if need_migrate:
                    cache_service._run_migrate_async(old_root, new_root)
                    messages.append("正在把原有缓存搬到新目录，完成后占用数字会自动更新")
                    # 迁移会改占用，把体积缓存清零让下次重算
                    cache_service.invalidate_size_cache()
            except Exception:  # noqa: BLE001 - 迁移调度失败不阻断保存
                logger.warning("缓存目录迁移调度失败", exc_info=True)

    if not patch:
        return ok({"max_gb": cache_service.limit_gb(None)}, "没有需要保存的缓存设置")

    db.patch_rule(patch)
    gb = patch.get("cache_max_gb", cache_service.limit_gb(db.get_rule().get("cache_max_gb")))
    return ok(
        {
            "max_gb": gb,
            "status": cache_service.stats(gb),
            "cache_root": cache_service.configured_text(),
            "roots": _displayed_cache_roots(),
        },
        "；".join(messages) or "缓存设置已保存",
    )


@router.post("/cache/purge")
async def api_cache_purge() -> Dict[str, Any]:
    """
    清空缓存（用户主动点「清理缓存」）。

    只删白名单目录（images/meta/detailcache）里的文件，
    离线快照 javdb、SQLite 库和迁移备份绝不触碰。
    """
    import asyncio

    from ..runtime import db
    from ..services import cache, imgproxy

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, cache.purge)

    # 内存里的图片缓存也一起清掉，否则「清了还有」很困惑
    try:
        imgproxy.clean()
    except Exception:
        pass

    rule = db.get_rule()
    gb = rule.get("cache_max_gb")
    return ok(
        {
            "freed": result["bytes"],
            "freed_text": cache.size_text(result["bytes"]),
            "files": result["files"],
            "status": cache.stats(gb, force=True),
        },
        f"已清理 {result['files']} 个文件，释放 {cache.size_text(result['bytes'])}",
    )


@router.post("/cache/clean")
async def api_cache_clean() -> Dict[str, Any]:
    """
    容量治理（等同定时任务跑一次）：超上限按最旧淘汰。

    和 purge 的区别：purge 全删，clean 只删到上限以内。
    """
    import asyncio

    from ..runtime import db
    from ..services import cache

    rule = db.get_rule()
    gb = rule.get("cache_max_gb")

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, cache.job_clean, gb)

    if result["files"]:
        msg = f"已淘汰 {result['files']} 个文件，释放 {cache.size_text(result['bytes'])}"
    else:
        msg = "缓存未超上限，无需清理"

    return ok(
        {
            "freed": result["bytes"],
            "freed_text": cache.size_text(result["bytes"]),
            "files": result["files"],
            "status": cache.stats(gb, force=True),
        },
        msg,
    )


# ---------------------------------------------------------------- 刮削

@router.get("/scrape")
async def api_scrape_get() -> Dict[str, Any]:
    """
    刮削配置 + 运行状态。

    conf     配置（前端设置页表单）
    status   运行状态（是否启用、处理数、最近一轮）
    recent   最近处理记录
    """
    from ..runtime import scrape_monitor
    from ..services import scrape, title_translate

    st = scrape_monitor.status()
    try:
        tr_info = title_translate.ready_info()
    except Exception:
        tr_info = {
            "enabled": False, "provider": "", "provider_name": "",
            "model": "", "configured": False, "available_today": False,
            "remaining": 0, "ready": False,
            "reason": "标题翻译状态读取失败",
        }
    return ok(
        {
            # ⚠️ 2026-12-10 修 bug：原来写 st.get("conf")，
            # 但 status() 根本不返回 conf 字段 → 永远回落 default_conf()，
            # 表现为「保存成功但刷新后配置变回默认」（用户报「刮削保存失败」）。
            # 配置必须直接读 get_conf()。
            "conf": scrape.get_conf(),
            # 直接透传 status()，避免手工挑字段漏掉新增的（如 hashes）
            "status": {
                "enabled": st.get("enabled"),
                "running": st.get("running"),
                "done": st.get("done"),
                "failed": st.get("failed"),
                "partial": st.get("partial", 0),
                "pending": st.get("pending", 0),
                "last_run": st.get("last_run") or {},
            },
            "recent": scrape_monitor.recent(50),
            "translate": tr_info,
            "budget": {"javdb": get_budget().snapshot()},
            "gate": __import__("backend.scrapers._gate", fromlist=["status"]).status(),
            "risk_events": list(get_budget().events),
        }
    )


@router.post("/scrape")
async def api_scrape_save(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存刮削配置。"""
    from ..services import scrape

    conf = body.get("conf") if isinstance(body.get("conf"), dict) else body
    try:
        saved = scrape.save_conf(conf)
    except Exception as e:
        return fail(f"保存失败：{e}")
    return ok({"conf": saved}, "已保存")


@router.post("/scrape/run")
async def api_scrape_run(body: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """
    手动触发一轮刮削检查（前端「现在检查」/「重新处理全部」）。

    force=true 忽略已处理记录与失败退避，重新刮已归档文件。
    扫描是同步阻塞流程（qB + 外部源），丢线程池避免卡事件循环。
    """
    from ..runtime import scrape_monitor

    force = bool((body or {}).get("force"))
    try:
        res = await asyncio.to_thread(scrape_monitor.scan_once, force=force)
    except Exception as e:
        logger.exception("手动刮削扫描失败")
        return fail(f"扫描失败：{e}")

    if res.get("error"):
        return fail(str(res.get("error")), res)
    if res.get("skipped"):
        return ok(res, str(res.get("reason") or "刮削未启用"))

    processed = int(res.get("processed") or 0)
    failed = int(res.get("failed") or 0)
    partial = int(res.get("partial") or 0)
    msg = f"扫描完成：补资料 {processed} 个，失败 {failed} 个"
    if partial:
        msg += f"，未归档 {partial} 个"
    if res.get("deferred"):
        msg += f"，另有 {res.get('deferred')} 个留待下轮"
    return ok(res, msg)


@router.post("/scrape/test")
async def api_scrape_test(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    测试单个番号能否刮到（不落盘）。

    body: {"number": "SSIS-334"}
    用于设置页「测试」按钮，确认源可用再开总开关。
    """
    from ..services import scrape

    num = str((body or {}).get("number") or "").strip().upper()
    if not num:
        return fail("请填番号")

    conf = scrape.get_conf()
    scraper = scrape.Scraper()
    try:
        movie = await scraper._search(num, conf)
    except Exception as e:
        return fail(f"刮削失败：{type(e).__name__}: {e}")

    if not movie:
        return fail(f"{num} 所有源都没找到")

    return ok(
        {
            "code": movie.get("code", ""),
            "title": movie.get("title", ""),
            "source": movie.get("_source_used", ""),
            "release_date": movie.get("release_date", ""),
            "duration": movie.get("duration", ""),
            "studio": movie.get("studio", ""),
            "score": movie.get("score", ""),
            "actors": [a.get("name") for a in (movie.get("actors") or [])],
            "tags": (movie.get("tags") or [])[:8],
            "has_cover": bool(movie.get("cover")),
            "samples": len(movie.get("samples") or []),
        },
        f"刮到 {num}：{str(movie.get('title', ''))[:40]}",
    )


@router.post("/scrape/forget")
async def api_scrape_forget(body: Dict[str, Any]) -> Dict[str, Any]:
    """删除一条处理记录（让它能被重新扫描）。"""
    from ..runtime import scrape_monitor

    path = str((body or {}).get("path") or "").strip()
    if not path:
        return fail("缺少 path")
    if scrape_monitor.forget(path):
        return ok({}, "已删除记录，下次扫描会重新处理")
    return fail("没有这条记录")


# ---------------------------------------------------------------- 配置

@router.get("/rule")
async def api_rule() -> Dict[str, Any]:
    """下载规则。"""
    from ..runtime import db

    return ok(db.get_rule())


@router.post("/rule")
async def api_rule_save(body: Dict[str, Any]) -> Any:
    """保存规则（增量合并）。规则非法时 400 + errors[]，整次不落库。"""
    from ..core.rule_defaults import RuleValidationError
    from ..runtime import db

    patch = body.get("rule") if isinstance(body.get("rule"), dict) else body
    if not isinstance(patch, dict):
        patch = {}
    try:
        rule = db.patch_rule(patch)
    except RuleValidationError as exc:
        errors = exc.errors or [{"message": str(exc)}]
        message = "规则有误：" + "；".join(e.get("message", "规则错误") for e in errors[:3])
        return JSONResponse(
            status_code=400,
            content={**fail(message, code="bad_request"), "errors": errors},
        )
    return ok(rule)


@router.get("/sites")
async def api_sites() -> Dict[str, Any]:
    """站点配置。"""
    from ..services import siteconfig

    sites, err = siteconfig.sites()
    if err:
        return fail(f"读取站点失败：{err}", {"sites": []})

    out = []
    for s in sites:
        out.append(
            {
                "id": s.get("id"),
                "name": s.get("name"),
                "domain": s.get("domain") or s.get("url"),
                "active": bool(s.get("active")),
                "has_cookie": bool(s.get("cookie")),
                "has_apikey": bool(s.get("apikey")),
                "adapter": _adapter_of(s),
            }
        )
    return ok({"sites": out})


@router.get("/sites/adapters")
async def api_site_adapters() -> Dict[str, Any]:
    """可新增的内置站点预设（前端「新增站点」列表直接读这里）。"""
    from ..clients import sites as site_client

    return ok(
        {
            "adapters": site_client.adapter_catalog(),
            "supported": [
                {"key": spec.key, "label": spec.label}
                for spec in site_client.SITE_ADAPTERS.values()
            ],
        }
    )


# ---------------------------------------------------------------- 站点管理
#
# 凭证语义（重要）：
#   GET 一律脱敏，只回 has_cookie / has_apikey 布尔值，**绝不回传明文**。
#   PUT 时字段缺省 = 不改；字段为空串 = 显式清空；有值 = 覆盖。
#   这样前端编辑表单不需要先把明文拿回来再提交一遍。

def _site_out(r: Dict[str, Any]) -> Dict[str, Any]:
    """
    本地站点行 → 前端结构。

    ⚠️ 只回布尔值，**不回任何明文片段**。
       mask() 对明文有意义（让人确认填的是哪条），但这里拿到的已经是
       解密后的明文，mask 后回传等于把凭证前 4 位和后 4 位送出后端。
       宁可少一点便利，也不要泄漏。
    """
    from ..services import siteconfig

    cookie = r.get("cookie") or ""
    apikey = r.get("apikey") or ""
    token = r.get("token") or ""
    adapter = _adapter_of(r)
    return {
        "id": r.get("id"),
        "name": r.get("name") or "",
        "domain": r.get("domain") or "",
        "adapter": adapter,
        "proxy": bool(r.get("proxy")),
        "proxy_url": siteconfig.redact_proxy_url(r.get("proxy_url")),
        "timeout": int(r.get("timeout") or 15),
        "active": bool(r.get("is_active", 1)),
        "pri": int(r.get("pri") or 0),
        "note": r.get("note") or "",
        # 对齐 MP 的字段
        "url": r.get("url") or "",
        "rss": r.get("rss") or "",
        "render": bool(r.get("render")),
        "public": bool(r.get("public")),
        "filter": r.get("filter") or "",
        "limit_interval": int(r.get("limit_interval") or 0),
        "limit_count": int(r.get("limit_count") or 0),
        "limit_seconds": int(r.get("limit_seconds") or 0),
        "downloader": r.get("downloader") or "",
        "has_cookie": bool(cookie),
        "has_apikey": bool(apikey),
        "has_token": bool(token),
        "source": "local",
    }


def _translate_public(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """标题翻译配置的对外视图：密钥只回布尔与掩码，绝不回传明文。"""
    from ..core import secretbox
    from ..services import title_translate

    return {
        "enabled": cfg["enabled"],
        "provider": cfg.get("provider", "mymemory"),
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "timeout": cfg["timeout"],
        "mymemory_email": cfg.get("mymemory_email", ""),
        "mymemory_emails": cfg.get("mymemory_emails", []),
        "baidu_appid": cfg.get("baidu_appid", ""),
        "api_key_mask": secretbox.mask(cfg["api_key"]),
        "has_api_key": bool(cfg["api_key"]),
        "baidu_secret_mask": secretbox.mask(cfg.get("baidu_secret", "")),
        "has_baidu_secret": bool(cfg.get("baidu_secret")),
        "usage": title_translate.usage_info(cfg),
        # 今日缓存命中 / 节省字符等只读统计（不含原文/番号/密钥）
        "stats": title_translate.stats_info(),
        "cache_v2": bool(cfg.get("cache_v2", True)),
        "reuse_across_models": bool(cfg.get("reuse_across_models", True)),
    }


@router.get("/translate")
async def api_translate_get() -> Dict[str, Any]:
    """
    读标题翻译配置（key 掩码回显）。

    为什么要单独一个端点、且 key 只回掩码：
    设置页要显示「已配置 / 未配置」，但绝不把 key 整串送回前端 ——
    前端能拿到就等于任何打开开发者工具的人都拿到了。
    """
    from ..core import secretbox
    from ..services import title_translate

    cfg = title_translate.get_config()
    return ok(_translate_public(cfg))


@router.post("/translate")
async def api_translate_save(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """保存标题翻译配置。api_key 空串 = 不改，__CLEAR__ = 清空。"""
    from ..core import secretbox
    from ..services import title_translate

    cfg = title_translate.save_config(payload or {})
    return ok(_translate_public(cfg))


@router.post("/translate/test")
async def api_translate_test(payload: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    """测试翻译接口连通性（拿一条固定日文片名试翻，不走缓存）。"""
    from ..services import title_translate

    result = await asyncio.to_thread(title_translate.test_config, payload or {})
    return ok(result)


@router.post("/translate/cache/clean")
async def api_translate_cache_clean() -> Dict[str, Any]:
    """清理 translate 表中被上游拒答污染的存量行（受 /api/translate 管理员写校验保护）。"""
    from ..services import title_translate

    result = await asyncio.to_thread(title_translate.purge_refusals)
    return ok(result)


@router.post("/translate/title")
async def api_translate_title(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """
    翻译一个片名（详情页打开后自动调用；关闭翻译时也可手动点「译成中文」）。

    单独一个请求，不塞进 /api/detail：
    详情页要秒开，翻译是 1-3 秒的额外网络调用，不该拖住首屏。
    命中缓存时几乎立刻返回。
    """
    from ..services import title_translate

    body = payload or {}
    text = str(body.get("text") or "").strip()
    if not text:
        return fail("缺少待翻译文本")

    no_cache = bool(body.get("no_cache"))
    force = bool(body.get("force"))
    cache_only = bool(body.get("cache_only"))
    number = str(body.get("number") or "").strip()
    field = str(body.get("field") or "title").strip().lower()
    if field not in ("title", "plot"):
        return fail("field 只能是 title 或 plot")
    result = await asyncio.to_thread(
        lambda: title_translate.translate_title(
            text,
            use_cache=not no_cache,
            force=force,
            number=number,
            field=field,
            cache_only=cache_only,
        )
    )
    # cache_only 未命中是正常结果（零上游），按成功信封返回 result.ok=false 供调用方判断
    if not result.get("ok") and not result.get("cache_only"):
        return fail(result.get("error") or "翻译失败")
    return ok(result)


@router.post("/translate/batch")
async def api_translate_batch(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """
    批量翻译片名/简介（列表海报标题优先走这里）。

    body: {items: [{text, number?, field?, use_cache?, force?, cache_only?}], max 100}
    服务层按 (番号, field) 或原文指纹去重，同一番号只翻一次；遇额度错误停止后续上游。
    """
    from ..services import title_translate

    items = (payload or {}).get("items")
    if not isinstance(items, list):
        return fail("缺少待翻译列表")
    cleaned = [it for it in items[:100] if isinstance(it, dict)]
    results = await asyncio.to_thread(title_translate.translate_batch, cleaned)
    total = len(items)
    return ok({"results": results, "truncated": total > len(cleaned), "total": total})


@router.get("/proxy")
async def api_get_proxy() -> Dict[str, Any]:
    """
    全局代理配置。

    为什么要全局：多数人只有一个梯子，逐个站点填地址很啰嗦。
    站点级 proxy_url 可覆盖全局，满足「个别站走另一条线」。
    """
    from ..services import siteconfig

    return ok(siteconfig.public_proxy(siteconfig.global_proxy()))


@router.post("/proxy")
async def api_set_proxy(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """保存全局代理配置。"""
    from ..services import siteconfig

    try:
        cfg = siteconfig.save_global_proxy(payload or {})
    except ValueError as exc:
        return fail(str(exc))
    return ok(siteconfig.public_proxy(cfg))


@router.post("/proxy/test")
async def api_test_proxy(payload: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    """
    测试代理连通性。

    打轻量回显接口而不是目标站 —— 否则失败时分不清是代理挂了还是站点挂了。
    """
    import urllib.request

    from ..services import siteconfig

    previous = siteconfig.global_proxy().get("url", "")
    try:
        url = siteconfig.resolve_proxy_url((payload or {}).get("url") or previous, previous)
    except ValueError as exc:
        return fail(str(exc))
    if not url:
        return fail("未填写代理地址")

    def _run() -> Dict[str, Any]:
        t0 = time.time()
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": url, "https": url})
            )
            with opener.open("http://www.gstatic.com/generate_204", timeout=10) as r:
                r.read(1)
            return {"ok": True, "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}：代理连接失败",
                    "url": siteconfig.redact_proxy_url(url)}

    result = await asyncio.to_thread(_run)
    return ok(result)


@router.get("/javdb/settings")
async def api_javdb_settings() -> Dict[str, Any]:
    """JavDB 运行设置（目前只有是否走代理）。"""
    from ..runtime import db
    from ..services import siteconfig

    cfg = db.get_setting("javdb") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    get_budget().configure(cfg)
    defaults = default_risk_alerts(get_budget().mode())
    return ok(
        {
            "risk_mode": get_budget().mode(),
            "risk_alerts": cfg.get("risk_alerts") or defaults,
            "proxy": bool(cfg.get("proxy")),
            "proxy_url": siteconfig.public_proxy(siteconfig.global_proxy())["url"],
        }
    )


@router.post("/javdb/settings")
async def api_javdb_save_settings(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """
    保存 JavDB 设置。

    改完必须 reset_client()，否则单例还拿着旧 proxy，看起来没生效。
    """
    from ..clients import javdb as javdb_client
    from ..runtime import db
    from ..services import siteconfig

    cfg = db.get_setting('javdb') or {}
    cfg = dict(cfg) if isinstance(cfg, dict) else {}
    if 'proxy' in payload:
        cfg['proxy'] = bool(payload['proxy'])
    cfg.setdefault('proxy', False)
    if 'risk_mode' in payload:
        if payload['risk_mode'] not in MODES:
            return fail('访问模式只能选保守、均衡或宽松')
        cfg['risk_mode'] = payload['risk_mode']
    cfg.setdefault('risk_mode', 'conservative')
    defaults = default_risk_alerts(cfg['risk_mode'] if 'risk_mode' in cfg else 'conservative')
    # 日阈值最多 400、5 分钟上限最多 60，仍禁止超过安全上限；consecutive_403 保持 2 不放宽封禁识别
    maxima = dict(day_warn=400, day_block=400, five_min_warn=60, consecutive_403=2)
    if 'risk_alerts' in payload:
        raw = payload['risk_alerts']
        if not isinstance(raw, dict) or any(
            not isinstance(raw.get(k, v), int) or isinstance(raw.get(k, v), bool)
            or not 1 <= raw.get(k, v) <= maxima[k]
            for k, v in defaults.items()
        ):
            return fail('告警阈值须为正整数，且不可高于安全上限（400 / 60）')
        cfg['risk_alerts'] = {k: raw.get(k, v) for k, v in defaults.items()}
    db.set_setting("javdb", cfg)
    get_budget().configure(cfg)
    javdb_client.reset_client()

    return ok(
        {
            "proxy": cfg["proxy"],
            "risk_mode": get_budget().mode(),
            "risk_alerts": cfg.get("risk_alerts") or defaults,
            "proxy_url": siteconfig.public_proxy(siteconfig.global_proxy())["url"],
        }
    )


@router.get("/sites/manage")
async def api_sites_manage() -> Dict[str, Any]:
    """站点管理列表（含未启用的，凭证脱敏）。"""
    from ..runtime import db

    rows = db.list_sites()
    return ok({"sites": [_site_out(r) for r in rows], "count": len(rows)})


@router.post("/sites")
async def api_site_create(body: Dict[str, Any]) -> Dict[str, Any]:
    """新增站点。"""
    from ..runtime import db
    from ..services import siteconfig

    name = str(body.get("name") or "").strip()
    domain = str(body.get("domain") or "").strip()
    if not name:
        return fail("站点名称不能为空")
    if not domain:
        return fail("域名不能为空")

    try:
        payload = {**body, "name": name, "domain": domain}
        if "proxy_url" in payload:
            payload["proxy_url"] = siteconfig.resolve_proxy_url(payload["proxy_url"], "")
        sid = db.upsert_site(payload)
    except Exception as e:
        return fail(f"新增失败：{siteconfig.redact_proxy_text(e)}")

    row = db.get_site(sid)
    return ok({"site": _site_out(row) if row else None})


@router.put("/sites/{site_id}")
async def api_site_update(site_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """
    更新站点。

    ⚠️ 只更新 body 里出现的字段。前端没提交的字段保持原值 ——
       否则「编辑名称」会把 cookie 清空。
    """
    from ..runtime import db
    from ..services import siteconfig

    previous = db.get_site(site_id)
    if not previous:
        return fail("站点不存在")

    payload = {k: v for k, v in body.items() if k != "id"}
    # 前端可能传 active（布尔）而不是 is_active（整数），统一一下
    if "active" in payload:
        payload["is_active"] = 1 if payload.pop("active") else 0

    try:
        if "proxy_url" in payload:
            payload["proxy_url"] = siteconfig.resolve_proxy_url(payload["proxy_url"], previous.get("proxy_url") or "")
        db.upsert_site({**payload, "id": site_id})
    except Exception as e:
        return fail(f"更新失败：{siteconfig.redact_proxy_text(e)}")

    row = db.get_site(site_id)
    return ok({"site": _site_out(row) if row else None})


@router.delete("/sites/{site_id}")
async def api_site_delete(site_id: int) -> Dict[str, Any]:
    from ..runtime import db

    if not db.delete_site(site_id):
        return fail("删除失败")
    return ok({"deleted": site_id})


# ---------------------------------------------------------------- 下载器管理

def _dl_out(r: Dict[str, Any]) -> Dict[str, Any]:
    """
    下载器行 → 前端结构。

    ⚠️ 这里**不做 mask**。list_downloaders 已经解密过，密码是明文；
       对它 mask 会把明文片段回传前端（如 Sb.7...720），等于泄漏。
       只回布尔值，密码一个字符都不出后端。
    """
    return {
        "id": r.get("id"),
        "name": r.get("name") or "",
        "type": r.get("type") or "",
        "host": r.get("host") or "",
        "username": r.get("username") or "",
        "is_default": bool(r.get("is_default")),
        "enabled": bool(r.get("enabled", 1)),
        "has_password": bool(r.get("password")),
    }


@router.get("/downloaders/manage")
async def api_downloaders_manage() -> Dict[str, Any]:
    from ..runtime import db

    rows = db.list_downloaders()
    return ok({"downloaders": [_dl_out(r) for r in rows]})


@router.post("/downloaders")
async def api_downloader_create(body: Dict[str, Any]) -> Dict[str, Any]:
    from ..runtime import db

    if not str(body.get("name") or "").strip():
        return fail("名称不能为空")
    if not str(body.get("host") or "").strip():
        return fail("地址不能为空")
    try:
        did = db.upsert_downloader(body)
    except Exception as e:
        return fail(f"新增失败：{e}")
    row = db.query_one("SELECT * FROM downloaders WHERE id=?", (did,))
    return ok({"downloader": _dl_out(row) if row else None})


@router.put("/downloaders/{did}")
async def api_downloader_update(did: int, body: Dict[str, Any]) -> Dict[str, Any]:
    from ..runtime import db

    payload = {k: v for k, v in body.items() if k != "id"}
    if "default" in payload:
        payload["is_default"] = 1 if payload.pop("default") else 0
    try:
        db.upsert_downloader({**payload, "id": did})
    except Exception as e:
        return fail(f"更新失败：{e}")
    row = db.query_one("SELECT * FROM downloaders WHERE id=?", (did,))
    return ok({"downloader": _dl_out(row) if row else None})


@router.delete("/downloaders/{did}")
async def api_downloader_delete(did: int) -> Dict[str, Any]:
    from ..runtime import db

    if not db.delete_downloader(did):
        return fail("删除失败")
    return ok({"deleted": did})


@router.post("/downloaders/{did}/test")
async def api_downloader_test(did: int) -> Dict[str, Any]:
    """测试下载器连通性（真登录一次）。"""
    from ..clients import qbittorrent
    from ..runtime import db

    rows = [d for d in db.list_downloaders() if str(d.get("id")) == str(did)]
    if not rows:
        return fail("下载器不存在")
    d = rows[0]
    if (d.get("type") or "") != "qbittorrent":
        return fail(f"暂不支持测试 {d.get('type')}")

    client = qbittorrent.QBClient(
        host=d.get("host") or "",
        username=d.get("username") or "",
        password=d.get("password") or "",
    )
    # qB 客户端是同步 HTTP，登录/取版本都丢线程池
    ok_login, msg = await asyncio.to_thread(client.login)
    if not ok_login:
        return fail(f"连接失败：{msg}")
    ver, verr = ("", "")
    try:
        ver, verr = await asyncio.to_thread(client.version) or ("", "")
    except Exception as e:  # noqa: BLE001 - 取版本失败不影响连通性结论
        ver, verr = "", str(e)
    return ok(
        {
            "connected": True,
            "version": ver,
            "message": "连接成功" if not verr else f"连接成功（取版本失败：{verr}）",
        }
    )


# ---------------------------------------------------------------- 配置来源

@router.get("/config-source")
async def api_config_source() -> Dict[str, Any]:
    """
    配置来源信息（现恒为 local —— Bridge 已移除）。
    """
    from ..services import siteconfig

    info = siteconfig.source_info()
    return ok(info)


@router.get("/bt-sources")
async def api_bt_sources() -> Dict[str, Any]:
    """外部 BT / 资源库源（含 apikey 原文，前端要能编辑）。"""
    from ..core import bt_sources as bts
    from ..runtime import db

    raw = db.kv_get("bt_sources", []) or []
    return ok(
        {
            "sources": bts.normalize_sources(raw),
            "protocols": [
                {"name": p, "label": bts.PROTOCOL_LABELS.get(p, p)} for p in bts.PROTOCOLS
            ],
        }
    )


@router.post("/bt-sources")
async def api_bt_sources_save(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存 BT 源列表（整表替换，逐条清洗，地址非法的直接丢弃）。"""
    from ..core import bt_sources as bts
    from ..runtime import db

    raw = body.get("sources") if isinstance(body, dict) else None
    cleaned = bts.normalize_sources(raw)

    dropped = 0
    if isinstance(raw, list):
        dropped = len(raw) - len(cleaned)

    db.kv_set("bt_sources", cleaned)
    msg = f"已保存 {len(cleaned)} 个源"
    if dropped > 0:
        msg += f"（{dropped} 条因地址非法被丢弃）"
    return ok({"sources": cleaned, "dropped": dropped}, msg)


@router.post("/bt-sources/test")
async def api_bt_sources_test(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    BT 源连通性测试。

    ⚠️ 不能只判 HTTP 状态码。原实现发一次 GET 看 200 就算通过，
       结果「地址能通但协议不对」也报 OK —— 用户配了个普通网页地址，
       测试通过，实际搜不到任何东西，排查半天。
       现在走真正的检索链：Torznab 先试 ``?t=caps``（不耗索引配额），
       失败再真搜一次；JSON 直接真搜。回的是实际命中条数。
    """
    from ..services import btsources

    src = body.get("source") if isinstance(body.get("source"), dict) else None
    if not src:
        return ok({"ok": False, "count": 0, "message": "缺少 source 参数"})

    keyword = str(body.get("keyword") or "").strip() or btsources.DEFAULT_TEST_KEYWORD

    proxy = ""
    try:
        from ..services import siteconfig

        proxy = str(siteconfig.global_proxy().get("url") or "")
    except Exception:
        pass

    import asyncio

    loop = asyncio.get_running_loop()
    # 检索是同步阻塞的（urllib），必须丢线程池，否则卡住整个事件循环
    res = await loop.run_in_executor(
        None, lambda: btsources.test_source(src, keyword, proxy=proxy)
    )
    return ok(res, res.get("message") or "")


# DEPRECATED(P2-6)：/remotes 与 /notices 无前端调用，历史兼容路由，保留勿新增依赖。
@router.get("/remotes")
async def api_remotes() -> Dict[str, Any]:
    """远端站点。"""
    from ..services import siteconfig

    sites, _ = siteconfig.sites()
    return ok(
        {
            "remotes": [
                {"name": s.get("name"), "domain": s.get("domain") or s.get("url")}
                for s in sites
                if s.get("active")
            ]
        }
    )


# DEPRECATED(P2-6)：无前端调用的历史兼容路由，保留勿新增依赖。
@router.get("/notices")
async def api_notices() -> Dict[str, Any]:
    """通知/公告。"""
    return ok({"notices": []})


@router.get("/check")
@_risk_route()
async def api_check(refresh: int = 0) -> Dict[str, Any]:
    """环境自检（含封禁状态，前端状态卡片读这里）。"""
    jc = javdb.get_client()
    auth = await asyncio.to_thread(jc.auth_check) if refresh == 1 else _local_auth(jc)
    left = javdb.ban_seconds_left()
    return ok(
        {
            "javdb": {
                "available": jc.available(),
                "budget": get_budget().snapshot(),
                "auth": auth,
                "banned": javdb.is_banned(),
                "ban_left_sec": left,
                "ban_left_min": left // 60,
                "ban_text": _ban_text(left),
                "ban_until": javdb.ban_until_text(),
                # 网页兜底通道状态（封号期间的主力）
                "web_fallback": _web_status(),
            },
            "cache": jc.cache.size(),
        }
    )


# ---------------------------------------------------------------- 媒体库关联

@router.get("/library/status")
async def api_library_status(
    numbers: str = "",
    refresh: int = 0,
) -> Dict[str, Any]:
    """
    批量查询媒体库入库状态。

    前端按番号批量取，未入库的也返回（in_library=false）。
    缓存优先，陈旧缓存后台刷新；外部失败全部降级，不抛 500。
    """
    from ..services import library_link

    raw_list = [x.strip() for x in str(numbers or "").split(",") if x.strip()]
    if not raw_list:
        return fail("缺少番号")
    if len(raw_list) > 200:
        raw_list = raw_list[:200]
    try:
        statuses = await asyncio.to_thread(
            library_link.get_status, raw_list, None, None, bool(refresh)
        )
    except Exception:
        logger.info("媒体库状态查询异常，已降级")
        statuses = {}
    return ok({"statuses": statuses or {}})


@router.get("/library/config")
async def api_library_config_get() -> Dict[str, Any]:
    """读取媒体库关联配置（API Key 只回 configured 布尔值，绝不回原文）。"""
    from ..services import library_link

    try:
        conf = library_link.get_public_config()
    except Exception:
        return fail("读取媒体库配置失败")
    return ok({"conf": conf})


@router.post("/library/config")
async def api_library_config_save(
    body: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """保存媒体库关联配置。emby_api_key 留空 = 不改，__CLEAR__ = 清空。"""
    from ..services import library_link

    raw = body if isinstance(body, dict) else {}
    conf = raw.get("conf") if isinstance(raw.get("conf"), dict) else raw
    try:
        saved = library_link.save_conf(conf)
    except Exception as e:
        # 不把任何配置值（尤其密钥）拼进错误消息
        msg = str(e) if isinstance(e, ValueError) else "保存失败"
        return fail(msg)
    return ok({"conf": library_link.get_public_config(saved)}, "已保存")


@router.get("/library/test")
async def api_library_test(provider: str = "emby") -> Dict[str, Any]:
    """测试媒体库连接，返回结果不含密钥。"""
    from ..services import library_link

    try:
        result = await asyncio.to_thread(library_link.test_provider, provider)
    except Exception:
        return fail("连接测试失败")
    if not result.get("ok"):
        return fail(str(result.get("message") or "连接测试失败"))
    return ok(
        {
            "provider": result.get("provider") or provider,
            "ok": True,
            "message": result.get("message") or "",
        }
    )


@router.post("/library/link")
async def api_library_link(
    body: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """手动关联媒体库条目（写入覆盖标记，自动刷新不覆盖）。"""
    from ..services import library_link

    try:
        status = await asyncio.to_thread(library_link.link_item, body or {})
    except ValueError as e:
        return fail(str(e) or "关联失败")
    except Exception:
        return fail("关联失败")
    return ok({"status": status}, "已关联媒体库")


@router.post("/library/unlink")
async def api_library_unlink(
    body: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """手动取消媒体库关联（写入覆盖标记，自动刷新不覆盖）。"""
    from ..services import library_link

    try:
        status = await asyncio.to_thread(library_link.unlink_item, body or {})
    except ValueError as e:
        return fail(str(e) or "取消关联失败")
    except Exception:
        return fail("取消关联失败")
    return ok({"status": status}, "已取消关联")


# DEPRECATED(P2-6)：无前端调用的历史兼容路由，保留勿新增依赖。
@router.post("/javdb/cache/clean")
async def api_javdb_cache_clean() -> Dict[str, Any]:
    """
    清 JavDB 元数据缓存（cli 结果缓存）。

    ⚠️ 2026-12-16：原路径 /cache/clean 与上面的「容量治理」版重复且不可达，
    改名为 /javdb/cache/clean 保留实现。前者清磁盘缓存，这个只清 javdb 内存/结果缓存。
    """
    jc = javdb.get_client()
    # cache.clean 只清内存字典（带锁），纯内存操作，不需要丢线程池
    n = jc.cache.clean()
    return ok({"cleaned": n})

@router.get("/auth")
async def api_auth() -> Dict[str, Any]:
    """javdb 登录态。"""
    jc = javdb.get_client()
    return ok(await asyncio.to_thread(jc.auth_check))


# ---------------------------------------------------------------- 图片代理

@public_router.get("/library/image")
async def api_library_image(item_id: str = "", tag: str = ""):
    """
    媒体库主图代理（匿名，给浏览器 <img> 用）。

    只允许从后端配置的 Emby 拉 `/Items/{id}/Images/Primary`，
    不把 Emby 地址或 API Key 暴露给前端；限制宽度 400 并落盘缓存。
    失败返回空 404，不污染页面。
    """
    from fastapi.responses import Response

    from ..services import library_link

    try:
        data, ctype = await asyncio.to_thread(
            library_link.fetch_emby_image, item_id, tag
        )
    except Exception:
        data, ctype = None, ""
    if not data:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return Response(
        content=data,
        media_type=ctype or "image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@public_router.get("/actor-img")
async def api_actor_img(path: str = ""):
    """
    本地演员头像（匿名）。

    NFO 里 `<actor><thumb>` 只在头像真落盘时写路径：
      · 默认写相对路径 `actors/<演员名>.jpg`（Emby/Kodi 约定）；
      · 若刮削设置里填了「演员头像外链前缀」，则写成
        `<前缀>/api/actor-img?path=<归档目录内相对路径>/actors/<演员名>.jpg`，
        给只认 http(s) 头像地址的媒体服务器用。

    本路由按刮削配置的「归档目录 / 海报镜像目录」作为白名单根目录取图
    （不再写死 /媒体库，fnOS 下目录授权路径通常不同）。

    安全：
      - 只允许读白名单根目录下 `actors/` 里的 *.jpg/*.jpeg/*.png/*.webp
      - 路径做 realpath 校验，禁止 .. 逃逸到根目录之外
      - 匿名（媒体服务器不带 Authorization，和 /api/img 同理）
    """
    from pathlib import Path as _Path
    from fastapi.responses import FileResponse, Response

    from ..services import scrape

    if not path:
        return Response(status_code=400, content=b"")

    rel = str(path).lstrip("/")
    if not rel or "\x00" in rel or "\\" in rel:
        return Response(status_code=400, content=b"")
    if "actors" not in _Path(rel).parts:
        return Response(status_code=403, content=b"")

    conf = scrape.get_conf()
    roots = []
    for key in ("archive_dir", "sidecar_dir"):
        raw = str(conf.get(key) or "").strip()
        if not raw:
            continue
        try:
            root = _Path(raw).resolve()
        except Exception:
            continue
        if root.is_dir() and root not in roots:
            roots.append(root)
    if not roots:
        return Response(status_code=404, content=b"")

    target = None
    for root in roots:
        try:
            cand = (root / rel).resolve()
        except Exception:
            continue
        # 防目录穿越：target 必须在白名单根目录之下
        if root not in cand.parents:
            continue
        if cand.is_file():
            target = cand
            break
    if target is None:
        return Response(status_code=404, content=b"")
    suffix = target.suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
        return Response(status_code=403, content=b"")
    media = {
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(suffix, "image/jpeg")
    return FileResponse(target, media_type=media)


@public_router.get("/img")
async def api_img(url: str = "", if_none_match: str = Header(default=""),
                   number: str = "", slot: str = ""):
    """
    图片代理（匿名）。

    为什么匿名：浏览器 <img src> 无法携带 Authorization 头。
    原插件的 /img 也是 allow_anonymous。
    安全边界：imgproxy 的 host 白名单只允许已知图床，挡住 SSRF。

    图床校验 Referer，浏览器直连会 403，必须走这里。

    ⚠️ 2026-12-08：删掉了原来的 `emby` / `type` 参数
    ------------------------------------------------------------
    媒体库设置已整体移除（用户不需要），这两个参数是给「Emby 原图」
    用的（`?emby=<id>&type=Primary`），现在没有调用方了。
    留着只会让人以为还有这个能力。
    """
    from fastapi.responses import Response

    from ..services import imgproxy, siteconfig

    if not url:
        return Response(status_code=400, content=b"")

    # ---------------------------------------------------------------
    # ⚠️ 必须丢线程池，不能直接在事件循环里跑。
    # ---------------------------------------------------------------
    # imgproxy.fetch 是**同步阻塞**的（urllib 拉图床）。这个路由是 async def，
    # 直接调用会把整个事件循环卡住 —— 一页 40 张图变成「一张一张排队下载」。
    # 实测：首屏 35 秒只出来 13 张，用户看到一大片裂图。
    # 每个图片请求都是独立的，天然可并发，run_in_executor 即可。
    import asyncio

    # ---------------------------------------------------------------
    # ⚠️ 2026-12-08 长图图床必须走代理
    # ---------------------------------------------------------------
    # images.projectjav.com / cf.javfree.me 从 NAS 直连会被 Connection reset，
    # 走全局代理 0.7 秒拿到 689KB。所以这里要带上代理。
    #
    # 之前一直没传 proxy，导致长图（和 projectjav 的封面）取不到。
    # 其它图床（img.m-team.cc 等）走不走代理都行，统一带上更省事 ——
    # 代理挂了也只是回落到直连（ProxyHandler 连不上会抛，下面会捕获）。
    proxy = ""
    try:
        cfg = siteconfig.global_proxy() or {}
        proxy = str(cfg.get("url") or "").strip()
    except Exception:
        logger.debug("读全局代理失败，图片走直连", exc_info=True)

    # ETag 与 imgproxy 磁盘缓存状态绑定（URL+番号+slot+文件大小/mtime），
    # 并不再按裸 URL 手算。命中原样 ETag 时提前 304，不触发取图。
    etag = imgproxy.etag_for(url, number, slot)
    common = {
        "Cache-Control": "public, max-age=86400",
        "ETag": etag,
        "Access-Control-Allow-Origin": "*",
    }
    _inm = (if_none_match or "")
    _wildcard = _inm.strip() == "*"
    _tags = [t.strip().removeprefix("W/").strip() for t in _inm.split(",") if t.strip()]
    if not _wildcard and etag in _tags:
        # 内容没变 —— 只回状态码，不带 body，不触发取图
        return Response(status_code=304, headers=common)

    data, ctype, err = await asyncio.to_thread(imgproxy.fetch, url, proxy, number=number, slot=slot)
    if data is None:
        # ---------------------------------------------------------------
        # ⚠️ 2026-12-07：原来返回 502，但浏览器 <img> 拿到 502 只会在
        #   控制台刷一条红色请求，用户看到的是裂图 + 一个「502」字样。
        #   图床抖动是常态（img.m-team.cc 会 ConnectionReset），
        #   这不是「服务端故障」，不该用 502 表达。
        #   改成 204 No Content：<img> 静默失败，触发 @error 走占位样式，
        #   不污染网络面板，也不让用户以为应用挂了。
        # ---------------------------------------------------------------
        logger.info(f"图片代理无内容（不视为故障）：{err}")
        return Response(
            status_code=204,
            headers={"Cache-Control": "no-store"},
        )

    # 取到图后再算一次 ETag（可能刚写入新缓存），通配 * 只在此处才回 304。
    common["ETag"] = imgproxy.etag_for(url, number, slot)
    if _wildcard or common["ETag"] in _tags:
        return Response(status_code=304, headers=common)

    return Response(
        content=data,
        media_type=ctype or "image/jpeg",
        headers=common,
    )


@router.get("/longimage")
async def api_longimage(number: str = "", force: int = 0) -> Dict[str, Any]:
    """
    长缩略图（剧情长条图）URL —— 只解析不下载，图片由前端直连。

    移植自原插件 /longimage。返回 { url }，url 为空表示两个源都没找到。

    ⚠️ 为什么丢线程池
    ------------------------------------------------------------
    longimage.resolve 内部是同步 urllib 抓 projectjav / javfree，
    单次可能 5~15 秒。这个路由是 async def，直接调用会堵死事件循环
    （和 /api/detail 踩过的坑一样）。

    ⚠️ 为什么匿名不需要
    这个接口要发外部请求（走代理），不是给 <img src> 用的，
    前端是 fetch 调用，可以带 Authorization。
    """
    import asyncio

    from ..runtime import db
    from ..services import longimage, siteconfig

    num = str(number or "").strip()
    if not num:
        return fail("缺少番号")

    # 全局代理：projectjav / javfree 都是境外站，直连不稳
    proxy = ""
    try:
        cfg = siteconfig.global_proxy() or {}
        proxy = str(cfg.get("url") or "").strip()
    except Exception:
        logger.debug("读全局代理失败，长图走直连", exc_info=True)

    loop = asyncio.get_running_loop()
    try:
        url, err = await asyncio.to_thread(longimage.resolve, db, num, proxy, bool(force))
    except Exception as e:
        logger.exception("长图解析失败")
        return fail(f"长图解析失败：{e}", {"url": ""})

    if err:
        return fail(err, {"url": ""})

    # ⚠️ 2026-12-15：长图也走 /api/img 代理，这样才能进缓存
    #    之前直接返回图床原始 URL，前端直连 —— 绕过代理 = 没有缓存，
    #    而且 images.projectjav.com / cf.javfree.me 直连会被 reset，
    #    走代理才稳（代理里有正确的 Referer 和线路选择）。
    proxied = ""
    if url:
        from ..services import imgproxy

        if imgproxy.is_allowed(url):
            proxied = _proxy_url(url, number=num, slot="long")
        else:
            # 白名单外的图床不代理（防 SSRF），退回原始 URL
            # 这些站直连可能失败，但总比让代理去访问任意地址安全
            logger.info(f"长图 host 不在白名单，返回原始 URL：{url[:70]}")
            proxied = url

    return ok({"url": proxied, "number": num, "raw_url": url})


# ---------------------------------------------------------------- 工具

def _adapter_of(site: Dict[str, Any]) -> str:
    """判断站点适配器：统一走后端站点注册表。"""
    from ..clients import sites as site_client

    return site_client.detect_adapter(site)
