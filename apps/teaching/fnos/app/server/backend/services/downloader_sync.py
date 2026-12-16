"""qBittorrent 配置同步（compose 环境变量 → 数据库 downloaders 表）。

为什么需要这个模块
==================
`downloaders` 表是下载器配置的唯一真实来源（界面「设置 → 下载器」读写它）。
但表在 data/teaching.db 里 —— 换机器、重建数据卷就得重新在界面点一遍。

用户希望「在 compose 里配好 qB」，所以加这层单向同步：

    compose 的 QB_HOST / QB_USERNAME / QB_PASSWORD
        ↓ 容器启动时
    downloaders 表里那条默认下载器

设计原则
========
1. **只在 QB_HOST 有值时同步**。环境变量留空 = 完全不碰数据库，
   保持「界面配一次就够」的老行为。
2. **幂等**。值没变就不写库，不刷新 updated_at，重启一百次也不产生噪音。
3. **单向**。环境变量覆盖数据库，不反向写。
   ⚠️ 所以一旦在 compose 里配了 QB_HOST，界面改 qB 设置会在下次重启时被覆盖 ——
      要么两边改成一致，要么把 compose 里的 QB_HOST 删掉。
4. **密码走 secretbox 加密**。不绕过 upsert_downloader，避免明文落库。
5. 同步失败**不影响启动**，只记 warning。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from .. import config
from ..db.conn import Database

logger = logging.getLogger(__name__)


def _db() -> Database:
    """拿数据库实例。延迟创建，避免 import 期就读盘。"""
    return Database(config.DB_PATH)


def _wanted() -> Optional[Dict[str, Any]]:
    """从环境变量读出期望的下载器配置。没配 QB_HOST 就返回 None。"""
    host = (config.QB_HOST or "").strip()
    if not host:
        return None
    return {
        "name": (config.QB_NAME or "QB").strip() or "QB",
        "type": "qbittorrent",
        "host": host,
        "username": (config.QB_USERNAME or "").strip(),
        "password": config.QB_PASSWORD or "",
        "is_default": 1,
        "enabled": 1,
    }


def sync_from_env() -> None:
    """把 compose 里的 qB 配置同步进 downloaders 表。

    在 startup 调用。任何异常都吞掉，绝不阻断服务启动。
    """
    try:
        want = _wanted()
        if want is None:
            logger.debug("QB_HOST 未配置，跳过下载器同步（沿用数据库里的设置）")
            return

        db = _db()
        rows = db.list_downloaders()

        # 找目标行：优先同名，其次默认下载器，最后第一条
        target = None
        for r in rows:
            if (r.get("name") or "").strip() == want["name"]:
                target = r
                break
        if target is None:
            for r in rows:
                if r.get("is_default"):
                    target = r
                    break
        if target is None and rows:
            target = rows[0]

        if target is None:
            # 库里一条都没有 —— 直接建
            did = db.upsert_downloader(want)
            logger.info(
                "已从环境变量创建下载器：%s → %s", want["name"], want["host"]
            )
            return

        # 对比现有值，只写有变化的字段（保持幂等）
        diff: Dict[str, Any] = {}
        for f in ("name", "type", "host", "username", "password"):
            cur = target.get(f)
            new = want.get(f)
            # password 在 list_downloaders 里已解密，可直接比对
            if (cur or "") != (new or ""):
                diff[f] = new
        for f in ("is_default", "enabled"):
            if int(target.get(f) or 0) != int(want.get(f) or 0):
                diff[f] = want[f]

        if not diff:
            logger.info(
                "下载器配置与环境变量一致，无需更新：%s → %s",
                want["name"],
                want["host"],
            )
            return

        diff["id"] = target["id"]
        db.upsert_downloader(diff)

        # 日志里不回显密码
        shown = {k: ("***" if k == "password" else v) for k, v in diff.items() if k != "id"}
        logger.info(
            "已从环境变量更新下载器 #%s：%s", target["id"], shown
        )
        logger.info(
            "⚠️  注意：以后在界面改 qB 设置，重启会被 compose 里的 QB_* 覆盖。"
            "如需改为界面管理，请从 compose 删掉 QB_HOST。"
        )
    except Exception as exc:  # 同步失败不能影响服务
        logger.warning("下载器同步失败（不影响启动）：%s", exc)
