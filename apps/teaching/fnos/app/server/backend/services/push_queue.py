"""下载推送队列 —— 「点了就记账，后台推送 + 失败重试」。

为什么要有这个模块
==================

原来的行为是「同步推送」：用户点下载 → HTTP 请求里同步换票、取种子、
推 qB → 全部完成才返回。三个问题：

1. **用户必须等**。取种实测 4.7~17.5s，慢的时候撞穿反向代理直接 502，
   而种子其实已经进 qB 了 —— 报错了但成功了，用户不知道到底成没成。
2. **退出详情页就断**。用户关掉页面，前端请求被取消，后端可能还在跑，
   也可能根本没跑完。
3. **失败无人管**。站点抖一下、qB 忙一下，推失败就永远失败了，
   用户只能自己回详情页再点一次 —— 而重复点会消耗站点下载额度。

现在的行为
==========

    点下载  →  立即记账（state=queued）→ 返回「已排队」→ 后台线程推送
                                                    ↓
                                          推成功 → state=downloading
                                          推失败 → 留在 queued，等下次重试

后台巡检每 CHECK_INTERVAL 秒跑一轮：

    对每条 queued/pushing 记录：
      a. 先问 qB「这个 hash 在不在」→ 在 = 推送已生效，转 downloading，停止重试
      b. 不在 → 看上次尝试时间，够 RETRY_INTERVAL 就再推
      c. 累计尝试达到 MAX_ATTEMPTS 就放弃，标 failed

「先查 qB」这步是核心：502 场景下用户以为失败了，其实种子已经在 qB，
不查就重推会白烧站点额度（M-Team 同种子每天 10 次）。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from ..core.recognize import normalize_key

logger = logging.getLogger(__name__)

#: 巡检间隔（秒）。每轮只做 qB 查询，很轻。
CHECK_INTERVAL = 60

#: 推送后多久开始检查 qB（秒）。给 qB 一点时间把种子落盘。
RETRY_INTERVAL = 300

#: 最多推送/取种次数。站点额度有限（M-Team 同种子每天 10 次），
#: 3 次足够覆盖「站点抖动 / qB 忙」这类瞬时故障。
MAX_ATTEMPTS = 3

#: 重试也没用的错误特征。
#:
#: ⚠️ 2026-12-08 为什么需要（SDMM-231 事故）：
#:   取种失败后进队列重试，每次重试都要重新换票 + 取种，
#:   而 M-Team 限制「同一种子每天最多下载 10 次」。
#:   3 次重试把当天额度烧掉 1/3，用户还是没下成。
#:
#:   这些错误重试是纯负收益：
#:     · 额度用尽 → 重试只会继续撞墙
#:     · 内容不对（HTML/JSON/非种子）→ 重试拿到的还是垃圾
#:     · 参数错误 / 站点明确拒绝 → 配置问题，不是抖动
#:   只有「网络超时 / 连接重置 / qB 忙」这类瞬时故障才值得重试。
_NO_RETRY_PATTERNS = (
    # 额度类
    "最多下载",
    "额度已用完",
    "额度用尽",
    "次数已用完",
    "quota",
    "rate limit",
    "too many",
    # 内容类（站点返回的不是种子）
    "不是合法种子",
    "bencode 解析失败",
    "种子缺少",
    "HTML 页面",
    "JSON 错误",
    "种子内容为空",
    # 参数/配置类
    "参数错误",
    "參數錯誤",
    "torrent_id 不对",
    "配置不完整",
    "未配置",
    "暂不支持",
    # 站点明确拒绝
    "HTTP 401",
    "HTTP 403",
    "HTTP 404",
    # 短时凭证链接（download.py 会加这个标记）
    "短时凭证链接",
)


def _is_no_retry_error(err: str) -> bool:
    """
    判断这个错误重试有没有意义。

    返回 True = 别重试了，直接标 failed（省站点额度、省用户等待）。
    """
    low = str(err or "").lower()
    if not low:
        return False
    return any(p.lower() in low for p in _NO_RETRY_PATTERNS)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _due(ts: str, seconds: int) -> bool:
    """ts 是否已经过去 seconds 秒。空值视为已到期。"""
    if not ts:
        return True
    try:
        t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return True
    return datetime.now(timezone.utc) >= t + timedelta(seconds=seconds)


class PushQueue:
    """下载推送队列。

    :param db: 数据库（提供 query / execute / query_one）
    :param downloader: services.download.DownloadService
    """

    def __init__(self, db: Any, downloader: Any):
        self.db = db
        self.downloader = downloader
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # 按台账 key 的推送互斥：手动重试 / 巡检 / 首次推送线程可能同时打到同一条
        self._key_locks: Dict[str, threading.Lock] = {}
        self._key_locks_guard = threading.Lock()

    def _key_lock(self, key: str) -> threading.Lock:
        with self._key_locks_guard:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    # ------------------------------------------------------------------ 记账

    def enqueue(
        self,
        *,
        number: str,
        title: str,
        site_id: Any,
        torrent_id: str,
        size: int = 0,
        source: str = "",
        need_magnet: bool = False,
        hash: str = "",
        sub_id: str = "",
    ) -> Dict[str, Any]:
        """记一条待推送。已在队列里的同番号同站点不重复入队。"""
        num = str(number or "").strip()

        # ⚠️ 2026-12-10 标题兜底
        # 磁力搜索（javdb/bt）给的 title 常是种子文件名，如
        # 「300MIUM-1458.torrent」「VOD-041-C.torrent」——
        # 带着 .torrent 后缀和站点前缀，显示在下载页很难看。
        # 这种情况用番号当标题，等刮削完成后会更新成真实片名。
        raw_title = str(title or "").strip()
        looks_like_file = (
            raw_title.lower().endswith((".torrent", ".mp4", ".mkv", ".avi", ".wmv"))
            or raw_title.startswith(("http://", "https://", "magnet:"))
        )
        if looks_like_file or not raw_title:
            title = num or raw_title
        else:
            title = raw_title

        # ⚠️ 2026-12-10 统一 key 规则：按番号去重
        # ------------------------------------------------------------
        # 原来 key = 「番号|站点|种子」，好处是同一番号在不同站点/不同种子
        # 各留一条可追溯记录。但和 download.py 的 key（normalize_key(番号)）
        # 规则冲突 —— 同一颗种子被写两行，下载页显示同一个番号两次
        # （用户报「点了两个番号显示同一个名字」）。
        #
        # 改为统一用 normalize_key(番号) 做 key：一部片只有一条记录。
        # 站点/种子 ID 仍存在 site_id / torrent_id 字段里，需要追溯时能查。
        # 重复推送同番号 → 命中同一条记录，走下面的状态判断，不会新增行。
        key = normalize_key(num) if num else f"|{site_id}|{torrent_id}"

        with self._lock:
            exist = self.db.query_one(
                "SELECT key, state, attempts FROM downloads WHERE key = ?", (key,)
            )

            if exist:
                state = str(exist.get("state") or "")
                # 已经在跑 / 已下完 / 已放弃的，不重复入队
                if state in ("downloading", "completed", "failed"):
                    return {
                        "ok": False,
                        "key": key,
                        "duplicated": True,
                        "state": state,
                        "message": {
                            "downloading": "这个种子已经在下载了",
                            "completed": "这个种子已经下完了",
                            "failed": "这个种子之前推送失败过，可在下载页重试",
                        }.get(state, "已存在"),
                    }

                # ---------------------------------------------------------
                # ⚠️ 2026-12-08：deleted / error / cancelled 是**可重下**状态
                # ---------------------------------------------------------
                # 用户反馈（SDMM-231）：
                #   "昨天点过下载没成功，现在下载 tag 显示删除。
                #    我重新点下载又显示已推送。"
                #
                # 根因：state='deleted' 不在上面的拦截列表里，
                # 就落到了下面「已在队列中」的分支 —— 但它明明已经不在队列里了，
                # 提示词完全是错的（显示"已推送"，实际什么都没发生）。
                #
                # 语义澄清：
                #   deleted   = 种子从 qB 消失且没下完（用户删了任务 / 下载失败被清）
                #               → 用户当然可以重新下载，这是正常诉求
                #   error     = qB 报错
                #   cancelled = 用户主动取消
                # 这三个都是「这条记录已经结束，重新点就该重来」。
                #
                # 所以这里改成：重置计数 + 重新激活为 queued（复用原记录，不新增行）。
                # 复用而不是新 INSERT 的好处：key 唯一，不会出现同一颗种子两条记录。
                # ---------------------------------------------------------
                if state in ("deleted", "error", "cancelled"):
                    sub_owner = str(sub_id or "").strip()
                    self.db.execute(
                        "UPDATE downloads SET state='queued', attempts=0, "
                        "failed_reason='', miss=0, hash='', last_progress=0, "
                        "last_try_at='', next_try_at='', updated_at=?, "
                        "sub_id=CASE WHEN ?<>'' THEN ? ELSE sub_id END WHERE key=?",
                        (_now(), sub_owner, sub_owner, key),
                    )
                    logger.info(
                        f"[推送队列] {key} 原状态 {state}（已结束），按用户重新下载处理 → 重置为 queued"
                    )
                    return {
                        "ok": True,
                        "key": key,
                        "duplicated": False,
                        "state": "queued",
                        "reactivated": True,
                        "previous_state": state,
                    }

                # queued / pushing：**不重置**重试计数，也不重新排队。
                #
                # 原来这里会 attempts=0 并重新激活 —— 用户连点两次就多推
                # 一次，白烧站点额度。实测 2026-12-07：重复点 IPX-580
                # 又触发了一次取种。
                #
                # 正确行为：告知「已在队列中」，让用户知道不用再点。
                return {
                    "ok": False,
                    "key": key,
                    "duplicated": True,
                    "state": state,
                    "message": "这个种子已经在队列里了，正在后台推送",
                }

            self.db.execute(
                "INSERT INTO downloads "
                "(key, number, title, size, hash, state, source, sub_id, "
                " created_at, updated_at, "
                " torrent_id, site_id, attempts, last_try_at, next_try_at, need_magnet) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,'','',?)",
                (
                    key,
                    num,
                    str(title or ""),
                    int(size or 0),
                    str(hash or ""),
                    "queued",
                    str(source or ""),
                    str(sub_id or "").strip(),
                    _now(),
                    _now(),
                    str(torrent_id or ""),
                    str(site_id or ""),
                    1 if need_magnet else 0,
                ),
            )
            return {"ok": True, "key": key, "duplicated": False, "state": "queued"}

    # ------------------------------------------------------------------ 推送

    def push_now(self, key: str) -> Dict[str, Any]:
        """立刻推一条（用户手动点「重试」走这里）。"""
        row = self.db.query_one("SELECT * FROM downloads WHERE key = ?", (key,))
        if not row:
            return {"ok": False, "error": "记录不存在"}
        return self._push_row(row, force=True)

    def _push_row(self, row: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
        """执行一次推送，并更新排队状态。

        按 key 加互斥锁并重新读库校验状态：同一台账行同一时刻只允许一个推送在跑，
        且只允许 queued/pushing 行被推送；已完成/下载中/已删除的行不会被重复推送。
        """
        key = str(row.get("key") or "")
        if not key:
            return {"ok": False, "error": "缺少 key"}

        with self._key_lock(key):
            fresh = self.db.query_one("SELECT * FROM downloads WHERE key = ?", (key,))
            if not fresh:
                return {"ok": False, "error": "记录不存在"}
            fresh = dict(fresh)

            state = str(fresh.get("state") or "")
            if state not in ("queued", "pushing"):
                return {
                    "ok": False,
                    "skipped": True,
                    "state": state,
                    "error": f"当前状态（{state or '未知'}）不允许推送",
                }

            row = fresh
            attempts = int(row.get("attempts") or 0)

            if not force and attempts >= MAX_ATTEMPTS:
                self.db.execute(
                    "UPDATE downloads SET state='failed', updated_at=? WHERE key=?",
                    (_now(), key),
                )
                return {"ok": False, "error": f"已尝试 {attempts} 次，放弃"}

            attempts += 1
            self.db.execute(
                "UPDATE downloads SET state='pushing', attempts=?, last_try_at=?, "
                "updated_at=? WHERE key=?",
                (attempts, _now(), _now(), key),
            )

            site_id = str(row.get("site_id") or "")
            torrent_id = str(row.get("torrent_id") or "")
            try:
                res = self.downloader.download(
                    site_id=int(site_id) if site_id.isdigit() else site_id,
                    torrent_id=torrent_id,
                    title=str(row.get("title") or ""),
                    number=str(row.get("number") or ""),
                    size=int(row.get("size") or 0),
                )
            except Exception as e:  # 推送本身不能把巡检线程打挂
                logger.warning(f"[推送队列] {key} 推送异常：{e}")
                res = {"ok": False, "error": str(e)}

            # 「qB 拒绝：种子可能已存在」不是失败 —— 这正是我们想要的结果。
            #
            # 实测（2026-12-07）：同一颗种子二次推送时 qB 报这句，但 qB 里
            # 明明有那颗种子（uploading）。原来判成失败 → 巡检每 5 分钟重推一次
            # → 白白消耗站点下载额度（M-Team 同种子 10 次/天）。
            #
            # 判据：错误信息里含「已存在/重复/exists/already」，就当作成功。
            err_lower = str((res or {}).get("error") or "").lower()
            dup = (
                "已存在" in err_lower
                or "重复" in err_lower
                or "exists" in err_lower
                or "already" in err_lower
            )

            if (res and res.get("ok")) or dup:
                self.db.execute(
                    "UPDATE downloads SET state='downloading', hash=?, miss=0, "
                    "failed_reason='', next_try_at='', updated_at=? WHERE key=?",
                    (str(res.get("hash") or row.get("hash") or ""), _now(), key),
                )
                logger.info(
                    f"[推送队列] {key} {'已存在，视为成功' if dup else '已推送'}（第 {attempts} 次）"
                )
            else:
                err = (res or {}).get("error") or "推送失败"

                # ---------------------------------------------------------
                # ⚠️ 2026-12-08：不可重试的错误直接判 failed，不进重试队列
                # ---------------------------------------------------------
                # 实测事故（SDMM-231）：取种超时后进队列重试，每次重试都要
                # 重新换票 + 取种，而 M-Team 限制「同一种子每天最多下载 10 次」——
                # 3 次重试就把当天额度烧掉 1/3，用户还没下成。
                #
                # 判据（两类）：
                #   ① 额度类：站点明确说额度用完了 → 重试只会继续撞墙
                #   ② 内容类：返回的不是种子（HTML/JSON/校验失败）→ 重试拿到的还是垃圾
                #
                # 对照 MP：它的 is_expiring_download_url + cache_invalid 也是这个思路 ——
                # 短时凭证链接失败后不再重试，避免白白消耗站点额度。
                # ---------------------------------------------------------
                if _is_no_retry_error(err):
                    self.db.execute(
                        "UPDATE downloads SET state='failed', failed_reason=?, "
                        "next_try_at='', updated_at=? WHERE key=?",
                        (err[:300], _now(), key),
                    )
                    logger.warning(
                        f"[推送队列] {key} 第 {attempts} 次推送失败（不可重试，不再排队）：{err[:100]}"
                    )
                else:
                    # 502 场景下「报错」不代表没推上去。
                    # 所以这里不直接判 failed，留在 queued 等巡检去 qB 核实。
                    self.db.execute(
                        "UPDATE downloads SET state='queued', failed_reason=?, "
                        "next_try_at=?, updated_at=? WHERE key=?",
                        (err[:300], _now(), _now(), key),
                    )
                    logger.warning(f"[推送队列] {key} 第 {attempts} 次推送失败：{err[:120]}")

            out = {"ok": bool(res and res.get("ok")), "attempts": attempts}
            out.update(res or {})
            return out

    # ------------------------------------------------------------------ 巡检

    def check_once(self) -> Dict[str, int]:
        """跑一轮巡检：核实 qB 状态 + 按需重推。"""
        rows = self.db.query(
            "SELECT * FROM downloads WHERE state IN ('queued','pushing') "
            "ORDER BY updated_at ASC LIMIT 50"
        )
        if not rows:
            return {"checked": 0, "retried": 0, "confirmed": 0, "failed": 0}

        # 取一次 qB 列表，避免每条都问一次
        qb, err = self.downloader._get_qb()
        if err:
            logger.warning(f"[推送队列] qB 不可用，跳过本轮：{err}")
            return {"checked": 0, "error": 1}

        try:
            items, list_err = qb.torrents_info(limit=2000)
        except Exception as e:
            logger.warning(f"[推送队列] 取 qB 列表异常：{e}")
            return {"checked": 0, "error": 1}
        if list_err:
            return {"checked": 0, "error": 1}

        by_hash = {
            str(t.get("hash") or "").lower(): t for t in items if t.get("hash")
        }
        # 没有 hash 时按番号兜底匹配。
        #
        # ⚠️ 为什么不用完整标题匹配：取种超时的那条记录 hash 是空的
        #    （没拿到种子就没有 hash），而台账标题是用户点的那条
        #    （「IPX-580 禁欲」），qB 里的实际名字是种子的真名
        #    （「IPX-580 禁欲の果て、汗と絶頂汁まみれで…」）—— 对不上。
        #
        #    实测 2026-12-07：这样会导致「qB 明明有，却判成没有」，
        #    5 分钟后重推 → 白烧一次站点额度。
        #
        #    改用番号匹配：番号是唯一可靠的关联键，qB 里的种子名
        #    一定带番号（发布组不会改）。
        qb_nums = {}
        from ..core import recognize as _rec

        for t in items:
            nm = str(t.get("name") or "")
            if not nm:
                continue
            n = _rec.extract_number(nm)
            if n:
                qb_nums.setdefault(n.upper().replace(" ", ""), t)

        checked = retried = confirmed = failed = 0
        for row in rows:
            checked += 1
            key = str(row.get("key") or "")
            h = str(row.get("hash") or "").lower()
            title = str(row.get("title") or "").strip()
            attempts = int(row.get("attempts") or 0)

            found = bool(h and h in by_hash)

            # hash 没有（取种失败/超时）时，用番号去 qB 里找
            if not found and not h:
                row_num = str(row.get("number") or "").upper().replace(" ", "")
                if row_num and row_num in qb_nums:
                    found = True
                    t_matched = qb_nums[row_num]

            if found:
                t = by_hash.get(h) or qb_nums.get(
                    str(row.get("number") or "").upper().replace(" ", "")
                ) or {}
                self.db.execute(
                    "UPDATE downloads SET state='downloading', hash=?, failed_reason='', "
                    "next_try_at='', miss=0, updated_at=? WHERE key=?",
                    (str(t.get("hash") or h or ""), _now(), key),
                )
                confirmed += 1
                logger.info(f"[推送队列] {key} 已在 qB 中，确认成功（停止重试）")
                continue

            # qB 里没有 → 够间隔就重推
            if not _due(str(row.get("last_try_at") or ""), RETRY_INTERVAL):
                continue

            if attempts >= MAX_ATTEMPTS:
                self.db.execute(
                    "UPDATE downloads SET state='failed', updated_at=? WHERE key=?",
                    (_now(), key),
                )
                failed += 1
                logger.warning(
                    f"[推送队列] {key} 已尝试 {attempts} 次仍未在 qB 找到，放弃"
                )
                continue

            logger.info(f"[推送队列] {key} 未在 qB 中找到，第 {attempts + 1} 次推送")
            res = self._push_row(row)
            if res.get("skipped"):
                continue
            retried += 1

        return {
            "checked": checked,
            "retried": retried,
            "confirmed": confirmed,
            "failed": failed,
        }

    # ------------------------------------------------------------------ 线程

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="push-queue", daemon=True
        )
        self._thread.start()
        logger.info("[推送队列] 巡检线程已启动")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        # 启动后先等一轮，别和首屏请求抢资源
        self._stop.wait(30)
        while not self._stop.is_set():
            try:
                res = self.check_once()
                if res.get("checked"):
                    logger.info(f"[推送队列] 巡检 {res}")
            except Exception as e:
                # 任何异常都不能让线程退出，否则重试机制静默失效
                logger.warning(f"[推送队列] 巡检异常（忽略）：{e}")
            self._stop.wait(CHECK_INTERVAL)
