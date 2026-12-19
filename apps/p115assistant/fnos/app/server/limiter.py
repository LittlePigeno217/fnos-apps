"""115 网盘助手 FPK —— 限流模块（由 limiter.js 1:1 移植）。

与 limiter.js 算法一致：
- RateLimiter：预约式固定间隔 QPS 控制器（interval = 1/qps）
- CooldownSlot：首调立即，后续严格按 cooldown 预约
- RequestPacer：Open 总预算 + 端点族预算双层预约

asyncio 等待用 asyncio.sleep 分段实现，语义与 JS 的 setTimeout/Promise 一致。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

ROUTES = {
    "auth",
    "directory",
    "metadata",
    "upload_control",
    "download_link",
    "life_ios",
    "life_web",
    "mutation",
    "other_open",
}

# ───── RateLimitProfile ─────
PROFILE_PRESETS = {
    "conservative": {
        "open_qps": 1,
        "directory_qps": 2,
        "directory_page_cooldown": 1.5,
        "metadata_cooldown": 1.0,
        "upload_cooldown": 1.0,
        "mutation_cooldown": 1.0,
        "life_ios_cooldown": 3.0,
        "life_web_cooldown": 3.0,
        "download_link_qps": 1,
    },
    "balanced": {
        "open_qps": 2,
        "directory_qps": 4,
        "directory_page_cooldown": 0.75,
        "metadata_cooldown": 0.5,
        "upload_cooldown": 0.5,
        "mutation_cooldown": 0.5,
        "life_ios_cooldown": 2.0,
        "life_web_cooldown": 2.0,
        "download_link_qps": 1,
    },
    "fast": {
        "open_qps": 3,
        "directory_qps": 5,
        "directory_page_cooldown": 0.25,
        "metadata_cooldown": 0.25,
        "upload_cooldown": 0.25,
        "mutation_cooldown": 0.25,
        "life_ios_cooldown": 1.0,
        "life_web_cooldown": 1.0,
        "download_link_qps": 1,
    },
}


def getRateLimitProfile(name: Any) -> dict:
    n = str(name or "").strip().lower()
    return PROFILE_PRESETS.get(n) or PROFILE_PRESETS["balanced"]


get_rate_limit_profile = getRateLimitProfile


def _check_cancelled(cancelled: Callable[[], Any] | None) -> bool:
    if cancelled:
        try:
            return bool(cancelled())
        except Exception:
            # 忽略取消判断异常
            return False
    return False


async def sleepSegmented(seconds: Any, cancelled: Callable[[], Any] | None = None) -> None:
    """分段 sleep：每 0.1s 检查一次取消源，避免整段等待无法中止。"""
    try:
        remaining = max(0.0, float(seconds or 0))
    except (TypeError, ValueError):
        remaining = 0.0
    if remaining <= 0:
        return
    while True:
        await asyncio.sleep(0.1)
        if _check_cancelled(cancelled):
            return
        remaining -= 0.1
        if remaining <= 0:
            return


sleep_segmented = sleepSegmented


def _now_seconds() -> float:
    return time.time()


class RateLimiter:
    def __init__(self, qps: float):
        self.interval = 0.0 if qps <= 0 else 1.0 / qps
        self._nextAllowedAt = 0.0
        self._reserved = False

    async def acquire(self, cancelled: Callable[[], Any] | None = None) -> None:
        if cancelled and cancelled():
            return
        now = _now_seconds()
        if not self._reserved:
            reserved_at = now
            self._reserved = True
        else:
            reserved_at = max(now, self._nextAllowedAt)
        self._nextAllowedAt = reserved_at + self.interval
        delay = max(0.0, reserved_at - now)
        if delay > 0:
            await sleepSegmented(delay, cancelled)


class CooldownSlot:
    def __init__(self, cooldown: float):
        self.cooldown = max(0.0, cooldown)
        self._nextAllowedAt = 0.0
        self._reserved = False

    async def acquire(self, cancelled: Callable[[], Any] | None = None) -> None:
        if cancelled and cancelled():
            return
        now = _now_seconds()
        if not self._reserved:
            reserved_at = now
            self._reserved = True
        else:
            reserved_at = max(now, self._nextAllowedAt)
        self._nextAllowedAt = reserved_at + self.cooldown
        delay = max(0.0, reserved_at - now)
        if delay > 0:
            await sleepSegmented(delay, cancelled)

    async def acquireAfter(self, cancelled: Callable[[], Any] | None = None) -> None:
        if cancelled and cancelled():
            return
        now = _now_seconds()
        reserved_at = max(now, self._nextAllowedAt) if self._reserved else now
        target = reserved_at + self.cooldown
        self._nextAllowedAt = target
        self._reserved = True
        delay = max(0.0, target - now)
        if delay > 0:
            await sleepSegmented(delay, cancelled)

    acquire_after = acquireAfter


def _opt(opts: Any, camel: str, snake: str, default: Any = None) -> Any:
    if opts is None:
        return default
    if isinstance(opts, dict):
        if camel in opts:
            return opts[camel]
        if snake in opts:
            return opts[snake]
        return default
    if hasattr(opts, camel):
        return getattr(opts, camel)
    if hasattr(opts, snake):
        return getattr(opts, snake)
    return default


class RequestPacer:
    def __init__(self, profile: Any = "balanced"):
        p = getRateLimitProfile(profile) if isinstance(profile, str) else profile
        self.openGlobal = RateLimiter(p["open_qps"])
        self.open_global = self.openGlobal
        self.directoryPage = CooldownSlot(p["directory_page_cooldown"])
        self.directory_page = self.directoryPage
        self._routes = {
            "auth": CooldownSlot(p["metadata_cooldown"]),
            "directory": RateLimiter(p["directory_qps"]),
            "metadata": CooldownSlot(p["metadata_cooldown"]),
            "upload_control": CooldownSlot(p["upload_cooldown"]),
            "download_link": RateLimiter(p["download_link_qps"]),
            "life_ios": CooldownSlot(p["life_ios_cooldown"]),
            "life_web": CooldownSlot(p["life_web_cooldown"]),
            "mutation": CooldownSlot(p["mutation_cooldown"]),
            "other_open": CooldownSlot(p["metadata_cooldown"]),
        }

    async def acquire(self, route: Any, opts: Any = None) -> None:
        if opts is None:
            opts = {}
        normalized = str(route or "").strip().lower()
        target_route = normalized
        is_open = _opt(opts, "isOpen", "is_open", False)
        cancelled = _opt(opts, "cancelled", "cancelled", None)
        if is_open and normalized not in ROUTES:
            target_route = "other_open"
        if is_open:
            await self.openGlobal.acquire(cancelled)
        slot = self._routes.get(target_route)
        if slot is not None:
            await slot.acquire(cancelled)

    async def acquireDirectoryPage(self, cancelled: Callable[[], Any] | None = None) -> None:
        await self.directoryPage.acquireAfter(cancelled)

    acquire_directory_page = acquireDirectoryPage


__all__ = [
    "ROUTES",
    "PROFILE_PRESETS",
    "getRateLimitProfile",
    "get_rate_limit_profile",
    "sleepSegmented",
    "sleep_segmented",
    "RateLimiter",
    "CooldownSlot",
    "RequestPacer",
]
