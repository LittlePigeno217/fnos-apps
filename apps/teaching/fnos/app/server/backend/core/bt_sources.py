"""
外部 BT / 资源库源配置。

⚠️ 契约照抄原插件 `btsources.py` + `settingsModel.ts` 的 `BtSourceItem`（2026-12-04）。

存储：kv 表 `bt_sources` 键，值是列表。本服务不读 MP 的插件配置，
独立维护一份，避免写坏 MP。

字段：
    id         稳定标识（前端增删靠它）
    name       显示名
    protocol   jackett / prowlarr / torznab / newznab / bt / api
    url        基地址
    apikey     密钥（GET 时回原文，前端要能编辑）
    enabled    是否启用
    priority   优先级（小的先搜）
    verifySsl  是否校验证书
"""

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

#: 认得的协议
PROTOCOLS: List[str] = [
    "jackett",
    "prowlarr",
    "torznab",
    "newznab",
    "bt",
    "api",
]

#: 协议的中文标签
PROTOCOL_LABELS: Dict[str, str] = {
    "jackett": "Jackett",
    "prowlarr": "Prowlarr",
    "torznab": "Torznab",
    "newznab": "Newznab",
    "bt": "BT 资源库",
    "api": "通用 API",
}


def valid_url(value: Any) -> bool:
    """地址合法性：与前端 `btSourceUrlOk()` 同口径（只认 http/https 且要有主机名）。"""
    text = str(value or "").strip()
    if not text:
        return False
    try:
        p = urlparse(text)
    except Exception:
        return False
    return p.scheme in ("http", "https") and bool(p.hostname)


def _clean_id(value: Any, fallback: str) -> str:
    """id 只留字母数字下划线短横，避免注入。"""
    text = re.sub(r"[^A-Za-z0-9_\-]", "", str(value or ""))
    return text[:40] or fallback


def normalize_source(raw: Any, index: int = 0) -> Optional[Dict[str, Any]]:
    """
    归一单条 BT 源。地址非法就返回 None（整条丢弃，不留半条脏数据）。
    """
    if not isinstance(raw, dict):
        return None

    url = str(raw.get("url") or "").strip()
    if not valid_url(url):
        return None

    protocol = str(raw.get("protocol") or "").strip().lower()
    if protocol not in PROTOCOLS:
        protocol = "jackett"

    try:
        priority = int(raw.get("priority") or index + 1)
    except (TypeError, ValueError):
        priority = index + 1

    return {
        "id": _clean_id(raw.get("id"), f"src{index + 1}"),
        "name": str(raw.get("name") or "").strip()[:60] or f"源 {index + 1}",
        "protocol": protocol,
        "url": url,
        "apikey": str(raw.get("apikey") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
        "priority": max(1, priority),
        "verifySsl": bool(raw.get("verifySsl", True)),
    }


def normalize_sources(raw: Any) -> List[Dict[str, Any]]:
    """
    归一整个列表：逐条清洗、id 去重、按 priority 排序。
    """
    if isinstance(raw, str):
        return []
    if not isinstance(raw, list):
        return []

    out: List[Dict[str, Any]] = []
    seen: set = set()

    for i, item in enumerate(raw):
        src = normalize_source(item, i)
        if not src:
            continue
        # id 撞了就补后缀，不然前端删 A 会删掉 B
        base = src["id"]
        n = 2
        while src["id"] in seen:
            src["id"] = f"{base}{n}"
            n += 1
        seen.add(src["id"])
        out.append(src)

    out.sort(key=lambda x: x["priority"])
    return out


def summarize(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    给 /bootstrap 用的摘要版：**不带 apikey 原文**，只给 hasApikey。

    原插件同样处理：`/bootstrap` 是首屏常驻调用，密钥不该每次回传。
    """
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "protocol": s["protocol"],
            "enabled": s["enabled"],
            "priority": s["priority"],
            "hasApikey": bool(s.get("apikey")),
        }
        for s in sources
    ]
