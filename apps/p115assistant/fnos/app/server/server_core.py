"""server.js 核心层（CoreMixin 移植）。

对应 server.js 第 2997-4547 行：class Server 的 constructor 到 _noteWatchStartFailure 末尾
（不含 _syncStrmDeleteWatcher）。
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import math
import os
import posixpath
import re
import stat as stat_mod
import threading
import urllib.parse

from server_common import *
from server_common import (
    CLOUD_BASE,
    EDITABLE_CONFIG_FIELDS,
    PUBLIC_CONFIG_FIELDS,
    atomic_write_text,
    cloudAdd,
    configLabel,
    cookieUserIdText,
    deleteSourceLabel,
    error,
    get_event_loop,
    hashString,
    inCheckinWindow,
    itemPickcode,
    js_int,
    js_number,
    js_string,
    json_dumps_compact,
    local_date_key,
    local_day_range,
    mappingIdsInConfig,
    mask,
    now_ms,
    ok,
    parseStrmCoordinates,
    pathWithinDirectory,
    perfAdd,
    perfSnapshot,
    posixDirname,
    randomHex,
    randomUUID,
    read_json_file,
    read_text_file,
    relativeCloudSegments,
    remapRelativePath,
    resolveFunctionVersion,
    sanitizeStrmSegment,
    sanitizeStrmRel,
    setImmediate,
    setInterval,
    setTimeout,
    sha256Hex,
    sleep_seconds,
    strmOutName,
)
from server_watchers import FileWatcher, UploadWorker
from server_strmdelete import StrmDeleteWatcher
from client import (
    U115Client,
    U115AccessLimitError,
    U115AuthError,
    U115IncompleteListingError,
    sleep,
)
from notify import Notifier
from upload_incremental import UploadDirty, UploadDirState
from strm_dir_state import StrmDirState, fingerprintOf
from rebuild_pending import RebuildPending
from retransfer_journal import RetransferJournal
import record_model
from logs import LogStore
from cleanup import maybeRunStartupCleanup


# ── 小工具（JS 语义近似）────────────────────────────────────────────────────


def _js_str(value):
    """近似 JS String(value)：None → "null"（与 String(undefined) 区分由调用方处理）。"""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
    if isinstance(value, list):
        return ",".join("" if x is None else _js_str(x) for x in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _err_msg(err):
    if err is None:
        return ""
    if isinstance(err, BaseException):
        return str(err)
    msg = getattr(err, "message", None)
    if msg is not None:
        return str(msg)
    return str(err)


def _number_js(value):
    """近似 JS Number(value)（无法解析返回 NaN）。"""
    if value is None:
        return float("nan")
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return 0
        try:
            f = float(s)
            if f.is_integer() and abs(f) < 1e21:
                return int(f)
            return f
        except ValueError:
            return float("nan")
    return float("nan")


def _js_round(value):
    try:
        return int(math.floor(float(value) + 0.5))
    except Exception:
        return 0


def _num_or0(value):
    n = _number_js(value)
    try:
        if isinstance(n, float) and (math.isnan(n) or math.isinf(n)):
            return 0
        return n
    except Exception:
        return 0


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _status_running(status):
    if isinstance(status, dict):
        return bool(status.get("running"))
    return bool(getattr(status, "running", False))


def _posix_join(a, b):
    """近似 path.posix.join：拼接并规范化（去掉 "./" 等）。"""
    return posixpath.normpath(posixpath.join(a, b))


def _fire_and_forget(coro_or_fn):
    """在事件循环中调度协程；无运行中事件循环则在线程里跑 asyncio.run。"""

    def _cb():
        if callable(coro_or_fn):
            res = coro_or_fn()
            return res
        return coro_or_fn

    try:
        setTimeout(_cb, 0)
    except Exception:
        pass


class CoreMixin:
    # ── 风控预设（参考 115 轻量助手插件：请求级限速 + 任务级 abort + 冷却恢复）──
    RISK_PROFILES = {
        "conservative": {
            "fileIntervalMs": 6000, "instantIntervalMs": 2000, "batchSize": 5,
            "batchPauseMs": 30000, "cooldownMs": 70 * 1000,
        },
        "balanced": {
            "fileIntervalMs": 3000, "instantIntervalMs": 1000, "batchSize": 10,
            "batchPauseMs": 15000, "cooldownMs": 70 * 1000,
        },
        "aggressive": {
            "fileIntervalMs": 1500, "instantIntervalMs": 500, "batchSize": 20,
            "batchPauseMs": 5000, "cooldownMs": 70 * 1000,
        },
    }

    def __init__(self, store):
        self.store = store
        # 坏配置文件要让用户看见：Store 的解析失败/阻止回写事件进「日志」页
        try:
            store.setLogHandler(
                lambda msg, level="ERROR": self.recordLog(msg, level or "ERROR", "SYSTEM")
            )
        except Exception:
            pass
        self._checkinLedgerInstance = None   # 签到账本（懒加载，独立文件）
        self._checkinLedgerMigrated = False
        self._notifier = Notifier(lambda: store.getConfig())
        self._client = None
        self._clientSignature = None
        self._browseCache = {}
        self._confirmCloudCache = {}         # 1.7.6：确认队列台账条目的网盘实况缓存
        data_dir = getattr(store, "dir", None) or getattr(store, "_dir", "") or ""
        self._rebuildPendingStore = RebuildPending({"dataDir": data_dir})
        # B1：重传事务记录（默认关闭；关闭时既不读盘也不写盘，任何判断都不看它）
        self._retransferJournal = RetransferJournal({"dir": data_dir})
        self._ledgerWriteFailures = 0

        self._ledgerWriteLastError = ""
        self._ledgerWriteLastAt = 0


        self._checkinBusy = False
        self._checkinToday = None
        self._checkinCheckedDate = ""
        self._uploadWorker = UploadWorker(
            lambda job: self._runWorkerJob(job),
            lambda: self._scheduleUploadStrmSync(),
        )
        self._fileWatcher = FileWatcher(self)
        self._riskState = {
            "limited": False,          # 风控触发
            "limitedAt": 0,            # 触发时间戳
            "limitedUntil": 0,         # 冷却截止时间戳（epoch ms）
            "limitedMessage": "",      # 错误描述
            "consecutiveFailures": 0,  # 连续失败计数（非风控）
        }
        self._logTail = []
        # 运行日志持久化（1.3.7）：结构化日志环除内存外落盘到 <data>/run-log.ndjson，
        # 每条 recordLog 追加一行 JSON，重启时读回 _logTail —— 对齐 checkin「落盘 + 启动读回」，
        # 使运行日志不因应用重启/热更而清空。上限与内存环一致（_logMax），追加累计到阈值压实一次界定文件大小。
        self._logMax = 2000
        self._logFile = os.path.join(store.dir, "run-log.ndjson")
        # 统一日志：logs/app.log 单一文件（四段格式、5MB 轮转），内存环 1500；启动迁移 + 尾部回读。
        try:
            self._logStore = LogStore(store.dir)
            self._logV2Migrate = self._logStore.init()
        except Exception as err:
            self._logStore = None
            self._logV2Migrate = {"ok": False, "error": _err_msg(err)}
        # P1 上传增量：脏集合（断点续跑）+ 目录状态（未变目录跳过逐文件 stat）
        # P2：STRM 网盘目录状态（uet 收敛 + 指纹交叉校验 + 深扫兜底）
        # 反向删除重设计第一期：新投影状态表（只写 + 对比，不参与任何判定）
        def _deep_scan_wheel_ms():
            raw = None
            try:
                cfg = self.store.getConfig() or {}
                raw = cfg.get("strm_deep_scan_minutes")
            except Exception:
                raw = None
            num = _number_js(raw)
            finite = not (
                isinstance(num, float) and (math.isnan(num) or math.isinf(num))
            )
            minutes = num if (finite and num >= 1) else 1440
            return max(60 * 1000, minutes * 60 * 1000)

        self._strmDirState = StrmDirState({
            "dataDir": store.dir,
            # 深扫兜底周期可配（分钟）：uet 未变的目录也会在这个周期后强制下钻一次
            "wheelMs": _deep_scan_wheel_ms,
        })
        # 取消强耦合：不依赖事务记录开关，重传进行中用内存集合自证（journal 只是附加来源）
        self._retransferInFlight = {}   # path -> 过期时间（10 分钟兜底，防漏清）
        self._uploadDirty = UploadDirty({"dataDir": store.dir})
        def _upload_deep_scan_wheel_ms():
            raw = None
            try:
                cfg = self.store.getConfig() or {}
                raw = cfg.get("upload_deep_scan_minutes")
            except Exception:
                raw = None
            num = _number_js(raw)
            finite = not (
                isinstance(num, float) and (math.isnan(num) or math.isinf(num))
            )
            minutes = num if (finite and num >= 1) else 360
            return max(60 * 1000, minutes * 60 * 1000)

        self._uploadDirState = UploadDirState({
            "dataDir": store.dir,
            "wheelMs": _upload_deep_scan_wheel_ms(),
        })
        self._logAppendCount = 0     # 自上次压实以来的追加条数（达 _logMax 触发压实）
        self._logPersistErr = False  # 落盘失败仅静默记一次标记，绝不经 console 输出（会递归回 recordLog）
        # 统一记录模型旁路 sink（批 1，灰度）：开关关闭时 _recordsSink 为 null，recordLog 走原路径零新增 IO。
        configSinkEnabled = False
        try:
            configSinkEnabled = (store.getConfig() or {}).get("records_sink_enabled") is True
        except Exception:
            pass
        self._recordsSinkEnabled = record_model.isSinkEnabled(os.environ) or configSinkEnabled
        self._recordsSink = (
            record_model.RecordsSink({"dir": store.dir, "max": self._logMax})
            if self._recordsSinkEnabled else None
        )
        self._recordsSeq = 0              # 进程内序号（写入新记录的 seq）
        self._recordsProcStart = now_ms()  # 进程启动基准，用于拼接记录 id
        self._recordsSinkInvalid = 0      # 被校验拒绝的记录数（显式计数，不静默改写）
        self._recordsSinkLastError = None  # 最近一次校验拒绝详情
        self._recordsSinkErr = False      # sink 运行时异常标记（静默降级）
        self._recordsSinkWriteErrors = 0  # sink 写盘失败次数（io_error，不影响主流程）
        # 批 3：迁移器。marker 存在 = 已迁移 → 读路径切新表、写路径冻结旧表（设计 §8 批 3）。
        # 惰性：不在构造期跑（构造期只算路径，零 IO）；由首个读 action / 首次历史写入触发一次。
        # 开关关闭 = 完全旧行为、零新增 IO；迁移异常只记标记，绝不影响主流程。
        self._recordsMarker = record_model.recordsMarkerPath(store.dir)
        self._recordsMigrate = {"ok": False, "skipped": False, "reason": "pending"}
        self._recordsMigrateDone = False
        self._recordsFrozenFlag = False
        self._recordsWriteFallback = 0  # 新表写入未成功、回退旧表的次数（S1-②，可观测）
        self._recordsMigrateMs = 0      # 首次迁移耗时（records_migration.ms）
        self._strmBusy = False          # STRM 生成的并发闸（同步与一次性任务共用）
        self._dupBusy = False           # 查重扫描/处理互斥闸
        self._dupQueueJob = None        # 查重处理队列（内存打点，仅供 dup_queue 轮询；不落盘）
        self._dupQueueSeq = 0           # 队列任务 id 自增序号
        self._dupSuppressCache = None   # 投影抑制清单内存缓存（mtime+size 失效）
        self._strmJob = None            # 当前/最近一次后台 STRM 任务（保留供前端轮询）
        self._strmQueue = []            # 等待执行的 STRM 任务（严格串行）
        self._strmWorkerActive = False  # 队列消费者是否在跑（避免并发消费）
        self._strmCancelFlag = False    # 协作式取消标记（扫描/写入循环逐次检查）
        self._strmJobSeq = 0            # 任务 id 自增序号
        self._currentTaskId = None      # 当前执行任务的记录关联 id（历史/日志共用）
        self._strmJobCtx = {}           # jobId -> 任务上下文（配对快照/基础地址等，不进 job 对象）
        self._strmJobClearTimers = {}   # jobId -> 10 分钟清理定时器（独立存放，避免被 JSON 序列化）
        self._uploadStrmSyncTimer = None      # 「上传后生成 STRM」防抖定时器（上传空闲回调触发）
        self._uploadStrmRiskRetryTimer = None  # 冷却期兜底同步的「延后补跑」定时器（每轮冷却最多 1 次）
        self._strmRiskRetryUsed = False       # 当前冷却周期是否已用掉那次延后补跑
        self._strmDeleteWatcher = StrmDeleteWatcher(self)  # STRM 联动删网盘（本地 .strm 消失 → 网盘进回收站）
        # P0-4：删除意图台账（关闭态也记录）。只读写自有 JSON，绝不调用 115。
        # 懒加载：首次用到才创建，避免纯读配置路径产生 IO。
        self._intentLedger = None
        self._intentSweepTimer = None   # 关闭态意图扫描定时器
        self._intentSweepBusy = False
        self._intentSweepCursor = 0
        # P0-5：网盘坐标解析失败的可观测台账（内存计数，不落盘；落盘由意图台账承担）。
        # 结构：total=去重后的路径数，by_reason=按原因分组，recent=最近 20 条（含 occurrences）。
        self._resolveFailures = {
            "total": 0, "by_reason": {}, "recent": [], "seen": {}, "last_at": 0,
        }
        self._strmReverseDeleteLast = None  # 上一次已知的开关状态（null=未知，进程刚启动）
        # P0 影子账本（1.6.0，只读观测）：不改变任何判定与行为，只在自有文件落盘报告。
        self._shadowTimer = None
        self._shadowBusy = False
        self._shadowLastReport = None
        self._shadowLastAt = 0
        self._shadowFirstRunDone = False
        self._shadowWasRunning = False
        self._shadowIndexCatchupRounds = 0  # interval=0 时索引补扫已用轮数（P0-1，上限 20）
        self._redirectUrlCache = {}   # 匿名 302 取链 URL 缓存（pickcode|ua → {url, expireAt}）
        self._redirectInflight = {}   # 匿名 302 singleflight 并发去重（同 key 共享一次取链）
        self._redirectCacheMax = 2048  # 缓存容量上限（超限裁剪最旧）
        self._streamUrlCache = {}     # stream 代理取链缓存（pickcode → {url, expireAt}，TTL 12s）
        self._streamCacheMax = 512    # stream 缓存上限（超限裁剪最旧）
        # 以下懒初始化标记在 Python 侧补成显式默认值，避免首次访问 AttributeError
        self._watchRetryTimer = None
        self._watchStartRetries = 0
        self._strmSyncTimer = None
        self._loginAnnounced = False
        self._loginErrLogged = None
        self._browseTraceHit = 0
        self._browseTraceMiss = 0
        # 统一日志管道：console 输出（上传/STRM/监听/风控/签到等执行日志）同步写入
        # 内存日志环（前端「日志」面板读取），2026-09-18。只包装一次。
        # 级别配对（设计 §4）：debug→DEBUG、log/info→INFO、warn→WARN、error→ERROR。
        # 批 2 起停用 _inferType：无显式 source 的 console 输出一律落 SYSTEM。
        # Python 版其余模块统一使用 print(..., flush=True)，这里只保留幂等标记。
        if not getattr(self, "_consoleHooked", False):
            self._consoleHooked = True
        # 启动读回：把上次运行的持久化日志载入内存环（须在 console hook 之后，读回本身不产生日志）。
        self._loadPersistedLog()

        # ── 启动迁移与对账（对应 Node constructor 里的 setImmediate）──
        # 旧配置升级：老版本里「自动删除 = 开」在新语义下风险更高，统一配对成「只提醒」，
        # 用户要自动删必须自己再开一次（迁移只做一次，写标记后不再改配置）。
        # 原 JS 为 setImmediate，这里按约定构造期同步执行；每段独立 try/except。
        try:
            # 三个值固定不再暴露：轮询 60 秒、记录留 90 天、重传记录恒开
            cfgFixed = store.getConfig() or {}
            poll_sec = _number_js(cfgFixed.get("strm_delete_poll_seconds"))
            retention_days = _number_js(cfgFixed.get("strm_intent_retention_days"))
            if poll_sec != 60 or retention_days != 90:
                store.updateConfig({
                    "strm_delete_poll_seconds": 60,
                    "strm_intent_retention_days": 90,
                })
        except Exception:
            pass
        try:
            # P1：三个已下线的配置键（记录开关 / 复查间隔 / 条数上限）从配置文件里清掉
            store.dropConfigKeys([
                "strm_delete_intent_record",
                "strm_intent_poll_seconds",
                "strm_intent_max_entries",
            ])
        except Exception:
            pass
        try:
            # 热更后自动清理：只删过期备份（patches/backup 留 5、manual-backup 留 3）与明确遗留
            # （info.log / p115assistant_version / updates/*.fpk），绝不碰数据文件。
            cfgCleanup = store.getConfig() or {}
            maybeRunStartupCleanup({
                "dataDir": data_dir,
                "enabled": cfgCleanup.get("cleanup_after_hotfix") is not False,
                "log": lambda msg: self.recordLog(msg, "INFO", "SYSTEM"),
            })
        except Exception:
            pass
        try:
            cfg0 = store.getConfig() or {}
            if cfg0.get("strm_auto_delete_migrated") is not True:
                wasOn = cfg0.get("strm_auto_delete") is True
                store.updateConfig({
                    "strm_auto_delete": False,
                    "strm_auto_delete_migrated": True,
                })
                if wasOn:
                    self.recordLog(
                        "旧配置已升级：自动删除改按新规则直接执行；不想让它删网盘，请把联动删网盘开关关掉",
                        "WARN", "STRM",
                    )
        except Exception:
            pass


        # B2：启动对账（只标记未完成事务，不动网盘、不动台账）。
        # 放到下一拍执行：构造期日志通道还没就绪，立刻写会丢日志。
        # 原 JS 为 setImmediate，这里按约定构造期同步执行。
        try:
            rec = self._reconcileRetransfers()
            if isinstance(rec, dict) and _num_or0(rec.get("checked")) > 0:
                print(
                    "[STRM] 启动对账：发现 " + _js_str(rec.get("checked")) + " 条未完成重传",
                    flush=True,
                )
            self._scheduleSuppressReconcileOnce()
            self._syncProjectionCompare()
        except Exception:
            pass

    # ── 风控 ──────────────────────────────────────────────────────────────

    def _riskProfileConfig(self):
        config = self.store.getConfig() or {}
        profileName = js_string(config.get("upload_risk_profile") or "conservative").lower()
        return self.RISK_PROFILES.get(profileName) or self.RISK_PROFILES["conservative"]

    def _riskLimited(self):
        state = self._riskState
        if not state.get("limited"):
            return False
        if now_ms() >= state.get("limitedUntil", 0):
            state["limited"] = False
            state["limitedMessage"] = ""
            print("【风控】冷却期结束，恢复上传", flush=True)
            self._appendHistory({
                "ts": now_ms(), "type": "upload", "title": "风控冷却结束",
                "detail": "已恢复上传能力", "ok": True,
            })
            return False
        return True

    def _riskPause(self, message):
        profile = self._riskProfileConfig()
        state = self._riskState
        # P0-1 C：仅当进入「新一轮冷却」时重置延后补跑额度；冷却被续期不算新周期。
        wasLimited = bool(state.get("limited")) and now_ms() < state.get("limitedUntil", 0)
        if not wasLimited:
            self._strmRiskRetryUsed = False
        state["limited"] = True
        state["limitedAt"] = now_ms()
        state["limitedUntil"] = now_ms() + profile.get("cooldownMs", 0)
        state["limitedMessage"] = js_string(message or "115 触发风控/访问上限")
        state["consecutiveFailures"] = 0
        seconds = _js_round(profile.get("cooldownMs", 0) / 1000)
        print(f"【风控】{state['limitedMessage']}，暂停上传 {seconds} 秒", flush=True)
        self._appendHistory({
            "ts": now_ms(), "type": "upload", "title": "风控触发",
            "detail": f"{state['limitedMessage']}；已暂停上传 {seconds} 秒",
            "ok": False,
        })

    def _riskCooldownRemaining(self):
        if not self._riskState.get("limited"):
            return 0
        return max(0, self._riskState.get("limitedUntil", 0) - now_ms())

    def _riskStatus(self):
        config = self.store.getConfig() or {}
        return {
            "limited": self._riskState.get("limited"),
            "remaining_ms": self._riskCooldownRemaining(),
            "message": self._riskState.get("limitedMessage") if self._riskState.get("limited") else "",
            "consecutive_failures": self._riskState.get("consecutiveFailures"),
            "profile": self._riskProfileConfig(),
            "profile_name": js_string(config.get("upload_risk_profile") or "conservative"),
        }

    async def _riskSleep(self, ms):
        if ms > 0:
            # 分片等待，风控冷却中可提前退出
            step = 250
            waited = 0
            while waited < ms:
                if self._riskLimited():
                    return
                chunk = min(step, ms - waited)
                await sleep(chunk / 1000)
                waited += chunk

    # ── 客户端工厂：配置变化后自动重建，保持与插件「改完即生效」一致 ──

    def _clientSignatureFromConfig(self):
        config = self.store.getConfig() or {}
        tokens = config.get("tokens") or {}
        if not isinstance(tokens, dict):
            tokens = {}
        return "\n".join([
            js_string(config.get("cookie") or ""),
            js_string(config.get("rate_limit_profile") or "balanced"),
            js_string(tokens.get("access_token") or ""),
            js_string(tokens.get("refresh_token") or ""),
        ])

    def _instrumentClient(self, client):
        """M0：给网盘调用打点（只累计耗时，不改任何逻辑）。同实例只包一次。"""
        if not client or getattr(client, "__perfWrapped", False):
            return client
        original = getattr(client, "_request", None)
        if not callable(original):
            return client

        async def _wrapped(*args, **kwargs):
            t0 = now_ms()
            try:
                res = original(*args, **kwargs)
                if inspect.isawaitable(res):
                    res = await res
                return res
            finally:
                if PERF["on"]:
                    cloudAdd(now_ms() - t0)

        client._request = _wrapped
        setattr(client, "__perfWrapped", True)
        return client

    def _getClient(self):
        signature = self._clientSignatureFromConfig()
        if self._client is None or signature != self._clientSignature:
            config = self.store.getConfig() or {}
            tokens = config.get("tokens") or {}
            if not isinstance(tokens, dict):
                tokens = {}
            saver = lambda toks: self._onTokensChanged(toks)
            self._client = U115Client({
                "cookie": js_string(config.get("cookie") or ""),
                "tokens": dict(tokens),
                "client_type": js_string(config.get("login_client_type") or ""),
                "rate_limit_profile": js_string(config.get("rate_limit_profile") or "balanced"),
                "tokenSaver": saver,
                "token_saver": saver,
            })
            self._clientSignature = signature
        return self._instrumentClient(self._client)

    def _onTokensChanged(self, tokens):
        try:
            config = self.store.getConfig()
            if isinstance(tokens, dict):
                config["tokens"] = dict(tokens)
            else:
                try:
                    config["tokens"] = dict(tokens or {})
                except Exception:
                    config["tokens"] = {}
            if self._client and getattr(self._client, "clientType", None):
                config["login_client_type"] = self._client.clientType
            self.store.saveConfig(config)
        except Exception as err:
            print(f"回写 115 token 失败：{_err_msg(err)}", flush=True)

    def _invalidateBrowseCache(self):
        self._browseCache.clear()

    # ── 配置 ──

    def _fpkVersion(self):
        """fpk 安装版本：读 fnOS 构建注入的 config/bootstrap/p115assistant-version.env"""
        try:
            envPath = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "..", "config", "bootstrap", "p115assistant-version.env",
            )
            with open(envPath, "r", encoding="utf-8") as fh:
                txt = fh.read()
            m = re.search(r"P115ASSISTANT_VERSION=([0-9.]+)", txt)
            if m:
                return m.group(1)
        except Exception:
            probe = getattr(self, "_probe", None)
            if callable(probe):
                try:
                    probe("fpk_version_read")
                except Exception:
                    pass
        return ""

    def _functionVersion(self, configVersion):
        """功能版本：优先信清单（runtime-manifest.json）和 VERSION。"""
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

        def _read_manifest():
            with open(os.path.join(base, "runtime-manifest.json"), "r", encoding="utf-8") as fh:
                j = json.load(fh)
            return j.get("version") if isinstance(j, dict) else None

        def _read_version_file():
            return (read_text_file(os.path.join(base, "VERSION"), "") or "").strip()

        def _read_bootstrap_env():
            txt = read_text_file(
                os.path.join(base, "config", "bootstrap", "p115assistant-version.env"), ""
            ) or ""
            m = re.search(r"P115ASSISTANT_VERSION=([0-9.]+)", txt)
            return m.group(1) if m else ""

        reads = {
            "manifest": _read_manifest,
            "versionFile": _read_version_file,
            "bootstrapEnv": _read_bootstrap_env,
        }
        return resolveFunctionVersion(reads, configVersion)

    def _buildInfo(self):
        """构建信息：版本 + 当前提交短号（清单在安装根，热更会一起更新）。"""
        fallback = {"commit": "", "label": ""}
        try:
            # server 目录的上一层就是安装根：<install>/server/../runtime-manifest.json
            file_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "..", "runtime-manifest.json"
            )
            with open(file_path, "r", encoding="utf-8") as fh:
                j = json.load(fh)
            commit = js_string((j.get("commit") if isinstance(j, dict) else None) or "").strip()
            version = js_string((j.get("version") if isinstance(j, dict) else None) or "").strip()
            if not commit:
                return fallback
            return {"commit": commit, "label": f"v{version} · {commit}" if version else commit}
        except Exception:
            return fallback

    def getConfig(self):
        try:
            config = self.store.getConfig() or {}
            publicConfig = {}
            for key in PUBLIC_CONFIG_FIELDS:
                publicConfig[key] = config.get(key)
            # fnos 凭据仅通过 fnos_status 告知「是否已配置」，不暴露值
            publicConfig["fnos_configured"] = bool(
                config.get("fnos_username") and config.get("fnos_password")
            )
            # fpk 安装版本（fnOS 构建注入 env；与热更新功能版本区分）
            publicConfig["fpk_version"] = (
                self._fpkVersion() or publicConfig.get("version") or ""
            )
            # 功能版本（热更清单版本；左下角显示用）
            publicConfig["function_version"] = self._functionVersion(
                publicConfig.get("version") or "1.0.0"
            )
            # 界面显示用：版本 + 短提交号（构建时自动取；取不到就只有版本）
            buildInfo = self._buildInfo()
            publicConfig["build_commit"] = buildInfo.get("commit")
            publicConfig["build_label"] = buildInfo.get("label") or (
                "v" + js_string(
                    publicConfig.get("version")
                    or publicConfig.get("function_version")
                    or ""
                )
            )
            if publicConfig.get("feishu_webhook"):
                publicConfig["feishu_webhook"] = mask(publicConfig["feishu_webhook"])
            return ok(publicConfig)
        except Exception as err:
            print(f"读取配置失败：{_err_msg(err)}", flush=True)
            return error("读取配置失败")

    # ── 危险配置组合硬拦（1.6.3）────────────────────────────────────────────

    def _directoryOverlap(self, firstDir, secondDir):
        """两个本地目录是否重叠。返回 "" 表示不重叠；否则返回人类可读的重叠描述。"""
        try:
            first = os.path.abspath(js_string(firstDir or ""))
            second = os.path.abspath(js_string(secondDir or ""))
        except Exception:
            return ""
        if not first or not second or first == "." or second == ".":
            return ""
        if first == second:
            return "两个目录是同一个"
        if pathWithinDirectory(first, second):
            return "输出目录在本地目录里面"
        if pathWithinDirectory(second, first):
            return "本地目录在输出目录里面"
        return ""

    def _uploadDeleteSourceConflict(self, config):
        """upload_delete_source 开启时，上传源与任何启用的 STRM 输出目录不得重叠。"""
        if not config or config.get("upload_delete_source") is not True:
            return ""
        raw_mappings = config.get("upload_mappings")
        raw_strm = config.get("strm_mappings")
        sources = [
            js_string(m.get("source"))
            for m in (raw_mappings if isinstance(raw_mappings, list) else [])
            if isinstance(m, dict)
            and m.get("enabled") is not False
            and js_string(m.get("source") or "").strip()
        ]
        targets = [
            js_string(m.get("target_dir"))
            for m in (raw_strm if isinstance(raw_strm, list) else [])
            if isinstance(m, dict)
            and m.get("enabled") is not False
            and js_string(m.get("target_dir") or "").strip()
        ]
        for source in sources:
            for target in targets:
                overlap = self._directoryOverlap(source, target)
                if not overlap:
                    continue
                return (
                    "「上传后删除本地文件」开着时，本地目录和输出目录不能重叠：\n"
                    f"本地目录：{source}\n输出目录：{target}\n重叠情况：{overlap}\n"
                    "这样字幕和海报会被「下载 → 上传 → 删本地 → 再下载」反复循环。请把输出目录挪到本地目录之外，"
                    "或关掉「上传后删除本地文件」。"
                )
        return ""

    def _reuploadReverseDeleteConflict(self, config):
        """1.8.7：重传覆盖与反向删除不再互斥（B4 放开），只提示。"""
        if not config:
            return ""
        policy = js_string(config.get("upload_conflict_policy") or "ask")
        if policy == "reupload" and config.get("strm_reverse_delete") is True:
            print(
                "[STRM] 「重传覆盖」与「联动删网盘」同时开启：两者可同开；联动删网盘会直接删网盘，"
                "程序自己删的文件（上传删源、查重、同步清理、重传换身份）会跳过",
                flush=True,
            )
        return ""

    def _validateDangerousCombos(self, nextConfig, options=None):
        """保存前统一校验：返回 "" 表示通过；否则是可原样返回给用户的拒绝文案。"""
        opts = options or {}
        if opts.get("skipReupload") is not True:
            reverseError = self._reuploadReverseDeleteConflict(nextConfig)
            if reverseError:
                return reverseError
        return self._uploadDeleteSourceConflict(nextConfig)

    async def saveConfig(self, payload):
        payload = payload or {}
        updates = {}
        for key, value in payload.items():
            if key in EDITABLE_CONFIG_FIELDS:
                updates[key] = value
        # 三个固定值不再暴露：每次保存都按固定值落库（外部传了也不认，历史旧值一并纠正）
        updates["strm_delete_poll_seconds"] = 60
        updates["strm_intent_retention_days"] = 90
        # A3：不认识的键不能"静默成功"
        ignoredKeys = [key for key in payload.keys() if key not in EDITABLE_CONFIG_FIELDS]
        if len(payload) and len(ignoredKeys) == len(payload):
            # 固定值仍要纠正落库（它们不该停在历史值），但不认识的键一律不认。
            try:
                self.store.updateConfig({
                    "strm_delete_poll_seconds": 60,
                    "strm_intent_retention_days": 90,
                })
            except Exception:
                pass
            return error(
                "没有可保存的配置项：这些键不认识（拼写错误或版本过旧）→ "
                + "、".join(ignoredKeys)
                + "；本次没有写入任何值"
            )
        ignoredNote = (
            "（已忽略不认识的键：" + "、".join(ignoredKeys) + "）" if ignoredKeys else ""
        )
        # feishu_webhook 为 password 类型，fnOS 表单不回显当前值；空值表示“保持当前”
        if "feishu_webhook" in updates and not _js_str(updates.get("feishu_webhook")).strip():
            del updates["feishu_webhook"]
        # relay_port 唯一权威（FP-1）：302 监听与 STRM URL 都以 config.relay_port 为准。
        if "relay_port" in updates:
            raw = _js_str(updates.get("relay_port")).strip()
            if raw == "":
                port = 3667
            else:
                if not re.match(r"^\d+$", raw):
                    return error("播放代理端口必须为 1-65535 的整数")
                port = int(raw)
                if port < 1 or port > 65535:
                    return error("播放代理端口必须为 1-65535 的整数")
            updates["relay_port"] = port
        # STRM 反向删除检查间隔：留空恢复默认 60 秒；只接受 5-300 的整数。
        if "strm_delete_poll_seconds" in updates:
            raw = _js_str(updates.get("strm_delete_poll_seconds")).strip()
            seconds = STRM_DELETE_DEFAULT_SECONDS
            if raw != "":
                if not re.match(r"^\d+$", raw):
                    return error("联动删网盘检查间隔必须为 5-300 秒")
                seconds = int(raw)
                if seconds < STRM_DELETE_MIN_SECONDS or seconds > STRM_DELETE_MAX_SECONDS:
                    return error("联动删网盘检查间隔必须为 5-300 秒")
            updates["strm_delete_poll_seconds"] = seconds
        # P0-4 删除意图台账
        # 1.6.13：分段计时是纯观测开关，默认开；只有明确 false 才关闭。
        if "strm_timing" in updates:
            updates["strm_timing"] = updates.get("strm_timing") is not False
        # 1.6.9：连带清理侧车是破坏性能力，默认关。
        if "strm_cleanup_sidecars" in updates:
            raw = updates.get("strm_cleanup_sidecars")
            updates["strm_cleanup_sidecars"] = (
                raw is True
                or (raw == 1 and not isinstance(raw, bool))
                or (
                    isinstance(raw, str)
                    and raw.strip().lower() in ("true", "1", "on", "yes")
                )
            )
        if "strm_intent_retention_days" in updates:
            raw = _js_str(updates.get("strm_intent_retention_days")).strip()
            days = 90
            if raw != "":
                if not re.match(r"^\d+$", raw):
                    return error("删除意图保留天数必须为 1-3650 天")
                days = int(raw)
                if days < 1 or days > 3650:
                    return error("删除意图保留天数必须为 1-3650 天")
            updates["strm_intent_retention_days"] = days
        if not updates:
            return error("没有可保存的配置项")
        try:
            # 1.6.3：危险组合必须在落库前硬拦（直连接口保存同样生效，不依赖前端）。
            preview = dict(self.store.getConfig() or {})
            preview.update(updates)
            comboError = self._validateDangerousCombos(preview)
            if comboError:
                return error(comboError)
            # 联动：STRM 基础连接变更 → 防抖 2s 自动触发一次同步重写（免等 watch）
            before = self.store.getConfig() or {}
            # 三个固定值：不再对外暴露，外部传什么都按固定值落库
            updates["strm_delete_poll_seconds"] = 60
            updates["strm_intent_retention_days"] = 90
            saved = self.store.updateConfig(updates)
            if saved is False:
                return error("配置没有保存：config.json 已损坏（已备份为 .corrupt-时间），先人工处理备份文件再改")
            # 操作日志：只记「已保存」这个动作，绝不记录任何配置键名或值（凭据一律不外泄）。
            try:
                self.recordLog("设置已保存（来源：接口）", "INFO", "CONFIG")
            except Exception:
                pass
            after = self.store.getConfig() or {}
            self._syncWatcher()   # 常驻化：总开关（enabled）变更后对齐监听启停
            # STRM 反向删除：开关或检查间隔变更 → 立即启停/重设轮询定时器（关闭必须真正停止）。
            if "strm_reverse_delete" in updates or "strm_delete_poll_seconds" in updates:
                self._syncStrmDeleteWatcher()
            # P0-4 删除意图台账：记录开关/间隔/保留期变更 → 重建台账（应用新保留期）并重排扫描。
            if "strm_intent_retention_days" in updates:
                self._intentLedger = None
                self._syncIntentSweeper()
            # P0 影子账本：开关/间隔/上限变更 → 立即对齐定时器（关闭必须真正停止且不再写盘）。
            if any(k in updates for k in ("strm_shadow_ledger", "strm_shadow_interval_seconds", "strm_shadow_max_items")):
                self._shadowFirstRunDone = False
                self._syncShadowLedger()
            relayChanged = _js_str(before.get("relay_port")) != _js_str(after.get("relay_port"))
            linkChanged = any(
                _js_str("" if k not in before else before.get(k))
                != _js_str("" if k not in after else after.get(k))
                for k in ("strm_base_url", "relay_port")
            )
            self._client = None
            self._clientSignature = None
            maskKeys = {"cookie", "tokens", "fnos_password", "fnos_username", "feishu_webhook"}

            def maskVal(k, v):
                if k in maskKeys:
                    return "(空)" if v == "" or v is None else "***"
                if isinstance(v, (dict, list)) or (v is not None and not isinstance(v, (str, int, float, bool))):
                    try:
                        t = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                    except Exception:
                        t = _js_str(v)
                else:
                    t = _js_str(v)
                return t[:57] + "..." if len(t) > 60 else t

            def cfg_json(value, present):
                if not present:
                    return ""
                try:
                    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                except Exception:
                    return js_string(value)

            diff_keys = [
                k for k in updates.keys()
                if js_string(cfg_json(before.get(k), k in before))
                != js_string(cfg_json(after.get(k), k in after))
            ]
            diffs = [
                f"{configLabel(k)}: {maskVal(k, before.get(k))} → {maskVal(k, after.get(k))}"
                for k in diff_keys[:12]
            ]
            self.recordLog(
                f"[设置] 已保存 {len(updates)} 项"
                + ("；变更：" + "；".join(diffs) if diffs else "（值未变化）"),
                "INFO", "CONFIG",
            )
            if linkChanged:
                clearTimeout(self._strmSyncTimer)

                async def _auto_strm_sync():
                    try:
                        res = self.strmSync({})
                        if inspect.isawaitable(res):
                            res = await res
                        if isinstance(res, dict) and res.get("success"):
                            msg = res.get("message") or ""
                        elif isinstance(res, dict) and res.get("message"):
                            msg = res.get("message")
                        else:
                            msg = "无启用的配对或无需更新"
                        self.recordLog(
                            f"STRM 基础连接变更，自动同步：{msg}",
                            "INFO", "STRM",
                        )
                    except Exception as err:
                        print(f"自动 STRM 同步失败：{_err_msg(err)}", flush=True)

                self._strmSyncTimer = setTimeout(_auto_strm_sync, 2000)
            # relay_port 变更 → 立即动态重绑 302 监听（relistener 由 main.js 注册）。
            # 新端口绑定失败时回退「新端口需重启生效」提示，配置保持已保存状态。
            relistener = getattr(self, "_relistener", None)
            if relayChanged and callable(relistener):
                try:
                    res = relistener(after.get("relay_port"))
                    if inspect.isawaitable(res):
                        await res
                    self.recordLog(
                        f"302 中转端口已切换：{after.get('relay_port')}", "INFO", "LINK"
                    )
                    return ok(None, f"配置已保存，播放代理端口已切换到 {after.get('relay_port')}")
                except Exception as err:
                    print(f"302 中转端口重绑失败：{_err_msg(err)}", flush=True)
                    self.recordLog(
                        f"302 中转端口重绑失败：{_err_msg(err)}（新端口 {after.get('relay_port')} 将在应用重启后生效）",
                        "WARN", "LINK",
                    )
                    return ok(
                        None,
                        f"配置已保存；播放代理端口 {after.get('relay_port')} 绑定失败（可能被占用），将在应用重启后生效",
                    )
            return ok(None, "配置已保存" + ignoredNote)
        except Exception as err:
            print(f"保存配置失败：{_err_msg(err)}", flush=True)
            return error("保存配置失败")

    # ── 登录 ──

    def status(self):
        try:
            client = self._getClient()
            config = self.store.getConfig() or {}
            tokens = getattr(client, "tokens", None) or {}
            if not isinstance(tokens, dict):
                access_token = getattr(tokens, "access_token", None)
            else:
                access_token = tokens.get("access_token")
            if access_token:
                authMode = "open"
            elif getattr(client, "cookie", None):
                authMode = "cookie"
            else:
                authMode = "none"
            return ok({
                "authenticated": bool(client.isAuthenticated()),
                "auth_mode": authMode,
                "client_type": getattr(client, "clientType", None),
                "login_client_type": config.get("login_client_type") or "",
                "user_id": cookieUserIdText(client),
                # M0 观测：事件循环延迟（p50/p99/max，毫秒），只读
                "event_loop": self._loopStats(),
                # 第二批：探测型 catch 的计数（只读，不写日志）
                "probes": self.probeStats(),
            })
        except Exception as err:
            print(f"读取登录状态失败：{_err_msg(err)}", flush=True)
            return error("读取登录状态失败")

    async def qrcode(self, payload):
        try:
            clientType = js_string((payload or {}).get("client_type") or "alipaymini")
            res = self._getClient().generateQrcode(clientType)
            if inspect.isawaitable(res):
                res = await res
            result = res or {}
            if not result.get("success"):
                return error(result.get("message") or "获取二维码失败")
            data = result.get("data") or {}
            content = js_string(data.get("code_content") or "")
            if not content:
                return error("115 未返回二维码内容")
            self.recordLog("已生成 115 扫码登录二维码（等待手机确认）", "INFO", "LINK")
            return ok({
                "content": content,
                "client_type": data.get("client_type") or clientType,
            })
        except Exception as err:
            print(f"获取二维码失败：{_err_msg(err)}", flush=True)
            self.recordLog("获取 115 二维码失败：" + _err_msg(err), "WARN", "LINK")
            return error(f"获取二维码失败：{_err_msg(err)}")

    async def checkLogin(self):
        try:
            client = self._getClient()
            res = client.checkLogin()
            if inspect.isawaitable(res):
                res = await res
            result = res or {}
            if not result.get("success"):
                return error(result.get("message") or "检查登录状态失败")
            data = result.get("data") or {}
            if data.get("status") == 2:
                if not getattr(self, "_loginAnnounced", False):
                    self._loginAnnounced = True
                    self.recordLog(
                        "115 登录成功（扫码确认，客户端类型 "
                        + js_string(getattr(client, "clientType", None) or "未知")
                        + "）",
                        "INFO", "LINK",
                    )
                config = self.store.getConfig()
                config["tokens"] = client.exportTokens()
                config["login_client_type"] = getattr(client, "clientType", None)
                if getattr(client, "cookie", None):
                    config["cookie"] = client.cookie
                self.store.saveConfig(config)
                self._invalidateBrowseCache()
                self._cloudIndex = None   # B4：换了账号，旧索引里的媒体/路径都不再可信
                self._checkinToday = None
            return ok(data)
        except Exception as err:
            # 扫码浮层每 3s 轮询会频繁命中这里（超时/网络抖动属预期中间态）；
            # 同一错误只记一次 WARN，避免刷屏，同时不再「静默」。
            msg = _err_msg(err)
            if self._loginErrLogged != msg:
                self._loginErrLogged = msg
                self.recordLog("115 登录状态检查失败：" + msg, "WARN", "LINK")
            print(f"检查登录状态失败：{msg}", flush=True)
            return error("检查登录状态失败")

    def logout(self):
        try:
            config = self.store.getConfig()
            config["cookie"] = ""
            config["tokens"] = {}
            config["login_client_type"] = ""
            self.store.saveConfig(config)
            self._client = None
            self._clientSignature = None
            self._invalidateBrowseCache()
            self._cloudIndex = None   # B4：退出登录后云媒体索引立即作废
            self._loginAnnounced = False
            self.recordLog("已退出 115 登录（本地凭据已清空）", "INFO", "LINK")
            return ok(None, "已退出登录")
        except Exception as err:
            print(f"退出登录失败：{_err_msg(err)}", flush=True)
            return error("退出登录失败")

    # ── 网盘浏览与管理 ──

    async def diskList(self, cid):
        try:
            if cid is None:
                raw_target = "0"
            elif isinstance(cid, dict):
                raw_target = cid.get("cid") or "0"
            else:
                raw_target = cid
            target = js_string(raw_target)
            hit = self._browseCache.get(target)   # 1.6.6：90s TTL
            if hit and now_ms() - hit.get("at", 0) < BROWSE_CACHE_TTL_MS:
                self._browseTraceHit = (getattr(self, "_browseTraceHit", 0) or 0) + 1
            else:
                self._browseTraceMiss = (getattr(self, "_browseTraceMiss", 0) or 0) + 1
            job = getattr(self, "_strmJob", None)
            tr = (_get(job, "_trace") if job else None)
            if hit and now_ms() - hit.get("at", 0) < BROWSE_CACHE_TTL_MS:
                if isinstance(tr, dict):
                    tr["cacheHits"] = tr.get("cacheHits", 0) + 1
                return ok({"cid": target, "items": copy.deepcopy(hit.get("items"))})
            if isinstance(tr, dict):
                tr["cacheMiss"] = tr.get("cacheMiss", 0) + 1
            items = []
            rows = self._getClient().getDirList(target)
            if inspect.isawaitable(rows):
                rows = await rows
            for raw in (rows or []):
                if not raw or not isinstance(raw, dict):
                    continue
                name = js_string(U115Client._itemName(raw) or "").strip()
                itemId = U115Client._itemId(raw)
                if not name or not itemId:
                    continue
                isDir = U115Client._isDirectory(raw)
                items.append({
                    "id": itemId,
                    "name": name,
                    "is_dir": isDir,
                    "size": 0 if isDir else js_int(U115Client._itemSize(raw) or 0, 0),
                    "mtime": js_int(U115Client._itemMtime(raw) or 0, 0),
                    "pickcode": js_string(
                        raw.get("pc") or raw.get("pickcode") or raw.get("pick_code") or ""
                    ),
                })
            items.sort(key=lambda x: (0 if x.get("is_dir") else 1, str(x.get("name") or "").lower()))
            self._browseCache[target] = {
                "items": copy.deepcopy(items),
                "at": now_ms(),
            }
            return ok({"cid": target, "items": items})
        except Exception as err:
            print(f"列目录失败：{_err_msg(err)}", flush=True)
            return error(f"列目录失败：{_err_msg(err)}")

    async def dirsOnly(self, cid):
        try:
            if cid is None:
                raw_target = "0"
            elif isinstance(cid, dict):
                raw_target = cid.get("cid") or "0"
            else:
                raw_target = cid
            target = js_string(raw_target)
            result = await self.diskList(target)
            if not result.get("success"):
                return result
            items = [
                {"name": item.get("name"), "cid": item.get("id")}
                for item in (result.get("data", {}).get("items") or [])
                if item.get("is_dir")
            ]
            items.sort(key=lambda x: str(x.get("name") or "").lower())
            return ok({"cid": target, "items": items})
        except Exception as err:
            print(f"浏览目录失败：{_err_msg(err)}", flush=True)
            return error(f"浏览目录失败：{_err_msg(err)}")

    async def diskMkdir(self, payload):
        data = payload or {}
        name = js_string(data.get("name") or "").strip()
        if not name:
            return error("目录名不能为空")
        if "/" in name or name == "." or name == "..":
            return error("目录名里不能带路径分隔符")
        parentCid = js_string(data.get("cid") or "").strip()   # 1.6.6：不再静默落到网盘根
        if not parentCid:
            return error("请先选定要新建目录的位置")
        try:
            res = self._getClient().createChildDir(parentCid, name)
            if inspect.isawaitable(res):
                await res
        except Exception as err:
            self._invalidateBrowseCache()   # 1.6.6：失败也刷
            print(f"新建目录失败：{_err_msg(err)}", flush=True)
            return error(f"新建目录失败：{_err_msg(err)}")
        self._invalidateBrowseCache()
        return ok(None, f"已新建目录 {name}")

    async def diskRename(self, payload):
        data = payload or {}
        fileId = js_string(data.get("file_id") or "").strip()
        name = js_string(data.get("name") or "").strip()
        if not fileId:
            return error("请先选择要重命名的文件")
        if not name:
            return error("新名字不能为空")
        try:
            res = self._getClient().renameItem(fileId, name)
            if inspect.isawaitable(res):
                await res
        except Exception as err:
            self._invalidateBrowseCache()   # 1.6.6：失败也刷
            print(f"改名失败：{_err_msg(err)}", flush=True)
            return error(f"改名失败：{_err_msg(err)}")
        self._invalidateBrowseCache()
        # 改名必须同步台账：否则下次同步会把改名后的文件当新文件，
        # 旧的 STRM 没人认领 → 变成孤儿。
        sync = None
        try:
            sync = await self._syncCloudRename(fileId, name)
        except Exception as err:
            self.recordLog("改名后同步记录失败：" + _err_msg(err), "WARN", "STRM")
        extra = (
            f"（已同步 {sync.get('updated')} 条记录，STRM {sync.get('renamed')} 个已改名）"
            if sync and sync.get("updated") else ""
        )
        return ok(sync or None, f"已改名为 {name}{extra}")

    async def _syncCloudRename(self, fileId, newName):
        """网盘页改名后，把台账里指向这个网盘文件的记录一起改名。"""
        targetId = js_string(fileId or "").strip()
        nextName = js_string(newName or "").strip()
        if not targetId or not nextName:
            return {"updated": 0, "renamed": 0, "skipped": 0}

        records = self._getStrmRecords()
        if not isinstance(records, dict):
            records = {}
        hits = []
        for key, rec in list(records.items()):
            if not rec or not isinstance(rec, dict):
                continue
            recId = js_string(rec.get("cloud_fileid") or rec.get("fileid") or "")
            if recId and recId == targetId:
                hits.append((key, rec))
        updated = 0
        renamed = 0
        skipped = 0
        dirty = []

        for key, rec in hits:
            oldName = js_string(rec.get("name") or "")
            if oldName == nextName:
                skipped += 1
                continue
            oldCloudPath = js_string(rec.get("cloud_path") or "")
            cloudDir = js_string(rec.get("cloud_dir") or "") or (
                posixpath.dirname(oldCloudPath) if oldCloudPath else ""
            )
            newCloudPath = _posix_join(cloudDir, nextName) if cloudDir else nextName

            # rel 是「网盘源根下的相对路径」：只换最后一段
            oldRel = js_string(rec.get("rel") or "")
            newRel = (
                _posix_join(posixpath.dirname(oldRel), nextName) if oldRel else nextName
            )

            # 本地 STRM：同目录 + 按新名字重新算输出名
            oldPath = js_string(rec.get("path") or "")
            newPath = oldPath
            if oldPath:
                dirLocal = os.path.dirname(oldPath)
                newPath = os.path.normpath(os.path.join(dirLocal, strmOutName(nextName)))

            localNote = ""
            if oldPath and newPath != oldPath:
                try:
                    if os.path.exists(oldPath):
                        if os.path.exists(newPath):
                            # 目标已存在：不覆盖，交给后续同步去对账
                            localNote = "目标 STRM 已存在，未改名"
                        else:
                            os.rename(oldPath, newPath)
                            renamed += 1
                    # 内容里的 file_name 换成新名字（sign/pickcode/expires 保持不动）
                    contentPath = (
                        newPath if os.path.exists(newPath)
                        else (oldPath if os.path.exists(oldPath) else "")
                    )
                    if contentPath:
                        raw = read_text_file(contentPath, "") or ""
                        encoded = urllib.parse.quote(nextName, safe="-_.!~*'()")
                        next_text = re.sub(
                            r"([?&]file_name=)([^&\s]*)",
                            lambda m: m.group(1) + encoded,
                            raw,
                            count=1,
                            flags=re.IGNORECASE,
                        )
                        if next_text != raw:
                            with open(contentPath, "w", encoding="utf-8") as fh:
                                fh.write(next_text)
                except Exception as err:
                    skipped += 1
                    self.recordLog(
                        "改名后更新 STRM 失败："
                        + os.path.basename(oldPath)
                        + "（" + _err_msg(err) + "）",
                        "WARN", "STRM",
                    )

            next_rec = dict(rec)
            next_rec.update({
                "name": nextName,
                "cloud_path": newCloudPath,
                "cloud_dir": cloudDir,
                "rel": newRel,
                "path": newPath,
            })
            records.pop(key, None)
            new_key = f"{js_string(rec.get('mapping_id') or '')}:{newRel}"
            records[new_key] = next_rec
            dirty.append(next_rec)
            updated += 1
            if localNote:
                self.recordLog("改名后" + localNote + "：" + nextName, "WARN", "STRM")

        if updated:
            self._saveStrmRecords(records)
            # 反向删除快照 + 查重抑制清单也要跟着改，否则会被当成「旧路径消失」
            for rec in dirty:
                try:
                    self._strmDeleteWatcher.updateSnapshotIdentity(
                        js_string(rec.get("path") or ""),
                        {
                            "pickcode": rec.get("pickcode"),
                            "cloud_path": rec.get("cloud_path"),
                            "name": rec.get("name"),
                        },
                    )
                except Exception:
                    skip_trace = getattr(self, "_skipTrace", None)
                    if callable(skip_trace):
                        try:
                            skip_trace(
                                "STRM", "云端改名", "", "S_CLOUD_RENAME",
                                "快照更新失败，记录不受影响",
                            )
                        except Exception:
                            pass

        if updated:
            self.recordLog(
                f"改名已同步到记录：{nextName}（更新 {updated} 条，本地 STRM 改名 {renamed} 个）",
                "INFO", "STRM",
            )
        return {"updated": updated, "renamed": renamed, "skipped": skipped}

    def _markRecordsCloudDeleted(self, pickcodes):
        """B4：网盘页人工删了网盘文件 → 按 pickcode 命中台账记录并标记。"""
        pcs = {
            js_string(v or "").strip()
            for v in (pickcodes or [])
            if js_string(v or "").strip()
        }
        if not pcs:
            return 0
        try:
            records = self._getStrmRecords()
            if not isinstance(records, dict):
                return 0
            changed = 0
            now = now_ms() // 1000
            for key in list(records.keys()):
                rec = records[key]
                if not rec or not isinstance(rec, dict):
                    continue
                pc = js_string(rec.get("pickcode") or "").strip()
                if not pc or pc not in pcs:
                    continue
                if rec.get("cloud_deleted_by_user") is True:
                    continue
                rec["cloud_deleted_by_user"] = True
                rec["cloud_deleted_at"] = now
                rec["identity_stale"] = True
                rec["stale_at"] = now
                changed += 1
            if changed:
                self._saveStrmRecords(records)
            return changed
        except Exception:
            return 0

    async def diskDelete(self, payload):
        data = payload or {}
        rawIds = data.get("file_ids") or data.get("ids")
        if isinstance(rawIds, (str, int, float)):
            rawIds = [rawIds]
        if not isinstance(rawIds, list) or not rawIds:
            return error("没有要删的文件")
        ids = []
        seen = set()
        for value in rawIds:
            v = js_string(value or "").strip()
            if v and v not in seen:
                seen.add(v)
                ids.append(v)
        if not ids:
            return error("没有要删的文件")
        client = self._getClient()
        # B4：删除前先把 file_id 解析成 pickcode —— 台账里只存 pickcode，没有 file_id。
        pickcodes = []
        for id_ in ids:
            try:
                item = client.getItemById(id_)
                if inspect.isawaitable(item):
                    item = await item
                pc_raw = None
                if isinstance(item, dict):
                    pc_raw = item.get("pickcode") or item.get("pc")
                elif item:
                    pc_raw = getattr(item, "pickcode", None) or getattr(item, "pc", None)
                pc = js_string(pc_raw or "").strip()
                if pc:
                    pickcodes.append(pc)
            except Exception:
                skip_trace = getattr(self, "_skipTrace", None)
                if callable(skip_trace):
                    try:
                        skip_trace(
                            "REVERSE", "云端删除", "", "S_CLOUD_DELETE_META",
                            "删除前读取云端身份失败，跳过该条",
                        )
                    except Exception:
                        pass
        try:
            res = client.deleteFile(ids)
            if inspect.isawaitable(res):
                await res
        except Exception as err:
            self._invalidateBrowseCache()   # 1.6.6：失败也刷
            print(f"删除失败：{_err_msg(err)}", flush=True)
            return error(f"删除失败：{_err_msg(err)}")
        self._invalidateBrowseCache()
        # B3/R9-1/B4：人工删了网盘文件 → 按 pickcode 把台账记录标成「网盘已被用户删除」。
        stale = self._markRecordsCloudDeleted(pickcodes)
        if stale > 0:
            self.recordLog(
                f"网盘页删除 {len(ids)} 项，已把 {stale} 条记录标为「网盘已由你删除」",
                "INFO", "STRM",
            )
        # B2：云媒体索引要同步摘除（内存 + 落盘），否则 TTL 内统计和影子账本仍是旧数
        for pickcode in pickcodes:
            try:
                self._noteReverseDeletedForIndex({"pickcode": pickcode})
            except Exception:
                pass
        # B4：确认队列的网盘实况缓存（60s）里这些 pickcode 的条目已失效
        if pickcodes:
            self._confirmCloudCache.clear()
        return ok(None, f"已删除 {len(ids)} 项")

    # ── 本地路径授权检查 ──

    def browseLocal(self, query):
        try:
            roots = self._accessibleRoots()
            if not roots:
                return error("没有可访问的本地目录，请先在应用设置里选择本地目录")
            requested = js_string((query or {}).get("path") or "")
            base = roots[0]
            current = os.path.abspath(base)
            if requested:
                candidate = os.path.abspath(os.path.join(base, requested))
                if candidate == base or candidate.startswith(base + os.sep):
                    current = candidate
                else:
                    return error("目录超出应用可访问根目录")
            try:
                stat = os.stat(current)
            except Exception:
                return error(f"目录不存在或不可读: {current}")
            if not stat_mod.S_ISDIR(stat.st_mode):
                return error(f"不是目录: {current}")
            try:
                names = os.listdir(current)
            except Exception:
                names = []
            names.sort(key=lambda a: str(a).lower())
            items = []
            for name in names:
                if str(name).startswith("."):
                    continue
                full = os.path.join(current, name)
                try:
                    st = os.stat(full)
                except Exception:
                    continue
                if stat_mod.S_ISDIR(st.st_mode):
                    rel = os.path.relpath(full, base).replace(os.sep, "/")
                    items.append({"name": name, "path": rel})
            current_rel = (
                "" if current == base
                else os.path.relpath(current, base).replace(os.sep, "/")
            )
            return ok({
                "base": js_string(base),
                "current": current_rel,
                "items": items,
            })
        except Exception as err:
            print(f"浏览本地目录失败：{_err_msg(err)}", flush=True)
            return error(f"浏览本地目录失败：{_err_msg(err)}")

    def _accessibleRoots(self):
        raw = (
            os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS")
            or os.environ.get("TRIM_DATA_SHARE_PATHS")
        )
        if not raw:
            return []
        roots = []
        for part in js_string(raw).split(":"):
            if not part.strip():
                continue
            try:
                root = os.path.abspath(part.strip())
                if root not in roots:
                    roots.append(root)
            except Exception:
                pass
        return roots

    def _authorizedLocalPath(self, value):
        """把配置里的本地路径规范化并检查边界；返回 [path, ""] 或 [None, 错误信息]。"""
        try:
            candidate = os.path.abspath(js_string(value or ""))
        except Exception as err:
            return [None, f"本地路径无效: {_err_msg(err)}"]
        if candidate == "/" or os.path.dirname(candidate) == candidate:
            return [None, "不允许使用文件系统根目录作为配对目录"]
        try:
            stat = os.stat(candidate)
        except Exception:
            return [None, f"目录不存在或不可读: {candidate}"]
        if not stat_mod.S_ISDIR(stat.st_mode):
            return [None, f"目录不存在或不可读: {candidate}"]
        roots = self._accessibleRoots()
        inRoots = False
        if roots:
            for root in roots:
                if candidate == root or candidate.startswith(root + os.sep):
                    inRoots = True
                    break
        # TOP6：收紧 ACL——默认拒绝，只认 TRIM_DATA_ACCESSIBLE_PATHS/SHARE_PATHS 静态白名单内的路径。
        if roots and not inRoots:
            return [
                None,
                f"目录不在应用可访问范围内（未在 TRIM_DATA_ACCESSIBLE_PATHS 白名单内）: {candidate}",
            ]
        return [candidate, ""]

    # ── 上传配对管理 ──

    def uploadMappings(self):
        config = self.store.getConfig() or {}
        mappings = copy.deepcopy(config.get("upload_mappings") or [])
        return ok({"mappings": mappings})

    def saveUploadMapping(self, payload):
        data = payload or {}
        item = dict(data) if isinstance(data, dict) else {}
        if not js_string(item.get("name") or "").strip():
            return error("配对名称不能为空")
        source, errText = self._authorizedLocalPath(item.get("source"))
        if source is None:
            return error(errText)
        item["source"] = js_string(source)
        target = js_string(item.get("target_cid") or "").strip()   # 1.6.6：目标目录必填
        if not target:
            return error("请选择 115 目标目录（不允许留空）")
        item["target_cid"] = target
        if "enabled" not in item:
            item["enabled"] = True
        if not js_string(item.get("id") or "").strip():
            item["id"] = f"{now_ms() // 1000}-{abs(hashString(source)) % 100000}"
        try:
            config = self.store.getConfig() or {}
            mappings = [
                m for m in (config.get("upload_mappings") or [])
                if m and isinstance(m, dict)
            ]
            existing = next(
                (
                    m for m in mappings
                    if js_string(m.get("id") or "") == js_string(item.get("id") or "")
                ),
                None,
            )
            if existing is not None:
                existing.update(item)
            else:
                mappings.append(item)
            # 1.6.3：新增/修改上传源同样要过重叠校验
            overlapError = self._uploadDeleteSourceConflict(
                {**config, "upload_mappings": mappings}
            )
            if overlapError:
                return error(overlapError)
            self.store.updateConfig({"upload_mappings": mappings})
            self._syncWatcher()   # 常驻化：配对变更后立即对齐监听启停
            # B3：改源目录/改名后，原源目录下的失败项已无归属，按新配对表清理
            self._pruneOrphanUploadFailures(self.store.getConfig())
            return ok({"id": item["id"]}, "配对已保存")
        except Exception as err:
            print(f"保存上传配对失败：{_err_msg(err)}", flush=True)
            return error(f"保存配对失败：{_err_msg(err)}")

    def deleteUploadMapping(self, payload):
        mappingId = js_string((payload or {}).get("id") or "").strip()
        if not mappingId:
            return error("请先选择要删除的上传配对")
        try:
            config = self.store.getConfig() or {}
            mappings = [
                m for m in (config.get("upload_mappings") or [])
                if not (
                    m and isinstance(m, dict)
                    and js_string(m.get("id") or "") == mappingId
                )
            ]
            self.store.updateConfig({"upload_mappings": mappings})
            self._syncWatcher()   # 常驻化：删除后若已无可用配对则自动停监听
            # B3：删配对后清理属于它的失败项，否则上传失败清单会一直挂着无归属条目
            pruned = self._pruneOrphanUploadFailures(self.store.getConfig())
            return ok(
                {"pruned": pruned},
                f"配对已删除，并清理 {pruned} 条失败记录" if pruned > 0 else "配对已删除",
            )
        except Exception as err:
            print(f"删除上传配对失败：{_err_msg(err)}", flush=True)
            return error(f"删除配对失败：{_err_msg(err)}")

    # ---- 上传失败清单（1.2.1：失败文件可单条重试）----

    def _recordUploadFailure(self, mapping, filePath, errorMessage):
        try:
            failures = self.store.getUploadFailures()
            if not isinstance(failures, dict):
                failures = {}
            mapping_name = ""
            if isinstance(mapping, dict):
                mapping_name = js_string(mapping.get("name") or "")
            failures[filePath] = {
                "name": os.path.basename(filePath),
                "mapping": mapping_name,
                "error": js_string(errorMessage or "")[:200],
                "ts": now_ms(),
            }
            keys = list(failures.keys())
            if len(keys) > 200:
                # 防膨胀：超出上限丢弃最旧的
                keys_sorted = sorted(
                    keys, key=lambda k: _num_or0((failures.get(k) or {}).get("ts"))
                )
                drop = keys_sorted[: len(keys) - 200]
                for k in drop:
                    failures.pop(k, None)
            self.store.saveUploadFailures(failures)
        except Exception as err:
            print(f"记录上传失败清单异常：{_err_msg(err)}", flush=True)

    def _clearUploadFailure(self, filePath):
        try:
            failures = self.store.getUploadFailures()
            if isinstance(failures, dict) and filePath in failures:
                del failures[filePath]
                self.store.saveUploadFailures(failures)
        except Exception as err:
            print(f"清理上传失败清单异常：{_err_msg(err)}", flush=True)

    def _pruneOrphanUploadFailures(self, config):
        """B3：失败项靠路径归属配对；配对删除/改源后清理无归属条目；返回清理条数。"""
        try:
            failures = self.store.getUploadFailures()
            if not isinstance(failures, dict):
                return 0
            pruned = 0
            for filePath in list(failures.keys()):
                if self._uploadMappingForPath(filePath, config):
                    continue
                failures.pop(filePath, None)
                pruned += 1
            if pruned:
                self.store.saveUploadFailures(failures)
            return pruned
        except Exception as err:
            print(f"清理无归属上传失败项异常：{_err_msg(err)}", flush=True)
            return 0

    def _normLocalPath(self, p):
        """统一分隔符并去掉尾斜杠：NAS 上既有 /，也可能从别的系统带进来 \\"""
        s = "" if p is None else _js_str(p)
        s = re.sub(r"\\", "/", s)
        s = re.sub(r"/{2,}", "/", s)
        s = re.sub(r"/+$", "", s)
        return s

    def _uploadMappingForPath(self, filePath, config):
        """找这条本地路径属于哪个上传配对：多配对嵌套时取最长的源目录（最具体）"""
        target = self._normLocalPath(filePath)
        if not target:
            return None
        raw_list = config.get("upload_mappings") if isinstance(config, dict) else None
        list_ = raw_list if isinstance(raw_list, list) else []
        best = None
        bestLen = -1
        for m in list_:
            if not isinstance(m, dict) or not m.get("source"):
                continue
            src = self._normLocalPath(m.get("source"))
            if not src:
                continue
            if target == src or target.startswith(src + "/"):
                if len(src) > bestLen:
                    best = m
                    bestLen = len(src)
        return best

    def dismissUploadFailure(self, payload):
        """POST 忽略（移除）单条上传失败记录：错误不会永久占着列表"""
        data = payload or {}
        filePath = js_string(data.get("filePath") or data.get("path") or "").strip()
        if not filePath:
            return error("缺少要忽略的文件路径")
        failures = self.store.getUploadFailures()
        if not isinstance(failures, dict):
            failures = {}
        if filePath not in failures:
            return error("该文件不在失败清单中（可能已被移除）")
        del failures[filePath]
        self.store.saveUploadFailures(failures)
        self.recordLog("已忽略上传失败项：" + os.path.basename(filePath), "INFO", "UPLOAD")
        return ok({"filePath": filePath, "remaining": len(failures)})

    def uploadFailures(self):
        """GET 上传失败清单"""
        failures = self.store.getUploadFailures()
        if not isinstance(failures, dict):
            failures = {}
        items = []
        for p in failures.keys():
            rec = failures.get(p)
            merged = {"path": p}
            if isinstance(rec, dict):
                merged.update(rec)
            items.append(merged)
        items.sort(key=lambda x: -_num_or0(x.get("ts")))
        return ok({"count": len(items), "items": items})

    def retryUploadFailure(self, payload):
        """POST 单文件重试：从失败清单移除 → 重新提交所属配对上传扫描"""
        data = payload or {}
        filePath = js_string(data.get("filePath") or data.get("path") or "").strip()
        if not filePath:
            return error("缺少要重试的文件路径")
        failures = self.store.getUploadFailures()
        if not isinstance(failures, dict):
            failures = {}
        if filePath not in failures:
            return error("该文件不在失败清单中（可能已重试成功）")
        config = self.store.getConfig() or {}
        mapping = self._uploadMappingForPath(filePath, config)
        if not mapping:
            total = sum(
                1 for m in (config.get("upload_mappings") or [])
                if m and isinstance(m, dict) and m.get("source")
            )
            return error(
                "该文件不在任何配对的源目录内（当前 " + str(total)
                + " 个配对）。可在该行点「忽略」移除此项。"
            )
        del failures[filePath]
        self.store.saveUploadFailures(failures)
        mappingId = js_string(mapping.get("id") or mapping.get("name") or "")
        self._uploadWorker.submit(mappingId)
        self.recordLog(f"已重试上传：{os.path.basename(filePath)}", "INFO", "UPLOAD")
        return ok(
            {"filePath": filePath, "mapping": mapping.get("name")},
            "已重新提交上传，结果见上传状态",
        )

    def uploadStatus(self):
        return ok({
            "active": self._uploadWorker.active(),
            "pending": self._uploadWorker.pending(),
            "progress": self._uploadWorker.progress(),
            "risk": self._riskStatus(),
            # P1：脏集合与目录状态（只读，界面可显示「待续传」条数）
            "dirty": self._uploadDirty.stats(),
        })

    # ── 实时文件监听 ──

    def _hasWatchableMappings(self, config=None):
        if config is None:
            config = self.store.getConfig()
        config = config or {}
        mappings = config.get("upload_mappings")
        if not isinstance(mappings, list):
            return False
        return any(
            isinstance(m, dict) and m.get("enabled") is not False and m.get("source")
            for m in mappings
        )

    def _watcherRunning(self):
        try:
            return _status_running(self._fileWatcher.status())
        except Exception:
            return False

    def _syncWatcher(self):
        """保存/删除配对、切换总开关、启动恢复后调用：把 watcher 实际启停对齐到「应否监听」。"""
        try:
            config = self.store.getConfig() or {}
            shouldWatch = bool(config.get("enabled")) and self._hasWatchableMappings(config)
            running = self._watcherRunning()
            if shouldWatch and not running:
                try:
                    self._fileWatcher.start()
                    running = self._watcherRunning()
                    if running:
                        self.recordLog("检测到上传配对，文件监听已自动开启", "DEBUG", "WATCH")
                        self._watchStartRetries = 0
                    else:
                        self._noteWatchStartFailure("start 返回后仍未运行")
                except Exception as err:
                    self._noteWatchStartFailure(_err_msg(err))
            elif not shouldWatch and running:
                self._fileWatcher.stop()
                running = self._watcherRunning()
                self.recordLog(
                    "无可用上传配对，文件监听已自动关闭（空闲不反复检查）", "INFO", "WATCH"
                )
            # 删除/停用配对后清掉对应快照；已启用未建快照的配对保持 starting 直到下一轮扫描
            if shouldWatch:
                activeIds = {
                    js_string(m.get("id") or "")
                    for m in (config.get("upload_mappings") or [])
                    if isinstance(m, dict) and m.get("enabled") is not False and m.get("source")
                }
                prune = getattr(self._fileWatcher, "pruneSnapshots", None)
                if callable(prune):
                    prune(activeIds)
                if running:
                    # 配对有增改：立刻补扫一轮，不等 30 秒定时 tick
                    def _kick_tick():
                        try:
                            tick = getattr(self._fileWatcher, "_tick", None)
                            if callable(tick):
                                _fire_and_forget(tick)
                        except Exception:
                            pass

                    setImmediate(_kick_tick)
            else:
                prune = getattr(self._fileWatcher, "pruneSnapshots", None)
                if callable(prune):
                    prune(set())
            # watch_enabled 是兼容字段：写的是「实际运行态」，不是「想不想监听」。
            if bool(config.get("watch_enabled")) != running:
                self.store.updateConfig({"watch_enabled": running})
            # 想监听但没跑起来（例如启动时挂载还没就绪）→ 拉起重试定时器。
            if shouldWatch and not running:
                self._scheduleWatchRetry()
            else:
                self._clearWatchRetry()
        except Exception as err:
            print(f"同步文件监听状态失败：{_err_msg(err)}", flush=True)

    def _scheduleWatchRetry(self):
        """想监听却没跑起来时的重试调度：每 60 秒重试一次，最多 30 次（约 30 分钟）。"""
        if getattr(self, "_watchRetryTimer", None):
            return
        num = _number_js(getattr(self, "_watchStartRetries", 0))
        self._watchStartRetries = num if (isinstance(num, (int, float)) and not isinstance(num, bool) and num == num) and num else 0

        def _retry_tick():
            config = self.store.getConfig() or {}
            shouldWatch = bool(config.get("enabled")) and self._hasWatchableMappings(config)
            if not shouldWatch:
                self._clearWatchRetry()
                return
            if self._watcherRunning():
                self._clearWatchRetry()
                return
            self._watchStartRetries += 1
            if self._watchStartRetries > 30:
                self.recordLog(
                    "文件监听仍未恢复（已重试 30 次），请检查上传配对的本地目录是否可访问",
                    "ERROR", "WATCH",
                )
                self._clearWatchRetry()
                return
            try:
                self._fileWatcher.start()
                if self._watcherRunning():
                    self.recordLog(
                        "文件监听已自动恢复（重试第 " + _js_str(self._watchStartRetries) + " 次）",
                        "INFO", "WATCH",
                    )
                    self.store.updateConfig({"watch_enabled": True})
                    self._clearWatchRetry()
            except Exception as err:
                self._noteWatchStartFailure(_err_msg(err))

        self._watchRetryTimer = setInterval(_retry_tick, 60000)
        if hasattr(self._watchRetryTimer, "unref"):
            try:
                self._watchRetryTimer.unref()
            except Exception:
                pass

    def _clearWatchRetry(self):
        if getattr(self, "_watchRetryTimer", None):
            clearInterval(self._watchRetryTimer)
            self._watchRetryTimer = None

    def _noteWatchStartFailure(self, reason):
        num = _number_js(getattr(self, "_watchStartRetries", 0))
        self._watchStartRetries = num if (isinstance(num, (int, float)) and not isinstance(num, bool) and num == num) and num else 0
        # 前两次只写 WARN，之后每 5 次一条，避免刷屏
        if self._watchStartRetries < 2 or self._watchStartRetries % 5 == 0:
            self.recordLog(
                "文件监听启动失败：" + _js_str(reason) + "（将每 60 秒自动重试）",
                "WARN", "WATCH",
            )
