"""PT 站点搜索与换票（M-Team / Rousi 最小实现）。

设计要点：
- 只读 config 里的站点列表，凭据经 config_store.site_api_key 解密后放进请求头，
  绝不回传、不写日志；错误文案统一过 _redact，避免异常文本带出 Key。
- 统一 item 结构给上层路由直接消费；不编造 download_url，下载地址一律走
  download_url() 服务端换票。
- 默认不跟随重定向（M-Team 反爬会 302 到 google，跟过去只会得到误导性错误）。
- http_client 可注入，测试用 fake 客户端，不发真实网络请求。
"""

from __future__ import annotations

import httpx

import config_store

PAGE_SIZE = 30
DEFAULT_TIMEOUT = 20.0

MTEAM_DOMAINS = ("m-team.cc", "mteam.cc", "m-team.io")
ROUSI_DOMAINS = ("rousi.pro", "rousi.cc", "rousi.org")

# M-Team 促销折扣 → 下载系数
MT_DOWNLOAD_FACTOR = {
    "FREE": 0.0,
    "PERCENT_50": 0.5,
    "PERCENT_70": 0.3,
    "_2X_FREE": 0.0,
    "_2X_PERCENT_50": 0.5,
}


# ── 站点识别 ──────────────────────────────────────────────────────────────


def host_of(value) -> str:
    """从站点字段里取纯主机名（容忍协议头、端口、路径）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
    return text.split("/")[0].split("?")[0].strip()


def detect_site_kind(site: dict) -> str:
    """按站点 type 或域名判断类型，返回 "mteam" / "rousi" / ""。"""
    if not isinstance(site, dict):
        return ""
    type_ = str(site.get("type") or "").strip().lower()
    if type_ in ("mteam", "rousi"):
        return type_
    host = host_of(site.get("baseUrl")).lower()
    if any(host == d or host.endswith("." + d) for d in MTEAM_DOMAINS):
        return "mteam"
    if any(host == d or host.endswith("." + d) for d in ROUSI_DOMAINS):
        return "rousi"
    return ""


def mteam_api_host(site: dict) -> str:
    """M-Team API 主机：已带 api. 原样用，否则按注册域拼 api.<域名>。"""
    host = host_of(site.get("baseUrl"))
    if not host:
        return ""
    if host.startswith("api."):
        return host
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return "api." + ".".join(parts[-2:])
    return "api." + host


def rousi_host(site: dict) -> str:
    return host_of(site.get("baseUrl"))


# ── 公共工具 ──────────────────────────────────────────────────────────────


def _redact(text: str, secret: str) -> str:
    """把可能混进错误文本的凭据替换掉。"""
    out = str(text or "")
    if secret:
        out = out.replace(secret, "***")
    return out


def _parse_response(resp, secret: str):
    """返回 (json 数据, error)；只暴露状态码，不回显响应体。"""
    status = int(getattr(resp, "status_code", 0) or 0)
    if status in (301, 302, 303, 307, 308):
        return None, f"HTTP {status} 重定向（未跟随）"
    if status >= 400:
        return None, f"HTTP {status}"
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - 非 JSON 一律按失败
        return None, "响应不是 JSON"
    return data, ""


def _post_json(client, url: str, headers: dict, body, secret: str):
    try:
        resp = client.post(url, headers=headers, json=body)
    except Exception as exc:  # noqa: BLE001 - 网络异常转成文案
        return None, _redact(f"请求异常：{type(exc).__name__}: {exc}", secret)
    return _parse_response(resp, secret)


def _get_json(client, url: str, headers: dict, params, secret: str):
    try:
        resp = client.get(url, headers=headers, params=params)
    except Exception as exc:  # noqa: BLE001
        return None, _redact(f"请求异常：{type(exc).__name__}: {exc}", secret)
    return _parse_response(resp, secret)


def discount_label(factor: float) -> str:
    """下载系数 → 展示文本：0=FREE，<1 显示百分比，>=1 不显示。"""
    try:
        value = float(factor)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return "FREE"
    if value < 1:
        return f"{int(round(value * 100))}%"
    return ""


def _mteam_discount(status: dict):
    """从 M-Team status 取 (下载系数, 免费截止时间)。"""
    st = status if isinstance(status, dict) else {}
    disc = str(st.get("discount") or "")
    dvf = MT_DOWNLOAD_FACTOR.get(disc, 1.0)
    freedate = str(st.get("discountEndTime") or "")
    rule = st.get("promotionRule") or {}
    if isinstance(rule, dict) and rule:
        rdisc = str(rule.get("discount") or "")
        dvf = MT_DOWNLOAD_FACTOR.get(rdisc, dvf)
        freedate = str(rule.get("endTime") or freedate)
    single = st.get("mallSingleFree") or {}
    if isinstance(single, dict) and str(single.get("status") or "") == "ONGOING":
        dvf = 0.0
        freedate = str(single.get("endDate") or freedate)
    return dvf, freedate


# ── M-Team ────────────────────────────────────────────────────────────────


def mteam_search_payload(keyword: str, mode: str | None = "adult", page: int = 0) -> dict:
    """成人区必须显式带 mode=adult；常规区不带 mode。"""
    body = {
        "keyword": keyword or "",
        "categories": [],
        "pageNumber": int(page or 0) + 1,
        "pageSize": PAGE_SIZE,
        "visible": 1,
    }
    if mode:
        body["mode"] = mode
    return body


def _mteam_rows(site: dict, payload, host: str) -> list[dict]:
    root = payload if isinstance(payload, dict) else {}
    data = root.get("data") if isinstance(root.get("data"), dict) else {}
    rows = data.get("data") if isinstance(data.get("data"), list) else []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = row.get("status") or {}
        dvf, _until = _mteam_discount(status)
        label = discount_label(dvf)
        tid = str(row.get("id") or "")
        out.append(
            {
                "site_id": site.get("id", ""),
                "site_name": site.get("name") or "",
                "torrent_id": tid,
                "title": str(row.get("name") or ""),
                "subtitle": str(row.get("smallDescr") or ""),
                "size": int(row.get("size") or 0),
                "seeders": int(status.get("seeders") or 0),
                "leechers": int(status.get("leechers") or 0),
                "category": str(row.get("category") or ""),
                "created_at": str(row.get("createdDate") or ""),
                "discount_label": label,
                "page_url": f"https://{host}/detail/{tid}" if host else "",
            }
        )
    return out


def _search_mteam(site: dict, api_key: str, keyword: str, page: int, client):
    name = site.get("name") or "M-Team"
    host = mteam_api_host(site)
    if not host:
        return [], f"{name} 未配置站点域名，已跳过"
    url = f"https://{host}/api/torrent/search"
    headers = {"Accept": "application/json, text/plain, */*", "x-api-key": api_key}

    # 成人区
    payload, err = _post_json(client, url, headers, mteam_search_payload(keyword, "adult", page), api_key)
    if payload is None:
        return [], f"{name} 搜索失败：{err or '无响应'}"
    code = payload.get("code") if isinstance(payload, dict) else None
    if code not in (0, "0", None):
        msg = payload.get("message") if isinstance(payload, dict) else ""
        return [], _redact(f"{name} 返回错误：{msg or code}", api_key)
    rows = _mteam_rows(site, payload, host)
    if rows:
        return rows, f"{name} 成人区命中 {len(rows)} 条"

    # 常规区兜底
    payload2, err2 = _post_json(client, url, headers, mteam_search_payload(keyword, None, page), api_key)
    if payload2 is None:
        return [], f"{name} 成人区无结果，常规区失败：{err2 or '无响应'}"
    code2 = payload2.get("code") if isinstance(payload2, dict) else None
    if code2 not in (0, "0", None):
        msg = payload2.get("message") if isinstance(payload2, dict) else ""
        return [], _redact(f"{name} 常规区返回错误：{msg or code2}", api_key)
    rows2 = _mteam_rows(site, payload2, host)
    if rows2:
        return rows2, f"{name} 常规区命中 {len(rows2)} 条（成人区无结果）"
    return [], f"{name} 未命中（成人区 + 常规区都为空）"


def _mteam_dl_token(site: dict, api_key: str, torrent_id: str, client):
    host = mteam_api_host(site)
    if not host:
        return "", "站点未配置域名"
    # M-Team 换票参数必须放 query string，放 body 会返回「參數錯誤」
    try:
        resp = client.post(
            f"https://{host}/api/torrent/genDlToken",
            headers={"Accept": "application/json", "x-api-key": api_key},
            params={"id": str(torrent_id)},
        )
    except Exception as exc:  # noqa: BLE001
        return "", _redact(f"请求异常：{type(exc).__name__}", api_key)
    data, err = _parse_response(resp, api_key)
    if data is None:
        return "", err or "换票失败"
    code = data.get("code") if isinstance(data, dict) else None
    if code not in (0, "0", None):
        msg = data.get("message") if isinstance(data, dict) else ""
        return "", _redact(f"换票返回错误：{msg or code}", api_key)
    url = data.get("data") if isinstance(data, dict) else ""
    if not isinstance(url, str) or not url:
        return "", "换票响应里没有下载地址"
    return url, ""


# ── Rousi ─────────────────────────────────────────────────────────────────


def _rousi_rows(site: dict, payload, host: str) -> list[dict]:
    root = payload if isinstance(payload, dict) else {}
    data = root.get("data") if isinstance(root.get("data"), dict) else {}
    rows = data.get("torrents") if isinstance(data.get("torrents"), list) else []
    out = []
    for row in rows:
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        promo_raw = row.get("promotion") or {}
        dvf = 1.0
        if isinstance(promo_raw, dict) and promo_raw.get("is_active"):
            try:
                dvf = float(promo_raw.get("down_multiplier", 1.0))
            except (TypeError, ValueError):
                dvf = 1.0
        label = discount_label(dvf)
        raw_cat = row.get("category")
        if isinstance(raw_cat, dict):
            cat = str(raw_cat.get("slug") or raw_cat.get("name") or "")
        else:
            cat = str(raw_cat or "")
        tid = str(row.get("id") or "")
        out.append(
            {
                "site_id": site.get("id", ""),
                "site_name": site.get("name") or "",
                "torrent_id": tid,
                "title": str(row.get("title") or ""),
                "subtitle": str(row.get("subtitle") or ""),
                "size": int(row.get("size") or 0),
                "seeders": int(row.get("seeders") or 0),
                "leechers": int(row.get("leechers") or 0),
                "category": cat,
                "created_at": str(row.get("created_at") or ""),
                "discount_label": label,
                "page_url": f"https://{host}/torrents/{tid}" if host else "",
            }
        )
    return out


def _search_rousi(site: dict, api_key: str, keyword: str, page: int, client):
    name = site.get("name") or "Rousi"
    host = rousi_host(site)
    if not host:
        return [], f"{name} 未配置站点域名，已跳过"
    data, err = _get_json(
        client,
        f"https://{host}/api/v1/torrents",
        {"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
        {"keyword": keyword, "page": int(page or 0) + 1, "page_size": PAGE_SIZE},
        api_key,
    )
    if data is None:
        return [], f"{name} 搜索失败：{err or '无响应'}"
    rows = _rousi_rows(site, data, host)
    if rows:
        return rows, f"{name} 命中 {len(rows)} 条"
    return [], f"{name} 未命中"


def _rousi_download_url(site: dict, api_key: str, torrent_id: str, client):
    host = rousi_host(site)
    if not host:
        return "", "站点未配置域名"
    data, err = _get_json(
        client,
        f"https://{host}/api/v1/torrents/{torrent_id}",
        {"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
        None,
        api_key,
    )
    if data is None:
        return "", err or "取下载地址失败"
    inner = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
    url = inner.get("download_url")
    if not isinstance(url, str) or not url:
        return "", "响应里没有 download_url"
    return url, ""


# ── 统一入口 ──────────────────────────────────────────────────────────────


def _make_client() -> httpx.Client:
    return httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=False)


def search(config, keyword: str, page: int = 0, http_client=None):
    """遍历启用站点搜索，返回 (统一 item 列表, 每站点中文提示)。"""
    items: list[dict] = []
    messages: list[str] = []
    sites = [
        s for s in ((config or {}).get("sites") or [])
        if isinstance(s, dict) and s.get("enabled")
    ]
    if not sites:
        return items, ["未启用任何站点"]

    own = http_client is None
    client = http_client if http_client is not None else _make_client()
    try:
        for site in sites:
            kind = detect_site_kind(site)
            name = site.get("name") or site.get("id") or "站点"
            if not kind:
                messages.append(f"{name} 暂不支持（仅支持 M-Team / Rousi）")
                continue
            api_key = config_store.site_api_key(config, site.get("id", ""))
            if not api_key:
                messages.append(f"{name} 未配置 API Key，已跳过")
                continue
            if kind == "mteam":
                got, msg = _search_mteam(site, api_key, keyword, page, client)
            else:
                got, msg = _search_rousi(site, api_key, keyword, page, client)
            items.extend(got)
            messages.append(msg)
    finally:
        if own:
            client.close()
    return items, messages


def download_url(config, site_id: str, torrent_id: str, http_client=None):
    """按站点类型换票，返回 (下载地址, error)；不编造伪协议地址。"""
    site = None
    for item in (config or {}).get("sites") or []:
        if isinstance(item, dict) and item.get("id") == site_id:
            site = item
            break
    if site is None:
        return "", "未找到站点"
    kind = detect_site_kind(site)
    if not kind:
        return "", "站点类型不支持"
    api_key = config_store.site_api_key(config, site_id)
    if not api_key:
        return "", "站点未配置 API Key"
    tid = str(torrent_id or "").strip()
    if not tid:
        return "", "种子 ID 为空"

    own = http_client is None
    client = http_client if http_client is not None else _make_client()
    try:
        if kind == "mteam":
            return _mteam_dl_token(site, api_key, tid, client)
        return _rousi_download_url(site, api_key, tid, client)
    finally:
        if own:
            client.close()
