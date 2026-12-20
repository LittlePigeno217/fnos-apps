"""
PT 站点「浏览最新发布」能力。

⚠️ 这是 PT 广场的核心，与「搜索」是两件不同的事：

    搜索：POST /torrent/search  +  keyword        → 找特定番号
    浏览：POST /torrent/search  +  categories     → 看最新有什么
           + sortField=CREATED_DATE DESC

原插件 AVHelper 的 PT 广场走的是**浏览**。之前独立版用「搜索 + 默认关键词 SSIS」
实现，导致广场里只有 SSIS 相关片子——完全是错的。

馒头成人区分类 ID（原插件 sitesearch.py:52-54 实测值，勿改）：
    有码 410 / 424 / 431 / 437
    无码 429 / 430 / 432 / 426
"""

import datetime as _dt
import logging
from typing import Any, Dict, List, Optional

from .sites import (
    UA,
    _request,
    _request_retry,
    host_of,
    mteam_api_host,
    mteam_rows,
    rousi_rows,
)

logger = logging.getLogger(__name__)

#: 馒头真人 JAV 分类
MTEAM_CENSORED = ["410", "424", "431", "437"]
MTEAM_UNCENSORED = ["429", "430", "432", "426"]
MTEAM_ALL = MTEAM_CENSORED + MTEAM_UNCENSORED

#: 每页条数（原插件 BROWSE_PAGE_SIZE）
BROWSE_PAGE_SIZE = 100

#: 置顶帖「陈旧」判定阈值（天）。只有置顶**且**早于这个天数才剔除。
#: 馒头返回的 toppingLevel 在本机全是 2（含当天新片），单看它会剔光整页。
STALE_TOPPING_DAYS = 30


def _parse_dt(value: Any) -> Optional[_dt.datetime]:
    """解析站点的 createdDate。支持 'YYYY-MM-DD HH:MM:SS' 和 ISO。"""
    s = str(value or "").strip()
    if not s:
        return None
    s = s.replace("T", " ").split(".")[0].split("+")[0].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def mteam_browse_payload(
    categories: Optional[List[str]] = None,
    labels: Optional[List[str]] = None,
    keyword: str = "",
    page: int = 1,
    page_size: int = BROWSE_PAGE_SIZE,
    sort_field: str = "",
) -> Dict[str, Any]:
    """
    构造馒头请求体（浏览 / 搜索共用）。

    :param sort_field: 排序字段。
        - 空 → 自动：有关键词用 SEEDERS，无关键词用 CREATED_DATE
        - "CREATED_DATE" → 按发布时间（广场「最新」用）
        - "SEEDERS"      → 按做种数（搜索用，资源质量优先）

    为什么搜索要按做种数
    --------------------
    馒头默认 CREATED_DATE DESC。搜关键词时，最新发布的那条永远排第一，
    哪怕它只有 1 个做种；而质量好的老种排在后面几页看不到。
    实测搜「焦らし」：82 组结果按时间倒序，第一条 DASS-492 只有 1 种。

    按做种数排 = 先看得到得动的资源，更符合「我要下这部片」的意图。
    """
    if not sort_field:
        sort_field = "SEEDERS" if str(keyword or "").strip() else "CREATED_DATE"

    body: Dict[str, Any] = {
        "mode": "adult",
        "categories": list(categories if categories is not None else MTEAM_ALL),
        "pageNumber": max(1, int(page or 1)),
        "pageSize": max(1, int(page_size or BROWSE_PAGE_SIZE)),
        "sortField": sort_field,
        "sortDirection": "DESC",
        "visible": 1,
    }
    if keyword:
        body["keyword"] = str(keyword)
    if labels:
        body["labelsNew"] = list(labels)
    return body


def drop_toppings(rows: List[Dict[str, Any]], keyword: str = "") -> List[Dict[str, Any]]:
    """
    无关键词浏览时剔除**历史**置顶帖。

    背景：馒头按 `sortField=CREATED_DATE&sortDirection=DESC` 返回时，
    最早的若干条可能夹着 2013-2025 年的全站置顶老帖。有关键词时不过滤
    （用户就是在找那一部片，置顶与否不影响命中）。

    ⚠️ 2026-12-05 实测修正：**不能只看 toppingLevel**。
    本机接口返回的整整 100 条 `toppingLevel` 全是 "2"，但它们的
    `createdDate` 全是当天新发布（08:46-09:03）。原实现（照抄原插件
    `topping_level <= 0`）会把整页剔光，表现成「馒头 最新 0 条」。

    所以判定条件是「置顶 **且** 明显陈旧」：
      topping_level > 0  且  createdDate 早于「今天 - STALE_DAYS 天」

    只满足置顶但发布时间很新的，一律保留。
    """
    items = [r for r in (rows or []) if isinstance(r, dict)]
    if str(keyword or "").strip():
        return items

    def _level(r: Dict[str, Any]) -> int:
        v = r.get("topping_level")
        if v is None:
            v = ((r.get("raw") or {}).get("status") or {}).get("toppingLevel")
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    cutoff = _dt.datetime.now() - _dt.timedelta(days=STALE_TOPPING_DAYS)
    out = []
    for r in items:
        # ⚠️ 免费种子一律保留，不参与「历史置顶」剔除（2026-12-07 修）
        #
        # 实测：馒头把**免费促销**做成 toppingLevel=1 的置顶位。
        # 某次请求 100 条里 9 条 FREE 全部 topping=1，发布时间从 2012 到 2026，
        # 全被「置顶且陈旧」判据剔掉 → 用户开「免费」筛选一条都没有，
        # 而站点网页上明明一堆。
        #
        # 促销是**当下有效**的（status.discount=FREE 带结束时间），
        # 跟帖子上不上置顶无关，不能因为片子老就当成历史帖忽略。
        if r.get("free"):
            out.append(r)
            continue
        if _level(r) <= 0:
            out.append(r)
            continue
        # 置顶：只有发布时间明显陈旧才剔除
        created = _parse_dt(r.get("created_at"))
        if created is None or created >= cutoff:
            out.append(r)
    # 兜底：全被剔除说明判定条件不适用于该站点，宁可全留
    return out if out else items


def browse_mteam(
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
    馒头成人区最新发布。

    标签位（原插件 browse() 同一套）：
      ai_only    → "AI破解"
      cnsub_only → "中字"
      res4k      → "4k"   ⚠️ 小写！馒头服务端认 "4k" 不认 "4K"

    实测（2026-12-05）：
      labels=["中字"]   首条 labelsNew=['中字','AI破解']
      labels=["4k"]     首条 standard=6（即 2160p）
      labels=["AI破解"] total 10000 → 2429
    """
    name = str(site.get("name") or "馒头")
    apikey = str(site.get("apikey") or "")
    if not apikey:
        return {"rows": [], "note": f"{name} 未配置 API Key", "has_more": False}

    cats = {
        "censored": MTEAM_CENSORED,
        "uncensored": MTEAM_UNCENSORED,
    }.get(str(kind or "all"), MTEAM_ALL)

    host = mteam_api_host(site)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": str(site.get("ua") or UA),
        "x-api-key": apikey,
    }

    # 标签：三个开关各自追加（原插件 browse() 里 labels.append 的同一顺序）
    label_list = list(labels or [])
    if ai_only and "AI破解" not in label_list:
        label_list.append("AI破解")
    if cnsub_only and "中字" not in label_list:
        label_list.append("中字")
    if res4k and "4k" not in label_list:
        label_list.append("4k")   # 小写，别改成 4K

    payload = mteam_browse_payload(
        categories=cats,
        labels=label_list,
        keyword=keyword,
        page=page,
    )

    data, err = _request_retry(
        "POST",
        f"https://{host}/api/torrent/search",
        headers,
        payload=payload,
        proxy=proxy,
    )
    if data is None:
        # ⚠️ 这里必须把错误说清楚。历史上把 403 当成「0 条」返回，
        # 用户看到的是「馒头 最新 0 条」—— 明明是被拒，却像是站点没资源。
        hint = ""
        low = str(err or "").lower()
        if "403" in low or "forbidden" in low:
            hint = "（403 被拒，检查 API 域名是否 api.m-team.cc、Key 是否失效）"
        elif "302" in low or "redirect" in low:
            hint = "（302 被跳转，通常是用了网页域名而非 api 域名）"
        elif any(x in low for x in ("http 500", "http 502", "http 503", "http 504")):
            hint = "（站点暂时波动，已自动重试仍失败，稍后再试）"
        return {
            "rows": [],
            "note": f"{name} 浏览失败：{err or '无响应'}{hint}",
            "has_more": False,
            "error": err or "no response",
        }

    code = data.get("code")
    if code not in (0, "0", None):
        return {
            "rows": [],
            "note": f"{name} 返回错误：{data.get('message') or code}",
            "has_more": False,
        }

    rows = drop_toppings(mteam_rows(site, data), keyword)

    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    total_pages = _int(body.get("totalPages"))
    raw_rows = body.get("data") if isinstance(body.get("data"), list) else []
    has_more = (page < total_pages) if total_pages else len(raw_rows) >= BROWSE_PAGE_SIZE

    return {
        "rows": rows,
        "note": f"{name} 最新 {len(rows)} 条",
        "has_more": has_more,
        "total": _int(body.get("total")) or _int(body.get("totalCount")),
    }


def browse_rousi(
    site: Dict[str, Any],
    keyword: str = "",
    page: int = 1,
    proxy: str = "",
    ai_only: bool = False,
    kind: str = "all",
    # 统一签名（browse_site 会按统一参数调用）；肉丝服务端没有这三个标签位，
    # 中字/4K 过滤由上层本地筛选负责，这里只收下不用。
    labels: Optional[List[str]] = None,
    cnsub_only: bool = False,
    res4k: bool = False,
) -> Dict[str, Any]:
    """
    Rousi 成人区最新发布。

    ⚠️ 逐条对齐原插件 `sitesearch.py::_browse_rousi`（2026-12-05 核对）：

    - `category=9kg` 就是成人专区；不带 keyword 即纯浏览最新（全站 1101 条）
    - **`ai_only=True` 时补 `keyword=LTX`**：肉丝的 LTX 是「AI 破解」标签，
      服务端会把 1101 条收窄到 44 条（实测）。这是原插件的「AI 破解」筛选，
      本实现之前漏了 —— 导致广场里混入大量非破解资源。
      ⚠️ LTX 标记在 `subtitle` 字段，不在 `title`；不要用标题判断。
    - `has_more` 优先用 `total_pages`，没有才退回「本页是否满」
    - 偶发 SSL 握手超时，失败重试一次（握手超时不重试，纯浪费）

    ⚠️ 2026-12-13 关于 kind（有码/无码分类）：
      肉丝的服务端**没有**有码/无码分类参数（category=9kg 是全部成人内容），
      所以这里无法按 kind 过滤。调用方（browse_site）在 kind 不是 all 时
      会直接跳过肉丝，不要指望这个函数返回过滤后的结果。
      保留 kind 形参只是为了签名统一，本函数不使用。
    """
    name = str(site.get("name") or "Rousi")
    apikey = str(site.get("apikey") or "")
    if not apikey:
        return {"rows": [], "note": f"{name} 未配置 API Key", "has_more": False}

    host = host_of(site.get("domain") or site.get("url") or "")
    if not host:
        return {"rows": [], "note": f"{name} 未配置域名", "has_more": False}

    params = {
        "category": "9kg",
        "page": max(1, int(page or 1)),
        "page_size": BROWSE_PAGE_SIZE,
    }
    if keyword:
        params["keyword"] = str(keyword)
    elif ai_only:
        # 原插件：未填关键词而开了 AI 破解时用 LTX 提纯
        params["keyword"] = "LTX"

    headers = {
        "Authorization": f"Bearer {apikey}",
        "Accept": "application/json",
        "User-Agent": str(site.get("ua") or UA),
    }

    query = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"https://{host}/api/v1/torrents?{query}"

    # Rousi SSL 抖动：单次超时 10s，只在**非握手**错误时重试一次。
    #
    # ⚠️ 两种超时要分开处理（2026-12-05 实测）：
    #   读超时  "The read operation timed out"        → 重试可能成功
    #   握手超时 "_handshake operation timed out"     → 重试必然还超时，纯浪费 10s
    # ⚠️ 单个子源耗时必须显著小于整页可接受时长，否则一个站抖动就把整页拖死。
    data = None
    err = ""
    for attempt in (1, 2):
        data, err = _request("GET", url, headers, proxy=proxy, timeout=10)
        if data is not None:
            break
        logger.info(f"{name} 第 {attempt} 次失败：{err}")
        if "handshake" in str(err).lower():
            break

    if data is None:
        return {
            "rows": [],
            "note": f"{name} 浏览失败：{err or '无响应'}",
            "has_more": False,
            "error": err or "no response",
        }

    rows = rousi_rows(site, data)

    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    total = _int(body.get("total"))
    total_pages = _int(body.get("total_pages")) or _int(body.get("totalPages"))
    # 原插件优先用 total_pages 判断还有没有下一页，更准
    if total_pages:
        has_more = int(page) < total_pages
    elif total:
        has_more = (page * BROWSE_PAGE_SIZE) < total
    else:
        has_more = len(rows) >= BROWSE_PAGE_SIZE

    return {
        "rows": rows,
        "note": f"{name} 最新 {len(rows)} 条",
        "has_more": has_more,
        "total": total,
    }


def _row_is_uncensored(row: Dict[str, Any]) -> bool:
    """单条种子是否无码：优先用现成 parsed，没有就按标题+描述补算。"""
    parsed = row.get("parsed")
    if not isinstance(parsed, dict):
        from ..core import recognize

        parsed = recognize.enrich_from_site_row(row)
        row["parsed"] = parsed
    return bool(parsed.get("is_uncensored"))


def _filter_by_kind_local(
    result: Dict[str, Any], kind: str, name: str
) -> Dict[str, Any]:
    """
    站点服务端不支持有码/无码分类时的本地过滤。
    kind=uncensored 只留判为无码的；kind=censored 排除判为无码的。
    """
    k = str(kind or "all").strip().lower()
    if k not in ("censored", "uncensored"):
        return result
    rows = result.get("rows") or []
    if not rows:
        return result
    want = k == "uncensored"
    kept = [r for r in rows if _row_is_uncensored(r) == want]
    out = dict(result)
    out["rows"] = kept
    if not out.get("error"):
        label = "无码" if want else "有码"
        out["note"] = f"{name} {label} {len(kept)} 条"
    return out


def browse_site(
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
    按站点的适配器声明分发到对应 browse 实现。

    三个标签位（对齐原插件 browse() 同名参数）：
      ai_only    → 馒头 labels=["AI破解"]；肉丝 keyword=LTX
      cnsub_only → 馒头 labels=["中字"]
      res4k      → 馒头 labels=["4k"]（小写！大写 4K 不匹配）

    ⚠️ 适配器声明 supports_kind=False 的站点（如肉丝、规则型）
    服务端没有有码/无码分类，这里用本地识别结果过滤，不再整站跳过。
    """
    from .sites import adapter_for

    spec = adapter_for(site)
    name = str(site.get("name") or "")
    if spec is None or not spec.supports_browse or spec.browse is None:
        return {"rows": [], "note": f"{name} 不支持成人区浏览", "has_more": False}

    try:
        result = spec.browse(
            site, kind=kind, keyword=keyword, page=page, labels=labels,
            proxy=proxy, ai_only=ai_only,
            cnsub_only=cnsub_only, res4k=res4k,
        )
    except Exception as e:
        logger.warning(f"{name} 浏览异常：{e}")
        return {"rows": [], "note": f"{name} 浏览异常：{str(e)[:120]}", "has_more": False}

    if not isinstance(result, dict):
        return {"rows": [], "note": f"{name} 浏览异常：返回格式不对", "has_more": False}
    if not spec.supports_kind:
        result = _filter_by_kind_local(result, kind, name)
    return result


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0
