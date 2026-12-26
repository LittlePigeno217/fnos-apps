"""
刮削监控：只刮「本项目推送到下载器的任务」，下载完成后硬链接 + 刮削。

⚠️ 2026-12-10 重写（第二版）：数据源改为 downloads 台账
------------------------------------------------------------
**用户原话**：「只刮削在项目中下载的文件，当下载器完成后，就开始做硬链接-刮削。」

第一版是查 qB 全部种子、按分类过滤，问题：
  · 用户手动往 qB 加的种子（合集、其它来源）也会被刮 —— 不是项目下载的
  · 依赖「小电影」分类名，改了分类就失效
  · 要遍历 99 个种子、跑 6 个合集的 1370 个文件才发现没番号，浪费

现在改为**以 downloads 表为准**：
  · `downloads` 表里每行 = 一次项目推送的下载任务，`number` 字段就是番号
  · 状态由 `sync_states()` 从 qB 同步（本模块负责定时调用）
  · 只有 `state == "completed"` 且未刮过的才处理
  · 手动加进 qB 的种子根本不在表里 → 天然不会被刮

处理流程（对齐用户要求「硬链接 → 刮削」）：
  1. 从 qB 取 content_path（精确落盘路径）
  2. 识别番号（优先用台账 number 字段，比文件名可靠）
  3. 刮削取元数据 → 下 poster/fanart/演员头像 → 写 NFO
  4. **硬链接**视频到归档目录（源文件保留，qB 继续做种）
  5. 标记台账已刮，不再重复

⚠️ 刮削失败不改下载状态：台账 state 由 qB 决定，刮削状态单独记在
   scrape_state.json。下载成功了就是成功了，刮削失败只影响元数据。
"""

from __future__ import annotations
from ..core.site_budget import Priority, current_priority
from ..clients.javdb import _background_priority

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from . import scrape

logger = logging.getLogger(__name__)

#: 已处理记录（存在 DATA_DIR，重启后不重复刮）
_STATE_FILE = "scrape_state.json"

#: 同一任务最多重试次数
MAX_ATTEMPTS = 3

#: 失败后等待多久才重试（秒）
RETRY_AFTER = 3600

#: 单轮最多刮几个。每部片下 poster+fanart+头像约 10-20 秒，
#: 40 个约 10 分钟，不会把线程堵太久。
BATCH_LIMIT = 40

#: 视频扩展名
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m4v", ".rmvb", ".flv"}


class ScrapeMonitor:
    """刮削监控：跟踪项目推送的下载任务，完成即硬链接 + 刮削。"""

    def __init__(self, db=None):
        self.db = db
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        #: 扫描互斥锁：定时线程与手动「立即扫描」并发时只允许一轮进入
        self._scan_lock = threading.Lock()
        #: {台账key 或 文件路径: {state, at, attempts, code, error, ...}}
        self._state: Dict[str, Dict[str, Any]] = {}
        #: 已刮过的任务标识（台账 key），避免重复
        self._done: Set[str] = set()
        self.last_run: Dict[str, Any] = {}
        self._load_state()

    # ---------------------------------------------------------------- 状态

    def _state_path(self) -> Path:
        return Path(os.getenv("TEACHING_DATA_DIR") or os.getenv("DATA_DIR") or "/app/data") / _STATE_FILE

    def _load_state(self) -> None:
        try:
            p = self._state_path()
            if p.exists():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and "items" in raw:
                    self._state = raw.get("items") or {}
                    # 兼容第一版的 hashes 字段（现在用台账 key）
                    self._done = set(raw.get("done") or raw.get("hashes") or [])
                else:
                    self._state = {
                        k: v for k, v in (raw or {}).items()
                        if isinstance(v, dict) and v.get("state") == "done"
                    }
                logger.info(
                    f"[刮削] 已载入 {len(self._state)} 条记录、"
                    f"{len(self._done)} 个已刮任务"
                )
        except Exception as e:
            logger.warning(f"[刮削] 读取状态失败：{e}")
            self._state = {}
            self._done = set()

    def _save_state(self) -> None:
        tmp = ""
        try:
            p = self._state_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                prefix=p.name + ".", suffix=".tmp", dir=str(p.parent)
            )
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(
                    {"items": self._state, "done": sorted(self._done)},
                    fh,
                    ensure_ascii=False,
                    indent=1,
                )
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
            tmp = ""
        except Exception as e:
            logger.warning(f"[刮削] 保存状态失败：{e}")
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    # ---------------------------------------------------------------- 下载器

    def _qb(self):
        """构造 qB 客户端。返回 (client, err)。"""
        try:
            from ..clients import qbittorrent
            from . import siteconfig

            cfg, err = siteconfig.qb_config()
            if err:
                return None, err
            if not cfg:
                return None, "没有配置 qBittorrent"

            client = qbittorrent.QBClient(
                host=cfg.get("host") or "",
                username=cfg.get("username") or "",
                password=cfg.get("password") or "",
            )
            ok, msg = client.login()
            if not ok:
                return None, msg
            return client, ""
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    @staticmethod
    def _is_done(t: Dict[str, Any]) -> bool:
        """种子是否下载完成（先看 progress 再看 state）。"""
        try:
            if float(t.get("progress") or 0) >= 1.0:
                return True
        except (TypeError, ValueError):
            pass
        return str(t.get("state") or "") in (
            "uploading", "stalledUP", "queuedUP", "pausedUP",
            "stoppedUP", "forcedUP", "checkingUP",
        )

    # ---------------------------------------------------------------- 定位文件

    @staticmethod
    def _host_path(raw: str) -> Optional[Path]:
        """把下载器容器里的路径换算成宿主机路径（找不到就原样返回）。

        qB 容器把媒体库挂成 /media，应用侧看到的是 /vol1/1000/媒体库。
        刮削器拿 qB 的 content_path 直接 exists() 会一律失败（no_file），
        所以按归档目录反推出媒体库根，再替换常见容器前缀。
        """
        if not raw:
            return None
        p = Path(raw)
        if p.exists():
            return p
        try:
            archive = str(scrape.get_conf().get("archive_dir") or "")
        except Exception:                                    # noqa: BLE001
            archive = ""
        if archive:
            root = Path(archive)
            for _ in range(2):                               # 成人库 / link - other / 媒体库
                root = root.parent
            s = str(p)
            for prefix in ("/media/", "/媒体库/", "/downloads/"):
                if s.startswith(prefix):
                    cand = root / s[len(prefix):]
                    if cand.exists():
                        return cand
        return p

    @staticmethod
    def _video_files(content_path: str, save_path: str = "",
                     tname: str = "", code: str = "") -> List[Path]:
        """
        从 qB 的 content_path 找出视频文件。

        content_path 有两种形态：
          · 单文件种子 → 直接是文件路径
          · 多文件种子 → 是目录路径

        ⚠️ content_path 可能失效：归档改名后 qB 还记着旧名。
        兜底顺序：content_path → save_path/番号.ext → save_path 下同番号文件。

        :param code: 台账里的番号（最可靠，优先用）
        """
        p = ScrapeMonitor._host_path(content_path) if content_path else None

        # 1) content_path 有效就直接用
        if p and p.exists():
            try:
                if p.is_file():
                    return [p] if p.suffix.lower() in VIDEO_EXTS else []
                if p.is_dir():
                    found = [
                        f for f in p.rglob("*")
                        if f.is_file() and f.suffix.lower() in VIDEO_EXTS
                    ]
                    if found:
                        return ScrapeMonitor._rank_videos(found, code)
                    return []
            except OSError:
                pass

        # 2) 兜底：按番号在 save_path 里找（归档改名后 content_path 失效）
        # ⚠️ 台账番号可能带版本后缀（RKI-607-UC），先清洗成标准番号再匹配
        probes: List[str] = []
        clean_code = scrape.extract_code(code) if code else ""
        for c in (clean_code, code):
            if c and c not in probes:
                probes.append(c)
        for probe in (tname, p.name if p else ""):
            c = scrape.extract_code(probe)
            if c and c not in probes:
                probes.append(c)

        root = ScrapeMonitor._host_path(save_path) if save_path else (p.parent if p else None)
        if not root or not root.is_dir():
            return []

        for c in probes:
            if not c:
                continue
            try:
                # 2a) 精确「番号.ext」
                for ext in VIDEO_EXTS:
                    hit = root / f"{c}{ext}"
                    if hit.is_file():
                        return [hit]
                # 2b) 番号开头的文件（番号-xxx.mp4 / 番号 xxx.mp4）
                cands = []
                for f in root.iterdir():
                    if not f.is_file() or f.suffix.lower() not in VIDEO_EXTS:
                        continue
                    if scrape.extract_code(f.name) == c:
                        cands.append(f)
                if cands:
                    return ScrapeMonitor._rank_videos(cands, c)
            except OSError:
                continue

        return []

    @staticmethod
    def _rank_videos(found: List[Path], code: str = "") -> List[Path]:
        """
        排序：优先「番号完全匹配」→「能识别番号」→ 体积大。

        AV 种子常见「正片 + 样品」结构，样品体积小，排在后面就不会被选中。
        合集种子（几百个文件）里，优先挑番号匹配的那个。
        """
        want = scrape.extract_code(code) if code else ""

        def rank(f: Path):
            try:
                size = f.stat().st_size
            except OSError:
                size = 0
            fcode = scrape.extract_code(f.name)
            if want and fcode == want:
                tier = 0          # 番号完全匹配，最优先
            elif fcode:
                tier = 1          # 能识别出番号
            else:
                tier = 2          # 无番号（样品、花絮）
            return (tier, -size)

        try:
            found.sort(key=rank)
        except Exception:
            pass
        return found

    # ---------------------------------------------------------------- 扫描

    @_background_priority(Priority.SCRAPE)
    def scan_once(self, force: bool = False) -> Dict[str, Any]:
        """入口互斥：已有扫描在跑时立刻返回 skipped，不排队不重复刮削。"""
        if not self._scan_lock.acquire(blocking=False):
            return {"skipped": True, "reason": "上一轮扫描仍在进行"}
        try:
            return self._scan_once_locked(force=force)
        finally:
            self._scan_lock.release()

    def _scan_once_locked(self, force: bool = False) -> Dict[str, Any]:
        """
        扫描一轮：从 downloads 台账取已完成任务 → 硬链接 + 刮削。

        force=True 忽略「已刮过」记录（前端「强制重刮」）。
        """
        conf = scrape.get_conf()
        if not conf.get("enabled") and not force:
            return {"skipped": True, "reason": "刮削未启用"}

        if not self.db:
            return {"error": "数据库不可用"}

        # 先同步一次 qB 状态，保证台账是最新的
        sync_info = ""
        try:
            # 复用 runtime 里已构造好的 downloader 实例（它持有 db），
            # 不要自己 new DownloadService —— 保持单例，避免重复打开数据库。
            from .. import runtime as _M

            dsvc = getattr(_M, "downloader", None)
            if dsvc is not None:
                sync_res = dsvc.sync_states()
                sync_info = str(sync_res)
        except Exception as e:
            logger.warning(f"[刮削] 同步下载状态失败（继续用台账现有状态）：{e}")

        # 取台账里已完成的任务
        try:
            rows = self.db.query(
                """SELECT key, number, title, hash, path, state, source, completed_at
                   FROM downloads
                   WHERE state = 'completed'
                   ORDER BY completed_at DESC"""
            )
        except Exception as e:
            logger.warning(f"[刮削] 读台账失败：{e}")
            return {"error": f"读台账失败：{e}"}

        stats: Dict[str, Any] = {
            "at": time.time(),
            "sync": sync_info,
            "tasks": len(rows),
            "skipped_done": 0,
            "skipped_failed": 0,
            "skipped_retry_wait": 0,
            "no_hash": 0,
            "no_file": 0,
            "processed": 0,
            "failed": 0,
            "partial": 0,
            "results": [],
        }

        # 需要 qB 元数据（content_path）才准确定位文件
        qb, qb_err = self._qb()
        by_hash: Dict[str, Dict[str, Any]] = {}
        if qb:
            items, list_err = qb.torrents_info(limit=1000)
            if not list_err:
                by_hash = {
                    str(t.get("hash") or "").lower(): t
                    for t in items if t.get("hash")
                }
        else:
            logger.warning(f"[刮削] qB 不可用（{qb_err}），只能按台账路径猜")

        pending: List[Tuple[str, Path, Dict[str, Any]]] = []

        for row in rows:
            key = str(row["key"])
            code = str(row["number"] or "").strip()
            h = str(row["hash"] or "").lower()

            if not force and key in self._done:
                stats["skipped_done"] += 1
                continue

            # 失败/未归档按次数上限与退避时间重试，避免源站故障时每轮重复打外部源
            prev = self._state.get(key) or {}
            if not force and prev.get("state") in ("failed", "partial"):
                if int(prev.get("attempts") or 0) >= MAX_ATTEMPTS:
                    stats["skipped_failed"] += 1
                    continue
                next_at = float(prev.get("next_retry_at") or 0)
                if next_at and time.time() < next_at:
                    stats["skipped_retry_wait"] += 1
                    continue

            if not h:
                stats["no_hash"] += 1
                continue

            t = by_hash.get(h)
            if not t:
                # qB 里没有这个种子（可能已删种）——跳过，不猜路径
                stats["no_file"] += 1
                continue

            if not self._is_done(t):
                # 台账说 completed 但 qB 说还没完（极少见），跳过
                continue

            content = str(t.get("content_path") or "")
            save_path = str(t.get("save_path") or row["path"] or "")
            tname = str(t.get("name") or row["title"] or "")

            videos = self._video_files(content, save_path, tname, code)
            if not videos:
                stats["no_file"] += 1
                logger.info(
                    f"[刮削] {code or key} 找不到视频文件"
                    f"（content={content[:50]} save={save_path[:30]}）"
                )
                continue

            pending.append((key, videos[0], {
                "code": code,
                "title": str(row["title"] or ""),
                "hash": h,
            }))

        if not pending:
            self._save_state()
            self.last_run = stats
            return stats

        batch = pending[:BATCH_LIMIT]
        stats["deferred"] = len(pending) - len(batch)

        scraper = scrape.Scraper(self.db)
        loop = asyncio.new_event_loop()

        try:
            for key, video, meta in batch:
                if self._stop.is_set():
                    break

                # ⚠️ 2026-12-10 番号必须清洗再用
                # 台账 number 可能带版本后缀：RKI-607-UC、FWAY-104-4K、SW-407-U。
                # 直接拿去刮会「所有源都没找到」（实测 RKI-607-UC 查不到，
                # RKI-607 能查到）。extract_code 会剥掉这些后缀。
                raw_code = meta["code"] or ""
                code = scrape.extract_code(raw_code) or scrape.extract_code(video.name) or raw_code
                prev = self._state.get(key) or {}
                # 手动强制重刮时重置重试计数，让失败退避重新开始
                attempts = 1 if force else int(prev.get("attempts") or 0) + 1

                try:
                    res = loop.run_until_complete(
                        scraper.scrape_one(video, conf, code_hint=code)
                    )
                except Exception as e:
                    logger.exception(f"[刮削] {code or video.name} 未捕获异常")
                    res = {"ok": False, "error": f"{type(e).__name__}: {e}"}

                if res.get("ok"):
                    stats["processed"] += 1
                    self._state[key] = {
                        "state": "done",
                        "at": time.time(),
                        "attempts": attempts,
                        "code": res.get("code") or code,
                        "error": res.get("error", ""),
                        "title": meta["title"],
                        "path": str(video),
                        "archived_to": res.get("archived_to", ""),
                        "archive_mode": res.get("archive_mode", ""),
                        "actors": res.get("actors", ""),
                        "next_retry_at": 0,
                        "exhausted": False,
                    }
                    self._done.add(key)
                    archived_to = str(res.get("archived_to") or "").strip()
                    if archived_to:
                        try:
                            from . import library_link

                            library_link.mark_archived(
                                res.get("code") or code,
                                archived_to,
                                title=str(meta.get("title") or ""),
                                db=self.db,
                            )
                        except Exception:
                            logger.debug("[刮削] 回写入库状态失败", exc_info=True)
                    logger.info(
                        f"[刮削] ✓ {res.get('code') or code}"
                        f"（{res.get('source')}）"
                        f" {res.get('archive_mode') or ''}"
                        f" {res.get('archived_to') or ''}"
                    )
                else:
                    partial = bool(res.get("partial"))
                    state = "partial" if partial else "failed"
                    exhausted = attempts >= MAX_ATTEMPTS
                    if partial:
                        stats["partial"] += 1
                    else:
                        stats["failed"] += 1
                    self._state[key] = {
                        "state": state,
                        "at": time.time(),
                        "attempts": attempts,
                        "code": res.get("code") or code,
                        "error": res.get("error", ""),
                        "title": meta["title"],
                        "path": str(video),
                        "next_retry_at": 0 if exhausted else time.time() + RETRY_AFTER,
                        "exhausted": exhausted,
                    }
                    # 失败/未归档不加入 _done：退避到期后重试，达到上限停止自动重试
                    logger.warning(
                        f"[刮削] {'未归档' if partial else '✗'} {code or video.name}："
                        f"{res.get('error')}"
                        + (
                            f"（已尝试 {attempts} 次，达到上限，停止自动重试）"
                            if exhausted
                            else ""
                        )
                    )

                stats["results"].append(res)
                self._save_state()

        finally:
            loop.close()

        self.last_run = stats
        return stats

    # ---------------------------------------------------------------- 线程

    def _loop(self) -> None:
        logger.info("[刮削] 监控线程已启动（跟踪项目推送的下载任务）")
        while not self._stop.is_set():
            try:
                conf = scrape.get_conf()
                if conf.get("enabled"):
                    res = self.scan_once()
                    if res.get("processed") or res.get("failed") or res.get("partial"):
                        logger.info(
                            f"[刮削] 本轮：台账 {res.get('tasks', 0)} 个已完成任务，"
                            f"刮削 {res.get('processed', 0)}，未归档 {res.get('partial', 0)}，"
                            f"失败 {res.get('failed', 0)}"
                        )
            except Exception:
                logger.exception("[刮削] 巡检异常")

            interval = 60
            try:
                interval = max(30, int(scrape.get_conf().get("interval") or 60))
            except Exception:
                pass
            self._stop.wait(interval)

        logger.info("[刮削] 监控线程已停止")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="scrape-monitor", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    # ---------------------------------------------------------------- 查询

    def status(self) -> Dict[str, Any]:
        """给前端的状态快照。"""
        conf = scrape.get_conf()
        done = sum(1 for v in self._state.values() if v.get("state") == "done")
        failed = sum(1 for v in self._state.values() if v.get("state") == "failed")
        partial = sum(1 for v in self._state.values() if v.get("state") == "partial")

        # 台账里已完成但还没刮的数量（给用户看「还有多少待刮」）
        pending = 0
        if self.db:
            try:
                row = self.db.query_one(
                    "SELECT COUNT(*) c FROM downloads WHERE state='completed'"
                )
                total_done = int(row["c"]) if row else 0
                pending = max(0, total_done - done)
            except Exception:
                pass

        return {
            "enabled": bool(conf.get("enabled")),
            "running": bool(self._thread and self._thread.is_alive()),
            "done": done,
            "failed": failed,
            "partial": partial,
            "pending": pending,
            "last_run": self.last_run,
            "recent": self.recent(20),
            # ⚠️ 2026-12-12 补：main.py 启动日志要读 _sc['conf'] 打扫描目录和间隔，
            # 但这里一直没返回 conf —— 导致启动时必报
            # 「刮削监控启动失败：'conf'」（KeyError）。
            # 这个 bug 从旧版本就在，只是被 except 吞成 warning，一直没人注意。
            "conf": conf,
        }

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        """最近处理记录，按时间倒序。"""
        rows = [
            {"key": k, **v}
            for k, v in self._state.items()
            if isinstance(v, dict)
        ]
        rows.sort(key=lambda r: float(r.get("at") or 0), reverse=True)
        return rows[:limit]

    def forget(self, key: str) -> bool:
        """删掉一条记录，让它重新处理。支持传台账 key 或文件路径。"""
        if key in self._state:
            del self._state[key]
            self._done.discard(key)
            self._save_state()
            return True
        # 兼容前端传文件路径
        for k, v in list(self._state.items()):
            if isinstance(v, dict) and v.get("path") == key:
                del self._state[k]
                self._done.discard(k)
                self._save_state()
                return True
        return False
