"""
通用站点规则引擎 —— 用配置描述站点，不写代码。

设计目标
========
新增一个 PT 站点 = 往 sites 表写一段 JSON 规则，不改任何 Python 代码。

两种站点形态
-----------
1. **json 型**（有开放 API，如 M-Team / Rousi）
   规则描述：请求方法、URL 模板、参数、认证头、响应字段路径。

2. **html 型**（NexusPHP 等网页站，如 PTT）
   规则描述：搜索 URL、表格选择器、各字段在行内的选择器。

规则示例（html 型 / PTT）
------------------------
{
  "kind": "html",
  "search": {
    "url": "{base}/torrents.php",
    "params": {"search": "{keyword}", "page": "{page}"}
  },
  "auth": {"cookie": true},
  "list": {
    "row": "table#torrenttable tr",
    "require": "a[href*='download.php?id=']"
  },
  "fields": {
    "torrent_id": {"regex": r"details\\.php\\?id=(\\d+)"},
    "title":      {"sel": "a[href*='details.php?id=']", "attr": "text"},
    "download":   {"sel": "a[href*='download.php']", "attr": "href"},
    "size":       {"sel": "td:nth-of-type(11)", "attr": "text", "parse": "size"},
    "seeders":    {"sel": "td:nth-of-type(12)", "attr": "text", "parse": "int"},
    "leechers":   {"sel": "td:nth-of-type(13)", "attr": "text", "parse": "int"},
    "completed":  {"sel": "td:nth-of-type(14)", "attr": "text", "parse": "int"}
  },
  "download": {"from_field": "download"}
}

规则示例（json 型 / Rousi）
---------------------------
{
  "kind": "json",
  "search": {
    "url": "https://{host}/api/v1/torrents",
    "method": "GET",
    "params": {"keyword": "{keyword}", "page": "{page}", "page_size": 30},
    "headers": {"Authorization": "Bearer {apikey}", "Accept": "application/json"}
  },
  "auth": {"apikey": true},
  "list": {"path": "data.torrents"},
  "fields": {
    "torrent_id": {"path": "id"},
    "title":      {"path": "title"},
    "size":       {"path": "size", "parse": "int"},
    "seeders":    {"path": "seeders", "parse": "int"}
  },
  "download": {
    "url": "https://{host}/api/v1/torrents/{torrent_id}",
    "method": "GET",
    "headers": {"Authorization": "Bearer {apikey}"},
    "path": "data.download_url"
  }
}

字段取值方式（fields 每项支持）
------------------------------
- sel + attr    : HTML 选择器（bs4 CSS）+ 取 text/html/href/src/属性名
- path          : JSON 路径（点号分隔，支持 a.b.c）
- regex         : 对整行 HTML/文本做正则，group(1)
- const         : 固定值
- parse         : 后处理 —— int / size / float / text

模板变量
--------
{base}       站点 URL（去尾斜杠）
{host}       主机名（含端口）
{keyword}    搜索关键词（URL 编码由引擎负责）
{page}       页码
{apikey}     站点 API Key（已解密）
{cookie}     站点 Cookie（已解密）
{torrent_id} 种子 ID（仅 download 段可用）
"""

import gzip
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# 统一输出结构（与现有 mteam/rousi 完全一致的字段名，调用方零改动）
_ROW_TEMPLATE = {
    "site_id": None,
    "site_name": "",
    "adapter": "",
    "torrent_id": "",
    "title": "",
    "description": "",
    "size": 0,
    "seeders": 0,
    "leechers": 0,
    "completed": 0,
    "category": "",
    "category_name": "",
    "created_at": "",
    "promotion": None,
    "discount_label": "",
    "free": False,
    "downloadvolumefactor": 1.0,
    "uploadvolumefactor": 1.0,
    "page_url": "",
    "download_url": "",
    "raw": None,
}


# ---------------------------------------------------------------------------
# 从 Cookie 里提取 NexusPHP 凭据
# ---------------------------------------------------------------------------

# NexusPHP 系站点把用户 ID 放在 c_secure_uid，值可能是 base64 或明文
_COOKIE_UID_KEYS = ("c_secure_uid", "uid", "userid")
# passkey 在页面里的常见形式
_PASSKEY_PATTERNS = (
    r"passkey=([a-fA-F0-9]{16,64})",
    r"passkey['\"]?\s*[:=]\s*['\"]([a-fA-F0-9]{16,64})",
)


def cookie_get(cookie: str, key: str) -> str:
    """从 'a=1; b=2' 形式的 Cookie 里取某个键。"""
    for part in str(cookie or "").split(";"):
        part = part.strip()
        if part.startswith(key + "="):
            return part.split("=", 1)[1].strip()
    return ""


def cookie_uid(cookie: str) -> str:
    """
    取用户 ID。

    NexusPHP 的 c_secure_uid 常见是 base64（如 MTA5Mzg3 → 109387），
    也有的站直接存明文。两种都处理。
    """
    import base64 as _b64

    for key in _COOKIE_UID_KEYS:
        raw = cookie_get(cookie, key)
        if not raw:
            continue
        # 先试 base64
        try:
            decoded = _b64.b64decode(raw, validate=True).decode("ascii").strip()
            if decoded.isdigit():
                return decoded
        except Exception:
            pass
        # 再试明文
        if raw.isdigit():
            return raw
        # 兜底：base64 解码不校验
        try:
            decoded = _b64.b64decode(raw + "===").decode("ascii").strip()
            if decoded.isdigit():
                return decoded
        except Exception:
            pass
    return ""


def extract_passkey(text: str) -> str:
    """从页面/响应里提取 passkey。"""
    for pat in _PASSKEY_PATTERNS:
        m = re.search(pat, str(text or ""))
        if m:
            return m.group(1)
    return ""


# ---------------------------------------------------------------------------
# 后处理：字段值转换
# ---------------------------------------------------------------------------

_SIZE_UNITS = {
    "B": 1,
    "KB": 1024,
    "MB": 1024 ** 2,
    "GB": 1024 ** 3,
    "TB": 1024 ** 4,
    "PB": 1024 ** 5,
    "K": 1024,
    "M": 1024 ** 2,
    "G": 1024 ** 3,
    "T": 1024 ** 4,
}


def parse_size(text: Any) -> int:
    """'44.73 GB' → 48030322416（字节）。无法识别返回 0。"""
    s = str(text or "").strip().replace(",", "")
    if not s:
        return 0
    # 纯数字直接返回
    if s.isdigit():
        return int(s)
    m = re.search(r"([\d.]+)\s*([KMGTP]?B?)\b", s, re.I)
    if not m:
        return 0
    try:
        num = float(m.group(1))
    except ValueError:
        return 0
    unit = (m.group(2) or "").upper()
    if not unit:
        return int(num)
    # 补全单位：G → GB, K → KB
    if unit not in _SIZE_UNITS and unit + "B" in _SIZE_UNITS:
        unit = unit + "B"
    factor = _SIZE_UNITS.get(unit)
    if factor is None:
        return int(num)
    return int(num * factor)


def parse_int(text: Any) -> int:
    """'1,234' → 1234；'1小时' → 1；无法识别返回 0。"""
    s = str(text or "").strip().replace(",", "")
    m = re.search(r"-?\d+", s)
    return int(m.group()) if m else 0


def parse_float(text: Any) -> float:
    s = str(text or "").strip().replace(",", "")
    m = re.search(r"-?[\d.]+", s)
    try:
        return float(m.group()) if m else 0.0
    except ValueError:
        return 0.0


_PARSERS = {
    "int": parse_int,
    "size": parse_size,
    "float": parse_float,
    "text": lambda v: str(v or "").strip(),
}


def _apply_parse(value: Any, how: Optional[str]) -> Any:
    if not how:
        return value
    fn = _PARSERS.get(str(how).lower())
    if fn is None:
        return value
    try:
        return fn(value)
    except Exception:
        return value


# ---------------------------------------------------------------------------
# 模板变量替换
# ---------------------------------------------------------------------------


def _render(tpl: Any, ctx: Dict[str, Any], *, urlencode: bool = False) -> Any:
    """
    把 {var} 替换成 ctx 里的值。

    urlencode=True 时对替换进去的值做 URL 编码（用于 query 参数）。
    """
    if not isinstance(tpl, str):
        return tpl

    def repl(m):
        key = m.group(1)
        if key not in ctx:
            return m.group(0)
        val = ctx[key]
        if val is None:
            return ""
        s = str(val)
        return urllib.parse.quote(s, safe="") if urlencode else s

    return re.sub(r"\{(\w+)\}", repl, tpl)


def _render_params(params: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, str]:
    """渲染 query 参数字典，值做 URL 编码。"""
    out = {}
    for k, v in (params or {}).items():
        rendered = _render(v, ctx, urlencode=True)
        if rendered in (None, ""):
            continue
        out[k] = str(rendered)
    return out


# ---------------------------------------------------------------------------
# HTTP 抓取（支持 gzip / 代理 / cookie）
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止自动跟随重定向（沿用 sites.py 的既有理由：M-Team 会 302 到 google）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
    proxy: str = "",
    allow_redirect: bool = True,
) -> Tuple[Optional[str], str]:
    """
    发请求，返回 (body_text, error)。

    自动处理 gzip；不解析 JSON（由调用方决定怎么用）。
    """
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())

    handlers = []
    if not allow_redirect:
        handlers.append(_NoRedirect())
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers) if handlers else urllib.request.build_opener()

    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc:
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            return raw.decode("utf-8", "replace"), ""
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            loc = (e.headers.get("Location") or "") if e.headers else ""
            return None, "HTTP %s 重定向到 %s（未跟随）" % (e.code, loc[:120])
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if "<html" in detail.lower():
            detail = "HTML 错误页（非 JSON 响应）"
        return None, "HTTP %s %s" % (e.code, detail.strip())
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------------------
# JSON 取值：a.b.c 路径
# ---------------------------------------------------------------------------


def json_path(data: Any, path: str, default: Any = None) -> Any:
    """按 'a.b.c' 从 dict 取值，任一层缺失返回 default。"""
    if not path:
        return data
    cur = data
    for seg in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(seg)
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return default
        else:
            return default
        if cur is None:
            return default
    return cur


# ---------------------------------------------------------------------------
# HTML 取值
# ---------------------------------------------------------------------------


def _html_value(node, spec: Dict[str, Any]) -> Any:
    """从一个 bs4 节点按 spec 取值。"""
    # 1) 正则（在节点内部查找，匹配链接/属性/文本）
    if "regex" in spec:
        pat = spec["regex"]
        on = spec.get("on")
        if on == "html":
            target = str(node)
        elif on == "href":
            # 把所有子元素的 href 拼起来再匹配（种子 ID 常在链接里）
            hrefs = " ".join(
                str(a.get("href") or "") for a in node.find_all(href=True)
            )
            target = hrefs or str(node)
        else:
            # 默认：先试所有 href，再试全文（避免 bs4 把属性从文本里剥掉）
            hrefs = " ".join(str(a.get("href") or "") for a in node.find_all(href=True))
            target = (hrefs + " " + node.get_text(" ", strip=True)).strip()
        m = re.search(pat, target)
        if not m:
            return spec.get("default", "")
        return m.group(1) if m.groups() else m.group(0)

    # 2) 直接子元素定位（bs4 不支持 :scope，用 nth_child 自己算）
    #    用法：{"child": 6}  取第 6 个直接子元素（1 起）
    if "child" in spec:
        idx = int(spec["child"])
        children = [c for c in node.children if getattr(c, "name", None)]
        if idx < 1 or idx > len(children):
            return spec.get("default", "")
        node = children[idx - 1]
    else:
        # 3) CSS 选择器
        sel = spec.get("sel")
        if sel:
            found = node.select_one(sel) if hasattr(node, "select_one") else None
            if found is None:
                return spec.get("default", "")
            node = found

    # 4) 取属性
    attr = spec.get("attr", "text")
    if attr == "text":
        return node.get_text(" ", strip=True)
    if attr == "html":
        return str(node)
    return node.get(attr) or spec.get("default", "")


# ---------------------------------------------------------------------------
# 规则执行
# ---------------------------------------------------------------------------


class RuleEngine:
    """按站点规则执行搜索与取种。"""

    def __init__(self, site: Dict[str, Any], rule: Dict[str, Any], proxy: str = ""):
        self.site = site or {}
        self.rule = rule or {}
        self.proxy = proxy or ""
        self.timeout = self._timeout()

    def _timeout(self) -> int:
        try:
            raw = self.site.get("timeout")
            val = int(float(raw)) if raw not in (None, "", 0, "0") else 30
        except (TypeError, ValueError):
            val = 30
        return max(5, min(60, val))

    # -- 上下文 -------------------------------------------------------------

    def _ctx(self, **extra) -> Dict[str, Any]:
        base = str(self.site.get("url") or self.site.get("domain") or "").rstrip("/")
        if base and not base.startswith("http"):
            base = "https://" + base
        host = base.split("://", 1)[-1].split("/")[0] if base else ""
        ctx = {
            "base": base,
            "host": host,
            "domain": str(self.site.get("domain") or ""),
            "name": str(self.site.get("name") or ""),
            "apikey": str(self.site.get("apikey") or ""),
            "cookie": str(self.site.get("cookie") or ""),
            "token": str(self.site.get("token") or ""),
            "ua": str(self.site.get("ua") or UA),
        }
        ctx.update(extra)
        return ctx

    def _headers(self, spec_headers: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, str]:
        """渲染请求头；cookie/apikey 由 auth 声明自动注入。"""
        out = {"User-Agent": ctx.get("ua") or UA}
        auth = self.rule.get("auth") or {}
        if auth.get("cookie") and ctx.get("cookie"):
            out["Cookie"] = ctx["cookie"]
        if auth.get("apikey") and ctx.get("apikey"):
            # 默认用 x-api-key；可用 auth.header 改
            out[auth.get("header") or "x-api-key"] = ctx["apikey"]
        for k, v in (spec_headers or {}).items():
            out[k] = str(_render(v, ctx))
        return out

    # -- 搜索 ---------------------------------------------------------------

    def search(self, keyword: str, page: int = 0) -> Tuple[List[Dict[str, Any]], str]:
        name = self.site.get("name") or "站点"
        search_spec = self.rule.get("search") or {}
        if not search_spec:
            return [], "%s 规则缺少 search 段" % name

        # 认证前置检查
        auth = self.rule.get("auth") or {}
        if auth.get("apikey") and not self.site.get("apikey"):
            return [], "%s 未配置 API Key，无法搜索" % name
        if auth.get("cookie") and not self.site.get("cookie"):
            return [], "%s 未配置 Cookie，无法搜索" % name

        kind = str(self.rule.get("kind") or "html").lower()
        # page 起始值：有的站 0 起，有的 1 起
        page_val = page + int(search_spec.get("page_start", 0) if kind == "json" else 0)
        ctx = self._ctx(keyword=keyword, page=page_val)

        url = _render(search_spec.get("url") or "", ctx)
        if not url:
            return [], "%s 规则缺少 search.url" % name

        params = _render_params(search_spec.get("params") or {}, ctx)
        if params:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

        method = str(search_spec.get("method") or "GET").upper()
        headers = self._headers(search_spec.get("headers") or {}, ctx)
        payload = search_spec.get("body")
        if isinstance(payload, dict):
            payload = json.loads(_render(json.dumps(payload, ensure_ascii=False), ctx))

        body, err = fetch(
            url, headers=headers, method=method, payload=payload,
            timeout=self.timeout, proxy=self.proxy,
            allow_redirect=bool(search_spec.get("allow_redirect", kind == "json" and False)),
        )
        if body is None:
            return [], "%s 搜索失败：%s" % (name, err or "无响应")

        try:
            rows = self._extract_rows(body, kind)
        except Exception as e:
            logger.exception("%s 解析异常", name)
            return [], "%s 解析失败：%s: %s" % (name, type(e).__name__, e)

        if not rows:
            return [], "%s 未命中" % name
        return rows, "%s 命中 %d 条" % (name, len(rows))

    def _extract_rows(self, body: str, kind: str) -> List[Dict[str, Any]]:
        if kind == "json":
            return self._rows_from_json(body)
        return self._rows_from_html(body)

    def _rows_from_json(self, body: str) -> List[Dict[str, Any]]:
        try:
            data = json.loads(body)
        except Exception as e:
            raise ValueError("响应不是合法 JSON（可能是 HTML 错误页）: %s" % e)

        list_path = (self.rule.get("list") or {}).get("path") or ""
        items = json_path(data, list_path, default=[])
        if isinstance(items, dict):
            items = list(items.values())
        if not isinstance(items, list):
            return []

        fields = self.rule.get("fields") or {}
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            out.append(self._build_row(item, fields, item, kind="json"))
        return out

    def _rows_from_html(self, body: str) -> List[Dict[str, Any]]:
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            raise RuntimeError("缺少 beautifulsoup4，无法解析 HTML 站点")

        soup = BeautifulSoup(body, "html.parser")
        list_spec = self.rule.get("list") or {}
        row_sel = list_spec.get("row")
        if not row_sel:
            raise ValueError("规则缺少 list.row 选择器")

        nodes = soup.select(row_sel)
        require = list_spec.get("require")
        if require:
            nodes = [n for n in nodes if n.select_one(require)]

        # 直接子元素数量过滤：排除表格内嵌套子表的行
        #   用法 "min_td": 12 —— 行必须有 >=12 个直接子 td 才算数据行
        min_td = list_spec.get("min_td")
        if min_td:
            want = int(min_td)
            nodes = [
                n for n in nodes
                if len([c for c in n.children if getattr(c, "name", None) == "td"]) >= want
            ]

        fields = self.rule.get("fields") or {}
        out = []
        seen = set()
        for node in nodes:
            row = self._build_row(node, fields, node, kind="html")
            # 至少要有个 torrent_id 或标题，否则是空行/表头
            if not row.get("torrent_id") and not row.get("title"):
                continue
            # 去重：同一 torrent_id 只保留第一条（避免嵌套表造成的重复）
            tid = str(row.get("torrent_id") or "")
            if tid:
                if tid in seen:
                    continue
                seen.add(tid)
            out.append(row)
        return out

    def _build_row(
        self, item: Any, fields: Dict[str, Any], raw: Any, kind: str
    ) -> Dict[str, Any]:
        row = dict(_ROW_TEMPLATE)
        row["site_id"] = self.site.get("id")
        row["site_name"] = self.site.get("name") or ""
        row["adapter"] = self.rule.get("_adapter") or self.site.get("adapter") or ""
        row["raw"] = raw

        for field, spec in (fields or {}).items():
            if not isinstance(spec, dict):
                # 简写：field: "路径或选择器"
                spec = {"path": spec} if kind == "json" else {"sel": spec}
            try:
                if "const" in spec:
                    val = spec["const"]
                elif kind == "json":
                    val = json_path(item, spec.get("path") or "", default=spec.get("default", ""))
                else:
                    val = _html_value(item, spec)
                val = _apply_parse(val, spec.get("parse"))
            except Exception:
                val = spec.get("default", "" if kind == "html" else None)
            row[field] = val

        # 补默认字段
        if not row.get("page_url") and row.get("torrent_id"):
            base = self._ctx().get("base") or ""
            tpl = (self.rule.get("page_url") or "").strip()
            if tpl:
                row["page_url"] = _render(tpl, self._ctx(torrent_id=row["torrent_id"]))
            elif base:
                row["page_url"] = "%s/details.php?id=%s" % (base, row["torrent_id"])

        # size 保证是 int
        try:
            row["size"] = int(row.get("size") or 0)
        except (TypeError, ValueError):
            row["size"] = 0

        for k in ("seeders", "leechers", "completed"):
            try:
                row[k] = int(row.get(k) or 0)
            except (TypeError, ValueError):
                row[k] = 0

        return row

    # -- 下载 ---------------------------------------------------------------

    def download_url(self, torrent_id: str) -> Tuple[str, str]:
        name = self.site.get("name") or "站点"
        dl = self.rule.get("download") or {}
        if not dl:
            return "", "%s 规则缺少 download 段" % name

        ctx = self._ctx(torrent_id=torrent_id)

        # 情况 1：搜索结果里已带完整下载链接，但调用方只给了 torrent_id。
        # 此时重新走一次搜索拿该行（代价小，且能拿到 passkey 上下文）。
        if dl.get("from_search") or self.rule.get("download_from_field"):
            field = dl.get("from_search") or self.rule.get("download_from_field")
            rows, err = self.search(str(self.site.get("last_keyword") or ""), 0)
            for r in rows:
                if str(r.get("torrent_id")) == str(torrent_id):
                    link = str(r.get(field) or r.get("download_url") or "")
                    if link:
                        return self._absolutize(link), ""
            return "", "%s 未在搜索结果中找到该种子" % name

        # 情况 2：自己拼链接。模板里可用 {passkey} {uid}，引擎自动补。
        url_tpl = dl.get("url") or ""
        if not url_tpl:
            return "", "%s 规则缺少 download.url" % name

        # 需要 passkey/uid 时，先抓一次搜索页把它们捞出来
        needs_pk = "{passkey}" in url_tpl
        needs_uid = "{uid}" in url_tpl
        if needs_pk or needs_uid:
            pk, uid = self._resolve_credentials(needs_pk, needs_uid)
            ctx["passkey"] = pk
            ctx["uid"] = uid
            if needs_pk and not pk:
                return "", "%s 未能从页面提取 passkey" % name
            if needs_uid and not uid:
                return "", "%s 未能从 Cookie 解析 uid" % name

        url = _render(url_tpl, ctx)
        params = _render_params(dl.get("params") or {}, ctx)
        if params:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

        # 纯拼链接（不需要请求）—— html 站的典型情况
        if dl.get("direct") or not (dl.get("path") or dl.get("sel") or dl.get("raw")):
            return self._absolutize(url), ""

        method = str(dl.get("method") or "GET").upper()
        headers = self._headers(dl.get("headers") or {}, ctx)
        payload = dl.get("body")
        if isinstance(payload, dict):
            payload = json.loads(_render(json.dumps(payload, ensure_ascii=False), ctx))

        body, err = fetch(
            url, headers=headers, method=method, payload=payload,
            timeout=self.timeout, proxy=self.proxy,
            allow_redirect=bool(dl.get("allow_redirect", False)),
        )
        if body is None:
            return "", err or "取下载地址失败"

        # 响应本身就是链接
        if dl.get("raw"):
            return body.strip(), ""

        # 从 JSON 取
        path = dl.get("path")
        if path:
            try:
                data = json.loads(body)
            except Exception:
                return "", "响应不是合法 JSON"
            val = json_path(data, path, default="")
            if not val:
                return "", "响应里没有 %s" % path
            return str(val), ""

        # 从 HTML 取
        sel = dl.get("sel")
        if sel:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(body, "html.parser")
            node = soup.select_one(sel)
            if node is None:
                return "", "页面里没有匹配 %s 的元素" % sel
            attr = dl.get("attr", "href")
            return (node.get(attr) or node.get_text(strip=True)), ""

        return "", "download 规则不完整"

    def _absolutize(self, link: str) -> str:
        """把相对链接补成绝对地址。"""
        s = str(link or "").strip()
        if not s:
            return ""
        if s.startswith(("http://", "https://")):
            return s
        base = self._ctx().get("base") or ""
        if s.startswith("/"):
            return base + s
        return base + "/" + s

    def _resolve_credentials(self, need_pk: bool, need_uid: bool) -> Tuple[str, str]:
        """
        获取 passkey 与 uid。

        uid 从 Cookie 解；passkey 从搜索页正文里正则提取。
        优先用规则里显式配置的常量，避免每次都抓页面。
        """
        dl = self.rule.get("download") or {}
        pk = str(dl.get("passkey") or "")
        uid = str(dl.get("uid") or "")

        cookie = str(self.site.get("cookie") or "")
        if need_uid and not uid:
            uid = cookie_uid(cookie)
        if need_pk and not pk:
            # 抓一次搜索页（空关键词也能出结果列表）
            pk = self._fetch_passkey()
        return pk, uid

    def _fetch_passkey(self) -> str:
        """请求一次列表页，从正文里提取 passkey。"""
        search_spec = self.rule.get("search") or {}
        ctx = self._ctx(keyword="", page=0)
        url = _render(search_spec.get("url") or "", ctx)
        if not url:
            return ""
        params = _render_params(search_spec.get("params") or {}, ctx)
        if params:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        headers = self._headers(search_spec.get("headers") or {}, ctx)
        body, err = fetch(url, headers=headers, timeout=self.timeout, proxy=self.proxy)
        if not body:
            logger.info("提取 passkey 失败：%s", err)
            return ""
        return extract_passkey(body)


# ---------------------------------------------------------------------------
# 对外便捷函数
# ---------------------------------------------------------------------------


def rule_for(site: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    从站点配置里取出规则。

    约定：规则存在 sites 表的 `rule_json` 列；若该列为空，
    则尝试从 `note` 列解析（兼容早期手工填写的做法）。
    """
    for key in ("rule_json", "rule", "note"):
        raw = site.get(key)
        if not raw:
            continue
        if isinstance(raw, dict):
            return raw
        s = str(raw).strip()
        if not s.startswith("{"):
            continue
        try:
            rule = json.loads(s)
        except Exception:
            continue
        if isinstance(rule, dict) and (rule.get("search") or rule.get("kind")):
            rule.setdefault("_adapter", str(site.get("adapter") or "rule"))
            return rule
    return None


def has_rule(site: Dict[str, Any]) -> bool:
    return rule_for(site) is not None


def search_by_rule(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    rule = rule_for(site)
    if not rule:
        return [], "%s 未配置站点规则" % (site.get("name") or "站点")
    return RuleEngine(site, rule, proxy).search(keyword, page)


def browse_by_rule(
    site: Dict[str, Any],
    kind: str = "all",
    keyword: str = "",
    page: int = 1,
    labels: Optional[List[str]] = None,
    proxy: str = "",
    ai_only: bool = False,
    cnsub_only: bool = False,
    res4k: bool = False,
) -> Dict[str, Any]:
    """
    规则型站点的「浏览最新」：复用规则里的 browse 段；
    没单独配 browse 时退回 search 段（空关键词即最新列表）。
    """
    name = str(site.get("name") or "站点")
    rule = rule_for(site)
    if not rule:
        return {"rows": [], "note": "%s 未配置站点规则" % name, "has_more": False}
    spec = rule.get("browse") or rule.get("search") or {}
    if not spec:
        return {"rows": [], "note": "%s 规则缺少浏览配置" % name, "has_more": False}
    use = dict(rule)
    use["search"] = spec
    try:
        rows, note = RuleEngine(site, use, proxy).search(keyword or "", max(0, int(page or 1) - 1))
    except Exception as e:
        logger.warning("%s 规则浏览异常：%s", name, e)
        return {
            "rows": [],
            "note": "%s 浏览异常：%s" % (name, str(e)[:120]),
            "has_more": False,
        }
    if not rows:
        return {"rows": [], "note": note, "has_more": False}
    try:
        size = int(spec.get("page_size") or rule.get("page_size") or 30)
    except (TypeError, ValueError):
        size = 30
    return {
        "rows": rows,
        "note": "%s 最新 %d 条" % (name, len(rows)),
        "has_more": len(rows) >= max(1, size),
    }


def download_by_rule(
    site: Dict[str, Any], torrent_id: str, proxy: str = ""
) -> Tuple[str, str]:
    rule = rule_for(site)
    if not rule:
        return "", "%s 未配置站点规则" % (site.get("name") or "站点")
    return RuleEngine(site, rule, proxy).download_url(torrent_id)
