"""外部 BT / 资源库接口（照原插件 avhelper/btsources.py 移植）。

两条**通用标准协议**，不写任何易失效的站点爬虫：

1. ``protocol == "json"``：极简 HTTP JSON API —— 站点/自建网关返回一个列表或
   ``items`` / ``results`` / ``data`` / ``torrents`` / ``magnets`` 里的列表；
   字段名宽容映射（见 :func:`map_json_item`）。
2. ``protocol == "torznab"``：标准 Torznab（Jackett / Prowlarr / Bitmagnet 等都实现），
   解析 RSS ``<channel>/<item>`` 与 ``<torznab:attr>``。

安全与运行约束（与上游一致）：

* 只允许 ``http(s)://`` 且带合法主机名的地址（``file://`` / ``ftp://`` / 裸路径一律拒绝）；
* 响应正文限读 :data:`MAX_RESPONSE_BYTES`，超限直接放弃；
* XML **显式拒绝**含 ``<!DOCTYPE`` / ``<!ENTITY`` 的正文（防 XXE），再用标准库解析；
* 密钥只走请求头（JSON 协议）或标准查询参数（Torznab 要求 ``apikey=``），
  **任何日志 / 返回消息都不含密钥原文**（见 :func:`_scrub_text` / :func:`_scrub_url`）。

:return: 中间结构 ``{title, _enclosure, hash, size, seeders, pubdate, page_url, cnsub, uncensored}``，
         由调用方（``search.py``）转成候选。
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import logging

logger = logging.getLogger(__name__)

#: 外部 BT 源在 kv 表里的键
BT_SOURCES_KEY = "bt_sources"

PROTOCOL_JSON = "json"
PROTOCOL_TORZNAB = "torznab"
PROTOCOLS = (PROTOCOL_JSON, PROTOCOL_TORZNAB)
PROTOCOL_LABELS = {PROTOCOL_JSON: "JSON API", PROTOCOL_TORZNAB: "Torznab"}

#: 单次请求超时（秒）
TIMEOUT = 10
#: 响应正文上限（2 MB）：外部源不受我们控制，必须限读
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
#: 连通性测试用的默认关键词
DEFAULT_TEST_KEYWORD = "SSIS-001"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

#: JSON 响应里可能装列表的键（顺序即尝试顺序）
_LIST_KEYS = ("items", "results", "data", "torrents", "magnets")

#: 出现这两种声明一律拒绝解析（XXE / 实体扩展攻击的入口）
_XML_FORBIDDEN = re.compile(r"<!\s*(doctype|entity)", re.I)

_SIZE_UNITS = {
    "b": 1,
    "kb": 1024,
    "kib": 1024,
    "mb": 1024**2,
    "mib": 1024**2,
    "gb": 1024**3,
    "gib": 1024**3,
    "tb": 1024**4,
    "tib": 1024**4,
}
_SIZE_TEXT = re.compile(r"([\d.]+)\s*([a-zA-Z]{1,3})")
_HASH40 = re.compile(r"^[0-9a-fA-F]{40}$")
_BTIH = re.compile(r"urn:btih:([0-9a-fA-F]{40})", re.I)
_SECRET_QUERY = re.compile(r"((?:api_?key|apikey|passkey|token)=)[^&\s'\"<>]+", re.I)


# ---------------------------------------------------------------- 脱敏


def _scrub_text(value: Any) -> str:
    """把要进日志/返回消息的文本里的 ``apikey=…`` 抹成 ``apikey=***``。"""
    return _SECRET_QUERY.sub(r"\1***", str(value or ""))


def _scrub_url(url: Any) -> str:
    """日志里展示的地址：去掉查询串里的密钥。"""
    return _scrub_text(url)


def pick_bool(value: Any, default: bool = False) -> bool:
    """宽容布尔：``"0"/"false"/"no"/"off"/""`` 算 False，其余按真假。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("", "0", "false", "no", "off", "n", "f"):
        return False
    if text in ("1", "true", "yes", "on", "y", "t"):
        return True
    return bool(value)


# ---------------------------------------------------------------- 地址校验


def valid_url(url: Any) -> bool:
    """地址是否可用：仅 ``http(s)://``，且必须有主机名。

    ``file:///etc/passwd``、``ftp://x``、裸路径、只有 scheme 的空地址一律不合法 ——
    外部源地址是用户可填的自由文本，不能让它变成读本地文件或任意协议调用的入口。
    """
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    return bool(parts.hostname)


def host_of(url: Any) -> str:
    """取裸主机名（限流按它记账）；取不到回空串。"""
    try:
        return str(urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 配置归一


def protocol_of(source: Dict[str, Any]) -> str:
    """取有效协议：Torznab 系（jackett/prowlarr/torznab/newznab）走 XML，其余走 JSON。

    ``core.bt_sources`` 允许 6 种协议名，但底层只有两种**协议形态**：
    Jackett / Prowlarr / Torznab / Newznab 输出的都是标准 Torznab XML，
    ``bt`` / ``api`` 是通用 JSON 接口。这里做唯一一次映射，
    之后所有代码只认 ``json`` / ``torznab``。
    """
    raw = str(source.get("protocol") or "").strip().lower()
    if raw in ("jackett", "prowlarr", "torznab", "newznab"):
        return PROTOCOL_TORZNAB
    return PROTOCOL_JSON


def load_sources(store: Any) -> List[Dict[str, Any]]:
    """从 kv 读出外部源（读取失败当没配置）。"""
    if store is None:
        return []
    from ..core import bt_sources as core

    try:
        raw = store.kv_get(BT_SOURCES_KEY, None)
    except Exception as error:  # 旁路功能，绝不打断主流程
        logger.error(f"读取外部 BT 源配置失败：{_scrub_text(error)}")
        return []
    return core.normalize_sources(raw)


def enabled_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只留启用的源，按 ``priority`` 升序（同优先级保持配置顺序）。"""
    rows = [item for item in (sources or []) if isinstance(item, dict) and item.get("enabled", True)]
    return sorted(rows, key=lambda item: _as_int(item.get("priority"), 999))


# ---------------------------------------------------------------- 字段换算


def parse_size(value: Any) -> int:
    """大小归一成**字节整数**。

    兼容：字节整数 / 浮点、``"4.8 GB"`` / ``"850 MB"`` 这类带单位字符串、纯数字字符串。
    认不出来（或负数）回 ``0``（界面显示 ``—``，不会编造体积）。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if not text:
        return 0
    bare = text.replace(",", "").replace(" ", "")
    if bare.isdigit():
        return int(bare)
    match = _SIZE_TEXT.search(text.replace(",", ""))
    if not match:
        return 0
    try:
        number = float(match.group(1))
    except ValueError:
        return 0
    unit = (match.group(2) or "b").lower()
    factor = _SIZE_UNITS.get(unit)
    if factor is None:
        # 单位认不出时按裸数字处理（很多接口直接给字节数但写成字符串）
        factor = 1
    return max(0, int(number * factor))


def size_bytes_of(item: Dict[str, Any]) -> int:
    """一条记录的体积：``size`` 优先，其次 ``size_mb``（单数 MB 写的接口）。"""
    if not isinstance(item, dict):
        return 0
    if item.get("size") not in (None, ""):
        return parse_size(item.get("size"))
    try:
        return max(0, int(float(item.get("size_mb") or 0) * 1024 * 1024))
    except (TypeError, ValueError):
        return 0


def extract_hash(item: Dict[str, Any]) -> str:
    """从记录里取 40 位 info hash（``hash`` / ``info_hash`` / 磁力里的 ``btih:``）。"""
    if not isinstance(item, dict):
        return ""
    for key in ("hash", "info_hash", "infoHash", "infohash"):
        value = str(item.get(key) or "").strip()
        if _HASH40.match(value):
            return value.lower()
    for key in ("magnet", "enclosure", "download_url", "url", "link", "magneturl"):
        found = _BTIH.search(str(item.get(key) or ""))
        if found:
            return found.group(1).lower()
    return ""


def first_text(item: Dict[str, Any], *keys: str) -> str:
    """按顺序取第一个非空文本字段。"""
    for key in keys:
        value = item.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


# ---------------------------------------------------------------- 协议一：JSON

_JSON_PLACEHOLDERS = ("{keyword}", "{q}")


def build_json_url(source: Dict[str, Any], keyword: str) -> str:
    """JSON 协议的请求地址。

    * URL 里有 ``{keyword}`` / ``{q}`` 占位符 → 直接替换（模板形态）；
    * 否则把 ``q=<keyword>`` 追加进查询参数（保留原 URL 已有的参数）。
    """
    url = str(source.get("url") or "").strip()
    token = urllib.parse.quote(str(keyword or ""), safe="")
    if any(mark in url for mark in _JSON_PLACEHOLDERS):
        for mark in _JSON_PLACEHOLDERS:
            url = url.replace(mark, token)
        return url
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(name == "q" for name, _ in query):
        query.append(("q", str(keyword or "")))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )


def json_headers(source: Dict[str, Any]) -> Dict[str, str]:
    """JSON 协议的请求头：密钥只走请求头，绝不拼进 URL（避免进日志）。"""
    headers = {"User-Agent": UA, "Accept": "application/json"}
    apikey = str(source.get("apikey") or "").strip()
    if apikey:
        headers["Authorization"] = f"Bearer {apikey}"
    return headers


def _records_of(payload: Any) -> List[Dict[str, Any]]:
    """从响应里挖出记录列表：顶层数组，或几个常见键下的数组（``data`` 里还能再套一层）。"""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in _LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = _records_of(value)
            if nested:
                return nested
    return []


def map_json_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """把 JSON 协议的一条记录映射成统一中间结构。"""
    if not isinstance(item, dict):
        return {}
    title = first_text(item, "title", "name", "subject")
    magnet = first_text(item, "magnet", "magneturl", "magnet_url")
    enclosure = first_text(item, "enclosure", "download_url", "downloadUrl", "url", "link")
    digest = extract_hash(item)
    if not enclosure and not magnet and digest:
        enclosure = f"magnet:?xt=urn:btih:{digest}"
    return {
        "title": title,
        "_enclosure": enclosure or magnet,
        "hash": digest,
        "size": size_bytes_of(item),
        "seeders": _as_int(first_text(item, "seeders", "peers", "seeds", "seed"), 0),
        "pubdate": first_text(item, "pubdate", "date", "published_at", "publishedAt"),
        "page_url": first_text(item, "page_url", "pageUrl", "detail_url", "detailUrl", "link"),
        "cnsub": pick_bool(item.get("cnsub"), False),
        "uncensored": pick_bool(item.get("uncensored"), False),
    }


def parse_json_payload(payload: Any) -> List[Dict[str, Any]]:
    """JSON 响应 → 中间结构列表（空记录丢弃）。"""
    out: List[Dict[str, Any]] = []
    for item in _records_of(payload):
        mapped = map_json_item(item)
        if mapped:
            out.append(mapped)
    return out


# ---------------------------------------------------------------- 协议二：Torznab


def build_torznab_url(source: Dict[str, Any], keyword: str, *, caps: bool = False) -> str:
    """Torznab 请求地址：合并 ``t`` / ``q`` / ``apikey`` 到原 URL 的查询参数上。"""
    url = str(source.get("url") or "").strip()
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    names = {name for name, _ in query}
    if caps:
        query = [(name, value) for name, value in query if name != "q"]
        if "t" not in names:
            query.append(("t", "caps"))
    else:
        if "t" not in names:
            query.append(("t", "search"))
        query = [(name, value) for name, value in query if name != "q"]
        query.append(("q", str(keyword or "")))
    apikey = str(source.get("apikey") or "").strip()
    if apikey and "apikey" not in names:
        query.append(("apikey", apikey))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )


def _local_name(tag: Any) -> str:
    """去掉命名空间的标签名（``{ns}item`` → ``item``）。"""
    text = str(tag or "")
    return text.rsplit("}", 1)[-1].lower()


def _children(node: Any, name: str) -> List[Any]:
    """按本地名取子元素（兼容任意命名空间前缀）。"""
    return [child for child in list(node) if _local_name(child.tag) == name]


def _first_text_of(node: Any, name: str) -> str:
    for child in _children(node, name):
        text = str(child.text or "").strip()
        if text:
            return text
    return ""


def _attrs(node: Any) -> Dict[str, str]:
    """``<torznab:attr name="seeders" value="12"/>`` → ``{seeders: "12"}``。"""
    out: Dict[str, str] = {}
    for child in list(node):
        if _local_name(child.tag) != "attr":
            continue
        name = str(child.get("name") or "").strip().lower()
        value = str(child.get("value") or "").strip()
        if name and value and name not in out:
            out[name] = value
    return out


def parse_torznab(text: Any) -> List[Dict[str, Any]]:
    """解析 Torznab / RSS 正文，返回中间结构列表。

    **先做两道安全判定**：正文超限、含 ``<!DOCTYPE`` / ``<!ENTITY`` 一律拒绝（抛 ``ValueError``）。
    """
    raw = text if isinstance(text, (bytes, bytearray)) else str(text or "").encode("utf-8")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError(f"响应超过 {MAX_RESPONSE_BYTES // (1024 * 1024)} MB 上限")
    body = raw.decode("utf-8", errors="replace")
    if _XML_FORBIDDEN.search(body):
        raise ValueError("XML 含 DOCTYPE/ENTITY 声明，已拒绝解析")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise ValueError(f"XML 解析失败：{error}") from error

    items = [node for node in root.iter() if _local_name(node.tag) == "item"]
    out: List[Dict[str, Any]] = []
    for node in items:
        attrs = _attrs(node)
        enclosure_url = ""
        enclosure_length = ""
        for holder in _children(node, "enclosure"):
            enclosure_url = str(holder.get("url") or "").strip()
            enclosure_length = str(holder.get("length") or "").strip()
            if enclosure_url:
                break
        magnet = str(attrs.get("magneturl") or "").strip()
        link = _first_text_of(node, "link")
        size = (
            parse_size(attrs.get("size"))
            or parse_size(_first_text_of(node, "size"))
            or parse_size(enclosure_length)
        )
        digest = extract_hash(
            {
                "hash": attrs.get("infohash"),
                "magnet": magnet,
                "enclosure": enclosure_url,
                "link": link,
            }
        )
        if not enclosure_url and not magnet and digest:
            enclosure_url = f"magnet:?xt=urn:btih:{digest}"
        out.append(
            {
                "title": _first_text_of(node, "title"),
                "_enclosure": enclosure_url or magnet,
                "hash": digest,
                "size": size,
                "seeders": _as_int(attrs.get("seeders"), 0),
                "pubdate": _first_text_of(node, "pubdate"),
                "page_url": link,
                "cnsub": pick_bool(attrs.get("cnsub"), False),
                "uncensored": False,
            }
        )
    return out


# ---------------------------------------------------------------- HTTP


def _fetch_text(
    url: str, *, headers: Dict[str, str], verify: bool, proxy: str = ""
) -> Tuple[str, str]:
    """发一次 GET 并返回 ``(正文, 失败原因)``；绝不抛异常、绝不打日志泄露密钥。"""
    safe_url = _scrub_url(url)

    # 内网 / 回环地址不走代理。
    # 全局代理是外部地址，它回连不到 127.0.0.1 / 局域网 —— 走代理只会拿到 502。
    host = host_of(url)
    if host and (
        host in ("localhost", "127.0.0.1", "::1")
        or host.startswith("127.")
        or host.startswith("10.")
        or host.startswith("192.168.")
        or host.startswith("172.16.")
        or host.startswith("172.17.")
        or host.startswith("172.18.")
        or host.startswith("172.19.")
        or host.startswith("172.2")
        or host.startswith("172.30.")
        or host.startswith("172.31.")
    ):
        proxy = ""

    try:
        if proxy:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            opener = urllib.request.build_opener(handler)
        else:
            opener = urllib.request.build_opener()
        if not verify:
            import ssl

            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            opener.add_handler(urllib.request.HTTPSHandler(context=ctx))
        req = urllib.request.Request(url, headers=headers, method="GET")
        with opener.open(req, timeout=TIMEOUT) as response:
            status = int(getattr(response, "status", 0) or 0)
            if status != 200:
                return "", f"HTTP {status}（{safe_url}）"
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except Exception as error:
        return "", f"{type(error).__name__}: {_scrub_text(error)[:160]}"
    if len(raw) > MAX_RESPONSE_BYTES:
        return "", f"响应超过 {MAX_RESPONSE_BYTES // (1024 * 1024)} MB 上限（{safe_url}）"
    return raw.decode("utf-8", errors="replace"), ""


def _decode_json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return None


# ---------------------------------------------------------------- 番号校验


def _norm_num(value: Any) -> str:
    """番号归一：去空格/下划线/点，转大写。``ssis 334`` → ``SSIS334``。"""
    return re.sub(r"[\s_.\-]", "", str(value or "")).upper()


def match_number(title: str, target: str) -> bool:
    """标题里的番号是否**就是**目标番号。

    ⚠️ 为什么必须有这一层
    ---------------------
    外部 BT 源（尤其 FreeJAV 这类）的搜索是**模糊**的：
    搜 ``OFJE-714`` 会返回整个 OFJE 系列 —— OFJE-506、OFJE-191……

    实测（2026-12-07）：搜 OFJE-714，FreeJAV 回了 3 条，
    番号分别是 OFJE-506 / 无番号 / OFJE-191，**一条都不是 714**。
    如果照单全收，用户看到的「714 资源」全是别的片，
    推到 qB 下完才发现错了 —— 这比搜不到更糟。

    PT 站点搜索走的是站内精确检索，不需要这层；外部源必须校验。

    认不出番号的标题**一律拒绝**：宁可少给，不能给错。
    """
    from ..core import recognize

    want = _norm_num(target)
    if not want:
        return False
    got = recognize.extract_number(str(title or ""))
    if not got:
        return False
    return _norm_num(got) == want


def filter_by_number(rows: List[Dict[str, Any]], target: str) -> Tuple[List[Dict[str, Any]], int]:
    """按番号过滤检索结果，返回 ``(保留的行, 丢弃数)``。"""
    kept: List[Dict[str, Any]] = []
    dropped = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if match_number(str(row.get("title") or ""), target):
            kept.append(row)
        else:
            dropped += 1
    return kept, dropped


# ---------------------------------------------------------------- 检索


def search_source(
    source: Dict[str, Any],
    keyword: str,
    *,
    proxy: str = "",
    fetcher: Any = None,
    verify_number: bool = False,
) -> Dict[str, Any]:
    """检索一个外部源，返回 ``{"ok": bool, "items": [...], "message": str}``。

    ``items`` 已是 :func:`map_json_item` 的中间结构。

    :param verify_number: 是否按番号严格过滤。
        详情页/按番号找种时必须为 True —— 外部源是模糊搜索，
        不校验就会把整个系列（OFJE-506/191…）当成目标片返回。
    """
    name = str(source.get("name") or "")
    if source.get("enabled") is False:
        return {"ok": False, "items": [], "message": "该源已停用"}
    if not valid_url(source.get("url")):
        return {"ok": False, "items": [], "message": "接口地址不合法（只支持 http/https）"}

    fetch = fetcher or _fetch_text
    protocol = protocol_of(source)
    verify = pick_bool(source.get("verifySsl"), True)

    if protocol == PROTOCOL_TORZNAB:
        request_url = build_torznab_url(source, keyword)
        text, why = fetch(request_url, headers={"User-Agent": UA}, verify=verify, proxy=proxy)
        if not text:
            logger.info(f"外部 BT 源 {name} 请求失败：{_scrub_text(why)}")
            return {"ok": False, "items": [], "message": _scrub_text(why) or "请求失败"}
        try:
            items = parse_torznab(text)
            if verify_number:
                items, dropped = filter_by_number(items, keyword)
                if dropped:
                    logger.info(f"外部 BT 源 {name}：番号不符丢弃 {dropped} 条")
        except ValueError as error:
            logger.info(f"外部 BT 源 {name} 解析失败：{_scrub_text(error)}")
            # 用户最容易犯的错：把普通网页地址当 Torznab 填进来。
            # 原样回「XML 含 DOCTYPE 声明已拒绝」完全看不出问题在哪 ——
            # 换成能指导下一步的说法。
            head = text[:400].lstrip().lower()
            if head.startswith("<!doctype") or head.startswith("<html"):
                msg = "这个地址返回的是普通网页，不是 Torznab 接口。请填 Jackett/Prowlarr 的 /api/v2.0/indexers/all/results/torznab 地址"
            else:
                msg = _scrub_text(error)
            return {"ok": False, "items": [], "message": msg}
        return {"ok": True, "items": items, "message": f"命中 {len(items)} 条"}

    request_url = build_json_url(source, keyword)
    text, why = fetch(request_url, headers=json_headers(source), verify=verify, proxy=proxy)
    if not text:
        logger.info(f"外部 BT 源 {name} 请求失败：{_scrub_text(why)}")
        return {"ok": False, "items": [], "message": _scrub_text(why) or "请求失败"}
    payload = _decode_json(text)
    if payload is None:
        return {"ok": False, "items": [], "message": "响应不是 JSON"}
    items = parse_json_payload(payload)
    if verify_number:
        items, dropped = filter_by_number(items, keyword)
        if dropped:
            logger.info(f"外部 BT 源 {name}：番号不符丢弃 {dropped} 条")
    return {"ok": True, "items": items, "message": f"命中 {len(items)} 条"}


def test_source(
    source: Dict[str, Any], keyword: str = DEFAULT_TEST_KEYWORD, *, proxy: str = "", fetcher: Any = None
) -> Dict[str, Any]:
    """对单个源做一次连通性测试，返回 ``{"ok", "count", "elapsedMs", "message"}``。

    Torznab 先试 ``?t=caps``（标准能力查询，几乎不耗索引配额），不被接受再退回一次搜索；
    JSON 直接发一次查询。错误消息一律脱敏。
    """
    from ..core import bt_sources as core

    started = time.time()
    rows = core.normalize_sources([source if isinstance(source, dict) else {}])
    if not rows:
        return {
            "ok": False,
            "count": 0,
            "elapsedMs": 0,
            "message": "配置不完整：名称必填，接口地址必须是 http/https",
        }
    target = rows[0]
    # 「测试连通」与启停无关：关掉某源后仍应能先测一下再决定是否启用
    target["enabled"] = True
    fetch = fetcher or _fetch_text
    verify = pick_bool(target.get("verifySsl"), True)

    if protocol_of(target) == PROTOCOL_TORZNAB:
        caps_url = build_torznab_url(target, keyword, caps=True)
        text, why = fetch(caps_url, headers={"User-Agent": UA}, verify=verify, proxy=proxy)
        if text and not _XML_FORBIDDEN.search(text):
            elapsed = int((time.time() - started) * 1000)
            return {
                "ok": True,
                "count": 0,
                "elapsedMs": elapsed,
                "message": "Torznab 能力查询通过（连通正常）",
            }
        if why:
            logger.info(f"外部 BT 源测试 caps 失败：{_scrub_text(why)}")

    result = search_source(target, keyword, proxy=proxy, fetcher=fetcher)
    elapsed = int((time.time() - started) * 1000)
    return {
        "ok": bool(result.get("ok")),
        "count": len(result.get("items") or []),
        "elapsedMs": max(0, elapsed),
        "message": _scrub_text(result.get("message") or ""),
    }
