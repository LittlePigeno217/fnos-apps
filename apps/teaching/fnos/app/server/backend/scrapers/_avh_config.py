"""
刮削器配置适配层。

⚠️ 2026-12-09 为什么需要这个文件
------------------------------------------------------------
`scrapers/` 这批代码是从 seaside111/jav-search 移植过来的，原项目有个
`config_manager.load()` 返回整个配置 dict。Teaching 的配置存在 SQLite
（settings 表 + kv 表），没有那个模块。

这里提供一个同名同签名的 `load()`，把 Teaching 的配置翻译成原项目
期望的键名，这样 `scrapers/` 里的代码**一行都不用改**。

原项目用到的配置键（已全部覆盖）：
    proxy                       全局代理 URL
    javdb_flaresolverr_url      JavDB 的 FlareSolverr 地址
    fc2_flaresolverr_url        FC2 的 FlareSolverr 地址
    javdb_flaresolverr_use_proxy    FlareSolverr 是否复用主代理
    fc2_flaresolverr_use_proxy     同上（FC2）
    fc2_missav_enabled          MissAV 备用源开关
    fc2_missav_base             MissAV 自定义域名
"""

from __future__ import annotations

import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)


def _db():
    """延迟导入，避免循环依赖（main → scrapers → 这里 → main）。"""
    from ..runtime import db

    return db


def load() -> Dict[str, Any]:
    """
    读取刮削相关配置，键名对齐原 jav-search 项目。

    配置存在 kv 表的 `scrape_conf`（前端设置页写入），结构见
    `backend/services/scrape.py::default_conf()`。

    失败一律返回空 dict —— 刮削器内部都用了 `cfg.get(...)` 带默认值，
    配置读不到时退化成「无代理 + 无 FlareSolverr」，不会崩。
    """
    try:
        conf = _db().kv_get("scrape_conf", {}) or {}
    except Exception as e:
        logger.warning(f"读取刮削配置失败，使用默认值：{e}")
        return {}

    if not isinstance(conf, dict):
        return {}

    # 代理：刮削设置里填了「专用代理」就优先用它；
    # 留空才回落到全局「网络代理」（settings 表 key='proxy'，需开启）。
    proxy = str(conf.get("proxy") or "").strip()
    if not proxy:
        try:
            p = _db().get_setting("proxy") or {}
            if isinstance(p, dict) and p.get("enabled"):
                proxy = str(p.get("url") or "").strip()
        except Exception:
            pass

    return {
        "proxy": proxy,
        "javdb_flaresolverr_url": str(conf.get("javdb_fs_url") or "").strip(),
        "fc2_flaresolverr_url": str(conf.get("fc2_fs_url") or "").strip(),
        "javdb_flaresolverr_use_proxy": bool(conf.get("fs_use_proxy", True)),
        "fc2_flaresolverr_use_proxy": bool(conf.get("fs_use_proxy", True)),
        "fc2_missav_enabled": bool(conf.get("missav_enabled", False)),
        "fc2_missav_base": str(conf.get("missav_base") or "").strip(),
    }
