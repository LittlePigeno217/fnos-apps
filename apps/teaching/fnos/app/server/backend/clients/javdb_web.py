"""
JavDB 官网 Web 会话通道 —— 完整替代 javdb-cli。

为什么要这个模块
================
javdb-cli（v0.8.5，最新版）内部走的是 JavDB **App API**
（`/api/v1/users?...&app_version=1.9.28`）。2026-12-15 起该接口对所有请求
返回：

    UpgradeRequired: Please update the app to the latest version and try again

实测结论（见 workspace/diag_sn_* 与 verify_appver.py）：

    · 不是版本号问题 —— 把 app_version 改成 1.9.44 / 1.9.50 一样报
    · 不是签名问题 —— 签名算法按 javdb-cli 常量实现后，服务端从
      「參數不能爲空: jdsignature」变成「UpgradeRequired」，
      说明签名已通过、是端点整体被封
    · 不是网络/代理问题 —— 同样的代理下 curl 官网 200 正常
    · 换 host 无效 —— 4 个镜像 host 行为完全一致

所以 **App API 这条路已死**，必须改走官网 Web 会话。本模块就是那条路。

架构
====
    登录：GET /login → 取 csrf-token + 会话 cookie
          GET /rucaptcha/ → GIF 验证码（人填，绝不 OCR/自动猜）
          POST /auth/signin → 表单登录，拿 _jdb_session
          GET / → 验证登录态（找 /logout 链接）

    读取：/search          搜索（影片 + 演员）
          /v/<id>          详情（含磁力）
          /rankings/movies 榜单
          /actors          演员榜

会话与限速
==========
· 会话存 `data/javdb-web.json`（0600），与 javdb-cli 的 auth.json 分开
· **限速沿用本模块原有的铁律**：网页抓取和 cli 打的是同一站点，
  账号封禁是账号级的，但爬虫判定是 **IP 级**的 —— 被判定爬虫要换出口 IP，
  比封号麻烦得多。所以 WEB_MIN_INTERVAL 比 cli 更慢，且有每日预算。
· 登录/取验证码**不计入**每日预算（否则用户重试几次就把额度吃光），
  但仍走间隔闸。

依赖
====
容器内没有 lxml，但有 beautifulsoup4 4.12.3 + httpx。
所以用 **bs4 的 CSS 选择器**，不引入新依赖。
所有选择器都已用真实页面验证过（见 workspace/_probe_bs4.py）。
"""

from __future__ import annotations

import base64
import contextvars
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core.site_budget import acquire_javdb, report_javdb, get_budget, BudgetBlocked, record_denial
from bs4 import BeautifulSoup

logger = logging.getLogger("backend.clients.javdb_web")

# ---------------------------------------------------------------- 常量

ORIGIN = "https://javdb.com"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

#: 验证码有效期（秒）。官网自己也是 5 分钟。
CAPTCHA_TTL = 300

#: 单次 HTTP 超时（连接, 读取）
TIMEOUT = (6, 25)

#: 官网页面响应大小上限，避免异常大响应占满内存
MAX_BYTES = 8 * 1024 * 1024

#: 榜单周期 / 分类的官网取值
_PERIODS = {"day": "daily", "week": "weekly", "month": "monthly"}
_KINDS = {"censored", "uncensored", "western", "fc2"}

#: 登录态文件（与 cli 的 auth.json 分开，互不干扰）
_SESSION_FILE = "javdb-web.json"


# ---------------------------------------------------------------- 限速

def _rl(count_budget=True):
    return acquire_javdb(count_quota=count_budget, allow_during_ban=not count_budget)


def _proxy() -> str:
    """全局代理地址。javdb 国内直连不通（实测超时），必须走代理。"""
    try:
        from ..services import siteconfig

        return str(siteconfig.global_proxy().get("url") or "")
    except Exception:
        return ""


_request_budget = contextvars.ContextVar('web_request_budget', default=None)


class _BudgetRedirectHandler(urllib.request.HTTPRedirectHandler):
    """每次重定向重新领取时间片，不能让 urllib 的隐式重试绕开计数。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        state = _request_budget.get()
        if request is not None and state is not None:
            report_javdb(state['ticket'], status=code,
                         source='web' if state['count'] else 'login')
            state['ticket'] = None
            state['ticket'] = _rl(count_budget=state['count'])
        return request


def _opener(proxy: str) -> urllib.request.OpenerDirector:
    value = str(proxy or "").strip()
    if not value:
        return urllib.request.build_opener(_BudgetRedirectHandler())
    return urllib.request.build_opener(
        _BudgetRedirectHandler(),
        urllib.request.ProxyHandler({"http": value, "https": value})
    )


# ---------------------------------------------------------------- 会话存储


def _data_dir() -> Path:
    """数据目录。容器里是 /app/data，与 auth_token.txt / teaching.db 同级。"""
    # fnOS 由 main.py 设置 TEACHING_DATA_DIR；容器独立版用 TEACHING_DATA；
    # 再兼容只设置 DATA_DIR 的部署（与 backend/config.py 同源）。
    # 都没有时再回落，避免把网页会话写进会被升级覆盖的应用目录。
    root = (
        os.environ.get("TEACHING_DATA")
        or os.environ.get("TEACHING_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "/app/data"
    )
    p = Path(root)
    if not p.exists():
        # 兜底：跟着本文件的父目录往上找 data/
        cand = Path(__file__).resolve().parents[2] / "data"
        if cand.exists():
            return cand
    return p


def _session_path() -> Path:
    return _data_dir() / _SESSION_FILE


def _load() -> Dict[str, Any]:
    p = _session_path()
    try:
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception as e:
        logger.debug("读取网页会话失败：%s", e)
    return {}


def _save(username: str, cookies: Dict[str, str]) -> None:
    """原子写，0600。只存账号名 + cookie，绝不存密码。"""
    target = _session_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    payload = {"username": username, "cookies": cookies, "saved_at": int(time.time())}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def has_session() -> bool:
    d = _load()
    return bool((d.get("cookies") or {}).get("_jdb_session"))


def session_username() -> str:
    return str(_load().get("username") or "")


def _cookies() -> Dict[str, str]:
    return dict(_load().get("cookies") or {})


def _cookie_header(cookies: Dict[str, str]) -> str:
    return "; ".join("%s=%s" % (k, v) for k, v in cookies.items() if v)


# ---------------------------------------------------------------- HTTP


class WebError(Exception):
    """仅含可直接展示的文案，不传递请求体、Cookie 或上游原文。"""

    def __init__(self, message: str, reason: str = "protocol"):
        super().__init__(message)
        self.reason = reason
        self.message = message

    def result(self) -> Dict[str, Any]:
        return {"ok": False, "reason": self.reason, "message": self.message}


class _Resp:
    """urllib 响应的小包装：状态码 + 头 + body。"""

    def __init__(self, status: int, headers: Dict[str, str], body: bytes, set_cookies: List[str]):
        self.status = status
        self.headers = headers
        self.body = body
        self.set_cookies = set_cookies

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace").lstrip("\ufeff")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8", "replace"))


def _split_timeout(timeout):
    if isinstance(timeout, (tuple, list)) and len(timeout) >= 2:
        return float(timeout[0]), float(timeout[1])
    return float(timeout), float(timeout)


def _set_read_timeout(resp, read_timeout: float) -> None:
    """urllib 只接受单值超时；连接建立后把底层 socket 改为读取超时。"""
    try:
        sock = resp.fp.raw._sock
        sock.settimeout(read_timeout)
    except Exception:
        pass


def _read_bounded(resp, limit: int = MAX_BYTES) -> bytes:
    raw = resp.read(limit + 1)
    if len(raw) > limit:
        raise WebError("JavDB 官网响应过大。", "network")
    return raw


def _request(
    path_or_url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    form: Optional[Dict[str, str]] = None,
    cookies: Optional[Dict[str, str]] = None,
    csrf: str = "",
    timeout: Tuple[int, int] = TIMEOUT,
    count_budget: bool = True,
    extra_headers: Optional[Dict[str, str]] = None,
) -> _Resp:
    """
    发一次请求。GET（form 为空）或 POST urlencoded（form 非空）。

    ⚠️ 登录接口 `/auth/signin` 要求 `multipart/form-data`（官网前端用的
       FormData），但实测 urlencoded + X-CSRF-Token 也能过；这里跟插件保持一致
       用 multipart，避免服务端哪天收紧。
    """
    url = path_or_url if path_or_url.startswith("http") else ORIGIN + path_or_url
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

    headers = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if cookies:
        headers["Cookie"] = _cookie_header(cookies)
    if extra_headers:
        headers.update(extra_headers)

    body: Optional[bytes] = None
    method = "GET"
    if form is not None:
        method = "POST"
        boundary = "----WebKitFormBoundary" + secrets.token_hex(8)
        parts = []
        for k, v in form.items():
            parts.append("--" + boundary)
            parts.append('Content-Disposition: form-data; name="%s"' % k)
            parts.append("")
            parts.append(str(v))
        parts.append("--" + boundary + "--")
        parts.append("")
        body = "\r\n".join(parts).encode("utf-8")
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        headers["Origin"] = ORIGIN
        headers["Referer"] = ORIGIN + "/login"
        if csrf:
            headers["X-CSRF-Token"] = csrf
        headers["Accept"] = "application/json, text/javascript, */*; q=0.01"

    req = urllib.request.Request(url, data=body, headers=headers, method=method)

    proxy = _proxy()
    try:
        ticket = _rl(count_budget=count_budget)
    except BudgetBlocked as e:
        record_denial(e)
        raise WebError(e.message, e.reason) from None
    state = {'ticket': ticket, 'count': count_budget}
    token = _request_budget.set(state)
    status, text, error = None, '', ''
    connect_timeout, read_timeout = _split_timeout(timeout)
    try:
        with _opener(proxy).open(req, timeout=connect_timeout) as r:
            _set_read_timeout(r, read_timeout)
            raw = _read_bounded(r)
            hdrs = {k.lower(): v for k, v in r.headers.items()}
            sc = r.headers.get_all("Set-Cookie") or []
            status, text = r.status, raw.decode("utf-8", "replace")
            return _Resp(r.status, hdrs, raw, list(sc))
    except WebError:
        raise
    except urllib.error.HTTPError as e:
        try:
            raw = b""
            try:
                raw = e.read(MAX_BYTES + 1)[:MAX_BYTES]
            except Exception:
                pass
        finally:
            try:
                e.close()
            except Exception:
                pass
        status, text = e.code, raw.decode("utf-8", "replace")
        hdrs = {k.lower(): v for k, v in (e.headers or {}).items()}
        sc = (e.headers.get_all("Set-Cookie") if e.headers else None) or []
        # 4xx 带 JSON 正文时要让调用方读到 action/errors（登录失败靠它分档）
        if "json" in hdrs.get("content-type", "") or (form is not None and e.code in (400, 401, 403, 422)):
            return _Resp(e.code, hdrs, raw, list(sc))
        if e.code == 429:
            raise WebError("JavDB 官网请求过于频繁，请稍后再试。", "rate_limited") from None
        if e.code in (401, 403):
            raise WebError("JavDB 官网限制访问此内容，请确认网页登录状态和账号权限。", "web_denied") from None
        raise WebError("JavDB 官网暂时无法响应（HTTP %s）。" % e.code, "network") from None
    except BudgetBlocked as e:
        record_denial(e)
        raise WebError(e.message, e.reason) from None
    except Exception as e:
        error = type(e).__name__
        raise WebError("无法连接 JavDB 官网，请检查代理和网络：%s" % type(e).__name__, "network") from None
    finally:
        try:
            if state['ticket']:
                report_javdb(state['ticket'], status=status, text=text, error=error,
                             source='web' if count_budget else 'login')
        finally:
            _request_budget.reset(token)


def _doc(path: str, **params) -> BeautifulSoup:
    """GET 一个页面并解析成 soup。"""
    r = _request(path, params=params or None, cookies=_cookies())
    if r.status != 200:
        raise WebError("JavDB 官网暂时无法响应（HTTP %s）。" % r.status, "network")
    return BeautifulSoup(r.text, "html.parser")


def _parse_set_cookie(set_cookies: List[str]) -> Dict[str, str]:
    """从 Set-Cookie 头里抠出 cookie 键值（跳过删除型 Max-Age=0）。"""
    out: Dict[str, str] = {}
    for line in set_cookies:
        first = line.split(";", 1)[0]
        if "=" not in first:
            continue
        k, v = first.split("=", 1)
        k, v = k.strip(), v.strip()
        if not k:
            continue
        if re.search(r"max-age\s*=\s*0\b", line, re.I):
            continue
        out[k] = v
    return out


# ---------------------------------------------------------------- 登录


_pending: Dict[str, Tuple[float, Dict[str, str], str]] = {}
_pending_lock = threading.Lock()
_login_lock = threading.Lock()


def captcha() -> Dict[str, Any]:
    """
    取一张登录验证码。

    返回 {ok, captchaKey, image(dataURL), expiresIn}。
    **不缓存图片、不 OCR、不自动猜码** —— 验证码必须由人填。
    """
    if not _login_lock.acquire(blocking=False):
        return WebError("正在处理上一次登录，请稍候。", "busy").result()
    try:
        r = _request("/login", count_budget=False)
        if r.status != 200:
            raise WebError("JavDB 官网未返回登录页（HTTP %s）。" % r.status, "network")
        soup = BeautifulSoup(r.text, "html.parser")

        csrf = ""
        meta = soup.select_one('meta[name="csrf-token"]')
        if meta:
            csrf = meta.get("content") or ""

        has_form = bool(soup.select('form[action="/auth/signin"]'))
        has_captcha = bool(soup.select('form[action="/auth/signin"] input[name="_rucaptcha"]'))
        if not has_form or not has_captcha:
            raise WebError("JavDB 官网未返回图形验证码登录表单（页面结构可能已变）。", "protocol")

        cookies = _parse_set_cookie(r.set_cookies)

        # 取图必须带同一批 cookie，否则验证码和会话对不上
        img = _request(
            "/rucaptcha/",
            params={"t": int(time.time() * 1000)},
            cookies=cookies,
            count_budget=False,
            extra_headers={"Referer": ORIGIN + "/login"},
        )
        if img.status != 200:
            raise WebError("JavDB 官网未返回验证码图片（HTTP %s）。" % img.status, "network")
        if not img.body.startswith((b"GIF87a", b"GIF89a")):
            raise WebError("JavDB 官网返回的不是有效验证码图片。", "protocol")

        cookies.update(_parse_set_cookie(img.set_cookies))
        if not cookies.get("_jdb_session") or not cookies.get("_rucaptcha_session_id"):
            raise WebError("JavDB 官网未建立验证码会话。", "protocol")

        key = "web:" + secrets.token_urlsafe(24)
        with _pending_lock:
            now = time.monotonic()
            for old, (end, *_rest) in list(_pending.items()):
                if end <= now:
                    _pending.pop(old, None)
            if len(_pending) >= 16:
                _pending.pop(next(iter(_pending)))
            _pending[key] = (now + CAPTCHA_TTL, cookies, csrf)

        return {
            "ok": True,
            "captchaKey": key,
            "expiresIn": CAPTCHA_TTL,
            "host": ORIGIN,
            "source": "web",
            "image": "data:image/gif;base64," + base64.b64encode(img.body).decode("ascii"),
        }
    except WebError as e:
        return e.result()
    finally:
        _login_lock.release()


def login(username: str, password: str, key: str, code: str) -> Dict[str, Any]:
    """
    用验证码完成登录。

    ⚠️ 密码只在本次调用的内存里出现，绝不写日志 / 落盘 / 回传。
    成功后只保存 {username, cookies}。
    """
    if not str(username or "").strip() or not str(password or ""):
        return WebError("请填写账号和密码。", "invalid_input").result()
    if not str(code or "").strip():
        return WebError("请填写验证码。", "invalid_input").result()

    if not _login_lock.acquire(blocking=False):
        return WebError("正在处理上一次登录，请稍候。", "busy").result()
    try:
        with _pending_lock:
            item = _pending.pop(str(key or ""), None)
        if not item:
            return WebError("验证码已使用或已过期，请重新取图。", "invalid_captcha").result()
        expire_at, cookies, csrf = item
        if expire_at <= time.monotonic():
            return WebError("验证码已过期，请重新取图。", "invalid_captcha").result()

        r = _request(
            "/auth/signin",
            form={
                "page": "1",
                "email": str(username).strip(),
                "password": str(password),
                "_rucaptcha": str(code).strip(),
                "remember": "1",
            },
            cookies=cookies,
            csrf=csrf,
            count_budget=False,
        )

        try:
            result = r.json()
        except Exception:
            return WebError("JavDB 官网未返回有效登录结果，请重新取图后再试。", "protocol").result()

        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            return WebError("无法确认 JavDB 网页登录结果，原登录态未变更。", "protocol").result()

        if not result.get("ok"):
            errors = result.get("errors") if isinstance(result.get("errors"), dict) else {}
            if "captcha" in errors or "_rucaptcha" in errors or result.get("code") == "session_expired":
                return WebError("验证码错误或已过期，请重新取图。", "invalid_captcha").result()
            if "password" in errors or "email" in errors:
                return WebError("账号或密码不对，请核对后重试。", "bad_credentials").result()
            msg = str(result.get("message") or result.get("error") or "").strip()
            return WebError(
                "JavDB 官网未接受本次登录%s" % (("：" + msg) if msg else "，请前往官网确认账号状态。"),
                "login_failed",
            ).result()

        # 合并响应里的新 cookie（登录成功会刷新 _jdb_session）
        merged = dict(cookies)
        merged.update(_parse_set_cookie(r.set_cookies))
        if not merged.get("_jdb_session"):
            return WebError("JavDB 官网未返回可保存的登录会话，原登录态未变更。", "protocol").result()

        # 用首页验证登录态真的生效了
        try:
            page = _request("/", cookies=merged, count_budget=False)
            soup = BeautifulSoup(page.text, "html.parser")
            logged_in = bool(soup.select('a[href="/logout"], a[href="/signout"], form[action="/logout"]'))
            if not logged_in:
                return WebError("登录接口返回成功，但官网首页仍未显示已登录，请重试。", "login_failed").result()
        except WebError:
            # 验证页拿不到不算登录失败 —— 会话已经拿到了
            logger.debug("登录后验证首页失败，但已取得会话 cookie")

        try:
            _save(str(username).strip(), merged)
        except OSError as e:
            logger.warning("保存网页登录态失败：%s", e)
            return WebError("已拿到登录态但写入失败，请检查数据目录权限。", "write_failed").result()

        logger.info("JavDB 网页登录成功（账号 %s）", str(username).strip())
        return {"ok": True, "logged_in": True, "source": "web", "username": str(username).strip()}
    except WebError as e:
        return e.result()
    finally:
        _login_lock.release()


def check() -> Dict[str, Any]:
    """检测当前网页会话是否仍然有效。"""
    if not has_session():
        return {"ok": True, "logged_in": False, "source": "web", "reason": "no_session"}
    try:
        page = _request("/", cookies=_cookies(), count_budget=False)
        soup = BeautifulSoup(page.text, "html.parser")
        if soup.select('a[href="/logout"], a[href="/signout"], form[action="/logout"]'):
            return {"ok": True, "logged_in": True, "source": "web", "username": session_username()}
        return {"ok": True, "logged_in": False, "source": "web", "reason": "auth_expired",
                "message": "JavDB 网页会话已失效，请重新登录。"}
    except WebError as e:
        return {"ok": False, "logged_in": False, "source": "web",
                "reason": e.reason, "message": e.message}


def logout() -> Dict[str, Any]:
    """清除本地网页会话（不请求官网）。"""
    p = _session_path()
    try:
        if p.exists():
            p.unlink()
        return {"ok": True, "logged_in": False}
    except OSError as e:
        return {"ok": False, "message": "删除会话文件失败：%s" % e}


# ---------------------------------------------------------------- 解析

_RE_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*([KMGTP])i?B", re.I)
_RE_SCORE = re.compile(r"(\d+(?:\.\d+)?)\s*分")
_RE_HASH = re.compile(r"btih:([a-fA-F0-9]{40})", re.I)


def _text(node) -> str:
    return node.get_text(" ", strip=True) if node is not None else ""


def _size_mb(text: str) -> Tuple[float, str]:
    """'6.33GB' → (6481.92, '6.33 GB')。上层要数字 MB。"""
    m = _RE_SIZE.search(text or "")
    if not m:
        return 0.0, ""
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"K": 1 / 1024.0, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024, "P": 1024.0 ** 3}
    return val * mult.get(unit, 1.0), "%s %s" % (m.group(1), unit + "B")


def _movies(soup) -> List[Dict[str, Any]]:
    """搜索/榜单页的影片列表。选择器已用真实页面验证。"""
    out: List[Dict[str, Any]] = []
    for a in soup.select('div.movie-list a[href^="/v/"]'):
        href = a.get("href") or ""
        mid = href[3:]
        if not re.fullmatch(r"[A-Za-z0-9]+", mid or ""):
            continue
        strong = a.select_one("div.video-title strong")
        number = _text(strong)
        if not number:
            continue
        tags = _text(a.select_one("div.tags"))
        # ⚠️ 官网列表页**不给磁力条数**，只给一个「含磁鏈」标签。
        #    cli 的榜单接口返回 magnets 是个数字（如 3），前端 PosterCard 用
        #    `v-if="magnets"` 判断，缺字段就显示「无磁力」。
        #    所以这里用标签推断：有「含磁鏈」= 至少 1 条，标记成 1 而不是真实条数。
        #    真实条数只有详情页才知道，点下载时前端会去 /api/detail 取。
        has_magnet = ("含磁鏈" in tags) or ("含磁链" in tags)
        cover = a.select_one("img")
        # 标题 = video-title 里除 <strong> 之外的文本
        title = ""
        vt = a.select_one("div.video-title")
        if vt:
            full = _text(vt)
            title = full.replace(number, "", 1).strip() if number in full else full
        out.append({
            "number": number,
            "id": mid,
            "title": title or (a.get("title") or ""),
            "cover_url": (cover.get("src") or "") if cover else "",
            "release_date": _text(a.select_one("div.meta")),
            "score": (_RE_SCORE.search(_text(a.select_one("div.score"))) or [None, ""])[1]
            if a.select_one("div.score") else "",
            "has_cnsub": ("中字" in tags) or ("字幕" in tags),
            # 列表卡上的题材标签（空格分隔的文本），供演员页统计热门标签
            "tags": [t for t in re.split(r"\s+", tags or "") if t and "含磁" not in t],
            # 列表页只能判断「有没有」，给不出真实条数（详情页才有）。
            # 用 -1 表示「有磁力，条数未知」，0 表示官网没标含磁鏈。
            # 前端据此显示「有磁力」而不是假的「🧲 1」。
            "magnets": -1 if has_magnet else 0,
            "source": "web",
        })
    return out


#: 演员头像图床（官网演员卡与演员页都用它）。
#: 2026-12-16 实测：官网没有给头像的独立字段，但 URL 是**可推导**的 ——
#:   演员页 /actors/<id> 的 <span class="avatar" style="background-image: url(...)">
#:   演员榜/搜索结果 <img class="avatar" src="...">
#: 两者都恒等于 https://c0.jdbstatic.com/avatars/<id 前两位小写>/<id>.jpg
#: （44 条月榜 + 50 条无码榜逐一比对，0 例外）。
#: 推导失败的 id 请求会 403，前端 @error 落到占位，不会裂图。
AVATAR_BASE = "https://c0.jdbstatic.com/avatars/"


def _avatar_for(aid: str) -> str:
    """按演员 id 推导头像地址。id 非法时返回空串。"""
    s = str(aid or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]+", s):
        return ""
    return AVATAR_BASE + s[:2].lower() + "/" + s + ".jpg"


def _actors(soup) -> List[Dict[str, Any]]:
    """
    演员链接 → [{name, id, aliases, avatar_url}]。

    ⚠️ 2026-12-16 修「演员头像获取不到」
    ------------------------------------------------------------
    这里原来只取 name / id / aliases，**没有 avatar_url**。
    而 /api/actors（演员榜）与 /api/actor（作品史 entity）都直接读
    avatar_url 字段，于是：

      · 我的演员（收藏）  → favs.avatar 是空串 → 列表头像全空
      · 详情页演员 chips → actors[].avatar_url 为空 → 芯片只剩名字
      · 演员作品史       → entity.avatar_url 为空 → 大头像空

    影片详情页（/v/<id>）的演员链接本身**不带 <img>**，只有名字和 id
    （实测 nav.movie-panel-info a[href^="/actors/"] 内无子元素），
    所以头像只能按 id 推导 —— 见 _avatar_for 的实测依据。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    # 优先只扫演员区块。整页扫会把导航下拉里的 /actors/censored、
    # /actors/uncensored、/actors/western 当成演员（名字是「有碼」「無碼」），
    # 污染搜索结果与演员匹配。
    scope = soup.select("#actors a[href^='/actors/'], div.actors a[href^='/actors/']")
    links = scope or soup.select('a[href^="/actors/"]')
    for a in links:
        href = a.get("href") or ""
        aid = href[len("/actors/"):].strip("/")
        name = _text(a)
        if not name or not aid or aid in seen:
            continue
        if not re.fullmatch(r"[A-Za-z0-9]+", aid):
            continue
        seen.add(aid)
        aliases = [s.strip() for s in (a.get("title") or "").split(",") if s.strip()]
        # 优先用页面里真实出现的头像（演员榜卡片的 <img class="avatar">），
        # 没有才按 id 推导。两种来源同源，结果一致。
        img = a.select_one("img.avatar") or a.select_one("img")
        avatar = (img.get("src") or "").strip() if img is not None else ""
        if not avatar:
            avatar = _avatar_for(aid)
        out.append(
            {"name": name, "id": aid, "aliases": aliases, "avatar_url": avatar}
        )
    return out


def _magnets(soup) -> List[Dict[str, Any]]:
    """详情页磁力列表。"""
    out: List[Dict[str, Any]] = []
    seen = set()
    for a in soup.select('div.magnet-name a[href^="magnet:"]'):
        href = a.get("href") or ""
        m = _RE_HASH.search(href)
        if not m:
            continue
        h = m.group(1).lower()
        if h in seen:
            continue
        seen.add(h)
        meta = _text(a.select_one("span.meta"))
        tags = _text(a.select_one("div.tags"))
        name = _text(a.select_one("span.name"))
        size_mb, size_text = _size_mb(meta)
        blob = meta + " " + tags + " " + name
        out.append({
            "magnet": href,
            "hash": h,
            "name": name or h[:12],
            "size": size_mb,          # 数字 MB，对齐 cli 口径
            "size_text": size_text,
            "hd": "高清" in blob,
            "cnsub": ("字幕" in blob) or ("中字" in blob),
            "source": "web",
        })
    return out


# ---------------------------------------------------------------- 读接口


def search(keyword: str) -> Optional[Dict[str, Any]]:
    """搜索影片（含中文关键词时附带演员结果）。"""
    kw = str(keyword or "").strip()
    if not kw:
        return None
    soup = _doc("/search", q=kw, f="all")
    movies = _movies(soup)
    actors: List[Dict[str, Any]] = []
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", kw):
        try:
            actors = _actors(_doc("/search", q=kw, f="actor"))
        except WebError:
            actors = []
    if not movies and not actors:
        logger.debug("网页搜索 %r 无结果", kw)
        return None
    return {"movies": movies, "actors": actors, "source": "web"}


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


#: 详情页题材行的字段名（简繁都接住）
_DETAIL_TAG_KEYS = {"類別", "类别", "標籤", "标签", "题材", "題材"}


def _detail_tags(soup: Any) -> List[Dict[str, str]]:
    """从详情页「類別」行提取题材标签，保留官网标签 id。"""
    out: List[Dict[str, str]] = []
    seen = set()
    for row in soup.select("nav.movie-panel-info div.panel-block"):
        k = _text(row.select_one("strong")).rstrip("：:").strip()
        if k not in _DETAIL_TAG_KEYS:
            continue
        for a in row.select('a[href*="/tags"]'):
            name = _text(a).strip()
            if not name:
                continue
            href = a.get("href") or ""
            m = re.search(r"/tags\?([a-z]\d{1,2})=(\d{1,8})", href)
            tid = f"{m.group(1)}:{m.group(2)}" if m else ""
            key = tid or name
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": tid, "name": name})
    return out


def detail_by_id(mid: str, with_magnets: bool = True) -> Optional[Dict[str, Any]]:
    """影片 ID → 详情。"""
    if not re.fullmatch(r"[A-Za-z0-9]+", str(mid or "")):
        return None
    soup = _doc("/v/" + mid)

    fields: Dict[str, str] = {}
    for row in soup.select("nav.movie-panel-info div.panel-block"):
        k = _text(row.select_one("strong")).rstrip("：:")
        v = _text(row.select_one("span.value"))
        if k:
            fields[k] = v

    number = fields.get("番號") or fields.get("番号") or ""
    if not number:
        h2 = soup.select_one("h2 strong")
        number = _text(h2)
    if not number:
        return None
    # ⚠️ 官网 panel-block 里 `番號:` 与值之间是分开的两个节点，
    #    _text() 用 " " 连接会得到 "SSIS -001"（多一个空格）。
    #    番号结构是「字母-数字」，所以把字母与数字之间的空白去掉。
    number = re.sub(r"\s*-\s*", "-", number.strip())
    number = re.sub(r"\s+", "", number) if re.fullmatch(r"[A-Za-z]+\s*-?\s*\d+[A-Za-z]*", number) else number

    cover = soup.select_one("img.video-cover")
    title = _text(soup.select_one(".current-title"))

    actors = []
    for a in soup.select('nav.movie-panel-info a[href^="/actors/"]'):
        aid = (a.get("href") or "")[len("/actors/"):].strip("/")
        nm = _text(a)
        if nm and aid:
            # ⚠️ 影片页的演员链接只有名字 + id，没有 <img>（实测 2026-12-16），
            #    头像必须按 id 推导，否则详情页演员芯片永远只有名字。
            actors.append({"name": nm, "id": aid, "avatar_url": _avatar_for(aid)})

    previews = []
    for a in soup.select('div.preview-images a.tile-item'):
        img = a.select_one("img")
        previews.append({
            "large_url": a.get("href") or "",
            "thumb_url": (img.get("src") or "") if img else "",
        })

    dur = re.search(r"\d+", fields.get("時長") or fields.get("时长") or "")
    score_txt = fields.get("評分") or fields.get("评分") or ""
    score_m = _RE_SCORE.search(score_txt)

    out: Dict[str, Any] = {
        "number": number,
        "id": mid,
        "title": title,
        "cover_url": (cover.get("src") or "") if cover else "",
        "release_date": fields.get("日期", ""),
        "duration": int(dur.group(0)) if dur else 0,
        "maker_name": fields.get("片商", ""),
        "score": score_m.group(1) if score_m else "",
        "actors": actors,
        "preview_images": previews,
        "tags": _detail_tags(soup),
        "source": "web",
    }
    if with_magnets:
        rows = _magnets(soup)
        out["magnets"] = rows
        out["magnets_count"] = len(rows)
        out["has_cnsub"] = any(m["cnsub"] for m in rows)
    return out


def detail_by_number(number: str, with_magnets: bool = True) -> Optional[Dict[str, Any]]:
    """番号 → 详情。先搜再抓详情（两次请求，各计一次额度）。"""
    num = str(number or "").strip()
    if not num:
        return None
    try:
        soup = _doc("/search", q=num, f="all")
    except WebError:
        return None
    target = None
    for m in _movies(soup):
        if _norm(m["number"]) == _norm(num):
            target = m["id"]
            break
    if not target:
        logger.debug("网页详情：未找到完全匹配的番号 %r", num)
        return None
    return detail_by_id(target, with_magnets=with_magnets)


def magnets(number: str, cnsub: bool = False) -> Optional[Dict[str, Any]]:
    """只要磁力。"""
    d = detail_by_number(number, with_magnets=True)
    if not d:
        return None
    rows = d.get("magnets") or []
    if cnsub:
        rows = [r for r in rows if r["cnsub"]]
    return {"number": d["number"], "magnets": rows, "source": "web"}


def rankings(period: str = "week", kind: str = "censored") -> Optional[Dict[str, Any]]:
    """榜单。period: day/week/month，kind: censored/uncensored/fc2。"""
    p = _PERIODS.get(str(period or "week"))
    k = str(kind or "censored")
    if not p or k not in _KINDS:
        return None
    soup = _doc("/rankings/movies", p=p, t=k)
    movies = _movies(soup)
    if not movies:
        return None
    return {"movies": movies, "source": "web", "period": period, "kind": kind}


def _pagination_meta(soup, page: int, path: str = "") -> Tuple[bool, int]:
    """从官网页脚分页控件解析 (has_more, total_pages)。

    ⚠️ 2026-12-20 修「演员榜页码永远只多一页」：旧实现只认 a.pagination-link
    且没有页码时直接伪造 total = page + 1，页面没匹配到分页样式就会永远显示
    「第 N 页 / 共 N+1 页」。这里改成同时看链接 href 里的 page 参数（不限
    class）并识别「下一页」链接；下一页箭头只用来判 has_more，不拿来凑
    总页数。看不到页码时 total 返回当前页（前端据此隐藏总页数），不再编造
    一个假的总页数。
    """
    max_page = 0
    has_more = False

    def _page_from_href(href: str) -> int:
        m = re.search(r"[?&](?:amp;)?page=(\d+)", href or "", re.I)
        return int(m.group(1)) if m else 0

    def _disabled(a) -> bool:
        classes = " ".join(a.get("class") or []).lower()
        return (
            "disabled" in classes
            or str(a.get("aria-disabled") or "").lower() == "true"
        )

    # 下一页：rel=next / 常见 class / 文案「下一页 / » / Next」
    next_nodes = soup.select(
        'a[rel="next"], a.pagination-next, a.next_page, '
        'a[aria-label*="Next" i], a[aria-label*="下一页"]'
    )
    for a in next_nodes:
        if not _disabled(a):
            has_more = True
            break

    for a in soup.select("a[href]"):
        href = str(a.get("href") or "")
        if path and path not in href:
            continue
        pg = _page_from_href(href)
        if not pg:
            continue
        text = a.get_text(" ", strip=True)
        low = text.lower()
        if low in ("下一页", "下页", "next", "next ›", "next »", "›", "»", ">", "→"):
            if not _disabled(a):
                has_more = True
            continue
        # 页码链接：数字文本，或带 pagination 字样（兼容其它分页皮肤）
        classes = " ".join(a.get("class") or []).lower()
        is_page_num = bool(re.fullmatch(r"\d+", text))
        if is_page_num or "pagination" in classes:
            if re.search(r"\d", text):
                nums = re.findall(r"\d+", text)
                if nums:
                    max_page = max(max_page, int(nums[-1]))
            max_page = max(max_page, pg)

    if max_page > page:
        has_more = True
    total = max_page if max_page else page
    return has_more, total


#: 分类最新列表路径：官网 /tags?c10=1（有码）/ /tags/<kind>?c10=1。
#: c10=1 是官网「可播放/含磁链」筛选（无登录时 /tags 会 302 登录页，需网页会话）。
_CATEGORY_KINDS = {
    "censored": "/tags",
    "uncensored": "/tags/uncensored",
    "western": "/tags/western",
    "fc2": "/tags/fc2",
    "anime": "/tags/anime",
}


#: 分类「基本」组 → 官网 c10 标记（逗号组合，实测 hred 链接取值）。
#: 1=含磁鏈/可下載、2=含字幕、3=含預覽圖、4=單體影片、5=含預覽視頻、
#: 6=可播放、7=中字可播放、8=LTX破解可播放。
_MAIN_C10: Dict[str, Tuple[str, ...]] = {
    "p": ("1", "6"),
    "z": ("1", "7"),
    "k": ("8",),
    "m": ("1",),
    "c": ("1", "2"),
    "s": ("1", "4"),
    "i": ("1", "3"),
    "v": ("1", "5"),
}


def category_latest(
    kind: str = "censored",
    page: int = 1,
    *,
    year: str = "",
    main: Any = (),
    tags: Any = (),
    has_magnets: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    分类最新列表（可分页）。

    与 rankings 的区别：榜单固定 60 部、无翻页；/tags 分类列表每页约 40 部、
    支持官网 page 参数（分页控件 pagination-link），供发现页「加载更多」按源站翻页。

    官网 /tags 页支持的基本筛选映射：main → c10 逗号标记、year → c11、
    tags（已带 cN:值 形式）→ 对应 cN 参数（同组逗号拼接）。官网 /tags 无
    排序/月份参数，这里不传 sort/order/month。

    返回 {movies, page, has_more, total_pages, kind, source}。
    """
    k = str(kind or "censored").strip().lower()
    path = _CATEGORY_KINDS.get(k)
    if not path:
        return None
    try:
        pg = max(1, int(page))
    except (TypeError, ValueError):
        pg = 1
    params: Dict[str, Any] = {}
    flags: List[str] = []
    for mv in main or ():
        for flag in _MAIN_C10.get(str(mv or "").strip().lower(), ()):
            if flag not in flags:
                flags.append(flag)
    if has_magnets and "1" not in flags:
        flags.append("1")
    # 无任何基本筛选时保持官网默认：含磁鏈（c10=1）
    if not flags:
        flags = ["1"]
    params["c10"] = ",".join(sorted(flags, key=int))
    y = str(year or "").strip()
    if re.fullmatch(r"\d{4}", y):
        params["c11"] = y
    grouped: Dict[str, List[str]] = {}
    for raw in tags or ():
        m = re.fullmatch(r"(c(?:[1-9]|1[0-2])):([A-Za-z0-9_-]{1,32})", str(raw or "").strip())
        if not m:
            continue
        vals = grouped.setdefault(m.group(1), [])
        if m.group(2) not in vals:
            vals.append(m.group(2))
    for cn, vals in grouped.items():
        params[cn] = ",".join(vals)
    if pg > 1:
        params["page"] = pg
    soup = _doc(path, **params)
    movies = _movies(soup)
    if not movies:
        return None
    has_more, total = _pagination_meta(soup, pg, path)
    return {
        "movies": movies,
        "page": pg,
        "has_more": has_more,
        "total_pages": total,
        "kind": k,
        "source": "web",
    }


#: 内置热门类别（官网 /tags 列表需登录才能整页抓取，失败时用它做兜底）。
#: id 形如「c2:158」= 官网 /tags?c2=158。来自真实详情页的「類別」链接实测值。
_HOT_TAGS: Tuple[Dict[str, str], ...] = (
    {"id": "c2:158", "name": "女教師"},
    {"id": "c3:106", "name": "連褲襪"},
    {"id": "c1:107", "name": "戀腿癖"},
    {"id": "c7:28", "name": "單體作品"},
    {"id": "c5:61", "name": "足交"},
    {"id": "c5:197", "name": "騎乗位"},
    {"id": "c7:390", "name": "LTX破解"},
)


def _parse_tag_id(value: str) -> Optional[Tuple[str, str]]:
    """校验并拆分标签 id「cN:数字」，防注入到 URL 参数。"""
    m = re.fullmatch(r"([a-z]\d{1,2}):(\d{1,8})", str(value or "").strip())
    return (m.group(1), m.group(2)) if m else None


#: 官网 /tags 页的分组标题 → 题材分组名（「基本」「年份」是筛选不是题材，跳过）
_TAG_GROUPS = ("主題", "角色", "服裝", "體型", "行爲", "玩法", "類別", "時長")

#: 热门题材的先后顺序。官网 /tags 页不给热度数据，这里按常用度手排：
#: 最常被点的放前面，标签云里单独一块「热门」排在最上面，其余仍按官网分组。
_HOT_ORDER: Tuple[str, ...] = (
    "巨乳",
    "中出",
    "單體作品",
    "女教師",
    "熟女",
    "制服",
    "美少女",
    "已婚婦女",
    "女大學生",
    "姐姐",
    "角色扮演",
    "連褲襪",
    "戀腿癖",
    "潮吹",
    "口交",
    "女上位",
    "騎乗位",
    "母親",
    "OL",
    "妹妹",
    "無碼流出",
    "4K",
    "調教",
    "捆綁",
)
_HOT_RANK: Dict[str, int] = {n: i for i, n in enumerate(_HOT_ORDER)}


def tag_list() -> Dict[str, Any]:
    """
    类别标签清单。优先抓官网 /tags 页（带会话），解析失败回退内置热门清单。
    返回 {tags:[{id,name,group,hot}], source}：热门排在前面（hot=True），
    其余按官网分组顺序，group 是官网分组标题（主題/角色/服裝/…）。
    """
    try:
        soup = _doc("/tags")
        out: List[Dict[str, Any]] = []
        seen = set()
        skip_names = ("類別", "有碼", "無碼", "歐美", "FC2", "動漫", "全部")
        for dt in soup.select("dt.tag-category"):
            strong = dt.find("strong")
            group = _text(strong).strip() if strong else ""
            if group not in _TAG_GROUPS:
                continue
            for a in dt.select('a[href^="/tags?"]'):
                href = a.get("href") or ""
                m = re.search(r"/tags\?([a-z]\d{1,2})=(\d{1,8})", href)
                name = _text(a).strip()
                if not m or not name or len(name) > 24:
                    continue
                tid = f"{m.group(1)}:{m.group(2)}"
                parsed = _parse_tag_id(tid)
                if not parsed:
                    continue
                cid = parsed[0]
                # c1~c9 是题材（主題/角色/服裝/體型/行爲/玩法/類別/時長），
                # c10=功能筛选、c11+=年份，都不是题材。
                if cid not in {f"c{i}" for i in range(1, 10)}:
                    continue
                if tid in seen or name in skip_names:
                    continue
                seen.add(tid)
                out.append({"id": tid, "name": name, "group": group, "hot": name in _HOT_RANK})
        if out:
            hot = sorted([t for t in out if t["hot"]], key=lambda t: _HOT_RANK[t["name"]])
            rest = [t for t in out if not t["hot"]]
            return {"tags": (hot + rest)[:400], "source": "web"}
    except Exception:
        logger.debug("抓取官网标签清单失败，回退内置热门清单", exc_info=True)
    fallback = []
    for t in _HOT_TAGS:
        d = dict(t)
        d["group"] = "熱門"
        d["hot"] = True
        fallback.append(d)
    return {"tags": fallback, "source": "builtin"}


def _normalize_kind(kind: str) -> str:
    """分类 kind 规范化：非法值兜底 censored。"""
    k = str(kind or "censored").strip().lower()
    return k if k in _CATEGORY_KINDS else "censored"


def tag_search(tag_id: str, page: int = 1, kind: str = "censored") -> Optional[Dict[str, Any]]:
    """
    按类别标签抓影片（真·标签搜索）。tag_id 形如「c2:158」= /tags?c2=158。
    kind 决定分类路径（有码 /tags、无码 /tags/uncensored、欧美 /tags/western、
    FC2 /tags/fc2），题材参数叠加在路径上；非法 kind 兜底 censored。
    分页用官网 page 参数；列表结构与榜单/搜索同构，复用 _movies 解析。
    """
    parsed = _parse_tag_id(tag_id)
    if not parsed:
        # 时长组标签值是区间字符串（如 c9:45-90），非纯数字
        m = re.fullmatch(r"(c9):([A-Za-z0-9_-]{1,32})", str(tag_id or "").strip())
        if not m:
            return None
        parsed = (m.group(1), m.group(2))
    group, val = parsed
    k = _normalize_kind(kind)
    path = _CATEGORY_KINDS[k]
    # 官网标签 ID 是纯数字，转 int 让参数规范化（httpx/urllib 编码一致）
    params = {group: int(val) if val.isdigit() else val}
    try:
        pg = int(page)
    except (TypeError, ValueError):
        pg = 1
    if pg > 1:
        params["page"] = pg
    soup = _doc(path, **params)
    movies = _movies(soup)
    if not movies:
        return None
    return {"movies": movies, "source": "web", "tag": tag_id, "page": pg, "kind": k}


def actors_rank() -> Optional[Dict[str, Any]]:
    """演员月榜（官网 /actors 页的「月榜」区块）。"""
    soup = _doc("/actors")
    # 找 h3 文本为「月榜」的兄弟 div
    for h3 in soup.find_all("h3"):
        if _text(h3) == "月榜":
            box = h3.find_next_sibling()
            if box is not None:
                rows = _actors(box)
                if rows:
                    return {"actors": rows, "source": "web"}
    return None


#: 演员库分页允许的分类（对应官网 /actors/<kind>）。
_ACTOR_KINDS = ("censored", "uncensored", "western")

#: 演员库总页数探测缓存：kind -> (时间戳, 总页数)。
#: 官网分页只显示当前页附近的窗口页码（如 1..7 …），看不到末页；
#: 请求一个超大页码时官网会夹到末页并把 is-current 标在真实末页上。
_ACTOR_TOTAL_CACHE: Dict[str, Any] = {}


def _probe_actor_total_pages(kind: str) -> int:
    """探测演员库总页数（结果缓存 1 小时，避免每翻一页都多打一次源站）。"""
    now = time.time()
    hit = _ACTOR_TOTAL_CACHE.get(kind)
    if hit and now - float(hit[0]) < 3600:
        return int(hit[1])
    total = 0
    try:
        soup = _doc("/actors/" + kind, page=99999)
        cur = soup.select_one(".pagination-link.is-current")
        if cur is not None:
            m = re.search(r"(\d+)", cur.get_text(" ", strip=True) or "")
            if not m:
                m = re.search(r"page=(\d+)", str(cur.get("href") or ""))
            if m:
                total = int(m.group(1))
    except Exception:
        total = 0
    if total:
        _ACTOR_TOTAL_CACHE[kind] = (now, total)
    return total


def actors_library(page: int = 1, kind: str = "censored") -> Optional[Dict[str, Any]]:
    """
    演员库分页榜（官网 /actors/<kind>?page=N）。

    与 actors_rank（首页月榜固定 12 人）不同，这里是**完整演员库**，
    每页约 53 人、支持翻页，供「从演员榜挑选」弹窗按源站分页浏览。

    返回：
        {actors, page, has_more, total_pages, kind, source}
    其中 total_pages 从分页控件推断；官网用省略号折叠时取可见的最大页码，
    has_more 以「下一页」链接为准（比页码更可靠）。
    """
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    kind = str(kind or "censored").strip().lower()
    if kind not in _ACTOR_KINDS:
        kind = "censored"

    path = "/actors/" + kind
    params = {"page": page} if page > 1 else None
    soup = _doc(path, **(params or {}))

    # 全页扫演员卡（演员库整页都是演员，不存在导航下拉污染；
    # 保留 _actors 的 scope 逻辑即可）。
    rows = _actors(soup)
    if not rows:
        return None

    # 解析分页：下一页链接 → has_more；链接/页码里的最大页 → total_pages。
    # 官网分页皮肤变过（a.pagination-link 有时整块不出现），用 href page=N
    # 统一解析，避免 total_pages 永远退化成 page+1。
    has_more, total = _pagination_meta(soup, page, path)

    # 请求页超过末页时官网会夹到末页：is-current 标的是真实页，以它为准。
    cur_el = soup.select_one(".pagination-link.is-current")
    cur_page = 0
    if cur_el is not None:
        m = re.search(r"(\d+)", cur_el.get_text(" ", strip=True) or "")
        if m:
            cur_page = int(m.group(1))
    if cur_page and cur_page < page:
        page = cur_page
        has_more = False

    # 官网分页只露当前页附近的窗口页码，推算不出总页数 → 探测末页（有缓存）。
    if has_more:
        probed = _probe_actor_total_pages(kind)
        if probed:
            total = max(total, probed)
    elif total < page:
        total = page

    return {
        "actors": rows,
        "page": page,
        "has_more": has_more,
        "total_pages": total,
        "kind": kind,
        "source": "web",
    }


def _actor_entity(doc, aid: str, fallback: str) -> Dict[str, Any]:
    """用源站演员页回填真实姓名/别名，避免按 ID 取作品却显示传入的错名。"""
    h2 = doc.select_one("h2")
    raw = _text(h2) if h2 else ""
    raw = re.sub(r"\s*\d[\d,]*\s*部\s*影片.*$", "", raw).strip()
    parts = [p.strip() for p in re.split(r"[,，]", raw) if p.strip()]
    name = parts[0] if parts else str(fallback or "")
    aliases: List[str] = []
    for part in parts[1:]:
        aliases.extend([x.strip() for x in part.split() if x.strip()])
    return {
        "id": aid,
        "name": name,
        "aliases": aliases,
        "avatar_url": _avatar_for(aid),
    }


def _actor_total(doc) -> Optional[int]:
    """从演员页提取源站作品总数，取不到返回 None。"""
    text = doc.get_text(" ", strip=True)
    # 演员页头部形如「三上悠亜, 三上悠亞 鬼头桃菜 324 部影片」。
    # 必须先认「N 部影片」，否则会误命中标签云里的「美少女電影(81)」。
    m = re.search(r"(\d[\d,]*)\s*部\s*影片", text)
    if not m:
        m = re.search(
            r"(?:出演过(?:的)?电影|出演過(?:的)?電影|Movies?)[^\d]{0,12}(\d[\d,]*)",
            text,
            re.I,
        )
    if not m:
        return None
    try:
        n = int(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return n if n > 0 else None


def _actor_hot_tags(doc) -> List[Dict[str, Any]]:
    """从演员页标签云取热门题材：名称、数量、筛选码。"""
    out: List[Dict[str, Any]] = []
    seen = set()
    # 页面上可能先出现影片卡片的 div.tags（只有题材名、没有括号计数），
    # 不能只认第一个块；逐块扫描，只收带「名称(N)」且带 t= 筛选码的标签云项。
    for block in doc.select("div.tags"):
        for a in block.select("a[href]"):
            text = _text(a)
            m = re.match(r"(.+?)\s*[\(（](\d+)[\)）]$", text)
            if not m:
                continue
            name = m.group(1).strip()
            count = int(m.group(2))
            if not name or count <= 0 or name in seen:
                continue
            if any(x in name for x in ("含磁", "破解", "可播放", "字幕")):
                continue
            href = str(a.get("href") or "")
            cm = re.search(r"[?&]t=([^&]+)", href)
            if not cm:
                continue
            code = cm.group(1).strip()
            if not code:
                continue
            seen.add(name)
            out.append({"name": name, "count": count, "code": code})
            if len(out) >= 8:
                return out
    return out


def _actor_error(message: str) -> Dict[str, Any]:
    """演员解析失败时返回带明确原因的结构，避免上层只报「未知错误」。"""
    return {
        "movies": [],
        "entity": None,
        "source": "web",
        "total": None,
        "total_works": None,
        "hot_tags": [],
        "error": message,
    }


def actor(
    name: str, page: int = 1, limit: int = 30, tag: str = "", jid: str = ""
) -> Optional[Dict[str, Any]]:
    """演员作品列表。有源站 ID 时按 ID 取；无 ID 时只接受官网明确列出的同名演员。"""
    nm = str(name or "").strip()
    aid = str(jid or "").strip()
    if not nm and not aid:
        return None
    if aid:
        if not re.fullmatch(r"[A-Za-z0-9]+", aid):
            return _actor_error("源站演员 ID 格式不正确")
        ent = {"id": aid, "name": nm, "aliases": [], "avatar_url": _avatar_for(aid)}
    else:
        try:
            cands = _actors(_doc("/search", q=nm, f="actor"))
        except WebError:
            return None
        matches = [a for a in cands if nm in [a["name"], *a["aliases"]]]
        if not matches:
            return _actor_error(
                f"未找到与「{nm}」匹配的演员；老收藏若缺少源站 ID，请从演员榜重新收藏"
            )
        if len(matches) > 1:
            return _actor_error(
                f"姓名「{nm}」匹配到 {len(matches)} 位演员，无法确定是哪一位；"
                "请从演员榜重新收藏以保存源站 ID"
            )
        ent = matches[0]

    try:
        pg = max(1, int(page))
    except (TypeError, ValueError):
        pg = 1
    try:
        lim = max(1, int(limit))
    except (TypeError, ValueError):
        lim = 30
    start = max((pg - 1) * lim, 0)
    first, skip = divmod(start, 40)
    movies: List[Dict[str, Any]] = []
    total: Optional[int] = None
    hot_tags: List[Dict[str, Any]] = []
    last_doc = None
    tag_code = str(tag or "").strip()

    # 演员页每页约 40 部；按起始偏移取到覆盖 [start, start+limit) 所需的源站页。
    # 有源站 ID 时，实体姓名/别名一律从演员页回填，传入错名也不影响归属。
    entity_filled = False
    has_next_link = False
    idx = first + 1
    while True:
        params = {"page": idx}
        if tag_code:
            params["t"] = tag_code
            params["sort_type"] = "0"
        try:
            doc = _doc("/actors/" + str(ent.get("id") or ""), **params)
        except WebError:
            if not movies:
                return _actor_error("演员页暂时无法访问，请检查网页登录状态后重试")
            break
        last_doc = doc
        if aid and not entity_filled:
            ent = _actor_entity(doc, aid, nm)
            entity_filled = True
        if total is None:
            total = _actor_total(doc)
            hot_tags = _actor_hot_tags(doc)
        got = _movies(doc)
        if not got:
            has_next_link = False
            break
        movies.extend(got)
        has_next_link = bool(doc.select('a[rel="next"]'))
        if len(movies) >= skip + lim or not has_next_link:
            break
        idx += 1
        if idx > first + 50:
            break

    page_movies = movies[skip:skip + lim]
    if tag_code or total is None:
        has_more = has_next_link or len(movies) > skip + lim
    else:
        # 有源站总数时，hasMore 与总数保持一致（避免 p*limit == total 时还多给一页）。
        has_more = (start + lim) < total or len(movies) > skip + lim
    if total is None and last_doc is not None and not has_next_link and movies:
        total = first * 40 + len(movies)
    return {
        "movies": page_movies,
        "entity": ent,
        "source": "web",
        "page": pg,
        "limit": lim,
        "total": total,
        "total_works": total,
        "has_more": has_more,
        "hasMore": has_more,
        "hot_tags": hot_tags,
    }


# ---------------------------------------------------------------- 状态


def status() -> Dict[str, Any]:
    """给设置页看的运行状态。"""
    budget = get_budget().snapshot()
    used = budget['quota']['day']['used']
    maximum = budget['quota']['day']['max']
    banned = budget['reason'] == 'banned'
    ban_left_sec = budget['left_sec']
    d = _load()
    return {
        "mode": "web",
        "budget": budget,
        "has_session": has_session(),
        "username": session_username(),
        "saved_at": d.get("saved_at") or 0,
        "daily_budget": maximum,
        "used_today": used,
        "left_today": max(maximum - used, 0),
        "min_interval": budget["min_interval"],
        "proxy": bool(_proxy()),
        "banned": banned,
        "ban_left_sec": ban_left_sec,
        "ban_policy": "read_paused_login_allowed",
    }
