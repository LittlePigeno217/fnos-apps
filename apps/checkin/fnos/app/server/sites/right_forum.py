"""恩山无线论坛适配器：每日登录送 1 积分（已停用旧 erling_qd 签到插件）。

规则：每日登录即送 1 积分，积分日志见
https://www.right.com.cn/forum/home.php?mod=spacecp&ac=credit&op=log

流程：
1. 解析 Cookie（配置直填 Cookie，或用账号密码走 Discuz 表单登录获取 *_auth Cookie）；
2. 校验登录态并读取积分日志；
3. 若当天日志出现「登录 +1 积分」，视为今日已达成；否则在刚完成登录时再复查一次。
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Callable

import httpx

BASE = "https://www.right.com.cn/forum"
LOGIN_PAGE = "/member.php?mod=logging&action=login"
LOGIN_SUBMIT = "/member.php?mod=logging&action=login&loginsubmit=yes&handlekey=login&inajax=1"
FORUM_PAGE = "/forum.php"
CREDIT_LOG_PAGE = "/home.php?mod=spacecp&ac=credit&op=log"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
CHALLENGE_MARKERS = ("_waf_is_mobile", "CF_APP_WAF", '"sceneId"', 'id="renderData"')
CAPTCHA_MARKERS = ("seccodeverify", "misc.php?mod=seccode", "请输入验证码", "需要验证码", "验证码不正确")
CREDIT_RE = re.compile(r"(?<!今日)积分[:：]?\s*([\d,]+)")
EXT_CREDIT_RE = re.compile(r"""id=["']extcreditmenu["'][\s\S]{0,80}?积分[:：]?\s*([\d,]+)""")
FORMHASH_RE = re.compile(r"""name=["']formhash["']\s+value=["']([0-9a-fA-F]{8})["']""")
LOGINHASH_RE = re.compile(r"loginhash=([0-9a-zA-Z]+)")
ARG1_RE = re.compile(r"""arg1=["']([0-9A-Fa-f]+)["']""")
DATE_RE = re.compile(r"(20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|今天|今日)")
CREDIT_DELTA_RE = re.compile(r"([+＋-]\s*\d+(?:\.\d+)?)")
LOGIN_REASON_RE = re.compile(r"(每日登录|登录|登陆|签到)")
# 阿里云 WAF acw_sc__v2 挑战：40 位固定异或键（社区通用解），位重排表随挑战页下发
ACW_SC_KEY = "3000176000856006061501533003690027800375"
ACW_COOKIE_NAME = "acw_sc__v2"
ACW_SC_TABLE = (
    0xF, 0x23, 0x1D, 0x18, 0x21, 0x10, 0x1, 0x26, 0xA, 0x9,
    0x13, 0x1F, 0x28, 0x1B, 0x16, 0x17, 0x19, 0xD, 0x6, 0xB,
    0x27, 0x12, 0x14, 0x8, 0xE, 0x15, 0x20, 0x1A, 0x2, 0x1E,
    0x7, 0x4, 0x11, 0x5, 0x3, 0x1C, 0x22, 0x25, 0xC, 0x24,
)


def _solve_acw_sc_v2(arg1: str) -> str:
    """复刻挑战页 JS：按位重排表重排 arg1，再与固定键 hexXor。"""
    q = [""] * len(ACW_SC_TABLE)
    for x in range(len(arg1)):
        for z, slot in enumerate(ACW_SC_TABLE):
            if slot == x + 1 and z < len(q):
                q[z] = arg1[x]
    u = "".join(q)
    out = []
    for i in range(0, min(len(u), len(ACW_SC_KEY)), 2):
        try:
            val = int(u[i:i + 2], 16) ^ int(ACW_SC_KEY[i:i + 2], 16)
        except ValueError:
            return ""
        out.append(f"{val:02x}")
    return "".join(out)


class SiteError(Exception):
    """站点侧可展示错误。"""


class _RowTextParser(HTMLParser):
    """提取表格行与列表项文本，供积分日志解析。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[str] = []
        self._depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("tr", "li"):
            if self._depth == 0:
                self._buf = []
            self._depth += 1
        elif self._depth > 0 and tag in ("td", "th", "br"):
            self._buf.append(" | ")

    def handle_endtag(self, tag):
        if tag in ("tr", "li") and self._depth > 0:
            self._depth -= 1
            if self._depth == 0:
                text = re.sub(r"\s+", " ", "".join(self._buf)).strip(" |")
                if text:
                    self.rows.append(text)

    def handle_data(self, data):
        if self._depth > 0:
            self._buf.append(data)


def _headers(cookie: str = "", referer: str = "", ajax: bool = False) -> dict[str, str]:
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if cookie:
        headers["Cookie"] = cookie
    if referer:
        headers["Referer"] = referer
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    return headers


def _is_captcha_page(text: str) -> bool:
    """阿里云滑块验证页（_waf_is_mobile / sceneId / AliyunCaptcha），无法程序化通过。"""
    return any(marker in text for marker in CHALLENGE_MARKERS)


def _is_acw_challenge(text: str) -> bool:
    """阿里云 WAF JS 挑战页（acw_sc__v2）：含混淆 arg1 与重排表。"""
    return "var arg1='" in text and ARG1_RE.search(text) is not None


def _request(client: httpx.Client, path: str, cookie: str = "", referer: str = "",
             ajax: bool = False, method: str = "GET", data: dict | None = None) -> httpx.Response:
    """带 WAF 处理的请求：遇 acw_sc__v2 JS 挑战自动求解重试；滑块验证页原样返回由调用方处理。"""
    headers = _headers(cookie=cookie, referer=referer, ajax=ajax)
    if method == "POST":
        resp = client.post(BASE + path, data=data, headers=headers)
    else:
        resp = client.get(BASE + path, headers=headers)
    for _ in range(2):
        if not _is_acw_challenge(resp.text):
            break
        arg1_match = ARG1_RE.search(resp.text)
        if not arg1_match:
            break
        acw = _solve_acw_sc_v2(arg1_match.group(1))
        if not acw:
            break
        client.cookies.set(ACW_COOKIE_NAME, acw, domain="www.right.com.cn")
        if method == "POST":
            resp = client.post(BASE + path, data=data, headers=headers)
        else:
            resp = client.get(BASE + path, headers=headers)
    return resp


def _warmup(client: httpx.Client) -> None:
    """先访问论坛首页获取基础 Cookie，可显著降低登录页触发滑块验证的概率。"""
    try:
        client.get(BASE + FORUM_PAGE, headers=_headers())
    except httpx.HTTPError:
        pass


def _ensure_usable(text: str) -> None:
    if _is_captcha_page(text):
        raise SiteError("恩山触发安全验证（滑块），请稍后重试或更新 Cookie")
    if any(marker in text for marker in CAPTCHA_MARKERS):
        raise SiteError("恩山登录需要人机验证，请改用 Cookie 登录")
    if "论坛开启了游客访问" in text or "您尚未登录" in text:
        raise SiteError("恩山登录态已失效，请更新 Cookie 或账号密码")


def extract_hold(html: str | None) -> int | None:
    """从页面提取当前积分总数。"""
    if not html:
        return None
    match = EXT_CREDIT_RE.search(html) or CREDIT_RE.search(html)
    if not match:
        return None
    return int(match.group(1).replace(",", ""))


def _extract_formhash(html: str) -> str:
    match = FORMHASH_RE.search(html)
    if not match:
        raise SiteError("恩山登录页未获取到 formhash，可能被安全验证拦截，请改用 Cookie 登录")
    return match.group(1)


def _extract_loginhash(html: str) -> str:
    match = LOGINHASH_RE.search(html)
    return match.group(1) if match else ""


def _cookie_from_response(resp: httpx.Response) -> str:
    """从 Set-Cookie 收集 *_auth 及辅助 Cookie，组装为 Cookie 头。"""
    jar = {}
    for name, value in resp.cookies.items():
        if value:
            jar[name] = value
    for raw in resp.headers.get_list("set-cookie"):
        part = raw.split(";", 1)[0].strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if value:
            jar[name.strip()] = value.strip()
    if not any(name.endswith("_auth") for name in jar):
        return ""
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def _password_login(client: httpx.Client, username: str, password: str) -> str:
    _warmup(client)
    page = _request(client, LOGIN_PAGE, referer=BASE + FORUM_PAGE)
    _ensure_usable(page.text)
    formhash = _extract_formhash(page.text)
    loginhash = _extract_loginhash(page.text)
    submit_url = LOGIN_SUBMIT
    if loginhash:
        submit_url += "&loginhash=" + loginhash
    form = {
        "formhash": formhash,
        "referer": BASE + "/",
        "loginfield": "username",
        "username": username,
        "password": password,
        "questionid": "0",
        "answer": "",
        "cookietime": "2592000",
    }
    resp = _request(client, submit_url, referer=BASE + LOGIN_PAGE, ajax=True, method="POST", data=form)
    _ensure_usable(resp.text)
    cookie = _cookie_from_response(resp)
    if not cookie:
        if "密码错误" in resp.text or "用户名或密码错误" in resp.text:
            raise SiteError("恩山账号或密码错误，请检查凭据")
        if "多次登录" in resp.text or "登录失败次数" in resp.text:
            raise SiteError("恩山登录失败次数过多，请稍后重试或改用 Cookie")
        raise SiteError("恩山登录未返回有效 Cookie，请检查账号密码或改用 Cookie 登录")
    return cookie


def parse_credit_log(html: str, today: str) -> list[dict]:
    """解析积分日志，返回当天与登录相关的积分变动记录。"""
    parser = _RowTextParser()
    parser.feed(html)
    rows = parser.rows or [line.strip() for line in re.split(r"[\r\n]+", re.sub(r"<[^>]+>", " ", html)) if line.strip()]
    results = []
    for row in rows:
        if not DATE_RE.search(row) or not LOGIN_REASON_RE.search(row):
            continue
        if not ("今天" in row or "今日" in row or today.replace("-", "/") in row or today in row):
            continue
        delta = None
        for token in CREDIT_DELTA_RE.findall(row):
            value = float(token.replace("＋", "+").replace(" ", ""))
            if value > 0:
                delta = int(value) if value.is_integer() else value
                break
        if delta is None:
            continue
        results.append({"row": row[:240], "credit": delta})
    return results


def _fetch(client: httpx.Client, path: str, cookie: str, ajax: bool = False,
           optional: bool = False) -> str | None:
    """GET 页面；optional=True 时滑块验证页返回 None 而不是报错（积分日志页被 WAF 强拦时降级）。"""
    resp = _request(client, path, cookie=cookie, referer=BASE + FORUM_PAGE, ajax=ajax)
    if optional and _is_captcha_page(resp.text):
        return None
    _ensure_usable(resp.text)
    return resp.text


def resolve_cookie(client: httpx.Client, account: dict) -> tuple[str, str]:
    """返回 (cookie, 来源)；来源为 'cookie' 或 'login'。"""
    cookie = str(account.get("cookie") or "").strip()
    username = str(account.get("username") or "").strip()
    password = str(account.get("password") or "").strip()
    if cookie:
        # 已手填 Cookie：先校验登录态，失效时若有账号密码则自动重登
        forum = _fetch(client, FORUM_PAGE, cookie)
        uid = re.search(r"discuz_uid\s*=\s*['\"](\d+)['\"]", forum)
        if uid and uid.group(1) != "0":
            return cookie, "cookie"
        if username and password:
            new_cookie = _password_login(client, username, password)
            return new_cookie, "login"
        raise SiteError("恩山 Cookie 已失效，请更新 Cookie 或补充账号密码")
    if username and password:
        return _password_login(client, username, password), "login"
    raise SiteError("请先填写恩山账号密码或 Cookie（每日登录即送 1 积分）")


def test_connection(account: dict, client_factory: Callable[[], httpx.Client] | None = None) -> dict:
    factory = client_factory or (lambda: httpx.Client(timeout=15.0, follow_redirects=True))
    with factory() as client:
        cookie, _ = resolve_cookie(client, account)
        forum = _fetch(client, FORUM_PAGE, cookie)
        log_html = _fetch(client, CREDIT_LOG_PAGE, cookie, optional=True)
        hold = extract_hold(forum) or extract_hold(log_html or "")
        return {
            "site": "right_forum",
            "site_name": "恩山无线论坛",
            "message": "Cookie 有效，可读取积分日志（每日登录送 1 积分）",
            "hold_value": hold,
        }


def run_checkin(account: dict, client_factory: Callable[[], httpx.Client] | None = None,
                today: str | None = None) -> dict:
    factory = client_factory or (lambda: httpx.Client(timeout=15.0, follow_redirects=True))
    today = today or datetime.now().strftime("%Y-%m-%d")
    with factory() as client:
        cookie, via = resolve_cookie(client, account)
        forum = _fetch(client, FORUM_PAGE, cookie)
        log_html = _fetch(client, CREDIT_LOG_PAGE, cookie, optional=True)
        hold = extract_hold(forum) or extract_hold(log_html or "")
        rows = parse_credit_log(log_html, today) if log_html else []
        if rows:
            reward = max(int(r["credit"]) for r in rows)
            already = via != "login"
            return {
                "site": "right_forum",
                "site_name": "恩山无线论坛",
                "status": "今日已签到" if already else "签到成功",
                "message": f"今日登录已获得 {reward} 积分（积分日志已确认）",
                "reward": f"+{reward} 积分",
                "reward_value": reward,
                "reward_unit": "积分",
                "hold_value": hold,
                "credit_log": rows[0]["row"],
            }
        if via == "login":
            # 刚完成登录：登录即送积分；积分日志可能被 WAF 拦截或异步写入，短暂等待后重试几次
            rows = []
            for _ in range(3):
                time.sleep(1.2)
                log_html = _fetch(client, CREDIT_LOG_PAGE, cookie, optional=True)
                rows = parse_credit_log(log_html, today) if log_html else []
                if rows:
                    break
            if rows:
                reward = max(int(r["credit"]) for r in rows)
                return {
                    "site": "right_forum",
                    "site_name": "恩山无线论坛",
                    "status": "签到成功",
                    "message": f"登录成功，今日获得 {reward} 积分",
                    "reward": f"+{reward} 积分",
                    "reward_value": reward,
                    "reward_unit": "积分",
                    "hold_value": extract_hold(log_html) or hold,
                    "credit_log": rows[0]["row"],
                }
            return {
                "site": "right_forum",
                "site_name": "恩山无线论坛",
                "status": "执行成功",
                "message": "登录成功（每日登录送 1 积分），积分日志暂无法读取（站点安全验证），请稍后到论坛查看",
                "reward": "+1 积分",
                "reward_value": 1,
                "reward_unit": "积分",
                "hold_value": hold,
                "credit_log": "",
            }
        return {
            "site": "right_forum",
            "site_name": "恩山无线论坛",
            "status": "今日已签到",
            "message": "Cookie 有效，但积分日志暂无今日登录 +1 记录（每日登录送 1 积分）",
            "reward": "-",
            "reward_value": 0,
            "reward_unit": "积分",
            "hold_value": hold,
            "credit_log": "",
        }
