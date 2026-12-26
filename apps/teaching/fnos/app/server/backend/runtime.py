"""原版 standalone 后端的运行时单例。

原版 `backend/main.py` 在模块级构造 db / downloader / searcher / push_queue /
sub_scheduler / scrape_monitor，其余模块用 `from ..main import db` 取用。
移植进 fnOS 后不能加载原版 main.py（它会创建第二个 FastAPI app、挂静态目录），
所以把全局实例集中到这里，其余模块改为 `from ..runtime import ...`。

注意：
- 本模块只建实例，不建 app、不注册路由。
- 线程（推送队列 / 订阅调度 / 刮削监控）由 fnOS 主入口的 lifespan 负责 start/stop。
"""

from __future__ import annotations

import logging
import os

# ⚠️ 必须在任何网络请求之前执行：强制出站走 IPv4。
# 原版 main.py 顶部第一件事就是它（本机 IPv6 能解析但不通，Cloudflare 直接 403）。
# 这里同样放在所有业务 import 之前；失败不影响启动。
try:
    from . import netprefer

    netprefer.install()
except Exception:  # noqa: BLE001 - 网络偏好失败不应阻断启动
    logging.getLogger(__name__).warning("IPv4 优先补丁安装失败，继续使用系统默认解析", exc_info=True)

from . import config

# 原版部分模块（secretbox / _detailcache / javdb / cache / scrape_monitor）在导入时
# 直接读 DATA_DIR 环境变量。fnOS 主入口只设了 TEACHING_DATA_DIR，这里统一桥接，
# 保证所有落盘路径都指向同一个 @appdata 目录。必须在导入这些模块之前执行。
os.environ.setdefault("DATA_DIR", str(config.DATA_DIR))

from .db.conn import Database
from .services.download import DownloadService
from .services.search import SearchService
from .services.push_queue import PushQueue
from .services import sub_scheduler as sub_sched_mod
from .services import cache as cache_service
from .services.scrape_monitor import ScrapeMonitor

logger = logging.getLogger(__name__)

#: 数据库（fnOS 下 DATA_DIR = TEACHING_DATA_DIR）
db = Database(config.DB_PATH)

#: 跨站搜索 / 下载 / 推送队列 / 定时任务
searcher = SearchService()
downloader = DownloadService(db)
push_queue = PushQueue(db, downloader)
sub_scheduler = sub_sched_mod.SubScheduler(db, searcher, push_queue=push_queue)
scrape_monitor = ScrapeMonitor(db)


def apply_configured_cache_root(database=None) -> str:
    """把规则里保存的缓存目录应用到进程环境；空值恢复启动时的部署默认。"""
    target = database or db
    try:
        raw = str((target.get_rule() or {}).get("cache_root") or "").strip()
    except Exception:  # noqa: BLE001 - 老库/坏数据不应阻断启动
        logger.warning("读取缓存目录设置失败，使用默认目录", exc_info=True)
        raw = ""
    try:
        return cache_service.set_configured_root(raw)
    except Exception:  # noqa: BLE001 - 失效路径不应阻断启动
        logger.warning("应用缓存目录设置失败，使用默认目录", exc_info=True)
        return ""


apply_configured_cache_root()

# 旧默认位置（/cache/images）的存量缓存一次性搬进新默认目录（data/cache）。
# 用户配置过自己的缓存目录时不会触发。
try:
    _migrated = cache_service.migrate_legacy_cache()
    if _migrated:
        logger.info(_migrated)
    # 散在 DATA_DIR 的旧分区（meta/cache/detailcache）也一并搬进缓存根
    _moved = cache_service.migrate_legacy_subdirs()
    if _moved:
        logger.info(f"旧缓存分区迁移完成（{_moved} 项）")
except Exception:  # noqa: BLE001 - 迁移失败不阻断启动
    logger.warning("缓存目录迁移检查失败", exc_info=True)

# 与原版 main 一致：确保认证 token 就绪（与 fnOS 主入口共用 DATA_DIR/auth_token）。
try:
    config.ensure_auth_token()
except Exception:  # noqa: BLE001
    logger.warning("确保认证 token 失败（不影响启动）", exc_info=True)


def rebind(data_dir: str) -> bool:
    """把全局实例重新绑定到指定数据目录（主入口 data_dir 与当前不一致时调用）。

    返回是否发生了重绑定。测试里每个用例用独立临时目录，避免拿到上一个用例
    已被删除的数据库；生产环境主入口与 TEACHING_DATA_DIR 一致，通常不会触发。
    """
    global db, searcher, downloader, push_queue, sub_scheduler, scrape_monitor

    target = os.path.abspath(str(data_dir))
    if os.path.abspath(str(config.DATA_DIR)) == target:
        return False

    stop_background()
    try:
        from .core import crypto as _core_crypto
        _core_crypto.reset_key_cache()
    except Exception:
        pass
    try:
        import crypto as _top_crypto
        _top_crypto.reset_key_cache()
    except Exception:
        pass
    os.environ["DATA_DIR"] = target
    os.environ["TEACHING_DATA_DIR"] = target
    config.DATA_DIR = __import__("pathlib").Path(target)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.DB_PATH = str(config.DATA_DIR / "teaching.db")
    config.IMAGE_DIR = cache_service.image_root()
    config.IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    # token 可能已被上一个数据目录缓存（ensure_auth_token 会写模块级 AUTH_TOKEN），
    # 换目录后必须清空，否则 get_token 仍返回旧 token。
    # ⚠️ 但 AUTH_TOKEN 环境变量是显式配置（compose），不能丢 —— 按环境重新取。
    config.AUTH_TOKEN = (os.environ.get("AUTH_TOKEN") or "").strip()

    db = Database(config.DB_PATH)
    searcher = SearchService()
    downloader = DownloadService(db)
    push_queue = PushQueue(db, downloader)
    sub_scheduler = sub_sched_mod.SubScheduler(db, searcher, push_queue=push_queue)
    scrape_monitor = ScrapeMonitor(db)
    apply_configured_cache_root(db)
    return True


def start_background() -> None:
    """启动后台线程：推送队列 / 订阅调度 / 刮削监控 / 演员榜日更。单个失败不影响其它。"""
    try:
        from .services import actor_rank

        actor_rank.start_daily_scheduler()
    except Exception:  # noqa: BLE001
        logger.warning("演员榜日更调度启动失败", exc_info=True)
    for name, obj in (
        ("push_queue", push_queue),
        ("sub_scheduler", sub_scheduler),
        ("scrape_monitor", scrape_monitor),
    ):
        try:
            obj.start()
        except Exception:  # noqa: BLE001
            logger.warning("后台任务启动失败：%s", name, exc_info=True)


def stop_background() -> None:
    """停止后台线程；对象没有 stop() 或停止失败都只记日志。"""
    for name, obj in (
        ("push_queue", push_queue),
        ("sub_scheduler", sub_scheduler),
        ("scrape_monitor", scrape_monitor),
    ):
        stop = getattr(obj, "stop", None)
        if not callable(stop):
            continue
        try:
            stop()
        except Exception:  # noqa: BLE001
            logger.warning("后台任务停止失败：%s", name, exc_info=True)
