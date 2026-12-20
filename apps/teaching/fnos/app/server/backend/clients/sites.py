"""
M-Team（馒头）与 Rousi（肉丝）站点客户端。

完全独立运行，已实测验证：
- M-Team 成人区 API：POST /api/torrent/search，x-api-key 头，mode=adult
- Rousi API：GET /api/v1/torrents?keyword=...，Bearer token
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

PAGE_SIZE = 30

# 站点域名识别
MTEAM_DOMAINS = ("m-team.cc", "mteam.cc", "m-team.io")
ROUSI_DOMAINS = ("rousi.pro", "rousi.cc", "rousi.org")

ADAPTER_MTEAM = "mteam"
ADAPTER_ROUSI = "rousi"
ADAPTER_RULE = "rule"       # 配置驱动：规则来自 sites 表，不写代码

# 馒头促销折扣 → 下载系数（逐条照抄原插件 sitesearch.py:69-73）
#   FREE=免费, PERCENT_50=下载计50%, PERCENT_70=下载计70%,
#   _2X_FREE=免费且上传2倍, _2X_PERCENT_50=下载50%且上传2倍
MT_DOWNLOAD_FACTOR = {
    "FREE": 0.0,
    "PERCENT_50": 0.5,
    "PERCENT_70": 0.3,
    "_2X_FREE": 0.0,
    "_2X_PERCENT_50": 0.5,
}
MT_UPLOAD_FACTOR = {"_2X": 2.0, "_2X_FREE": 2.0, "_2X_PERCENT_50": 2.0}


def discount_label(dvf: float) -> str:
    """
    下载系数 → 展示文本（原插件 sitesearch.py:122 同一公式）。

    dvf <= 0  →  "FREE"
    dvf <  1  →  "50%" / "30%"
    dvf >= 1  →  ""（没促销，不显示）
    """
    if dvf <= 0:
        return "FREE"
    if dvf < 1:
        return f"{int(round(dvf * 100))}%"
    return ""


def mteam_discount(status: Dict[str, Any]) -> Tuple[float, float, str]:
    """
    从馒头 status 取（下载系数, 上传系数, 免费截止时间）。

    逐条对齐原插件 `sitesearch.py::mteam_discount`：
      1. status.discount 查表（FREE / PERCENT_50 / PERCENT_70 / _2X_FREE / _2X_PERCENT_50）
      2. status.promotionRule 覆盖（新版接口把促销放这里）
      3. status.mallSingleFree.status == "ONGOING" → 强制免费（商城单种免费）
    """
    st = status or {}
    disc = str(st.get("discount") or "")
    dvf = MT_DOWNLOAD_FACTOR.get(disc, 1.0)
    uvf = MT_UPLOAD_FACTOR.get(disc, 1.0)
    freedate = str(st.get("discountEndTime") or "")

    rule = st.get("promotionRule") or {}
    if isinstance(rule, dict) and rule:
        rdisc = str(rule.get("discount") or "")
        dvf = MT_DOWNLOAD_FACTOR.get(rdisc, dvf)
        uvf = MT_UPLOAD_FACTOR.get(rdisc, uvf)
        freedate = str(rule.get("endTime") or freedate)

    single = st.get("mallSingleFree") or {}
    if isinstance(single, dict) and str(single.get("status") or "") == "ONGOING":
        dvf = 0.0
        freedate = str(single.get("endDate") or freedate)

    return dvf, uvf, freedate
ADAPTER_MP = "mp"          # 无原生适配器的站点（不参与搜索）


class SiteAdapter:
    """
    站点适配器声明。

    每个适配器登记：识别域名、显示名、能力位（能不能搜索 / 浏览 / 按
    有码无码分类）、以及对应的实现函数。新增站点时只在这里加一条，
    搜索、下载、广场、界面内置站点列表都会自动跟上，不需要再改多处 if。
    """

    __slots__ = (
        "key",
        "label",
        "domains",
        "supports_browse",
        "supports_kind",
        "search",
        "download_url",
        "browse",
        "preset",
    )

    def __init__(
        self,
        key: str,
        label: str,
        *,
        domains: Tuple[str, ...] = (),
        supports_browse: bool = False,
        supports_kind: bool = False,
        search: Any = None,
        download_url: Any = None,
        browse: Any = None,
        preset: Optional[Dict[str, str]] = None,
    ):
        self.key = key
        self.label = label
        self.domains = tuple(domains or ())
        self.supports_browse = bool(supports_browse)
        self.supports_kind = bool(supports_kind)
        self.search = search
        self.download_url = download_url
        self.browse = browse
        self.preset = dict(preset or {}) or None


# M-Team 成人区分类 ID
MTEAM_JAV_CENSORED = ["410", "424", "431", "437"]
MTEAM_JAV_UNCENSORED = ["429", "430", "432", "426"]
MTEAM_JAV_ALL = MTEAM_JAV_CENSORED + MTEAM_JAV_UNCENSORED


def detect_adapter(site: Dict[str, Any]) -> str:
    """
    判断站点该走哪个适配器。

    优先级：
      1. 注册表里的内置域名白名单（mteam / rousi / 以后新增的适配器）
      2. 站点配置了规则 JSON   → ADAPTER_RULE（配置驱动，新增站点走这里）
      3. 都没有                 → ADAPTER_MP（不支持）
    """
    raw = f"{site.get('domain') or ''} {site.get('url') or ''}".lower()
    for spec in SITE_ADAPTERS.values():
        if spec.domains and any(d in raw for d in spec.domains):
            return spec.key

    # 配置驱动：站点自己带规则就能用，无需改代码
    try:
        from .site_rules import has_rule

        if has_rule(site):
            return ADAPTER_RULE
    except Exception:
        logger.exception("检测站点规则失败")

    return ADAPTER_MP


def adapter_spec(adapter: str) -> Optional[SiteAdapter]:
    """按适配器 key 取声明；未知适配器返回 None。"""
    return SITE_ADAPTERS.get(str(adapter or ""))


def adapter_for(site: Dict[str, Any]) -> Optional[SiteAdapter]:
    """取站点对应的适配器声明；不支持的站点返回 None。"""
    return SITE_ADAPTERS.get(detect_adapter(site))


def adapter_catalog() -> List[Dict[str, Any]]:
    """可新增的内置站点预设（给界面「新增站点」列表用）。"""
    out: List[Dict[str, Any]] = []
    for spec in SITE_ADAPTERS.values():
        if not spec.preset:
            continue
        out.append(
            {
                "key": spec.key,
                "label": spec.label,
                "name": spec.preset.get("name") or spec.label,
                "domain": spec.preset.get("domain") or "",
                "url": spec.preset.get("url") or "",
            }
        )
    return out


def is_supported(site: Dict[str, Any]) -> bool:
    """
    站点是否可用于搜索/下载。

    ⚠️ 新增站点只需满足其一：已登记适配器 / 配置了规则 JSON。
    调用方应改用本函数，而不是硬列 ADAPTER_MTEAM/ADAPTER_ROUSI ——
    否则新增规则型站点会被漏掉。
    """
    return adapter_for(site) is not None


def host_of(value: Any) -> str:
    """从站点字段里取纯主机名（容忍协议头、端口、路径）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
    return text.split("/")[0].split("?")[0].strip()


def registered_domain(host: str) -> str:
    """从主机名推断注册域（api.<注册域>）。"""
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def mteam_web_host(site: Dict[str, Any]) -> str:
    """
    解析 M-Team 网页主机（种子详情页所在域）。

    ⚠️ 网页域 ≠ API 域：api.m-team.cc 是接口端点，浏览器打开它不会跳到
    种子页面（详情页在 kp.m-team.cc）。站点配置的 domain/url 若已是网页域
    则直接用；只配了 api 域或没配时按注册域推 kp.<注册域>。
    """
    for key in ("web_domain", "web_host"):
        value = str(site.get(key) or "").strip()
        if value:
            host = host_of(value)
            if host and not host.startswith("api."):
                return host
    raw = str(site.get("domain") or site.get("url") or "")
    host = host_of(raw)
    if host and not host.startswith("api."):
        return host
    base = registered_domain(host) or "m-team.cc"
    return f"kp.{base}"


def mteam_api_host(site: Dict[str, Any]) -> str:
    """解析 M-Team API 主机：优先站点配置，其次 api.<注册域>。"""
    for key in ("api_domain", "api_host"):
        value = str(site.get(key) or "").strip()
        if value:
            host = host_of(value)
            if host:
                return host
    raw = str(site.get("domain") or site.get("url") or "")
    host = host_of(raw)
    if host.startswith("api."):
        return host
    base = registered_domain(host)
    return f"api.{base}" if base else "api.m-team.cc"


def _request(
    method: str,
    url: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 40,
    proxy: str = "",
) -> Tuple[Optional[Dict[str, Any]], str]:
    """发 HTTP 请求，返回 (json, error)。"""
    if params:
        qs = urllib.parse.urlencode(params)
        url = f"{url}{'&' if '?' in url else '?'}{qs}"

    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {**headers, "Content-Type": "application/json"}

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())

    # ⚠️ 禁止自动跟随重定向。
    # M-Team 的反爬会把非浏览器/错域名的请求 302 到 https://www.google.com/<原路径>，
    # urllib 默认会跟过去，拿回一个 404 的 Google 页面，报错就变成
    # "JSONDecodeError" 之类，完全看不出真实原因。这里直接暴露 302。
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    handlers = [_NoRedirect()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)

    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body), ""
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            loc = (e.headers.get("Location") or "") if e.headers else ""
            return None, f"HTTP {e.code} 重定向到 {loc}（未跟随）"
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        # HTML 错误页去掉标签，只留有用信息
        if "<html" in detail.lower():
            detail = "HTML 错误页（非 JSON 响应）"
        # 5xx 网关错误（Cloudflare 等）的响应体是一大段 JSON/HTML，对用户没意义，
        # 只说清「站点暂时不可用」就好，状态码保留给排查
        elif e.code >= 500:
            detail = "站点暂时不可用"
        return None, f"HTTP {e.code} {detail}".strip()
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


#: 可以自动重试的瞬时错误特征（5xx 网关错误 / 超时 / 连接被重置）
_TRANSIENT_HINTS = (
    "http 500", "http 502", "http 503", "http 504",
    "timed out", "timeout", "connection reset", "connection aborted",
    "remote end closed", "temporarily", "bad gateway",
)


def _is_transient(err: str) -> bool:
    """判断这次失败是不是站点临时抖动（值得重试）。

    403 / 302 这类是配置或用错域名，重试只会重复失败，直接不重试。
    """
    low = str(err or "").lower()
    if "403" in low or "forbidden" in low or "重定向" in low or "redirect" in low:
        return False
    return any(h in low for h in _TRANSIENT_HINTS)


def _request_retry(
    method: str,
    url: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 40,
    proxy: str = "",
    attempts: int = 3,
    backoff: float = 0.8,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """带重试的 _request：馒头偶发 Cloudflare 502/503/504 时自动再试。

    只对瞬时错误重试；403/302 这类配置错误直接返回，不浪费时间。
    第 n 次失败后等 backoff * n 秒再试（0.8s、1.6s）。
    """
    data = None
    err = ""
    total = max(1, int(attempts or 1))
    for i in range(total):
        data, err = _request(
            method, url, headers,
            payload=payload, params=params, timeout=timeout, proxy=proxy,
        )
        if data is not None:
            return data, ""
        if i >= total - 1 or not _is_transient(err):
            break
        logger.info(f"请求失败（{err}），{backoff * (i + 1):.1f}s 后重试 {i + 2}/{total}")
        time.sleep(max(0.0, float(backoff) * (i + 1)))
    return None, err


# ---------------------------------------------------------------------------
# M-Team
# ---------------------------------------------------------------------------


def mteam_search_payload(
    keyword: str, mode: Optional[str] = "adult", page: int = 0
) -> Dict[str, Any]:
    """构造馒头搜索请求体：成人区必须显式带 mode=adult，且不带分类过滤。"""
    body: Dict[str, Any] = {
        "keyword": keyword or "",
        "categories": [],
        "pageNumber": int(page or 0) + 1,
        "pageSize": PAGE_SIZE,
        "visible": 1,
    }
    if mode:
        body["mode"] = mode
    return body


def mteam_rows(site: Dict[str, Any], payload: Any) -> List[Dict[str, Any]]:
    """把 M-Team 搜索响应映射成统一种子结构。"""
    data = (payload or {}).get("data") or {}
    rows = data.get("data") or []
    out = []
    host = mteam_api_host(site)
    web_host = mteam_web_host(site)
    apikey = str(site.get("apikey") or "")
    ua = str(site.get("ua") or UA)

    for row in rows:
        status = row.get("status") or {}

        # 促销（2026-12-05 修）：
        # ⚠️ 之前从 row 顶层读 discount/discountEndTime —— 这些字段在 status 里面，
        #    所以 promo 永远是空字典，界面上一个「FREE」都看不到。
        #    实测馒头 91 条里 67 条 FREE + 24 条 50%，全被吞掉。
        dvf, uvf, freedate = mteam_discount(status)
        label = discount_label(dvf)
        promo = {}
        if label:
            promo = {
                "discount": label,
                "download_factor": dvf,
                "upload_factor": uvf,
                "until": freedate,
            }

        out.append(
            {
                "site_id": site.get("id"),
                "site_name": site.get("name") or "",
                "adapter": ADAPTER_MTEAM,
                "torrent_id": str(row.get("id") or ""),
                "title": str(row.get("name") or ""),
                "description": str(row.get("smallDescr") or ""),
                "size": int(row.get("size") or 0),
                "seeders": int(status.get("seeders") or 0),
                "leechers": int(status.get("leechers") or 0),
                "completed": int(status.get("timesCompleted") or 0),
                "category": str(row.get("category") or ""),
                "created_at": str(row.get("createdDate") or ""),
                # ⚠️ 置顶等级必须**扁平化**出来（照抄原插件 sitesearch.py:120）。
                # 浏览模式要剔除全站历史置顶（2013-2025 的老帖），
                # 若只在 raw.status.toppingLevel 里留着，过滤函数读不到就会
                # 把整页都当置顶剔掉 —— 表现是「馒头 最新 0 条」。
                "topping_level": int(status.get("toppingLevel") or 0),
                "promotion": promo,
                # 扁平字段：聚合层/前端直接用，不必再钻 promotion
                "discount_label": label,
                "free": label == "FREE",
                # 下载计费系数。0 = 免费。
                # ⚠️ 筛选一律用这个数值判断，不要用 free 布尔 ——
                #    MP 的规则引擎就是 `downloadvolumefactor == 0`，
                #    用同一口径便于对照排查，也能正确处理 _2X_FREE 之类。
                "downloadvolumefactor": dvf,
                "uploadvolumefactor": uvf,
                # ⚠️ 不要在这里编 download_url。
                # 下载统一走 get_download_url() → mteam_dl_token() 服务端换票，
                # 编个 "mteam://" 伪协议没有任何消费方，只会让人以为下载地址已就绪。
                # ⚠️ 种子详情页用网页域（kp.m-team.cc），不是 API 域 ——
                #    浏览器打开 api.m-team.cc/detail/... 不是详情页。
                "page_url": f"https://{web_host}/detail/{row.get('id')}",
                "imdb": str(row.get("imdb") or ""),
                "labels": row.get("labels") or [],
                "raw": row,
            }
        )
    return out


def search_mteam(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    """馒头：先搜成人区，没有再看常规区。"""
    name = site.get("name") or "馒头"
    apikey = str(site.get("apikey") or "")
    if not apikey:
        return [], f"{name} 未配置 API Key，无法搜索"

    host = mteam_api_host(site)
    url = f"https://{host}/api/torrent/search"
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": str(site.get("ua") or UA),
        "x-api-key": apikey,
    }

    # 成人区
    payload, err = _request_retry(
        "POST", url, headers,
        payload=mteam_search_payload(keyword, "adult", page),
        proxy=proxy,
        timeout=_site_timeout(site),
    )
    if payload is None:
        return [], f"{name} 成人区搜索失败：{err or '无响应'}"

    code = payload.get("code")
    if code not in (0, "0", None):
        return [], f"{name} 成人区返回错误：{payload.get('message') or code}"

    rows = mteam_rows(site, payload)
    if rows:
        return rows, f"{name} 成人区命中 {len(rows)} 条"

    # 常规区兜底
    payload2, err2 = _request_retry(
        "POST", url, headers,
        payload=mteam_search_payload(keyword, None, page),
        proxy=proxy,
        timeout=_site_timeout(site),
    )
    if payload2 is not None:
        rows2 = mteam_rows(site, payload2)
        if rows2:
            return rows2, f"{name} 常规区命中 {len(rows2)} 条（成人区无结果）"

    return [], f"{name} 未命中（成人区 + 常规区都为空）"


def mteam_dl_token(
    site: Dict[str, Any], torrent_id: str, proxy: str = ""
) -> Tuple[str, str]:
    """
    M-Team 换票：POST /api/torrent/genDlToken，返回 (下载地址, error)。

    实测（2026-12-04）：参数必须放 **query string**（`?id=xxx`），
    放 body 会返回 code=1「參數錯誤」。这是 M-Team API 的怪癖。
    """
    apikey = str(site.get("apikey") or "")
    if not apikey:
        return "", "未配置 API Key"
    host = mteam_api_host(site)
    data, err = _request_retry(
        "POST",
        f"https://{host}/api/torrent/genDlToken",
        {
            "Accept": "application/json",
            "User-Agent": str(site.get("ua") or UA),
            "x-api-key": apikey,
        },
        params={"id": str(torrent_id)},
        proxy=proxy,
    )
    if data is None:
        return "", err or "换票失败"
    if data.get("code") not in (0, "0", None):
        return "", f"换票返回错误：{data.get('message') or data.get('code')}"
    return str((data.get("data") or "")), ""


# ---------------------------------------------------------------------------
# Rousi
# ---------------------------------------------------------------------------


def rousi_rows(site: Dict[str, Any], payload: Any) -> List[Dict[str, Any]]:
    """
    把肉丝响应映射成统一种子结构。

    ⚠️ 逐条对齐原插件 `sitesearch.py::rousi_rows`（2026-12-05 核对）：

    1. **`title` 是片名，`subtitle` 才是中文/版本说明。**
       肉丝的 title 是日文原名（`RKI-607-UC 新・世界一ザーメンを...`），
       subtitle 是 `Jasna LTX模型破解 | 中文标题 色花堂中字`。
       番号识别要用 title，中文信息在 subtitle。

    2. **`category` 是字符串 `'9kg'`，不是 dict。**
       原插件兼容 dict（取 slug/name），本机实测是裸字符串，两种都处理。

    3. **`download_url` 不能写 `rousi://` 伪协议。**
       下载走 `get_download_url()` → `rousi_download_url()` 换票
       （GET /api/v1/torrents/{id} 取 data.download_url），
       伪协议没有任何消费方，写了也是死链。

    4. **免费标记**：promotion.is_active 时 down_multiplier=0 是免费种，
       until 是免费截止时间。
    """
    data = (payload or {}).get("data") or {}
    rows = data.get("torrents") or []
    if not isinstance(rows, list):
        return []

    out = []
    host = host_of(site.get("domain") or site.get("url") or "")

    for row in rows:
        if not isinstance(row, dict) or row.get("id") is None:
            continue

        # 促销：肉丝用 promotion.down_multiplier（0=免费, 0.5=50%）
        # ⚠️ 必须用与馒头同一个 discount_label() 公式，
        #    否则「FREE」的大小写/写法不一致，前端筛选会漏。
        promo_raw = row.get("promotion") or {}
        dvf, uvf = 1.0, 1.0
        freedate = ""
        if isinstance(promo_raw, dict) and promo_raw.get("is_active"):
            try:
                dvf = float(promo_raw.get("down_multiplier", 1.0))
                uvf = float(promo_raw.get("up_multiplier", 1.0))
            except (TypeError, ValueError):
                dvf, uvf = 1.0, 1.0
            freedate = str(promo_raw.get("until") or "")
        label = discount_label(dvf)
        promo: Dict[str, Any] = {}
        if label:
            promo = {
                "discount": label,
                "download_factor": dvf,
                "upload_factor": uvf,
                "until": freedate,
            }

        # category 兼容 dict 和字符串两种形状（本机实测是 '9kg'）
        raw_cat = row.get("category")
        if isinstance(raw_cat, dict):
            cat = str(raw_cat.get("slug") or raw_cat.get("name") or "")
        else:
            cat = str(raw_cat or "")

        out.append(
            {
                "site_id": site.get("id"),
                "site_name": site.get("name") or "",
                "adapter": ADAPTER_ROUSI,
                "torrent_id": str(row.get("id") or ""),
                "title": str(row.get("title") or ""),
                # subtitle = 中文名 / LTX 破解 / 字幕说明
                "description": str(row.get("subtitle") or ""),
                "size": int(row.get("size") or 0),
                "seeders": int(row.get("seeders") or 0),
                "leechers": int(row.get("leechers") or 0),
                "completed": int(row.get("downloads") or 0),
                "category": cat,
                "category_name": str(row.get("category_name") or ""),
                "created_at": str(row.get("created_at") or ""),
                "promotion": promo,
                "discount_label": label,
                "free": label == "FREE",
                # 下载计费系数。0 = 免费。
                "downloadvolumefactor": dvf,
                "uploadvolumefactor": uvf,
                "page_url": f"https://{host}/torrents/{row.get('id')}",
                "raw": row,
            }
        )
    return out


def search_rousi(
    site: Dict[str, Any], keyword: str, page: int = 1, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    """肉丝：GET 搜索，不带 category（带上会把 9kg 区过滤掉）。"""
    name = site.get("name") or "Rousi"
    apikey = str(site.get("apikey") or "")
    if not apikey:
        return [], f"{name} 未配置 API Key，无法搜索"

    host = host_of(site.get("domain") or site.get("url") or "")
    if not host:
        return [], f"{name} 未配置站点域名，无法搜索"

    data, err = _request(
        "GET",
        f"https://{host}/api/v1/torrents",
        {
            "Accept": "application/json",
            "Authorization": f"Bearer {apikey}",
            "User-Agent": str(site.get("ua") or UA),
        },
        params={"keyword": keyword, "page": page, "page_size": PAGE_SIZE},
        proxy=proxy,
        # 用站点表里的 timeout（配的 15s），别再吃 _request 的默认 40s
        timeout=_site_timeout(site),
    )
    if data is None:
        return [], f"{name} 搜索失败：{err or '无响应'}"

    rows = rousi_rows(site, data)
    if rows:
        return rows, f"{name} 命中 {len(rows)} 条"
    return [], f"{name} 未命中"


def rousi_download_url(
    site: Dict[str, Any], torrent_id: str, proxy: str = ""
) -> Tuple[str, str]:
    """
    肉丝取下载地址（换票）：GET /api/v1/torrents/{id} → data.download_url。

    ⚠️ 超时按实测定（2026-12-05）：
      这个详情接口正常 5-12s，偶发抖动到 40s+。
      原来沿用 _request 默认 40s 单次，抖动时必然超时且不重试 → 下载失败。
      现在 30s × 2 次重试（读超时才重试，握手超时直接放弃）。

    ⚠️ 与原插件一致：换票返回的 download_url 是短时有效的直链，
       取种子字节时**不再带站点 Cookie/API Key**（URL 自带能力）。
    """
    apikey = str(site.get("apikey") or "")
    host = host_of(site.get("domain") or site.get("url") or "")
    if not apikey or not host:
        return "", "配置不完整"

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {apikey}",
        "User-Agent": str(site.get("ua") or UA),
    }

    data = None
    err = ""
    for attempt in (1, 2):
        data, err = _request(
            "GET",
            f"https://{host}/api/v1/torrents/{torrent_id}",
            headers,
            timeout=30,
            proxy=proxy,
        )
        if data is not None:
            break
        logger.info(f"肉丝换票第 {attempt} 次失败：{err}")
        # 握手超时重试没用，直接放弃
        if "handshake" in str(err).lower():
            break

    if data is None:
        return "", err or "取下载地址失败"

    inner = data.get("data") or {}
    url = str(inner.get("download_url") or "")
    if not url:
        return "", "响应里没有 download_url"
    return url, ""


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------


def _site_timeout(site: Dict[str, Any], default: int = 40) -> int:
    """
    取站点配置里的 timeout（秒）。

    ⚠️ 2026-12-07：站点表里一直有 timeout 列（馒头/Rousi 都配了 15），
    但 search_* / rousi_download_url 全部沿用 _request 的默认 40 秒，
    配置形同虚设。实测 Rousi 读超时能卡满 46 秒，
    详情页串行搜站点时直接把请求拖穿反代窗口 → 用户看到 502。

    这里统一读表里的值，并夹到合理区间：
      下限 5 秒（太短会把本来能成功的慢请求杀掉）
      上限 30 秒（超过这个值在详情页场景已经无意义，只会拖死整页）
    """
    try:
        raw = site.get("timeout")
        val = int(float(raw)) if raw not in (None, "", 0, "0") else int(default)
    except (TypeError, ValueError):
        val = int(default)
    return max(5, min(30, val))


def _search_mteam(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    return search_mteam(site, keyword, page, proxy)


def _search_rousi(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    return search_rousi(site, keyword, page + 1, proxy)


def _search_rule(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    from .site_rules import search_by_rule

    return search_by_rule(site, keyword, page, proxy)


def _download_rule(
    site: Dict[str, Any], torrent_id: str, proxy: str = ""
) -> Tuple[str, str]:
    from .site_rules import download_by_rule

    return download_by_rule(site, torrent_id, proxy)


def _browse_mteam(site: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    from .browse import browse_mteam

    return browse_mteam(site, **kwargs)


def _browse_rousi(site: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    from .browse import browse_rousi

    return browse_rousi(site, **kwargs)


def _browse_rule(site: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    from .site_rules import browse_by_rule

    return browse_by_rule(site, **kwargs)


#: 站点适配器注册表（新增内置站点只需加一条）
SITE_ADAPTERS: Dict[str, SiteAdapter] = {
    spec.key: spec
    for spec in (
        SiteAdapter(
            ADAPTER_MTEAM,
            "馒头 API",
            domains=MTEAM_DOMAINS,
            supports_browse=True,
            supports_kind=True,
            search=_search_mteam,
            download_url=mteam_dl_token,
            browse=_browse_mteam,
            preset={
                "name": "馒头",
                "domain": "kp.m-team.cc",
                "url": "https://kp.m-team.cc/",
            },
        ),
        SiteAdapter(
            ADAPTER_ROUSI,
            "Rousi API",
            domains=ROUSI_DOMAINS,
            supports_browse=True,
            supports_kind=False,
            search=_search_rousi,
            download_url=rousi_download_url,
            browse=_browse_rousi,
            preset={
                "name": "Rousi",
                "domain": "rousi.pro",
                "url": "https://rousi.pro/",
            },
        ),
        SiteAdapter(
            ADAPTER_RULE,
            "规则站点",
            supports_browse=True,
            supports_kind=False,
            search=_search_rule,
            download_url=_download_rule,
            browse=_browse_rule,
        ),
    )
}


def search_site(
    site: Dict[str, Any], keyword: str, page: int = 0, proxy: str = ""
) -> Tuple[List[Dict[str, Any]], str]:
    """按适配器分发搜索。规则型站点走通用引擎，无需改代码。"""
    spec = adapter_for(site)
    if spec is None or spec.search is None:
        return [], f"{site.get('name')} 暂不支持（未配置站点规则）"
    return spec.search(site, keyword, page, proxy)


def get_download_url(
    site: Dict[str, Any], torrent_id: str, proxy: str = ""
) -> Tuple[str, str]:
    """按适配器分发取下载地址。规则型站点走通用引擎。"""
    spec = adapter_for(site)
    if spec is None or spec.download_url is None:
        return "", f"{site.get('name')} 暂不支持"
    return spec.download_url(site, torrent_id, proxy)
