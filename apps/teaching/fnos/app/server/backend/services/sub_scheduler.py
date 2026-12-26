"""
订阅调度器 —— 定期检查订阅是否有新资源，按规则提示或自动下载。

设计（2026-12-20 更新）
======================
规则 trigger=notify（默认）：只检查 + 提示，用户自己决定点不点下载。
规则 trigger=auto（直接下载）：每次检查命中后，把当前全部命中按同一套
优先级规则/评分口径挑出最优候选（过滤已下载、已在队列、本订阅已自动
入队的种子），自动入队并后台推送；受 maxPerDay（每天最多下载）与
minIntervalMin（两次检查最小间隔）约束。首次检查命中同样可以自动选种。

数据流
------
  定时器（默认 6 小时）
    → 遍历 sub 表里 auto_check=1 的订阅
      → 调 search 服务搜索该关键词
        → 命中数 > 0 且与上次不同 → touch_sub 记录并更新快照/基线
          → trigger=auto 时从当前全部命中按规则选最优一颗入队

如何判定「新」
--------------
sub 表没有存历史种子 ID 列表。为了不引入新表，用 payload_json 存
上一次命中的 torrent_id 集合（JSON 数组）。每次检查对比差集得到新命中。
自动选种不只看「新命中」，也包括首次检查或 trigger 从 notify 改为 auto
后就已存在的命中。

配置（存 kv 表 `sub_conf`）
--------------------------
{
  "enabled": true,        // 总开关
  "interval": 21600,      // 检查间隔秒，默认 6 小时
  "max_per_round": 5      // 每轮最多检查几个订阅，防一次性打满站点
}
"""

from ..core.site_budget import Priority, current_priority
from ..clients.javdb import _background_priority
import inspect
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: kv 表里存订阅调度配置的键
CONF_KEY = "sub_conf"
#: 自动下载记账（日期 + 当天次数），用于规则里的 maxPerDay 上限
AUTO_KV_KEY = "sub_auto_state"
#: 各订阅已自动入队的种子标识（sid -> ["site_id:torrent_id", ...]），防重复入队
AUTO_QUEUED_KEY = "sub_auto_queued"

DEFAULT_CONF: Dict[str, Any] = {
    "enabled": False,        # 默认关闭：用户主动开启才跑，避免无感消耗站点额度
    "interval": 21600,       # 6 小时
    "max_per_round": 5,
}

MIN_INTERVAL = 1800          # 最短 30 分钟，防手滑设成 1 秒
MAX_INTERVAL = 86400 * 7     # 最长 7 天

#: 每个订阅最多存多少条影片快照（卡片渲染用）
#: 50 条 ≈ 12KB/订阅；20 个订阅约 240KB，SQLite 单行上限 1GB 完全够
MAX_SNAPSHOT = 50
#: payload.ids 去重基线上限（独立于 MAX_SNAPSHOT，超出丢最旧）
MAX_SNAPSHOT_IDS = 500

#: 失败订阅指数退避：首次 10 分钟，每次翻倍，上限 6 小时
FAIL_BACKOFF_BASE = 600
FAIL_BACKOFF_MAX = 21600

#: 下载台账里算「已处理」的活跃状态（不重查、不重复选种）
ACTIVE_DOWNLOAD_STATES = {"queued", "pushing", "downloading", "paused"}
#: 允许按规则重试的失败状态
RETRYABLE_DOWNLOAD_STATES = {"failed", "error", "cancelled", "deleted"}

#: qB 里可确认为「用户已手动下载/在处理」的种子状态（白名单，其余一律忽略）。
#: 只收明确处于下载/排队/做种中的状态；error/missingFiles、暂停做种
#: （pausedUP/stoppedUP）、未知状态等边界一律不纳入，宁可漏判不可误判。
QB_MANUAL_DONE_STATES = {
    "uploading", "stalledUP", "forcedUP", "queuedUP", "checkingUP",
    "downloading", "metaDL", "stalledDL", "forcedDL", "queuedDL",
    "checkingDL", "pausedDL",
}
#: qB 手动种子番号形态白名单：只认标准番号 / FC2 / HEYZO / 东京热，
#: 日期型（112626-001）与泛化标题解析出的可疑番号一律跳过。
_QB_NUMBER_RE = re.compile(
    r"^(?:[A-Z]{2,6}-\d{2,5}|FC2-\d{5,8}|HEYZO-\d{3,5}|N\d{3,5})$"
)
#: 每个订阅最多保留的已自动入队种子标识（只留最近记录）
MAX_AUTO_QUEUED = 200

_ERR_MSG_HINTS = (
    "失败", "异常", "错误", "未配置", "无法", "不支持", "缺少",
    "超时", "timeout", "无响应", "HTTP 4", "HTTP 5", "拒绝", "解析失败",
)


def _is_error_message(msg: str) -> bool:
    """判断搜索提示语是不是失败信息（成功提示统一带「命中/未命中」）。"""
    text = str(msg or "").strip()
    if not text:
        return False
    if "命中" in text:
        return False
    low = text.lower()
    return any(k.lower() in low for k in _ERR_MSG_HINTS)


def get_conf(db: Any) -> Dict[str, Any]:
    """读调度配置，缺字段用默认值补齐并夹到合法区间。"""
    raw = db.kv_get(CONF_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    conf = {**DEFAULT_CONF, **raw}

    try:
        interval = int(conf.get("interval") or DEFAULT_CONF["interval"])
    except (TypeError, ValueError):
        interval = DEFAULT_CONF["interval"]
    conf["interval"] = max(MIN_INTERVAL, min(MAX_INTERVAL, interval))

    try:
        conf["max_per_round"] = max(1, min(20, int(conf.get("max_per_round") or 5)))
    except (TypeError, ValueError):
        conf["max_per_round"] = 5

    conf["enabled"] = bool(conf.get("enabled"))
    return conf


def set_conf(db: Any, patch: Dict[str, Any]) -> Dict[str, Any]:
    """增量改配置，落库前归一。"""
    cur = get_conf(db)
    if isinstance(patch, dict):
        for k in DEFAULT_CONF:
            if k in patch:
                cur[k] = patch[k]
    out = get_conf(_FakeKv(cur))
    db.kv_set(CONF_KEY, out)
    return out


class _FakeKv:
    """给 get_conf 复用归一逻辑用的小适配器。"""

    def __init__(self, data: Dict[str, Any]):
        self._data = data

    def kv_get(self, key: str, default: Any = None) -> Any:
        return self._data if key == CONF_KEY else default


_PROXIED_RE = re.compile(r"^(?:[a-z]+://[^/]+)?(?:/app/teaching)?/api/img\?url=", re.I)


def proxy_cover_url(url: str, number: str = "") -> str:
    """订阅快照封面必须走本地 /api/img：裸图床地址浏览器直连 403。"""
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith("/api/img?url=") or _PROXIED_RE.match(text):
        return text
    out = "/api/img?url=" + quote(text, safe="")
    if number:
        out += "&number=" + quote(str(number), safe="")
    return out + "&slot=poster"


class _SubFlight:
    """同一条订阅的 singleflight 占位：并发调用共享同一次搜索结果。"""

    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[BaseException] = None


class SubScheduler:
    """订阅定时检查线程。"""

    def __init__(self, db: Any, searcher: Any, push_queue: Any = None):
        self._db = db
        self._searcher = searcher
        self._push_queue = push_queue
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # 短临界区锁：只保护调度器共享状态（status 快照、计数、singleflight 登记），
        # 绝不在持锁期间做网络搜索（否则定时轮次会阻塞手动检查）。
        self._lock = threading.RLock()
        # 按订阅 ID 的 singleflight 表：同一订阅手动/定时并发只产生一次搜索
        self._sub_locks: Dict[str, _SubFlight] = {}
        self._sub_locks_guard = threading.Lock()
        # 失败退避的内存兜底（db 支持 payload meta 时以库里为准）
        self._fail_meta: Dict[str, Dict[str, Any]] = {}
        self._last_run: str = ""
        self._last_result: Dict[str, Any] = {}

    # ------------------------------------------------------------------ singleflight

    def _singleflight(self, sid: str, fn: Any) -> Dict[str, Any]:
        """同一 sid 的并发检查合并为一次执行，其余调用等待并复用结果。"""
        with self._sub_locks_guard:
            flight = self._sub_locks.get(sid)
            if flight is None:
                flight = _SubFlight()
                self._sub_locks[sid] = flight
                leader = True
            else:
                leader = False

        if not leader:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            return dict(flight.result or {})

        try:
            result = fn()
            flight.result = result
            return result
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._sub_locks_guard:
                if self._sub_locks.get(sid) is flight:
                    self._sub_locks.pop(sid, None)
            flight.event.set()

    # ------------------------------------------------------------------ 单轮

    @_background_priority(Priority.BATCH)
    def check_once(self, force: bool = False) -> Dict[str, Any]:
        """
        跑一轮检查。返回 {checked, hit, new, skipped, errors}。

        force=True 时忽略 enabled 开关与失败退避（用户点「立即检查全部」走这条路）。
        全局锁只用于读候选/写状态；网络搜索在锁外执行，按订阅 singleflight
        避免同一订阅被手动与定时并发重复搜索。
        """
        conf = get_conf(self._db)
        if not conf.get("enabled") and not force:
            return {"checked": 0, "hit": 0, "new": 0, "skipped": 0, "errors": 0,
                    "reason": "订阅检查未启用"}

        with self._lock:
            subs = self._db.list_auto_subs()
            if not subs:
                return {"checked": 0, "hit": 0, "new": 0, "skipped": 0, "errors": 0,
                        "reason": "没有开启检查的订阅"}

            # 先按终态过滤，再切片 —— 已下载/已入库/队列中的订阅不占 max_per_round 名额
            terminal = self._terminal_numbers()

        from ..core import rule_defaults

        rule = rule_defaults.normalize_rule(self._db.kv_get("rule"))
        now_utc = datetime.now(timezone.utc)

        ready: List[Dict[str, Any]] = []
        skipped_terminal = 0
        interval_skipped = 0
        backoff_skipped = 0
        for sub in subs:
            sid = str(sub.get("id") or "")
            kw = str(sub.get("keyword") or "").strip()
            if not sid or not kw:
                skipped_terminal += 1
                continue
            if self._terminal_reason(kw, terminal, sid=sid):
                skipped_terminal += 1
                continue
            # 间隔跳过 / 失败退避都在切片前处理，不占 max_per_round 名额
            if not force and self._skip_by_check_interval(sub, rule, now_utc):
                interval_skipped += 1
                continue
            if not force and self._in_failure_backoff(sub, now_utc):
                backoff_skipped += 1
                continue
            ready.append(sub)

        limit = int(conf.get("max_per_round") or 5)
        todo = ready[:limit]

        stats = {"checked": 0, "hit": 0, "new": 0, "skipped": skipped_terminal,
                 "errors": 0, "interval_skipped": interval_skipped,
                 "backoff_skipped": backoff_skipped, "auto_queued": 0}

        for sub in todo:
            sid = str(sub.get("id") or "")
            kw = str(sub.get("keyword") or "").strip()
            if not sid or not kw:
                stats["skipped"] += 1
                continue

            try:
                result = self._singleflight(
                    sid,
                    lambda s=sub: self._check_one(s, rule=rule, terminal=terminal),
                )
            except Exception as e:
                logger.warning("[订阅] 检查 %s 异常（跳过）：%s", kw, e)
                self._record_failure(sub, str(e))
                stats["errors"] += 1
                continue

            if not result.get("ok"):
                # 搜索失败/站点全挂/写库失败：不写台账，保留上次快照与去重基线
                logger.warning(
                    "[订阅] %s 检查失败（保留上次快照）：%s",
                    kw, result.get("error") or "搜索失败",
                )
                if not result.get("_failure_recorded"):
                    self._record_failure(sub, result.get("error") or "搜索失败")
                stats["errors"] += 1
                continue

            if result.get("skipped"):
                stats["skipped"] += 1
                continue

            stats["checked"] += 1
            if result.get("total"):
                stats["hit"] += 1
            if result.get("new"):
                stats["new"] += 1
                logger.info(
                    "[订阅] %s 发现 %d 条新资源", kw, len(result.get("new_ids") or [])
                )
            if result.get("auto_queued"):
                stats["auto_queued"] += 1
                logger.info(
                    "[订阅] %s 已按「直接下载」规则自动入队 %s",
                    kw, result.get("auto_number") or "",
                )

        with self._lock:
            self._last_run = datetime.now().isoformat(timespec="seconds")
            self._last_result = {**stats, "at": self._last_run}
        return stats

    @staticmethod
    def _skip_by_check_interval(sub: Dict[str, Any], rule: Dict[str, Any], now: datetime) -> bool:
        """规则 minIntervalMin > 0 时，距上次检查不足间隔就跳过（填 0 不限制）。"""
        try:
            minutes = int(rule.get("minIntervalMin") or 0)
        except (TypeError, ValueError):
            minutes = 0
        if minutes <= 0:
            return False
        raw = str(sub.get("last_check") or "").strip()
        if not raw:
            return False
        try:
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            elapsed = (now - dt.astimezone(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return False
        return elapsed < minutes * 60

    @staticmethod
    def _number_key(raw: Any) -> str:
        """番号/关键词 → 归一化比对键（与下载台账 key 同一口径）。"""
        from ..core import recognize

        text = str(raw or "").strip()
        if not text:
            return ""
        num = recognize.extract_number(text) or text
        return recognize.normalize_key(num)

    @classmethod
    def _qb_manual_key(cls, name: str) -> str:
        """qB 种子名称 → 高置信度番号比对键；解析不出或形态可疑返回空串。"""
        from ..core import recognize

        text = str(name or "").strip()
        if not text:
            return ""
        num = recognize.extract_number(text)
        if not num:
            return ""
        num = str(num).strip().upper()
        # extract_number 会把「Some Movie 1080p」这类泛标题猜成 MOVIE-1080，
        # 原文里并没有这个番号——要求番号必须在原文中直接出现，避免误判。
        if num not in text.upper():
            return ""
        if not _QB_NUMBER_RE.match(num):
            return ""
        m = re.match(r"^([A-Z]{2,6})-(\d{2,5})$", num)
        if m:
            prefix, digits = m.group(1), m.group(2)
            # 「xxx-2026」这类四位年份形态大概率是季/年份标记，不是番号
            if len(digits) == 4 and 1900 <= int(digits) <= 2099:
                return ""
        return recognize.normalize_key(num)

    def _qb_manual_done_numbers(self) -> set:
        """从 qB 当前种子列表里提取高置信度「已下载」番号键。

        qB 未配置 / 构造失败 / 查询超时或报错一律静默降级为空集合，
        绝不影响订阅检查主流程。
        """
        q = self._push_queue
        downloader = getattr(q, "downloader", None) if q is not None else None
        get_qb = getattr(downloader, "_get_qb", None)
        if not callable(get_qb):
            return set()
        try:
            qb, err = get_qb()
        except Exception:
            return set()
        if not qb or err:
            return set()
        try:
            res = qb.torrents_info(limit=2000)
        except Exception:
            return set()
        if isinstance(res, tuple) and len(res) == 2:
            items, err2 = res
        else:
            items, err2 = res, ""
        if err2 or not isinstance(items, list):
            return set()
        out: set = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            state = str(item.get("state") or "").strip()
            if state not in QB_MANUAL_DONE_STATES:
                continue
            key = self._qb_manual_key(str(item.get("name") or ""))
            if key:
                out.add(key)
        return out

    def _terminal_numbers(self) -> Dict[str, Any]:
        """
        汇总当前已处理番号，供搜索前拦截 / 新命中过滤 / 自动选种共用。

        done   = downloads.state='completed' 或 media_item.in_library=1
        active = downloads.state in queued/pushing/downloading/paused
        failed/error/cancelled/deleted 不纳入，允许按规则重试。
        """
        done: set[str] = set()
        active: set[str] = set()
        reasons: Dict[str, str] = {}
        # 订阅精确归属（downloads.sub_id）：本订阅自己入队的记录优先命中，
        # 空/其它 sub_id 的老行仍走番号归一化兜底（由 done/active 承载）。
        sub_done: Dict[str, set] = {}
        sub_active: Dict[str, set] = {}
        sub_reason: Dict[str, Dict[str, str]] = {}

        try:
            rows = self._db.query(
                "SELECT key, number, state, sub_id FROM downloads"
            ) or []
        except Exception:
            rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_num = str(row.get("number") or "").strip()
            if raw_num:
                key = self._number_key(raw_num)
            else:
                raw_key = str(row.get("key") or "").strip()
                # 下载台账里没有番号的兜底 key（|站点|种子）不参与番号匹配
                if not raw_key or raw_key.startswith("|"):
                    continue
                key = self._number_key(raw_key)
            if not key:
                continue
            state = str(row.get("state") or "").strip().lower()
            owner = str(row.get("sub_id") or "").strip()
            if state == "completed":
                done.add(key)
                reasons.setdefault(key, "downloaded")
                active.discard(key)
                if owner:
                    sub_done.setdefault(owner, set()).add(key)
                    sub_reason.setdefault(owner, {}).setdefault(key, "downloaded")
                    sub_active.get(owner, set()).discard(key)
            elif state in ACTIVE_DOWNLOAD_STATES:
                if key not in done:
                    active.add(key)
                    if owner:
                        sub_active.setdefault(owner, set()).add(key)

        try:
            from . import library_link

            row_alive = library_link._cached_row_alive
            media_rows = self._db.query(
                "SELECT item_key, normalized_number, in_library, provider, "
                "matched_by, path FROM media_item"
            ) or []
        except Exception:
            row_alive = None
            media_rows = []
        for row in media_rows:
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("in_library") or 0) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            if row_alive is not None:
                try:
                    if not row_alive(row):
                        continue
                except Exception:
                    pass
            key = self._number_key(
                row.get("normalized_number") or row.get("item_key") or ""
            )
            if not key:
                continue
            done.add(key)
            reasons.setdefault(key, "in_library")
            active.discard(key)

        # qB 手动添加的种子：只补 done（已下载）信号，绝不当作 in_library；
        # 查询失败/未配置下载器静默降级，不抛错。
        try:
            qb_keys = self._qb_manual_done_numbers()
        except Exception:
            qb_keys = set()
        for key in qb_keys:
            done.add(key)
            reasons.setdefault(key, "downloaded")
            active.discard(key)

        return {
            "done": done,
            "active": active,
            "reason": reasons,
            "sub_done": sub_done,
            "sub_active": sub_active,
            "sub_reason": sub_reason,
        }

    def _terminal_reason(self, kw: str, terminal: Dict[str, Any], sid: str = "") -> str:
        key = self._number_key(kw)
        if not key:
            return ""
        owner = str(sid or "").strip()
        if owner:
            sub_done_map = (terminal.get("sub_done") or {}).get(owner)
            if sub_done_map and key in sub_done_map:
                return str(
                    ((terminal.get("sub_reason") or {}).get(owner) or {}).get(key)
                    or "downloaded"
                )
            sub_active_map = (terminal.get("sub_active") or {}).get(owner)
            if sub_active_map and key in sub_active_map:
                return "active"
        if key in (terminal.get("done") or set()):
            return str((terminal.get("reason") or {}).get(key) or "downloaded")
        if key in (terminal.get("active") or set()):
            return "active"
        return ""

    @staticmethod
    def _seed_token(row: Dict[str, Any]) -> str:
        """统一种子标识：`site_id:torrent_id`（与自动入队 token 同一口径）。"""
        tid = str((row or {}).get("torrent_id") or "").strip()
        if not tid:
            return ""
        site = str((row or {}).get("site_id") or "").strip()
        return f"{site}:{tid}"

    def _payload_meta(self, sub: Dict[str, Any]) -> Dict[str, Any]:
        """读 payload_json.meta（兼容旧库/轻量桩）。"""
        sid = str(sub.get("id") or "")
        meta: Dict[str, Any] = {}
        try:
            payload = self._db.get_sub_payload(sub) or {}
            raw_meta = payload.get("meta") if isinstance(payload, dict) else None
            if isinstance(raw_meta, dict):
                meta = dict(raw_meta)
        except Exception:
            meta = {}
        mem = self._fail_meta.get(sid)
        if isinstance(mem, dict):
            # 库里缺失（或写库失败的桩环境）时用内存兜底
            for k, v in mem.items():
                meta.setdefault(k, v)
        return meta

    def _in_failure_backoff(self, sub: Dict[str, Any], now: Optional[datetime] = None) -> bool:
        """失败退避未到期 → 本轮跳过（不占 max_per_round 名额）。"""
        meta = self._payload_meta(sub)
        raw = str(meta.get("next_attempt_at") or "").strip()
        if not raw:
            return False
        try:
            text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            cur = now or datetime.now(timezone.utc)
            return dt.astimezone(timezone.utc) > cur
        except (TypeError, ValueError):
            return False

    def _record_failure(self, sub: Dict[str, Any], error: str) -> None:
        """记录一次失败检查：last_attempt / last_error / fail_count / next_attempt_at。

        退避时间 = min(10min * 2^(fail_count-1), 6h)。优先写 payload_json.meta，
        写库不可用时保留在内存供本轮进程内的退避调度使用。
        """
        sid = str(sub.get("id") or "")
        if not sid:
            return
        now = datetime.now(timezone.utc)
        prev = self._payload_meta(dict(sub))
        try:
            fail_count = int(prev.get("fail_count") or 0) + 1
        except (TypeError, ValueError):
            fail_count = 1
        delay = min(
            FAIL_BACKOFF_BASE * (2 ** min(fail_count - 1, 20)),
            FAIL_BACKOFF_MAX,
        )
        updates = {
            "last_attempt": now.isoformat(timespec="seconds"),
            "last_error": str(error or "检查失败")[:200],
            "fail_count": fail_count,
            "next_attempt_at": (
                now + timedelta(seconds=delay)
            ).isoformat(timespec="seconds"),
        }
        with self._lock:
            self._fail_meta[sid] = updates
        fn = getattr(self._db, "update_sub_meta", None)
        if callable(fn):
            try:
                fn(sid, updates)
            except Exception as exc:
                logger.warning("[订阅] 记录失败退避失败 %s：%s", sid, exc)

    def _clear_failure_state(self, sid: str) -> None:
        with self._lock:
            self._fail_meta.pop(str(sid or ""), None)

    def _touch_sub_safe(self, sid: str, **kwargs: Any) -> None:
        """调用 db.touch_sub 并兼容未实现 meta 参数的轻量桩。

        写库失败向上抛出，由 _check_one 转成 ok=False（不误报成功）。
        """
        touch = self._db.touch_sub
        try:
            params = inspect.signature(touch).parameters
            accepts_meta = "meta" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if not accepts_meta:
                kwargs.pop("meta", None)
        except (TypeError, ValueError):
            pass
        touch(sid, **kwargs)

    @staticmethod
    def _retry_cooling(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
        """失败态重试的冷却：next_try_at 尚未到期则不重复选种。"""
        if not row:
            return False
        state = str(row.get("state") or "").strip().lower()
        if state not in RETRYABLE_DOWNLOAD_STATES:
            return False
        raw = str(row.get("next_try_at") or "").strip()
        if not raw:
            return False
        try:
            text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            cur = now or datetime.now(timezone.utc)
            return dt.astimezone(timezone.utc) > cur
        except (TypeError, ValueError):
            return False

    def _check_one(
        self,
        sub: Dict[str, Any],
        rule: Optional[Dict[str, Any]] = None,
        terminal: Optional[Dict[str, Any]] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        检查单个订阅（调用方需持有 self._lock）。

        返回 {ok, total, new, new_ids, first, snapshot}。
        搜索失败时返回 ok=False，不 touch_sub，保留原快照与 ids。
        已下载/已入库/队列中的订阅直接返回 skipped=True，不发起搜索。
        """
        sid = str(sub.get("id"))
        kw = str(sub.get("keyword") or "").strip()

        def _fail(err: str) -> Dict[str, Any]:
            return {
                "ok": False,
                "error": str(err or "搜索失败"),
                "total": 0,
                "new": [],
                "new_ids": [],
                "first": False,
                "snapshot": 0,
                "_failure_recorded": True,
            }

        if terminal is None:
            terminal = self._terminal_numbers()
        if not force:
            reason = self._terminal_reason(kw, terminal, sid=sid)
            if reason:
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": reason,
                    "total": 0,
                    "new": [],
                    "new_ids": [],
                    "first": False,
                    "snapshot": 0,
                    "auto_queued": False,
                }

        # 调搜索服务（与前端搜索走同一条路，保证结果一致）
        # 2026-12-18：规则面板已改名「订阅规则」，订阅检查必须带上保存的规则，
        # 否则「只要免费种子」这类开关对订阅不生效。
        from ..core import rule_defaults

        if rule is None:
            rule = rule_defaults.normalize_rule(self._db.kv_get("rule"))
        else:
            rule = rule_defaults.normalize_rule(rule)
        try:
            data = self._searcher.search(kw, rule=rule) or {}
        except Exception as exc:
            err = str(exc) or "搜索失败"
            self._record_failure(sub, err)
            return _fail(err)

        if not data.get("ok"):
            err = data.get("error") or "搜索失败"
            self._record_failure(sub, err)
            return _fail(err)

        rows: List[Dict[str, Any]] = list(data.get("items") or [])
        messages = [str(m) for m in (data.get("messages") or []) if str(m).strip()]

        # 兼容旧搜索实现：ok 为真但所有提示都是失败信息且无结果，不能清空快照。
        if not rows and messages and all(_is_error_message(m) for m in messages):
            err = "搜索站点均失败：" + "；".join(messages)[:200]
            self._record_failure(sub, err)
            return _fail(err)
        if not rows and data.get("degraded"):
            err = "搜索部分失败且无结果，保留上次快照"
            self._record_failure(sub, err)
            return _fail(err)

        total = int(data.get("total") or len(rows) or 0)

        # 本轮的种子标识集合（site_id:torrent_id，与自动入队 token 同口径）
        cur_ids: List[str] = []
        tid_by_token: Dict[str, str] = {}
        token_seen: set = set()
        num_by_token: Dict[str, str] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            tid = str(r.get("torrent_id") or "").strip()
            if not tid:
                continue
            token = self._seed_token(r)
            if not token or token in token_seen:
                continue
            token_seen.add(token)
            cur_ids.append(token)
            tid_by_token[token] = tid
            parsed = r.get("parsed") if isinstance(r.get("parsed"), dict) else {}
            num = str(
                r.get("number")
                or parsed.get("number")
                or ""
            ).strip()
            if not num:
                from ..core import recognize

                num = str(recognize.extract_number(r.get("title") or "") or "")
            num_by_token[token] = self._number_key(num)
        # ids 去重基线上限（超出丢最旧），与 MAX_SNAPSHOT 快照分开管理
        if len(cur_ids) > MAX_SNAPSHOT_IDS:
            cur_ids = cur_ids[-MAX_SNAPSHOT_IDS:]

        # 读最新行：上次结果和 check_count 以库里为准，避免调用方传入旧 dict。
        fresh = None
        try:
            fresh = self._db.query_one("SELECT * FROM sub WHERE id = ?", (sid,))
        except Exception:
            fresh = None
        cur_sub = dict(fresh) if fresh else dict(sub)

        # 上次的集合（payload_json 兼容老格式纯数组 / 新格式 {ids, items, meta}）
        payload = self._db.get_sub_payload(cur_sub)
        prev_ids = [
            str(x).strip() for x in (payload.get("ids") or []) if str(x).strip()
        ]
        prev_tokens = {x for x in prev_ids if ":" in x}
        # 旧裸 torrent_id 兼容迁移：按 tid 匹配任意站点的新 token，
        # 保证升级后第一轮不会把旧种当新命中。
        legacy_bare = {x for x in prev_ids if ":" not in x}
        raw_new_ids = [
            t for t in cur_ids
            if t not in prev_tokens and tid_by_token.get(t) not in legacy_bare
        ]
        # 已下载/已入库/活跃队列中的番号不报新；被剔除的 ID 仍进快照与 ids
        # （cur_ids 原样写回），避免下一轮又被当成新命中。
        done_set = terminal.get("done") or set()
        active_set = terminal.get("active") or set()
        sub_done_set = (terminal.get("sub_done") or {}).get(sid) or set()
        sub_active_set = (terminal.get("sub_active") or {}).get(sid) or set()
        new_ids: List[str] = []
        for token in raw_new_ids:
            nkey = num_by_token.get(token) or ""
            if nkey and (
                nkey in done_set
                or nkey in active_set
                or nkey in sub_done_set
                or nkey in sub_active_set
            ):
                continue
            new_ids.append(token)

        # 首轮语义：first_check_done 显式写在 payload.meta；老数据无该字段时
        # 回退到 check_count==0 且无历史 ids（从未检查）。
        # 首轮（含空结果首轮 / 有结果但不报新）new 一律为空。
        check_count = int(cur_sub.get("check_count") or 0)
        meta_prev = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        first_done = bool(meta_prev.get("first_check_done"))
        is_first = (not first_done) and check_count == 0 and not prev_ids

        # 保存快照（卡片渲染要番号/标题/封面，光存 ID 画不出来）
        snapshot = self._snapshot(rows)

        attempt_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta_update = {
            "last_attempt": attempt_at,
            "last_error": "",
            "fail_count": 0,
            "next_attempt_at": "",
            "first_check_done": 1,
        }
        try:
            with self._lock:
                self._touch_sub_safe(
                    sid,
                    hits=total,
                    new_count=(0 if is_first else len(new_ids)),
                    items=snapshot,
                    ids=cur_ids,
                    meta=meta_update,
                )
        except Exception as exc:
            err = f"保存订阅结果失败：{exc}"
            logger.warning("[订阅] %s %s", kw, err)
            # touch_sub 失败：本轮按失败处理（errors+1），不自动入队，
            # 不让前端误以为保存成功；下一轮会重复判新并重新保存。
            self._record_failure(sub, err)
            return _fail(err)
        self._clear_failure_state(sid)

        auto: Dict[str, Any] = {}
        # trigger=auto：首次检查、notify 改成 auto 后的已有命中、后续新命中
        # 都从当前全部命中里按规则选种，不再只看「新出现的种子」。
        if rule.get("trigger") == "auto":
            try:
                auto = self._auto_download(sid, kw, rows, rule, terminal=terminal)
            except Exception as e:
                logger.warning("[订阅] %s 自动下载判断异常：%s", kw, e)
                auto = {"auto_queued": False, "auto_reason": str(e)}

        return {
            "ok": True,
            "total": total,
            "new": (new_ids if not is_first else []),
            "new_ids": (new_ids if not is_first else []),
            "first": is_first,
            "snapshot": len(snapshot),
            **auto,
        }

    def _auto_download(
        self,
        sid: str,
        kw: str,
        rows: List[Dict[str, Any]],
        rule: Dict[str, Any],
        terminal: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """trigger=auto 时从当前全部命中里按优先级规则/评分选最优种子入队并后台推送。

        过滤条件与搜索/评分同一套口径：优先级规则首条命中、onlyFree、mustCnsub、
        minSeeders（免费种豁免）、分辨率策略、订阅站点 sites；排序用
        scoring.sort_key（优先级档位 → 评分 → 做种数 → PT 偏好）。
        跳过 downloads 已有记录、正在队列里以及本订阅已经自动入队过的种子。
        返回 auto_queued / auto_number / auto_key / auto_reason。
        受规则 maxPerDay（每天最多下载，0/缺省=不限）约束，不真的操作下载器。
        """
        from ..core import recognize, rule_engine, scoring

        q = self._push_queue
        if q is None:
            return {"auto_queued": False, "auto_reason": "no_queue"}
        if terminal is None:
            terminal = self._terminal_numbers()
        done_set = terminal.get("done") or set()
        active_set = terminal.get("active") or set()
        reason_map = terminal.get("reason") or {}
        # 精确匹配优先：downloads.sub_id == 当前订阅的记录先命中；
        # 其余（老行空串 / 其它订阅）退回番号归一化兜底（保持现状）。
        sub_done_set = (terminal.get("sub_done") or {}).get(sid) or set()
        sub_active_set = (terminal.get("sub_active") or {}).get(sid) or set()
        sub_reason_map = (terminal.get("sub_reason") or {}).get(sid) or {}

        # 每天最多下载：跨天自动清零（预检；最终占额度在选种后短锁原子执行）
        try:
            max_per_day = int(rule.get("maxPerDay") or 0)
        except (TypeError, ValueError):
            max_per_day = 0
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            state = self._db.kv_get(AUTO_KV_KEY) or {}
        if not isinstance(state, dict) or state.get("date") != today:
            state = {"date": today, "count": 0}
        try:
            used = int(state.get("count") or 0)
        except (TypeError, ValueError):
            used = 0
        if max_per_day > 0 and used >= max_per_day:
            return {"auto_queued": False, "auto_reason": "maxPerDay"}

        want_num = recognize.extract_number(kw) or ""
        want_key = recognize.normalize_key(want_num) if want_num else ""
        allowed_sites = [
            str(x).strip() for x in (rule.get("sites") or []) if str(x).strip()
        ]
        all_rules = list((rule.get("priority") or {}).get("rules") or ["ANY"])
        engine = rule_engine.RuleEngine(all_rules)
        score_rule = dict(rule)
        if rule.get("rule_schema") == 2:
            score_rule["onlyFree"] = False
            score_rule["mustCnsub"] = False
        try:
            min_seeders = int(rule.get("minSeeders") or 0)
        except (TypeError, ValueError):
            min_seeders = 0

        ranked: List[Dict[str, Any]] = []
        for raw_row in rows:
            if not isinstance(raw_row, dict):
                continue
            row = dict(raw_row)
            # 兼容快照/接口字段命名：is_free 与 free 都是免费标记
            if "free" not in row and row.get("is_free"):
                row["free"] = True
            if not row.get("site_name") and row.get("site"):
                row["site_name"] = row.get("site")

            title = str(row.get("title") or "")
            parsed = row.get("parsed")
            if not isinstance(parsed, dict) or not parsed:
                parsed = recognize.enrich_from_site_row(row)
            else:
                parsed = dict(parsed)
                res0 = str(row.get("resolution") or "").strip().lower()
                if res0 and not parsed.get("resolution"):
                    parsed["resolution"] = res0
                for flag in ("has_sub", "is_uncensored", "is_ai"):
                    if row.get(flag) and not parsed.get(flag):
                        parsed[flag] = True

            num = str(
                row.get("number")
                or parsed.get("number")
                or recognize.extract_number(title)
                or ""
            ).strip()
            if not num:
                continue
            if want_key and recognize.normalize_key(num) != want_key:
                continue

            # 站点范围：规则 sites 为空表示全部站点
            if allowed_sites:
                site_name = str(row.get("site_name") or "").strip()
                site_id_s = str(row.get("site_id") or "").strip()
                if site_name not in allowed_sites and site_id_s not in allowed_sites:
                    continue

            row_free = scoring.is_free(row)
            seeders = int(row.get("seeders") or 0)
            if rule.get("onlyFree") and not row_free:
                continue
            if not row_free and seeders < min_seeders:
                continue
            if rule.get("mustCnsub") and not parsed.get("has_sub"):
                continue

            # 分辨率策略：只排除低于目标画质的低清，避免 res=1080p 选到 720p
            want_res = str(rule.get("res") or "").strip().lower()
            row_res = str(parsed.get("resolution") or "").strip().lower()
            if want_res == "only4k":
                if row_res not in ("4k", "2160p", "uhd"):
                    continue
            elif want_res in ("1080p", "2160p"):
                if row_res not in ("1080p", "4k", "2160p", "uhd"):
                    continue

            # 优先级规则：与搜索同一套 RuleEngine，首条命中定档
            if rule_engine.is_bt_row(row):
                if str(rule.get("btMode") or "") == "off":
                    continue
                priority_rank = len(all_rules)
                priority_rule = "BT 源（不参与订阅规则）"
            else:
                hit = engine.first_match(engine.attributes(row, parsed))
                if hit is None:
                    continue
                priority_rank, priority_rule = hit

            score, _reasons = scoring.score_torrent(row, parsed, score_rule)
            ranked.append(
                {
                    **row,
                    "number": num,
                    "parsed": parsed,
                    "priority_rank": priority_rank,
                    "priority_rule": priority_rule,
                    "score": score,
                }
            )

        if not ranked:
            return {"auto_queued": False, "auto_reason": "no_candidate"}

        ranked.sort(key=lambda x: scoring.sort_key(x, rule))

        queued_tokens = self._auto_queued_tokens(sid)
        last_reason = ""
        best: Optional[Dict[str, Any]] = None
        best_key = ""
        best_token = ""
        for cand in ranked:
            tid = str(cand.get("torrent_id") or "").strip()
            site_id_s = str(cand.get("site_id") or "").strip()
            number = str(cand.get("number") or "").strip()
            key = recognize.normalize_key(number)
            token = f"{site_id_s}:{tid}" if tid else key
            if token and token in queued_tokens:
                last_reason = "already_auto_queued"
                continue
            # 终态口径：已下载/已入库跳过，活跃队列视为已处理；
            # failed/error/cancelled/deleted 允许按规则重试（交给 enqueue 决定是否重置）
            if key in sub_done_set:
                last_reason = (
                    "already_completed"
                    if sub_reason_map.get(key) == "downloaded"
                    else "already_in_library"
                )
                continue
            if key in sub_active_set:
                last_reason = "already_active"
                continue
            if key in done_set:
                last_reason = ("already_completed"
                               if reason_map.get(key) == "downloaded"
                               else "already_in_library")
                continue
            if key in active_set:
                last_reason = "already_active"
                continue
            try:
                exist = self._db.query_one(
                    "SELECT key, state, next_try_at, sub_id FROM downloads WHERE key = ?",
                    (key,),
                )
            except Exception:
                exist = None
            if exist:
                state = str(exist.get("state") or "").strip().lower()
                if state == "completed":
                    last_reason = "already_completed"
                    continue
                if state in ACTIVE_DOWNLOAD_STATES:
                    last_reason = "already_active"
                    continue
                if self._retry_cooling(exist):
                    last_reason = "retry_cooldown"
                    continue
                # 其余（failed/error/cancelled/deleted）继续尝试入队
            best = cand
            best_key = key
            best_token = token
            break

        if best is None:
            return {
                "auto_queued": False,
                "auto_reason": last_reason or "already_downloaded",
            }

        # 短锁内原子占当天额度：不同订阅并发选种也不会突破 maxPerDay
        with self._lock:
            state = self._db.kv_get(AUTO_KV_KEY) or {}
            if not isinstance(state, dict) or state.get("date") != today:
                state = {"date": today, "count": 0}
            try:
                used_now = int(state.get("count") or 0)
            except (TypeError, ValueError):
                used_now = 0
            if max_per_day > 0 and used_now >= max_per_day:
                return {"auto_queued": False, "auto_reason": "maxPerDay"}
            self._db.kv_set(AUTO_KV_KEY, {"date": today, "count": used_now + 1})

        title = str(best.get("title") or "")
        number = str(best.get("number") or "")
        res = q.enqueue(
            number=number,
            title=title,
            site_id=best.get("site_id") or "",
            torrent_id=str(best.get("torrent_id") or ""),
            size=int(best.get("size") or 0),
            source="sub",
            sub_id=sid,
        ) or {}
        if not res.get("ok"):
            # 入队失败退回刚占用的当天额度
            with self._lock:
                cur = self._db.kv_get(AUTO_KV_KEY) or {}
                if isinstance(cur, dict) and cur.get("date") == today:
                    try:
                        cur_count = int(cur.get("count") or 0)
                    except (TypeError, ValueError):
                        cur_count = 0
                    if cur_count > 0:
                        self._db.kv_set(
                            AUTO_KV_KEY, {"date": today, "count": cur_count - 1}
                        )
            return {
                "auto_queued": False,
                "auto_number": number,
                "auto_key": best_key,
                "auto_reason": str(res.get("message") or "enqueue_failed"),
            }

        # 记住本订阅已自动入队的种子（内部短锁保护 kv 读改写）
        self._remember_auto_queued(sid, best_token)
        qkey = str(res.get("key") or best_key)
        try:
            threading.Thread(
                target=q.push_now, args=(qkey,), daemon=True,
                name="sub-auto-push",
            ).start()
        except Exception as e:
            logger.warning("[订阅] 自动推送线程启动失败 %s：%s", qkey, e)
        return {"auto_queued": True, "auto_number": number, "auto_key": qkey}

    def _auto_queued_tokens(self, sid: str) -> set:
        """读本订阅已自动入队的种子标识集合。"""
        with self._lock:
            data = self._db.kv_get(AUTO_QUEUED_KEY) or {}
        if not isinstance(data, dict):
            return set()
        vals = data.get(sid)
        if not isinstance(vals, list):
            return set()
        return {str(x) for x in vals if str(x).strip()}

    def _remember_auto_queued(self, sid: str, token: str) -> None:
        """记下本订阅已自动入队的种子，避免下次检查重复入队。"""
        if not sid or not token:
            return
        with self._lock:
            data = self._db.kv_get(AUTO_QUEUED_KEY) or {}
            if not isinstance(data, dict):
                data = {}
            vals = data.get(sid)
            vals = [
                str(x) for x in vals
                if str(x).strip()
            ] if isinstance(vals, list) else []
            token = str(token)
            if token not in vals:
                vals.append(token)
            # 只保留最近 MAX_AUTO_QUEUED 条（幂等修剪，避免 kv 无限膨胀）
            if len(vals) > MAX_AUTO_QUEUED:
                vals = vals[-MAX_AUTO_QUEUED:]
            data = {**data, sid: vals}
            self._db.kv_set(AUTO_QUEUED_KEY, data)

    def check_sub(self, sub_id: str, force: bool = False) -> Dict[str, Any]:
        """手动检查单条订阅（按订阅 singleflight，不阻塞其他订阅的定时/手动检查）。

        已下载/已入库/队列中的订阅默认直接跳过；force=True 仅供单条接口显式重检。
        """
        import datetime

        sid = str(sub_id or "").strip()
        row = self._db.query_one("SELECT * FROM sub WHERE id = ?", (sid,))
        if not row:
            return {
                "ok": False,
                "error": "订阅不存在",
                "total": 0,
                "new": [],
                "new_ids": [],
                "first": False,
                "snapshot": 0,
            }
        kw = str(row.get("keyword") or "").strip()
        with self._lock:
            terminal = self._terminal_numbers()
        if not force:
            reason = self._terminal_reason(kw, terminal, sid=sid)
            if reason:
                now = datetime.datetime.now().isoformat(timespec="seconds")
                with self._lock:
                    self._last_run = now
                    self._last_result = {
                        "checked": 0, "hit": 0, "new": 0, "auto_queued": 0,
                        "skipped": 1, "errors": 0, "single": sid, "at": now,
                        "reason": reason,
                    }
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": reason,
                    "total": 0,
                    "new": [],
                    "new_ids": [],
                    "first": False,
                    "snapshot": 0,
                    "auto_queued": False,
                }
        try:
            # 网络搜索在锁外执行；同一订阅与定时轮次并发时共享同一次结果
            res = self._singleflight(
                sid,
                lambda: self._check_one(
                    dict(row), terminal=terminal, force=bool(force)
                ),
            )
        except Exception as e:
            logger.warning("[订阅] 检查 %s 异常：%s", kw, e)
            self._record_failure(dict(row), str(e))
            res = {
                "ok": False,
                "error": str(e),
                "total": 0,
                "new": [],
                "new_ids": [],
                "first": False,
                "snapshot": 0,
            }

        now = datetime.datetime.now().isoformat(timespec="seconds")
        ok = bool(res.get("ok"))
        skipped = bool(res.get("skipped"))
        stats: Dict[str, Any] = {
            "checked": 1 if ok and not skipped else 0,
            "hit": 1 if ok and res.get("total") else 0,
            "new": 1 if ok and res.get("new_ids") else 0,
            "auto_queued": 1 if ok and res.get("auto_queued") else 0,
            "skipped": 1 if skipped else 0,
            "errors": 0 if ok else 1,
            "single": sid,
            "at": now,
        }
        if not ok:
            stats["error"] = res.get("error") or "检查失败"
        if skipped:
            stats["reason"] = res.get("reason") or ""
        with self._lock:
            self._last_run = now
            self._last_result = stats
        return res

    @staticmethod
    def _snapshot(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        把搜索结果压成卡片需要的快照。

        ⚠️ 只留渲染用得上的字段，不存整条 raw：
           M-Team 的 raw 有 40+ 字段（体积翻 5 倍，还含站点内部标识）。

        ⚠️ 搜索结果**没有顶层 number 字段**（那是广场接口才有的分组结果）。
           这里每条是一个种子，番号要从 title 提取（recognize.extract_number）。
           提不出番号的（如合集/无番号种子）直接跳过，卡片没法命名。

        最多 MAX_SNAPSHOT 条（够翻两三屏，20 个订阅约 240KB）。
        """
        from ..core import recognize

        out: List[Dict[str, Any]] = []
        seen_tokens: set = set()
        for r in rows:
            if not isinstance(r, dict):
                continue

            parsed = r.get("parsed") or {}
            title = str(r.get("title") or "")

            # 番号：顶层优先（广场口径），否则从标题提取（搜索口径）
            number = str(r.get("number") or "").strip()
            if not number:
                number = recognize.extract_number(title) or ""
            if not number:
                continue

            site_id_s = str(r.get("site_id") or "")
            torrent_id_s = str(r.get("torrent_id") or "")
            token = f"{site_id_s}:{torrent_id_s}" if torrent_id_s else ""
            if token and token in seen_tokens:
                continue
            if token:
                seen_tokens.add(token)

            cov = proxy_cover_url(
                r.get("cover")
                or r.get("cover_hint")
                or parsed.get("cover")
                or parsed.get("cover_hint")
                or "",
                number,
            )
            res = str(r.get("resolution") or parsed.get("resolution") or "")

            out.append(
                {
                    "number": number,
                    "torrent_id": torrent_id_s,
                    "site": str(r.get("site") or ""),
                    "site_id": site_id_s,
                    "token": token,
                    "title": title[:200],
                    "size": int(r.get("size") or 0),
                    "seeders": int(r.get("seeders") or 0),
                    "leechers": int(r.get("leechers") or 0),
                    "resolution": res,
                    "has_sub": bool(
                        r.get("has_sub")
                        or r.get("cnsub")
                        or parsed.get("has_sub")
                    ),
                    "is_uncensored": bool(
                        r.get("is_uncensored")
                        or parsed.get("is_uncensored")
                    ),
                    "is_free": bool(r.get("is_free") or r.get("free")),
                    "priority_rank": int(r.get("priority_rank") or 0),
                    "priority_rule": str(r.get("priority_rule") or ""),
                    "cover": str(cov),
                }
            )
            if len(out) >= MAX_SNAPSHOT:
                break
        return out

    @staticmethod
    def _load_ids(sub: Dict[str, Any]) -> List[str]:
        """兼容老格式：纯 ID 数组 / 新格式 {ids, items}。"""
        raw = sub.get("payload_json") or ""
        if not raw:
            return []
        try:
            val = json.loads(raw)
        except Exception:
            return []
        if isinstance(val, list):
            return [str(x) for x in val if str(x).strip()]
        if isinstance(val, dict):
            ids = val.get("ids")
            if isinstance(ids, list):
                return [str(x) for x in ids if str(x).strip()]
        return []

    # ------------------------------------------------------------------ 线程

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="sub-scheduler", daemon=True
        )
        self._thread.start()
        logger.info("[订阅] 调度线程已启动")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        # 启动后先等一轮，别和首屏请求抢资源
        self._stop.wait(60)
        while not self._stop.is_set():
            try:
                conf = get_conf(self._db)
                if conf.get("enabled"):
                    res = self.check_once()
                    if res.get("checked"):
                        logger.info("[订阅] 本轮 %s", res)
                interval = conf.get("interval") or DEFAULT_CONF["interval"]
            except Exception as e:
                # 任何异常都不能让线程退出，否则订阅静默失效
                logger.warning("[订阅] 调度异常（忽略）：%s", e)
                interval = DEFAULT_CONF["interval"]
            self._stop.wait(max(MIN_INTERVAL, int(interval)))

    def status(self) -> Dict[str, Any]:
        conf = get_conf(self._db)
        subs = self._db.list_subs()
        auto = [s for s in subs if s.get("auto_check")]
        return {
            "conf": conf,
            "running": bool(self._thread and self._thread.is_alive()),
            "total": len(subs),
            "auto": len(auto),
            "last_run": self._last_run,
            "last_result": self._last_result,
        }
