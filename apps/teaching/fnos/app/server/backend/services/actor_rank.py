"""演员榜本地日更缓存。

需求：演员榜每天自动更新一次榜单到本地，前端演员榜直接读取本地。
实现：
- 每天每个 kind（censored/uncensored/western）预取前 N 页演员榜，
  落 kv（`actor_rank:<kind>`，含 fetched_at 日期戳），进程内镜像加速。
- `GET /api/actors` 优先读本地缓存：命中且是今天抓的 → 直接返回（零源站请求）；
  没有当天数据 → 触发后台日更线程并回落源站抓取（保证首次可用）。
- 日更线程在 start_background（服务启动）与每天首次访问时懒触发，一天只跑一轮。

⚠️ 线程里跑同步源站抓取（javdb client 是同步的），不阻塞事件循环。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: 每个 kind 预取的页数（挑选弹窗一般翻不了太深，5 页 × 50 ≈ 250 人够用）
PAGES_PER_KIND = 5
#: 支持的榜单分类
KINDS = ("censored", "uncensored", "western")

_KEY_PREFIX = "actor_rank:"
#: 进程内镜像：key -> (payload dict, fetched_date str)
_mirror: Dict[str, Dict[str, Any]] = {}
_mirror_lock = threading.Lock()
#: 日更去重：date -> True（当天已跑过一轮）
_refresh_dates: Dict[str, bool] = {}
_refresh_lock = threading.Lock()
_refreshing = threading.Event()


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _kv_key(kind: str) -> str:
    return _KEY_PREFIX + kind


def _db():
    from ..runtime import db  # 延迟导入，避免循环

    return db


def _load_kind(kind: str) -> Optional[Dict[str, Any]]:
    """读本地缓存（进程镜像 → kv）。返回 dict 或 None。"""
    with _mirror_lock:
        hit = _mirror.get(_kv_key(kind))
    if hit is not None:
        return hit
    try:
        raw = _db().kv_get(_kv_key(kind))
    except Exception:
        logger.warning("[actor_rank] 本地缓存读取失败", exc_info=True)
        return None
    if isinstance(raw, dict) and raw.get("actors"):
        with _mirror_lock:
            _mirror[_kv_key(kind)] = raw
        return raw
    return None


def _save_kind(kind: str, payload: Dict[str, Any]) -> None:
    """写本地缓存：kv 永久保存 + 进程镜像。"""
    payload = dict(payload)
    payload["fetched_date"] = _today()
    with _mirror_lock:
        _mirror[_kv_key(kind)] = payload
    try:
        _db().kv_set(_kv_key(kind), payload)
    except Exception:
        logger.warning("[actor_rank] 本地缓存写入失败", exc_info=True)


def is_fresh(kind: str) -> bool:
    """本地缓存是否是今天抓的。"""
    data = _load_kind(kind)
    return bool(data and data.get("fetched_date") == _today())


def get_local_page(kind: str, page: int) -> Optional[Dict[str, Any]]:
    """从本地缓存切一页给前端；页超出缓存范围返回 None（走源站翻页）。"""
    data = _load_kind(kind)
    if not data:
        return None
    actors: List[Dict[str, Any]] = data.get("actors") or []
    per = data.get("per_page") or 50
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    start = (page - 1) * per
    chunk = actors[start:start + per]
    if not chunk:
        return None
    return {
        "actors": chunk,
        "page": page,
        "kind": kind,
        "has_more": start + per < len(actors),
        "total_pages": max(1, (len(actors) + per - 1) // per),
        "from_local": True,
        "fetched_date": data.get("fetched_date") or "",
    }


def _fetch_kind(kind: str, page: int) -> Optional[Dict[str, Any]]:
    """抓一页源站演员榜（同步，线程内调用）。

    priority=USER(0)：演员榜是用户主动浏览的内容，日更不应被
    detail 预取（PREFETCH=2）的当日额度挤掉——quota_day 拦截时
    USER 优先放行，保证「每天自动更新一次」能落地。

    client.actors_library 只在网页优先/降级窗口时走网页；默认 CLI
    主线模式下它直接返回 None（CLI 无分页演员库）。日更为此在
    client 失败后直接调 javdb_web.actors_library（cookies 持久化、
    计入站点预算），保证日更不依赖当前模式。
    """
    from ..clients import javdb
    from ..clients import javdb_web

    jc = javdb.get_client()
    try:
        data = jc.actors_library(page, kind, priority=0)
        if data and data.get("actors"):
            return data
    except Exception:
        logger.warning("[actor_rank] client 抓取失败 kind=%s p%s", kind, page, exc_info=True)
    if not javdb.get_client().web_available():
        return None
    try:
        data = javdb_web.actors_library(page, kind)
        if data and data.get("actors"):
            return data
    except Exception:
        logger.warning("[actor_rank] 网页直抓失败 kind=%s p%s", kind, page, exc_info=True)
    return None


def refresh_all(force: bool = False) -> Dict[str, Any]:
    """日更一轮：每个 kind 预取 PAGES_PER_KIND 页合并落盘。返回摘要。"""
    today = _today()
    with _refresh_lock:
        if not force and _refresh_dates.get(today):
            return {"skipped": True, "date": today}
        if _refreshing.is_set():
            return {"skipped": True, "reason": "running"}
        _refreshing.set()
        _refresh_dates[today] = True

    summary: Dict[str, Any] = {"date": today, "kinds": {}}
    try:
        for kind in KINDS:
            actors: List[Dict[str, Any]] = []
            if not force:
                old = _load_kind(kind) or {}
                actors = list(old.get("actors") or [])
            for page in range(1, PAGES_PER_KIND + 1):
                data = _fetch_kind(kind, page)
                if not data or not data.get("actors"):
                    break
                actors = _merge_actors(actors, data.get("actors") or [])
                time.sleep(2)  # 页间留间隔，避免连续请求触发风控
            if actors:
                _save_kind(kind, {
                    "actors": actors,
                    "per_page": 50,
                    "kind": kind,
                })
            summary["kinds"][kind] = len(actors)
    finally:
        _refreshing.clear()
    logger.info("[actor_rank] 日更完成：%s", summary)
    return summary


def _merge_actors(base: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 id+名字去重合并，保持榜单顺序（新页追加在后面）。"""
    seen = set()
    out: List[Dict[str, Any]] = []
    for a in list(base) + list(incoming):
        if not isinstance(a, dict):
            continue
        key = (str(a.get("id") or ""), str(a.get("name") or ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def trigger_daily_refresh(force: bool = False) -> bool:
    """懒触发日更：当天没跑过就起后台线程，立即返回不阻塞。"""
    today = _today()
    with _refresh_lock:
        if not force and _refresh_dates.get(today):
            return False
        if _refreshing.is_set():
            return False
    # 标记放到线程内 refresh_all 里做（这里只判重），避免预标记
    # 让 scheduler 起的线程被 skipped。
    threading.Thread(target=refresh_all, kwargs={"force": force}, daemon=True,
                     name="actor-rank-refresh").start()
    return True


def start_daily_scheduler() -> None:
    """启动每天定时刷新守护线程（启动时跑一轮，之后每 6 小时检查一次日期）。

    放在 runtime.start_background 里启动；线程退出由 stop 标志控制。
    """
    def _loop():
        while True:
            try:
                trigger_daily_refresh()
            except Exception:
                logger.warning("[actor_rank] 定时刷新异常", exc_info=True)
            time.sleep(6 * 3600)

    threading.Thread(target=_loop, daemon=True, name="actor-rank-scheduler").start()
