"""
缓存治理：体积统计、过期清理、孤儿清理、容量淘汰、白名单安全删除。

2026-12-09 新增
------------------------------------------------------------
只做**治理部分**（体积统计/过期清理/孤儿清理/容量淘汰），
不做启动预热和索引表 —— 那些需要配合外部调度体系，本项目不需要。

能力清单与取舍：

  ✅ 搬过来
    · cache_max_gb 容量上限（默认 1GB）
    · 三层清理：过期 → 孤儿 → 超限淘汰（按 mtime 最旧先删）
    · 白名单：只删 images/ meta/ cache/，绝不碰 bin/ 和 teaching.db*
    · unique_size() 按 (st_dev, st_ino) 去重，硬链接只算一次
    · 体积统计放后台线程，热路径不等磁盘（Stale-While-Revalidate）
    · 单飞（single-flight）：同一时刻只跑一个扫描

  ❌ 不搬
    · warm_up() 启动预热 —— 依赖外部调度体系，本项目无用例
    · remember_thumbs() / num2thumb 索引 —— 原插件为任务队列补封面用
    · cache_idx 表 —— 我们用目录扫描代替索引表，少一张表的维护成本

⚠️ 为什么用「目录扫描」而不是原插件的「索引表」
------------------------------------------------------------
原插件有 `cache_idx(key, path, expires_at)` 表，写缓存时登记、清理时按表删。
好处是精确，坏处是**索引和实际文件会不同步**（进程崩溃、手工删文件、
旧版本遗留），所以它还得写 `files_outside_cache()` 来兜底孤儿文件。

我们缓存量小（实测长期 < 100MB），直接扫目录更简单可靠：
  · 过期判断用文件 mtime + TTL（不需要索引）
  · 孤儿判断不需要（扫到的就是全部）
  · 少一张表、少一类不同步 bug

⚠️ 白名单是安全底线（照抄原插件的教训）
------------------------------------------------------------
原插件注释里记着一次真实事故（安全审查 M-7）：
旧实现 `rglob(data_root)` 除了 `teaching.db*` 什么都不保，
`data_root` 配错（比如配成 `/config`）就会连宿主库和其它插件数据一起删。

所以这里 CACHE_SUBDIRS 白名单 + is_keep_file() 双保险：
  · 只扫 images/ meta/ cache/ 三个子目录
  · 遇到 teaching.db* / .pre-migrate-*.bak 一律跳过
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: 容量淘汰的白名单目录（相对 DATA_DIR）。
#: 只承认这三个 —— 其它任何东西（bin/、keys/、*.db）一件都不碰。
CACHE_SUBDIRS = ("images", "meta", "cache", "detailcache")

#: 默认缓存上限（GB）。原插件也是 1.0，实测长期占用 < 0.3G。
DEFAULT_MAX_GB = 1.0

#: 下限保护：填 0 或负数按 0.1G 处理（避免「上限 0」把缓存清空后又立刻重建）
MIN_MAX_GB = 0.1

#: 体积统计的内存缓存时长（秒）。热路径不重复扫盘。
SIZE_TTL = 60

#: 图片缓存根目录的默认值（Docker compose 挂到 /cache）。
DEFAULT_CACHE_ROOT = "/cache"

#: 进程启动时的 CACHE_ROOT，用于「留空恢复默认」时还原部署环境的值。
_BOOT_CACHE_ROOT = (os.getenv("CACHE_ROOT") or "").strip()

#: 单飞锁：同一时刻只允许一个体积扫描在跑
_SIZE_LOCK = threading.Lock()
_SIZE_SCANNING: Set[str] = set()


# ======================================================================
# 路径与白名单
# ======================================================================

def data_root() -> Path:
    """数据根目录（容器内 /app/data）。"""
    return Path(os.getenv("TEACHING_DATA_DIR") or os.getenv("DATA_DIR") or "/app/data")


def configured_root() -> Path:
    """当前生效的图片缓存根目录（不含 images 子目录）。"""
    return Path((os.getenv("CACHE_ROOT") or "").strip() or DEFAULT_CACHE_ROOT)


def effective_root_text() -> str:
    """给前端展示的当前缓存根目录。"""
    return str(configured_root())


def validate_cache_root(value: Any) -> str:
    """
    校验并归一用户设置的缓存根目录。

    约定：
      · 空 / None = 恢复默认（部署环境里的 CACHE_ROOT 或 /cache）
      · 必须是绝对路径，且不能是根目录
      · 路径存在时必须是文件夹；不存在则自动创建
      · 必须可写（真建一个临时文件再删，不用 os.access 猜）

    只校验「根目录」，实际写入仍固定追加 images 子目录，避免误删其它数据。
    """
    raw = str(value or "").strip()
    if not raw:
        return ""

    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError("缓存目录必须是绝对路径")
    if path == Path("/"):
        raise ValueError("不能把缓存目录设为系统根目录")
    if path.exists() and not path.is_dir():
        raise ValueError("该路径已经存在，但不是文件夹")

    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".teaching-cache-probe-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise ValueError(f"缓存目录不可写：{exc.strerror or exc}") from exc

    return str(path)


def set_configured_root(value: Any) -> str:
    """应用缓存根目录设置（空值恢复进程启动时的部署默认）。"""
    normalized = validate_cache_root(value)
    if normalized:
        os.environ["CACHE_ROOT"] = normalized
    elif _BOOT_CACHE_ROOT:
        os.environ["CACHE_ROOT"] = _BOOT_CACHE_ROOT
    else:
        os.environ.pop("CACHE_ROOT", None)
    return effective_root_text()


def image_root() -> Path:
    """
    图片缓存根目录（默认 /cache/images，可在设置页改）。

    ⚠️ 2026-12-15：图片缓存从 data/images 迁到这里
    ------------------------------------------------------------
    为什么要独立出来：
      · 图片是纯可再生数据，跟 teaching.db 放同一个卷会抢 IO
      · 用户可以单独清理/迁移这个目录，不用担心动到数据库
      · 容量大（几万张封面），不适合混在配置目录里

    设置页的缓存统计仍然把两边都算上，用户看到的数字是完整的。
    """
    return configured_root() / "images"


def cache_roots() -> List[Path]:
    """
    白名单目录，只返回真实存在的。

    两块来源：
      · DATA_DIR 下的 images/meta/cache/detailcache（原有的刮削中间产物）
      · CACHE_ROOT/images（2026-12-15 起的图片缓存，独立挂载）
    两者都只扫白名单，其它一概不碰。
    """
    out: List[Path] = []
    root = data_root()
    for name in CACHE_SUBDIRS:
        d = root / name
        if d.is_dir():
            out.append(d)
    img = image_root()
    if img.is_dir() and img not in out:
        out.append(img)
    return out


def is_keep_file(path: Path) -> bool:
    """
    清理时必须保留的文件。

    SQLite 主库和事务副产物（-wal/-shm）绝对不能当缓存删，
    迁移备份（.pre-migrate-*.bak）也是用户的救命稻草。
    """
    name = path.name
    if name.startswith("teaching.db"):
        return True
    if ".pre-migrate-" in name and name.endswith(".bak"):
        return True
    return False


def size_text(size: Any) -> str:
    """字节数 → 人类可读（B 取整，KB/MB/GB 保留 1 位）。"""
    try:
        value = max(float(size or 0), 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 1024:
        return f"{value:.0f} B"
    for unit in ("KB", "MB"):
        value /= 1024
        if value < 1024:
            return f"{value:.1f} {unit}"
    return f"{value / 1024:.1f} GB"


# ======================================================================
# 体积统计
# ======================================================================

def unique_size(files: List[Path]) -> int:
    """
    按 (st_dev, st_ino) 去重的总占用。

    ⚠️ 为什么必须去重：刮削用硬链接归档，同一个 inode 在下载目录和
    归档目录各有一个路径。不去重的话「缓存体积」会把一份数据算两次，
    用户看到的数字比实际大一倍。
    """
    seen: Set[Tuple[int, int]] = set()
    total = 0
    for path in files:
        try:
            info = path.stat()
        except OSError:
            continue
        key = (int(getattr(info, "st_dev", 0)), int(getattr(info, "st_ino", 0)))
        if key != (0, 0) and key in seen:
            continue
        seen.add(key)
        total += int(info.st_size)
    return total


def scan_size() -> int:
    """真的扫一遍白名单目录（阻塞、只读、按 inode 去重）。"""
    files: List[Path] = []
    for folder in cache_roots():
        try:
            files.extend(p for p in folder.rglob("*") if p.is_file())
        except OSError as e:
            logger.warning(f"[缓存] 扫描 {folder} 失败：{e}")
    return unique_size(files)


# 内存里的体积缓存：(时间戳, 字节数)
_size_cache: Tuple[float, int] = (0.0, 0)


def cache_size(force: bool = False) -> int:
    """
    缓存当前占用（字节）。热路径不等磁盘。

    三档语义（照原插件 cache_size 的设计）：
      1. 内存值未过期（< SIZE_TTL）→ 直接返回，不碰磁盘
      2. 已过期且 force=False → 立刻返回上次的值，后台起线程重算
      3. force=True → 当场同步重算（手动清理后要拿到准确数字）
    """
    global _size_cache
    now = time.time()
    stamp, val = _size_cache

    if not force:
        if stamp and now - stamp < SIZE_TTL:
            return int(val)
        start_size_refresh()
        return int(val)

    total = scan_size()
    _size_cache = (time.time(), int(total))
    return int(total)


def start_size_refresh() -> bool:
    """后台单飞重算体积；已有扫描在跑时直接返回 False。"""
    key = "default"
    with _SIZE_LOCK:
        if key in _SIZE_SCANNING:
            return False
        _SIZE_SCANNING.add(key)

    def worker():
        global _size_cache
        try:
            total = scan_size()
            _size_cache = (time.time(), int(total))
        except Exception as e:
            logger.error(f"[缓存] 后台统计体积失败：{e}")
        finally:
            with _SIZE_LOCK:
                _SIZE_SCANNING.discard(key)

    try:
        threading.Thread(target=worker, name="avh-cache-size", daemon=True).start()
    except RuntimeError as e:
        logger.warning(f"[缓存] 体积后台统计未启动：{e}")
        with _SIZE_LOCK:
            _SIZE_SCANNING.discard(key)
        return False
    return True


def size_forget() -> None:
    """让内存里的体积失效（下次读先回旧值，后台再重算）。"""
    global _size_cache
    _size_cache = (0.0, 0)


# ======================================================================
# 上限归一
# ======================================================================

def limit_gb(value: Any = None) -> float:
    """
    把「缓存上限 GB」归一成安全值。

    · 留空 / 非数字 / <= 0 → 默认 1.0
    · 小于 MIN_MAX_GB（0.1）→ 按 0.1 处理，避免上限过小导致反复清空重建
    """
    try:
        gb = float(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_GB
    if gb <= 0:
        return DEFAULT_MAX_GB
    return max(gb, MIN_MAX_GB)


def limit_bytes(value: Any = None) -> int:
    return int(limit_gb(value) * 1024 ** 3)


# ======================================================================
# 清理
# ======================================================================

def purge(ttl_map: Dict[str, int] | None = None) -> Dict[str, Any]:
    """
    手动清空缓存：删白名单目录下的全部非保留文件。

    ⚠️ 与 `job_clean()` 的语义区别
    ------------------------------------------------------------
    purge   = 用户主动点「清理缓存」→ 全删（图片 + JSON）
    job_clean = 定时任务 → 只删过期的 + 超上限淘汰

    用户点清理时期望的是「腾空间」，所以这里全删。
    但 SQLite 库和迁移备份绝不能删 —— 那是数据不是缓存。

    :param ttl_map: 可选，{子目录名: TTL秒}。给了就只删过期的（保守清理）
    :return: {"bytes": 释放字节数, "files": 删除文件数}
    """
    removed = 0
    count = 0
    counted: Set[Tuple[int, int]] = set()
    now = time.time()

    for folder in cache_roots():
        ttl = None
        if ttl_map:
            ttl = ttl_map.get(folder.name)

        for path in list(folder.rglob("*")):
            if not path.is_file() or is_keep_file(path):
                continue

            # 给了 TTL 就只删过期的
            if ttl:
                try:
                    if now - path.stat().st_mtime <= ttl:
                        continue
                except OSError:
                    continue

            try:
                info = path.stat()
                inode = (int(getattr(info, "st_dev", 0)), int(getattr(info, "st_ino", 0)))
                # 硬链接只算一次大小
                size = 0 if (inode in counted and inode != (0, 0)) else int(info.st_size)
                counted.add(inode)
                path.unlink()
                removed += size
                count += 1
            except Exception as e:
                logger.error(f"[缓存] 删除失败 {path}：{e}")

    size_forget()
    logger.info(f"[缓存] 清理完成，删除 {count} 个文件，释放 {size_text(removed)}")
    return {"bytes": removed, "files": count}


def job_clean(max_gb: Any = None) -> Dict[str, Any]:
    """
    定时清理：孤儿文件 → 超上限按 mtime 最旧淘汰。

    ⚠️ 为什么不删「过期」的
    ------------------------------------------------------------
    我们的缓存用「文件 mtime + 各模块自己的 TTL」判断新鲜度，
    没有一个统一的 expires_at。真正的过期判断在各模块内部完成
    （比如 imgproxy 的 _cache_get 会比对 TTL），这里只做容量治理。

    :return: {"bytes": 释放字节数, "files": 删除文件数, "total": 清理后体积}
    """
    removed = 0
    count = 0
    limit = limit_bytes(max_gb)

    files: List[Path] = []
    for folder in cache_roots():
        try:
            files.extend(p for p in folder.rglob("*") if p.is_file() and not is_keep_file(p))
        except OSError:
            pass

    total = unique_size(files)

    if total > limit:
        counted: Set[Tuple[int, int]] = set()
        # 最旧的先删（mtime 升序）
        try:
            ordered = sorted(files, key=lambda p: p.stat().st_mtime)
        except OSError:
            ordered = files

        for path in ordered:
            if total <= limit:
                break
            try:
                info = path.stat()
                inode = (int(getattr(info, "st_dev", 0)), int(getattr(info, "st_ino", 0)))
                size = 0 if (inode in counted and inode != (0, 0)) else int(info.st_size)
                counted.add(inode)
                path.unlink()
                total -= size
                removed += size
                count += 1
            except Exception:
                pass

    size_forget()
    if removed:
        logger.info(
            f"[缓存] 容量淘汰：删除 {count} 个文件，释放 {size_text(removed)}，"
            f"当前 {size_text(total)} / 上限 {limit_gb(max_gb)}G"
        )
    return {"bytes": removed, "files": count, "total": total}


def stats(max_gb: Any = None, force: bool = False) -> Dict[str, Any]:
    """给前端的状态快照。"""
    size = cache_size(force=force)
    limit = limit_bytes(max_gb)
    return {
        "size": size,
        "size_text": size_text(size),
        "limit": limit,
        "limit_text": f"{limit_gb(max_gb):g} GB",
        "used_pct": round(size / limit * 100, 1) if limit else 0,
        "roots": [p.name for p in cache_roots()],
    }
