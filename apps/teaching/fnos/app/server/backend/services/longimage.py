"""
长缩略图 URL 的解析 + 缓存。

⚠️ 2026-12-08 移植自原插件 cache.py::long_url
------------------------------------------------------------
缓存策略（照抄原插件的取值）：
  · 成功 → 7 天（长图 URL 是静态资源，不会变）
  · 失败 → 2 分钟负缓存（站点临时挂了不让用户每次重开都等，
           恢复后 2 分钟就能重试）

⚠️ 为什么不用 db.kv_set(expires_at=...) 做 TTL
------------------------------------------------------------
项目里 `db.kv_get()` **完全不检查 expires_at**（backend/db/conn.py:533），
它直接 `SELECT val FROM kv WHERE key=?` 就返回了。
所以写 expires_at 是无效的 —— 过期数据会永远被返回。

这里自己存时间戳，读取时比对。key 里带 `long:` 前缀避免和别的配置撞。
"""

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Optional, Tuple

from . import longshot

logger = logging.getLogger(__name__)

#: 成功结果缓存 7 天
TTL_OK = 7 * 86400

#: 失败负缓存 2 分钟
TTL_FAIL = 120

#: kv key 前缀
_KEY_PREFIX = "long:"


def _kv_key(number: str) -> str:
    return f"{_KEY_PREFIX}{str(number or '').strip().upper()}"


def _read_cache(db: Any, number: str) -> Optional[str]:
    """
    读缓存。

    :return: 命中的 URL（可能是空串，表示「确认没有长图」）；未命中或过期返回 None
    """
    try:
        raw = db.kv_get(_kv_key(number))
    except Exception:
        return None
    if not raw:
        return None

    # 兼容两种存法：dict（带时间戳）和纯字符串（早期/手工写入）
    if isinstance(raw, dict):
        ts = float(raw.get("t") or 0)
        ttl = float(raw.get("ttl") or TTL_OK)
        if time.time() - ts > ttl:
            return None
        return str(raw.get("url") or "")
    return str(raw)


def _write_cache(db: Any, number: str, url: str) -> None:
    """写缓存。url 为空 = 确认没有长图，用短 TTL 免得反复去外部站查。"""
    payload = {
        "url": url or "",
        "t": time.time(),
        "ttl": TTL_OK if url else TTL_FAIL,
    }
    try:
        db.kv_set(_kv_key(number), payload)
    except Exception:
        logger.debug(f"长图缓存写入失败 {number}", exc_info=True)


def _make_fetcher(proxy: str) -> Any:
    """
    造一个 (url, referer) -> HTML 的抓取器。

    走全局代理（和 PT 搜索同一套配置）：projectjav / javfree 都是境外站，
    直连不稳。原插件也是 `proxies=plugin.proxy_kwargs`。
    """

    def fetch(url: str, referer: str) -> Optional[str]:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": longshot.UA,
                "Referer": referer,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ja,en;q=0.9,zh;q=0.8",
            },
        )
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=15) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            logger.debug(f"长图抓取 HTTP {e.code}：{url}")
            return None
        except Exception as e:
            logger.debug(f"长图抓取失败 {url}：{e}")
            return None

    return fetch


def resolve(db: Any, number: str, proxy: str = "", force: bool = False) -> Tuple[str, str]:
    """
    解析一个番号的长图 URL（带缓存）。

    :param db: 数据库（提供 kv_get/kv_set）
    :param number: 番号
    :param proxy: 全局代理 URL（空 = 直连）
    :param force: True 绕过缓存重新解析（前端「重试」按钮用）
    :return: (url, error) —— 成功时 error 为空串；url 可能为空（确实没有长图）
    """
    num = str(number or "").strip()
    if not num:
        return "", "缺少番号"

    if not force:
        cached = _read_cache(db, num)
        if cached is not None:
            return cached, ""

    try:
        url = longshot.resolve_long(num, _make_fetcher(proxy)) or ""
    except Exception as e:
        logger.warning(f"长图解析异常 {num}：{e}")
        return "", f"解析失败：{e}"

    _write_cache(db, num, url)
    if url:
        logger.info(f"长图解析成功 {num}：{url[:80]}")
    else:
        logger.info(f"长图未找到 {num}（两个源都没有）")
    return url, ""
