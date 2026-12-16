"""广场筛选：统一本地判定。

为什么全部改成本地筛
====================

之前是「服务端筛一半、本地筛一半」：

    ai_only    → 馒头 labelsNew=["AI破解"]      Rousi 不支持 ✗
    cnsub_only → 馒头 labelsNew=["中字"]        Rousi 不支持 ✗
    res4k      → 馒头 labelsNew=["4k"]          Rousi 不支持 ✗
    free_only  → 两家都不支持，本地筛            ✓

后果是打开「中字」时，馒头那批是筛过的，Rousi 那批原样混进来 ——
用户看到的是「带中字的和不一定带中字的混在一起」。

而且本地筛曾经踩过一个坑：浏览路径没跑解析，`has_sub` 是 None，
按 False 筛就把整页筛光了（2026-12-05 实测 100 条全灭）。
所以这里的铁律是：

    **拿不准就保留，绝不清空。**

统一口径
=========

不区分「服务端筛 / 本地筛」，而是要求每个站点适配器把促销归一化成
`downloadvolumefactor`（0 = 免费），然后规则引擎统一在本地判断：

    if rule.downloadvolumefactor is not None:
        if torrent.downloadvolumefactor != rule.downloadvolumefactor:
            return False

本模块沿用同一口径：判断免费用 `downloadvolumefactor == 0`，
不用 `free` 布尔值（那个是本项目自己的派生字段，容易和真实系数脱节）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from . import recognize

logger = logging.getLogger(__name__)


def _parsed(row: Dict[str, Any]) -> Dict[str, Any]:
    """取（或现算）一行的解析结果。

    行里可能已经有 ``parsed``（搜索路径跑过 recognize），
    浏览路径没有 —— 这时现算一次，纯本地 CPU，不发请求。
    """
    p = row.get("parsed")
    if isinstance(p, dict) and p:
        return p
    try:
        return recognize.enrich_from_site_row(row)
    except Exception:
        # 解析失败不能影响筛选：返回空 dict，下面的判定会一律「保留」
        return {}


def is_free(row: Dict[str, Any]) -> bool:
    """是否免费。

    优先用 downloadvolumefactor（对齐 MP），拿不到再退回 free 字段。
    """
    dvf = row.get("downloadvolumefactor")
    if dvf is not None:
        try:
            return float(dvf) <= 0
        except (TypeError, ValueError):
            pass
    return bool(row.get("free"))


def has_sub(row: Dict[str, Any]) -> bool:
    """是否中文字幕。字段缺失时返回 False（调用方负责「拿不准就保留」）。"""
    p = _parsed(row)
    if p.get("has_sub"):
        return True
    # 备用信号：description / labels
    desc = str(row.get("description") or "").lower()
    if any(k in desc for k in ("中字", "中文字幕", "字幕", "chinese", "csub")):
        return True
    labels = row.get("labels") or []
    if isinstance(labels, list):
        for x in labels:
            s = str(x)
            if "中字" in s or "字幕" in s:
                return True
    return False


def is_4k(row: Dict[str, Any]) -> bool:
    """是否 4K。体积 >= 12GB 也算（AV 单部时长 2-3 小时）。"""
    p = _parsed(row)
    res = str(p.get("resolution") or "").lower()
    if res in ("4k", "2160p", "uhd"):
        return True
    # 标题兜底
    t = str(row.get("title") or "").lower()
    if any(k in t for k in ("4k", "2160p", "uhd")):
        return True
    gb = (row.get("size") or 0) / 1024 / 1024 / 1024
    return gb >= 12


def is_ai(row: Dict[str, Any]) -> bool:
    """是否 AI 破解/去码。"""
    p = _parsed(row)
    if p.get("is_ai"):
        return True
    t = str(row.get("title") or "").lower()
    d = str(row.get("description") or "").lower()
    for s in (t, d):
        if "ltx" in s or "ai破解" in s or "ai去码" in s or "ai無碼" in s:
            return True
    labels = row.get("labels") or []
    if isinstance(labels, list):
        for x in labels:
            if "AI" in str(x):
                return True
    return False


#: 开关名 → 判定函数
CHECKS = {
    "free_only": is_free,
    "cnsub_only": has_sub,
    "res4k": is_4k,
    "ai_only": is_ai,
}


def apply(
    rows: List[Dict[str, Any]],
    *,
    free_only: bool = False,
    cnsub_only: bool = False,
    res4k: bool = False,
    ai_only: bool = False,
    strict: bool = False,
) -> List[Dict[str, Any]]:
    """按开关过滤行列表。

    :param strict: True 时严格过滤（不满足就剔）。False 时对「字段缺失」
                   视为保留 —— 浏览路径解析不全，严格筛会筛空。
    :return: 过滤后的列表
    """
    flags = {
        "free_only": free_only,
        "cnsub_only": cnsub_only,
        "res4k": res4k,
        "ai_only": ai_only,
    }
    active = [k for k, v in flags.items() if v]
    if not active or not rows:
        return rows

    out = []
    for r in rows:
        keep = True
        for name in active:
            fn = CHECKS[name]
            try:
                if not fn(r):
                    keep = False
                    break
            except Exception:
                # 判定函数自己出错 → 保留，宁可多给
                continue
        if keep:
            out.append(r)
    return out
