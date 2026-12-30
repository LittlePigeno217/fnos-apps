"""server.js 4548-5552 行（行内含 _runUploadScanOnce）的 Python 移植：IntentsMixin。

包含删除意图台账、删除/撤销判定、解析失败观测、影子账本（STRM 同步检查）、
云媒体索引、文件监听启停、上传取消与上传扫描入口等。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import re

from server_common import *

from intent_ledger import DeleteIntentLedger, STATE_DELETED, STATE_ABSENT, STATE_UNRESOLVED, STATE_FAILED
from shadow import runShadow, formatReportLine
from empty_dir_prune import pruneEmptyDirs
from client import U115Client


# ── 兼容 JS 语义的小工具 ─────────────────────────────────────────────────────


def _truthy(v) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return not (v == 0 or v != v)
    if isinstance(v, str):
        return len(v) > 0
    return True


def _js_str(v) -> str:
    """近似 JS String(v)。"""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v == float("inf"):
            return "Infinity"
        if v == float("-inf"):
            return "-Infinity"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return ",".join("" if x is None else _js_str(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return str(v)


def _s(v) -> str:
    """JS: String(value || "")。"""
    return _js_str(v) if _truthy(v) else ""


def _mget(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    if obj is None:
        return default
    return getattr(obj, key, default)


def _node_basename(p) -> str:
    """Node path.basename 的近似（兼容尾斜杠与根路径）。"""
    s = _js_str(p) if _truthy(p) else ""
    if not s:
        return ""
    stripped = s.rstrip("/")
    if not stripped:
        return ""
    idx = stripped.rfind("/")
    return stripped[idx + 1:] if idx >= 0 else stripped


def _parse_int_js(value):
    """JS parseInt(value, 10)；无法解析返回 None（等价 NaN）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float):
            if value != value or math.isinf(value):
                return None
            return int(value)
        return value
    try:
        text = str(value).lstrip()
    except Exception:
        return None
    m = re.match(r"^[+-]?\d+", text)
    if not m:
        return None
    try:
        return int(m.group(0), 10)
    except ValueError:
        return None


def _num(v):
    """近似 JS Number(v)；非法返回 NaN。"""
    if v is None:
        return math.nan
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        if isinstance(v, int):
            return v
        if v != v or math.isinf(v):
            return v
        return int(v) if v.is_integer() and abs(v) < 1e21 else v
    if isinstance(v, str):
        text = v.strip()
        if not text:
            return 0
        low = text.lower()
        if low in ("infinity", "+infinity"):
            return float("inf")
        if low == "-infinity":
            return float("-inf")
        try:
            if low.startswith(("0x", "+0x", "-0x")):
                return int(text, 16)
            if low.startswith(("0b", "+0b", "-0b")):
                return int(text, 2)
            if low.startswith(("0o", "+0o", "-0o")):
                return int(text, 8)
            f = float(text)
            return int(f) if f.is_integer() and abs(f) < 1e21 else f
        except ValueError:
            return math.nan
    if isinstance(v, (list, tuple)):
        if len(v) == 0:
            return 0
        if len(v) == 1:
            return _num(v[0])
        return math.nan
    return math.nan


def _num_or0(v):
    """JS Number(v || 0)。"""
    return _num(v) if _truthy(v) else 0


def _js_num_str(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return _js_str(v)


def _js_round(v) -> int:
    return int(math.floor(float(v) + 0.5))


def _err_text(err) -> str:
    msg = getattr(err, "message", None)
    if _truthy(msg):
        return _js_str(msg)
    return _js_str(err)


def _detail_text(detail) -> str:
    if not _truthy(detail):
        return ""
    if isinstance(detail, dict):
        raw = detail.get("last_error") or detail.get("detail") or detail.get("message")
    else:
        raw = (
            getattr(detail, "last_error", None)
            or getattr(detail, "detail", None)
            or getattr(detail, "message", None)
        )
    if not _truthy(raw):
        return ""
    return _js_str(raw)[:200]


def _unref_handle(handle) -> None:
    if handle is None:
        return
    unref = getattr(handle, "unref", None)
    if callable(unref):
        unref()


def _spawn_coro(coro):
    """启动一个不等待的协程（等价 JS 的 fire-and-forget Promise）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        return loop.create_task(coro)

    async def _runner():
        try:
            await coro
        except Exception:
            pass

    setImmediate(_runner)
    return None


def _store_dir(store) -> str:
    return getattr(store, "dir", "") or getattr(store, "_dir", "") or ""


def _store_raw_dir(store) -> str:
    return getattr(store, "_dir", "") or getattr(store, "dir", "") or ""


class IntentsMixin:
    # ── 删除意图台账 ─────────────────────────────────────────────────────

    def _intents(self):
        ledger = getattr(self, "_intentLedger", None)
        if _truthy(ledger):
            return ledger
        retentionDays = None
        maxEntries = 500
        try:
            config = self.store.getConfig()
            retentionDays = _parse_int_js(_mget(config, "strm_intent_retention_days"))
            maxEntries = 500  # 已固定：按天数淘汰，条数上限只做兜底
        except Exception:
            # 配置暂不可读：走模块默认值
            pass
        data_dir = (
            getattr(self.store, "dir", None)
            or getattr(self.store, "_dir", None)
            or None
        )
        self._intentLedger = DeleteIntentLedger({
            "dataDir": data_dir,
            "retentionDays": retentionDays if retentionDays is not None else None,
            "maxEntries": maxEntries if maxEntries is not None else None,
        })
        return self._intentLedger

    def _recordDeleteIntent(self, filePath, entry, source):
        key = _s(filePath)
        if not key:
            return False
        # 1.7.7：待重建中的路径，自动来源不再落「删除意图」（用户显式确认 tombstone 例外）。
        autoSource = source != "tombstone" and source != "manual"
        if autoSource and self._isRebuildPending(key) and self._rebuildPendingReason(key) == "dismiss":
            print(f"[STRM] 待重建中，不记删除意图：{_node_basename(key)}（来源 {source or 'sync'}）", flush=True)
            return False
        try:
            ledger = self._intents()
            before = ledger.get(key)
            ledger.record(key, entry or {}, {"source": source or "sync"})
            if not _truthy(before):
                self.recordLog(
                    f"[联动删网盘] 已记录待删：{_node_basename(key)}（来自{deleteSourceLabel(source)}）",
                    "INFO", "STRM",
                )
            self._dualWriteProjection(
                key, "deleted",
                {"reason": "删除意图（来自" + deleteSourceLabel(source) + "）", "identity": entry or {}},
            )
            return True
        except Exception as err:
            print(f"[STRM] 删除意图记录失败 {key}：{_err_text(err)}", flush=True)
            self.recordLog(
                f"删除标记记录失败，已放弃本次清理：{_node_basename(key)}",
                "ERROR", "STRM",
            )
            return False

    # 第一期：把状态同步写进新表。任何异常都吞掉 —— 新表只做观测，不能影响老逻辑。
    # 投影状态功能已移除：保留同名空操作，避免旧调用点崩溃
    def _dualWriteProjection(self, *args, **kwargs):
        return None

    def _legacyProjectionState(self):
        return None

    def _seedProjectionFromLegacy(self):
        return 0

    def _projectionCompareRun(self):
        return {"at": now_ms(), "checked": 0, "diffs": [], "legacy": 0, "total": 0}

    def _markDeleteIntent(self, filePath, state, extra=None):
        try:
            ok_flag = self._intents().mark(_s(filePath), state, extra or {})
            # 第一期双写：意图终态配对到新状态表
            mapped = (
                "deleted" if state in ("deleted", "absent")
                else ("failed" if state == "failed" else "held")
            )
            self._dualWriteProjection(
                filePath, mapped,
                {"reason": "删除意图结果：" + _s(state)},
            )
            if not ok_flag:
                print(f"[STRM] 删除意图状态未能落盘：{_js_str(filePath)} → {_js_str(state)}", flush=True)
            return ok_flag
        except Exception as err:
            print(f"[STRM] 删除意图状态更新失败 {_js_str(filePath)}：{_err_text(err)}", flush=True)
            return False

    def _reviveDeleteIntent(self, filePath):
        try:
            revived = self._intents().revive(_s(filePath))
            if revived:
                self._dualWriteProjection(filePath, "live", {"reason": "文件回来了，撤销"})
            return revived
        except Exception as err:
            print(f"[STRM] 撤销删除意图失败 {_js_str(filePath)}：{_err_text(err)}", flush=True)
            return False

    def _autoDeleteEffective(self):
        cfg = self.store.getConfig()
        if _mget(cfg, "strm_auto_delete") is not True:
            return {"enabled": False, "reason": "switch_off"}
        problems = []
        if _mget(cfg, "strm_reverse_delete") is not True:
            problems.append("联动删网盘未开启")
        # 取消强耦合：自动删除不再要求「事务记录」开关；是否正在重传由判定阶段自己查
        raw_maps = _mget(cfg, "strm_mappings")
        raw_maps = raw_maps if isinstance(raw_maps, list) else []
        maps = [
            m for m in raw_maps
            if _truthy(m) and (isinstance(m, dict) or (not isinstance(m, (str, int, float, bool, list)))) and _mget(m, "enabled") is not False
        ]
        if not maps:
            problems.append("没有启用的 STRM 配对")
        if problems:
            if not getattr(self, "_autoDeleteWarned", False):
                self._autoDeleteWarned = True
                self.recordLog(
                    "自动删除开关已打开，但条件不满足（" + "、".join(problems) +
                    "），本次运行按关闭处理：这些条目会进「等你决定」列表",
                    "WARN", "STRM",
                )
            return {"enabled": False, "reason": "、".join(problems)}
        return {"enabled": True, "reason": ""}

    def _pickcodeClaimedByOther(self, pickcode, filePath):
        pc = _s(pickcode)
        if not pc:
            return False
        try:
            records = self._getStrmRecords()
            values = records.values() if isinstance(records, dict) else []
            for rec in values:
                if not _truthy(rec) or isinstance(rec, (str, int, float, bool, list)):
                    continue
                if _s(_mget(rec, "path")) == _s(filePath):
                    continue
                if _s(_mget(rec, "pickcode")) == pc:
                    return True
        except Exception:
            # 读不到账本按未占用处理，交给其它证据把关
            pass
        return False

    def _noteProjectionBlocked(self, filePath, outName):
        label = _s(outName) if _truthy(outName) else (_node_basename(_s(filePath)) or "")
        try:
            self._markRebuildPending([filePath], "deleted_intent")
        except Exception:
            # 标记失败不影响主流程
            pass
        try:
            self.recordLog(
                "该路径有删除记录（删除标记保护），本次不重建 STRM：" + label +
                "；如确认要重建，请在「联动删网盘」卡片下方「待重建」里点「放弃并重建」",
                "WARN", "STRM",
            )
        except Exception:
            # 日志失败不影响主流程
            pass

    def _noteSelfDelete(self, filePath, source):
        key = _s(filePath)
        if not key:
            return False
        labels = {
            "upload_delete_source": "上传后删源",
            "dup": "查重清理",
            "sync_cleanup": "同步清理",
            "retransfer": "重传换身份",
        }
        src_text = _s(source)
        label = labels.get(src_text) or (_s(source) if _truthy(source) else "") or "应用自删"
        try:
            watcher = self._strmDeleteWatcher
            watcher.noteSelfUnlink(key)
            watcher.noteSelfCleaned(key)
        except Exception:
            # 监听器不可用也不影响主流程
            pass
        try:
            self.recordLog("应用自删（" + label + "）：" + _node_basename(key), "DEBUG", "STRM")
        except Exception:
            # 日志失败不影响主流程
            pass
        return True

    def _clearSelfDelete(self, filePath):
        key = _s(filePath)
        if not key:
            return False
        try:
            self._strmDeleteWatcher.clearSelfUnlink(key)
        except Exception:
            # 忽略
            pass
        return True

    def _projectionBlocked(self, filePath):
        if not _truthy(filePath):
            return False
        try:
            key = os.path.abspath(_js_str(filePath))
        except Exception:
            return False
        # J2：切换后用新状态表判定；回退后继续用老表（墓碑 + 意图台账）
        switched = False
        try:
            switched = _mget(self.store.getConfig(), "strm_projection_authoritative") is True
        except Exception:
            switched = False
        _ = switched
        try:
            if self._strmDeleteWatcher.tombstoneFor(key):
                return True
        except Exception:
            skip = getattr(self, "_skipTrace", None)
            if callable(skip):
                skip("REVERSE", "删除判定", "", "S_TOMBSTONE_UNREADABLE", "墓碑不可读，继续看意图记录")
        try:
            if self._dupSuppressCheck(key):
                return True
        except Exception:
            skip = getattr(self, "_skipTrace", None)
            if callable(skip):
                skip("REVERSE", "删除判定", "", "S_SUPPRESS_UNREADABLE", "排除清单不可读，本次不拦")
        try:
            if self._intents().blocking(key):
                return True
        except Exception:
            skip = getattr(self, "_skipTrace", None)
            if callable(skip):
                skip("REVERSE", "删除判定", "", "S_INTENT_UNREADABLE", "意图记录不可读，按未拦处理")
        return False

    def _intentSweepSeconds(self, config=None):
        raw = 30  # 已固定：合并进主轮询，不再单独配置
        if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not math.isfinite(raw):
            return 30
        return min(300, max(10, raw))

    def _syncIntentSweeper(self):
        try:
            config = self.store.getConfig()
            wanted = _mget(config, "strm_reverse_delete") is not True  # 记录开关已移除：恒开
            seconds = self._intentSweepSeconds(config)
            if not wanted:
                timer = getattr(self, "_intentSweepTimer", None)
                if timer:
                    clearTimeout(timer)
                    self._intentSweepTimer = None
                self._intentSweepDelay = 0
                return
            timer = getattr(self, "_intentSweepTimer", None)
            if timer and getattr(self, "_intentSweepDelay", None) == seconds:
                return
            if timer:
                clearTimeout(timer)
            self._intentSweepDelay = seconds

            def schedule(delay):
                async def _tick():
                    try:
                        await self._sweepIntents()
                    except Exception as err:
                        print(f"[STRM] 删除意图扫描异常：{_err_text(err)}", flush=True)
                    finally:
                        if getattr(self, "_intentSweepDelay", None) == seconds:
                            schedule(seconds * 1000)

                self._intentSweepTimer = setTimeout(_tick, delay)
                _unref_handle(self._intentSweepTimer)

            schedule(min(10000, seconds * 1000))  # 首次 10s 内跑一次
        except Exception as err:
            print(f"[STRM] 删除意图扫描定时器同步失败：{_err_text(err)}", flush=True)

    async def _sweepIntents(self):
        if getattr(self, "_intentSweepBusy", False):
            return {"scanned": 0, "missing": 0, "revived": 0}
        self._intentSweepBusy = True
        summary = {"scanned": 0, "missing": 0, "revived": 0}
        try:
            config = self.store.getConfig()
            if _mget(config, "strm_reverse_delete") is True:
                return summary
            # 记录开关已移除：恒开，不再有「关闭记录」这条分支
            ledger = self._intents()
            records = self._getStrmRecords()
            # 1.6.11（#17）：配对已删除的孤儿记录不再产生删除意图（避免台账被永久污染）
            knownIds = mappingIdsInConfig(config)
            limit = 5000  # 单轮扫描上限：万级账本也按 5k/轮 轮转，避免长时间占线程
            rec_values = records.values() if isinstance(records, dict) else []
            list_ = [
                r for r in rec_values
                if _truthy(r) and isinstance(r, dict) and r.get("path")
            ]
            for record in list_[:limit]:
                full = _s(record.get("path")).strip()
                if not full:
                    continue
                recMapping = _s(record.get("mapping_id"))
                if recMapping and recMapping not in knownIds:
                    continue
                exists = False
                try:
                    exists = os.path.exists(full)
                except Exception:
                    continue  # 读不到 ≠ 不存在
                if exists:
                    if ledger.blocking(full) and self._reviveDeleteIntent(full):
                        summary["revived"] += 1
                    continue
                summary["scanned"] += 1
                if ledger.blocking(full):
                    continue
                summary["missing"] += 1
                self._recordDeleteIntent(full, record, "sweep")
            # 1.6.12（#18）：顺手把"过期、从没执行过、媒体也不在账本"的 pending 转成终态 absent
            expired = self._expireStalePendingIntents(config, records)
            summary["expired"] = expired.get("expired")
            last = getattr(self, "_intentSweepLastLogged", 0) or 0
            if summary["missing"] > 0 and now_ms() - last > 10 * 60 * 1000:
                self._intentSweepLastLogged = now_ms()
                self.recordLog(
                    f"删除标记扫描：新增 {summary['missing']} 条（联动删网盘关闭，网盘未改动）",
                    "INFO", "STRM",
                )
            return summary
        finally:
            self._intentSweepBusy = False

    def _expireStalePendingIntents(self, config, records):
        out = {"expired": 0, "sample": []}
        try:
            days = max(1, (_parse_int_js(_mget(config, "strm_intent_retention_days") if config else None) or 90))
            cutoff = now_ms() - days * 86400000
            ledger = self._intents()
            recorded = set()
            rec_values = records.values() if isinstance(records, dict) else []
            for rec in rec_values:
                p = _s(rec.get("path")).strip() if isinstance(rec, dict) else ""
                if not p:
                    continue
                try:
                    recorded.add(os.path.abspath(p))
                except Exception:
                    # 忽略非法路径
                    pass
            for entry in ledger.list({"state": "pending"}):
                key = _s(entry.get("path") if isinstance(entry, dict) else None)
                if not key:
                    continue
                if (_parse_int_js(entry.get("attempts") if isinstance(entry, dict) else None) or 0) > 0:
                    continue  # ② 试过但失败 → 保留
                if _mget(entry, "armed") is True:
                    continue  # ③ 真要执行 → 不动
                at = _parse_int_js(_mget(entry, "recorded_at")) or 0
                if not at or at >= cutoff:
                    continue  # ⑤ 未超保留期
                try:
                    resolved = os.path.abspath(key)
                except Exception:
                    resolved = key
                if resolved in recorded:
                    continue  # ④ 媒体仍在账本 → 保留
                ageDays = int(math.floor((now_ms() - at) / 86400000))
                if not self._markDeleteIntent(key, "absent", {
                    "reason": "expired_pending",
                    "expired_from_state": _mget(entry, "state"),
                    "expired_from_attempts": _parse_int_js(_mget(entry, "attempts")) or 0,
                }):
                    continue
                out["expired"] += 1
                if len(out["sample"]) < 20:
                    out["sample"].append({"path": key, "days": ageDays})
            if out["expired"] > 0:
                print(
                    f"[STRM] 过期删除意图转终态 {out['expired']} 条（>{days} 天、从未执行、媒体已不在记录）",
                    flush=True,
                )
                for item in out["sample"]:
                    print(f"[STRM]   过期意图：{item['path']}（存在 {item['days']} 天）", flush=True)
                self.recordLog(
                    f"过期删除标记转结束 {out['expired']} 条（保留期 {days} 天；未执行且媒体已不在记录）",
                    "INFO", "STRM",
                )
        except Exception as err:
            print(f"[STRM] 过期意图清理失败（不影响本轮扫描）：{_err_text(err)}", flush=True)
        return out

    def _countExpirablePending(self, ledger):
        try:
            config = self.store.getConfig()
            days = max(1, (_parse_int_js(_mget(config, "strm_intent_retention_days") if config else None) or 90))
            cutoff = now_ms() - days * 86400000
            recorded = set()
            recs = self._getStrmRecords() or {}
            rec_values = recs.values() if isinstance(recs, dict) else []
            for rec in rec_values:
                p = _s(rec.get("path")).strip() if isinstance(rec, dict) else ""
                if not p:
                    continue
                try:
                    recorded.add(os.path.abspath(p))
                except Exception:
                    # 忽略
                    pass
            n = 0
            for entry in ledger.list({"state": "pending"}):
                if (_parse_int_js(_mget(entry, "attempts")) or 0) > 0:
                    continue
                if _mget(entry, "armed") is True:
                    continue
                at = _parse_int_js(_mget(entry, "recorded_at")) or 0
                if not at or at >= cutoff:
                    continue
                try:
                    resolved = os.path.abspath(_s(_mget(entry, "path")))
                except Exception:
                    resolved = _s(_mget(entry, "path"))
                if resolved in recorded:
                    continue
                n += 1
            return n
        except Exception:
            return 0

    def _reviveResolveFailedIfRestored(self):
        try:
            entries = self._intents().list({"state": "unresolved", "limit": 50})
        except Exception:
            return 0
        if not isinstance(entries, list) or not entries:
            return 0
        revived = 0
        for entry in entries:
            filePath = _s(_mget(entry, "path")).strip()
            if not filePath:
                continue
            exists = False
            try:
                exists = os.path.exists(filePath)
            except Exception:
                exists = False
            if not exists:
                continue
            if self._reviveDeleteIntent(filePath):
                revived += 1
        if revived > 0:
            self.recordLog(f"解析失败的播放链接已恢复，撤销删除标记 {revived} 条", "INFO", "STRM")
        return revived

    def _intentStatus(self):
        try:
            stats = self._intents().stats()
            return {
                "enabled": True,
                "total": stats.get("total"),
                "by_state": stats.get("by_state"),
                "retention_days": stats.get("retention_days"),
                "max_entries": stats.get("max_entries"),
                "baseline_at": stats.get("baseline_at"),
                "load_error": stats.get("load_error"),
                "write_error": stats.get("write_error"),
                # P0-5：解析失败单独可见（不进 by_state，避免把「不知道删哪个」混进执行态计数）
                "resolve_failures": self._resolveFailureStatus(),
            }
        except Exception as err:
            return {"enabled": False, "error": _err_text(err)}

    def _noteResolveFailure(self, filePath, reason, detail, source):
        try:
            key = _s(filePath).strip() or "(空路径)"
            byReason = _s(reason) if _truthy(reason) else "unknown"
            bucket = getattr(self, "_resolveFailures", None)
            if not isinstance(bucket, dict):
                bucket = {"total": 0, "by_reason": {}, "recent": [], "seen": {}, "last_at": 0}
                self._resolveFailures = bucket
            if not isinstance(bucket.get("seen"), dict):
                bucket["seen"] = {}
            if not isinstance(bucket.get("by_reason"), dict):
                bucket["by_reason"] = {}
            if not isinstance(bucket.get("recent"), list):
                bucket["recent"] = []
            if "total" not in bucket:
                bucket["total"] = 0
            if "last_at" not in bucket:
                bucket["last_at"] = 0
            now = now_ms()
            existing = bucket["seen"].get(key)
            if _truthy(existing) and _mget(existing, "reason") == byReason:
                existing["occurrences"] = existing.get("occurrences", 0) + 1
                existing["last_at"] = now
                bucket["last_at"] = now
                return existing
            item = {
                "path": key,
                "name": _node_basename(key),
                "reason": byReason,
                "source": _s(source) if _truthy(source) else "unknown",
                "detail": _detail_text(detail),
                "first_at": now,
                "last_at": now,
                "occurrences": 1,
            }
            bucket["seen"][key] = item
            bucket["total"] = bucket.get("total", 0) + 1
            bucket["by_reason"][byReason] = (bucket["by_reason"].get(byReason) or 0) + 1
            bucket["last_at"] = now
            bucket["recent"].insert(0, item)
            if len(bucket["recent"]) > 20:
                del bucket["recent"][20:]
            self.recordLog(
                f"网盘坐标解析失败（{byReason}）：{item['name']}，已阻止 .strm 重建" +
                (f"；{item['detail']}" if item["detail"] else ""),
                "WARN", "STRM",
            )
            return item
        except Exception as err:
            print(f"[STRM] 解析失败观测记录异常（不影响主流程）：{_err_text(err)}", flush=True)
            return None

    def _resolveFailureStatus(self):
        bucket = getattr(self, "_resolveFailures", None)
        if not isinstance(bucket, dict):
            bucket = {"total": 0, "by_reason": {}, "recent": [], "seen": {}, "last_at": 0}
        return {
            "total": bucket.get("total", 0),
            "by_reason": dict(bucket.get("by_reason") or {}),
            "last_at": bucket.get("last_at", 0),
            "recent": [
                {
                    "path": item.get("path"),
                    "name": item.get("name"),
                    "reason": item.get("reason"),
                    "source": item.get("source"),
                    "detail": item.get("detail"),
                    "first_at": item.get("first_at"),
                    "last_at": item.get("last_at"),
                    "occurrences": item.get("occurrences"),
                }
                for item in (bucket.get("recent") or [])
                if isinstance(item, dict)
            ],
        }

    # ── P0 影子账本（1.6.0）：只读观测 ─────────────────────────────────

    def _shadowEnabled(self, config=None):
        cfg = config if _truthy(config) else self.store.getConfig()
        return _mget(cfg, "strm_shadow_ledger") is not False

    def _shadowIntervalMs(self, config=None):
        cfg = config if _truthy(config) else self.store.getConfig()
        seconds = _parse_int_js(_mget(cfg, "strm_shadow_interval_seconds"))
        if seconds is None:
            return 3600 * 1000
        if seconds <= 0:
            return 0  # 0 = 仅启动跑一次
        return max(60, seconds) * 1000  # 下限 60s，避免频繁读账本

    async def _cloudMediaIndex(self, force):
        cfg = self.store.getConfig()
        ttl_v = _parse_int_js(_mget(cfg, "strm_cloud_index_ttl_seconds"))
        ttlMs = max(60, ttl_v) * 1000 if (ttl_v is not None and ttl_v > 0) else 30 * 60 * 1000
        budget_v = _parse_int_js(_mget(cfg, "strm_cloud_index_dirs_per_run"))
        budget = min(200, max(5, budget_v)) if (budget_v is not None and budget_v > 0) else 120
        now = now_ms()
        cached = getattr(self, "_cloudIndex", None)
        if (not _truthy(force)) and _truthy(cached) and _mget(cached, "complete") and (now - _num_or0(_mget(cached, "at"))) < ttlMs:
            return cached

        statePath = os.path.join(_store_raw_dir(self.store), "cloud_index_state.json")
        state = None
        try:
            raw = read_text_file(statePath)
            if raw is not None:
                state = json.loads(raw)
                if not isinstance(state, dict):
                    state = None
        except Exception:
            state = None
        raw_maps = _mget(cfg, "strm_mappings") or []
        maps = [m for m in raw_maps if _truthy(m) and _mget(m, "enabled") is not False]
        rootKey = ",".join(_s(_mget(m, "source_cid")) for m in maps)
        # 旧的「扫了 1 个目录就 complete」状态不可信：没有文件且目录数过少时重扫
        _missing = object()
        dirs_raw = _mget(state, "dirs", _missing) if _truthy(state) else _missing
        if dirs_raw is _missing:
            dirs_num = math.nan  # Number(undefined) → NaN
        elif dirs_raw is None:
            dirs_num = 0  # Number(null) → 0
        else:
            dirs_num = _num(dirs_raw)
        bogus = (
            _truthy(state)
            and _mget(state, "complete") is True
            and (
                dirs_num <= 1
                or not isinstance(_mget(state, "files"), list)
                or len(_mget(state, "files") or []) == 0
            )
        )
        started_or_at = _mget(state, "started_at") if _truthy(state) else None
        if not _truthy(started_or_at):
            started_or_at = _mget(state, "at") if _truthy(state) else None
        staleComplete = (
            _truthy(state)
            and _mget(state, "complete") is True
            and (
                (now - _num_or0(started_or_at or 0)) > ttlMs
                or force is True
            )
        )
        # 状态缺失 / 根变化 / 伪造完成 / 旧完成态过期 / 显式 force 重建 → 丢弃旧状态重头扫
        if (
            not _truthy(state)
            or _mget(state, "root_key") != rootKey
            or bogus
            or staleComplete
        ):
            state = {
                "root_key": rootKey,
                "started_at": now,
                "queue": [
                    {
                        "cid": _s(_mget(m, "source_cid")),
                        "path": re.sub(r"/+$", "", _s(_mget(m, "source_name") or _mget(m, "source_path") or "")),
                        "tries": 0,
                    }
                    for m in maps
                ],
                "seen_cids": [],
                "picks": [],
                "paths": [],
                "files": [],
                "dirs": 0,
                "errors": 0,
                "complete": False,
            }

        client = self._getClient()

        # 配置里的 source_cid 可能是旧 id（父目录已不存在）：按路径名从根解析一次
        async def resolveByPath(p):
            segs = [seg for seg in _s(p).split("/") if seg]
            cid = "0"
            for name in segs:
                items = []
                try:
                    items = await client.getDirList(cid)
                except Exception:
                    return ""
                hit = None
                for it in (items or []):
                    if _s(_mget(it, "fc")) == "0" and _s(_mget(it, "fn")) == name:
                        hit = it
                        break
                if hit is None:
                    return ""
                cid = _s(_mget(hit, "fid"))
            return cid

        for job in list(state.get("queue") or []):
            if not _mget(job, "cid") and _mget(job, "path"):
                job["cid"] = await resolveByPath(_mget(job, "path"))
        init_seen = list(state.get("seen_cids") or [])
        init_picks = list(dict.fromkeys(state.get("picks") or []))
        init_paths = list(dict.fromkeys(state.get("paths") or []))
        seen = set(init_seen)
        seen_order = list(init_seen)
        picks = set(init_picks)
        picks_order = list(init_picks)
        paths = set(init_paths)
        paths_order = list(init_paths)
        files = state.get("files") or []
        processed = 0
        queue = state.get("queue")
        if not isinstance(queue, list):
            queue = []
            state["queue"] = queue
        while queue and processed < budget:
            job = queue.pop(0)
            cid = _s(_mget(job, "cid"))
            if not cid or cid in seen:
                continue
            seen.add(cid)
            seen_order.append(cid)
            state["dirs"] = int(_num_or0(state.get("dirs"))) + 1
            processed += 1
            items = []
            try:
                items = await client.getDirList(cid)
            except Exception:
                state["errors"] = int(_num_or0(state.get("errors"))) + 1
                # 失败不能当扫完：重排队（最多 3 次），下次接着试
                if _num_or0(_mget(job, "tries") or 0) < 3:
                    queue.append({
                        "cid": cid,
                        "path": _mget(job, "path"),
                        "tries": _num_or0(_mget(job, "tries") or 0) + 1,
                    })
                continue
            for it in (items or []):
                nm = _s(_mget(it, "fn"))
                isDir = _s(_mget(it, "fc")) == "0"
                fid = _s(_mget(it, "fid"))
                if isDir:
                    if fid not in seen:
                        queue.append({
                            "cid": fid,
                            "path": _s(_mget(job, "path")) + "/" + nm,
                        })
                    continue
                ext_match = re.search(r"\.[^.]+$", nm)
                ext = (ext_match.group(0) if ext_match else "").lower()
                if not re.match(r"\.(mp4|mkv|ts|iso|rmvb|avi|mov|mpeg|mpg|wmv|3gp|asf|m4v|flv|m2ts|tp|f4v)$", ext, re.I):
                    continue
                p = _s(_mget(job, "path")) + "/" + nm
                pc = _s(_mget(it, "pc")).lower()
                if pc and pc not in picks:
                    picks.add(pc)
                    picks_order.append(pc)
                p_lower = p.lower()
                if p_lower not in paths:
                    paths.add(p_lower)
                    paths_order.append(p_lower)
                files.append({
                    "name": nm,
                    "path": p,
                    "size": _num_or0(_mget(it, "fs")),
                    "mtime": _num_or0(_mget(it, "upt")),
                    "pickcode": pc,
                })
            if processed < budget:
                await asyncio.sleep(0.25)  # 轻微限速，避开访问上限

        complete = len(queue) == 0
        state["seen_cids"] = seen_order
        state["picks"] = picks_order
        state["paths"] = paths_order
        state["files"] = files
        state["complete"] = complete
        try:
            state_dir = os.path.dirname(statePath)
            if state_dir:
                os.makedirs(state_dir, exist_ok=True)
            tmp_path = statePath + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(json_dumps_compact(state))
            os.replace(tmp_path, statePath)
        except Exception:
            probe = getattr(self, "_probe", None)
            if callable(probe):
                probe("index_progress_save")
            # 进度落盘失败：下一轮从头来，不影响结果正确性

        index = {
            "at": now,
            "picks": picks,
            "paths": paths,
            "files": files,
            "dirs": state.get("dirs"),
            "errors": state.get("errors"),
            "complete": complete,
            "remaining": len(queue),
        }
        # 只有完整索引才替换缓存用于判定；半截索引只用于进度展示
        if complete:
            self._cloudIndex = index
        if complete:
            self.recordLog(
                f"网盘媒体索引已扫完：网盘上共 {len(files)} 个媒体、扫了 {state.get('dirs')} 个目录，"
                f"缓存 {_js_round(ttlMs / 60000)} 分钟",
                "INFO", "SYSTEM",
            )
        current = getattr(self, "_cloudIndex", None)
        if complete:
            return index
        if _truthy(current) and _mget(current, "complete"):
            return current
        return {**index, "ready": False}

    async def _runShadowOnce(self, forceIndex=None):
        if getattr(self, "_shadowBusy", False):
            return getattr(self, "_shadowLastReport", None)
        self._shadowBusy = True
        try:
            config = self.store.getConfig()
            if not self._shadowEnabled(config):
                return None
            cloudIndex = await self._cloudMediaIndex(forceIndex is True)
            raw_mappings = _mget(config, "strm_mappings")
            raw_mappings = raw_mappings if isinstance(raw_mappings, list) else []
            strmRoots = []
            for m in raw_mappings:
                if not _truthy(m) or _mget(m, "enabled") is False:
                    continue
                root_text = _s(_mget(m, "target_dir"))
                if root_text:
                    strmRoots.append(root_text)
            report = runShadow({
                "store": self.store,
                "config": config,
                "parseCoords": parseStrmCoordinates,
                # 2026-12-12 口径：只统计媒体（排除 sidecar），媒体按「同名 .strm 是否存在」判
                "mediaExtensions": _mget(config, "upload_media_extensions"),
                "strmRoots": strmRoots,
                # 2026-12-12：网盘侧以实况为准（带缓存），陈旧记录自动排除
                "cloudIndex": {
                    "picks": _mget(cloudIndex, "picks"),
                    "paths": _mget(cloudIndex, "paths"),
                    # P0-2：只有完整扫完的索引才算「实况就绪」，半截/空索引退回旧口径，避免误排除
                    "ready": _mget(cloudIndex, "complete") is True,
                    "complete": _mget(cloudIndex, "complete"),
                    "at": _mget(cloudIndex, "at"),
                    "files": _mget(cloudIndex, "files"),
                },
            })
            self._shadowLastReport = report
            self._shadowLastAt = now_ms()
            if _mget(report, "written") is False:
                print(f"[SHADOW] 同步记录报告写入失败：{_mget(report, 'write_error') or 'unknown'}", flush=True)
            else:
                self.recordLog(formatReportLine(report), "INFO", "SYSTEM", "SHADOW_REPORT")
            return report
        except Exception as err:
            print(f"[SHADOW] 同步记录观测失败（不影响主流程）：{_err_text(err)}", flush=True)
            return None
        finally:
            self._shadowBusy = False

    # ── 状态表对比 / 切换（与 server.js 原版一致：投影状态表功能已下线，接口保留返回空结果） ──

    def strmStateCompare(self):
        try:
            return ok(self._projectionCompareRun())
        except Exception as err:
            return error("对比失败：" + _err_text(err))

    def _syncProjectionCompare(self):
        try:
            clearTimeout(getattr(self, "_projectionCompareTimer", None))

            def outer():
                try:
                    self._projectionCompareRun()
                except Exception:
                    # 对比失败不影响主流程
                    pass

                def inner():
                    try:
                        self._projectionCompareRun()
                    except Exception:
                        # 同上
                        pass

                self._projectionCompareTimer = setInterval(inner, 12 * 3600 * 1000)
                _unref_handle(self._projectionCompareTimer)

            self._projectionCompareTimer = setTimeout(outer, 60 * 1000)
            _unref_handle(self._projectionCompareTimer)
        except Exception:
            # 不阻塞启动
            pass

    def strmStateSwitch(self):
        data = None
        try:
            data = self._projectionCompareRun()
        except Exception as err:
            return error("切换前对比失败：" + _err_text(err))
        if not _truthy(_mget(data, "ready_to_switch")):
            checked = _num_or0(_mget(data, "checked") or 0)
            if not _truthy(_mget(data, "compared_recently")):
                why = "最近 24 小时没有比对"
            elif checked < 100:
                why = "样本只有 " + _js_num_str(checked) + " 条（至少要 100 条）"
            else:
                why = _js_num_str(_mget(data, "zero_diff_days")) + " 天零差异（要满 7 天）"
            return error("还不能切换：" + why)
        self.store.updateConfig({"strm_projection_authoritative": True})
        self.recordLog("已切换到新状态表（可随时回退）", "WARN", "STRM")
        return ok({"switched": True}, "已切换到新状态表")

    def strmStateRollback(self):
        self.store.updateConfig({"strm_projection_authoritative": False})
        self.recordLog("已回退到老状态表", "WARN", "STRM")
        return ok({"switched": False}, "已回退到老状态表")

    def _syncShadowLedger(self):
        try:
            clearTimeout(getattr(self, "_shadowTimer", None))
            self._shadowTimer = None
            config = self.store.getConfig()
            if not self._shadowEnabled(config):
                if getattr(self, "_shadowWasRunning", False):
                    # SHADOW 已并入 SYSTEM（设计 §2.2）；SHADOW_DISABLED 不在 29 个 event 内，按 SYSTEM_CONSOLE 记录。
                    self.recordLog("同步记录已关闭（只读观测停止，行为与 1.5.0 一致）", "INFO", "SYSTEM")
                self._shadowWasRunning = False
                return
            self._shadowWasRunning = True
            intervalMs = self._shadowIntervalMs(config)
            self._shadowIndexCatchupRounds = 0  # 重新排定时器时重置索引补扫计数，保证幂等

            async def tick():
                try:
                    if not self._shadowEnabled():
                        return  # 运行中被关闭：不再继续
                    await self._runShadowOnce()
                except Exception as err:
                    # _runShadowOnce 内部已兜底，这里再兜一层，保证定时器链不中断
                    print(f"[SHADOW] 定时观测异常：{_err_text(err)}", flush=True)
                if intervalMs > 0:
                    self._shadowTimer = setTimeout(tick, intervalMs)
                    _unref_handle(self._shadowTimer)
                    return
                # P0-1：intervalMs=0（仅启动跑一次）时索引仍只扫一轮就停，324 个目录要 3 轮以上才能扫完。
                # 这里只在索引未扫完时按短延迟继续推进，扫完/到上限即停，不破坏「不做周期性观测」的语义。
                ci = getattr(self, "_cloudIndex", None)
                indexDone = _truthy(ci) and _mget(ci, "complete") is True
                rounds = _num_or0(getattr(self, "_shadowIndexCatchupRounds", 0))
                if indexDone or rounds >= SHADOW_INDEX_CATCHUP_MAX_ROUNDS:
                    self._shadowIndexCatchupRounds = 0
                    return
                self._shadowIndexCatchupRounds = rounds + 1
                self._shadowTimer = setTimeout(tick, SHADOW_INDEX_CATCHUP_DELAY_MS)
                _unref_handle(self._shadowTimer)

            # 首次延迟 8s：避开启动高峰（配对恢复 / 监听建立 / 302 绑定）。
            firstDelay = 0 if getattr(self, "_shadowFirstRunDone", False) else 8000

            async def first_tick():
                self._shadowFirstRunDone = True
                await tick()

            self._shadowTimer = setTimeout(first_tick, firstDelay)
            _unref_handle(self._shadowTimer)
        except Exception as err:
            print(f"同步记录状态失败：{_err_text(err)}", flush=True)

    def shadowReport(self):
        try:
            config = self.store.getConfig()
            if not self._shadowEnabled(config):
                return ok({
                    "enabled": False,
                    "mode": "shadow_readonly",
                    "note": "同步记录已关闭（strm_shadow_ledger=false）",
                })
            report = getattr(self, "_shadowLastReport", None)
            if not _truthy(report):
                # 首次请求：后台现算（要扫网盘实况），本次先返回 pending，不阻塞接口
                _spawn_coro(self._runShadowOnce())
                return ok({
                    "enabled": True,
                    "pending": True,
                    "mode": "shadow_readonly",
                    "note": "首次检查需要扫一遍网盘，稍后刷新查看",
                })
            merged = {"enabled": True}
            if isinstance(report, dict):
                merged.update(report)
            return ok(merged)
        except Exception as err:
            return error(f"读取同步记录失败：{_err_text(err)}")

    async def shadowRebuild(self):
        try:
            if not self._shadowEnabled():
                return error("影子比对功能已关闭，请先在设置里打开")
            report = await self._runShadowOnce(False)
            if not _truthy(report):
                return error("同步记录观测失败，详见运行日志")
            merged = {"enabled": True}
            if isinstance(report, dict):
                merged.update(report)
            return ok(merged, "同步记录已刷新（只读，不影响任何行为）")
        except Exception as err:
            return error(f"刷新同步记录失败：{_err_text(err)}")

    def watcherStart(self, payload=None):
        try:
            config = self.store.getConfig()
            # 总开关由运行设置唯一权威；不再隐式开启（2026-09-18）。
            if not _truthy(_mget(config, "enabled")):
                return error("应用未启用，请在应用设置 → 运行设置开启「启用」后再启动监听")
            raw_mappings = _mget(config, "upload_mappings") or []
            mappings = [
                m for m in raw_mappings
                if _truthy(m) and isinstance(m, dict) and _mget(m, "enabled") is not False and _mget(m, "source")
            ]
            if not mappings:
                return error("没有已启用、并且填了本地目录的配对")
            self.store.updateConfig({"watch_enabled": True})
            self._fileWatcher.start()
            status = self._fileWatcher.status()
            mapping_count = len(_mget(status, "mappings") or [])
            self.recordLog(f"文件监听已启动（{mapping_count} 个配对）", "INFO", "WATCH")
            return ok({"mappings": mapping_count}, "文件监听已启动，新增文件将自动上传")
        except Exception as err:
            print(f"启动文件监听失败：{_err_text(err)}", flush=True)
            return error(f"启动文件监听失败：{_err_text(err)}")

    def watcherStop(self, payload=None):
        try:
            self.store.updateConfig({"watch_enabled": False})
            self._fileWatcher.stop()
            self.recordLog("文件监听已停止", "INFO", "WATCH")
            return ok(None, "文件监听已停止")
        except Exception as err:
            print(f"停止文件监听失败：{_err_text(err)}", flush=True)
            return error(f"停止文件监听失败：{_err_text(err)}")

    async def cloudIndexRebuildAll(self):
        try:
            self._cloudIndex = None
        except Exception:
            # 忽略
            pass
        last = None
        for i in range(40):
            last = await self._cloudMediaIndex(i == 0)
            if _truthy(last) and _mget(last, "complete"):
                break
        files = len(_mget(last, "files")) if (_truthy(last) and isinstance(_mget(last, "files"), list)) else 0
        self.recordLog(f"云媒体索引已全量重建：{files} 个媒体", "INFO", "SYNC")
        return ok({
            "files": files,
            "complete": bool(_truthy(last) and _mget(last, "complete")),
            "at": _mget(last, "at") if _truthy(last) else None,
        })

    def _noteReverseDeletedForIndex(self, tombstone):
        pickcode = _s(_mget(tombstone, "pickcode") if _truthy(tombstone) else None)
        cloudPath = _s(_mget(tombstone, "cloud_path") if _truthy(tombstone) else None)
        if not pickcode and not cloudPath:
            return

        def hit(f):
            if not _truthy(f):
                return False
            if pickcode and _mget(f, "pickcode") == pickcode:
                return True
            if cloudPath and _mget(f, "path") == cloudPath:
                return True
            return False

        try:
            ci = getattr(self, "_cloudIndex", None)
            if _truthy(ci) and isinstance(_mget(ci, "files"), list):
                files = _mget(ci, "files")
                before = len(files)
                ci["files"] = [f for f in files if not hit(f)]
                # picks/paths 在 _cloudMediaIndex 里是 Set：对 Set 用 delete obj[key] 只删对象属性，
                # 不会移除成员（P1-9）。Set 走 .delete()，非 Set（旧结构/数组）按数组过滤。
                if pickcode:
                    if isinstance(_mget(ci, "picks"), set):
                        ci["picks"].discard(pickcode)
                    elif isinstance(_mget(ci, "picks"), list):
                        ci["picks"] = [x for x in ci["picks"] if _js_str(x) != pickcode]
                if cloudPath:
                    if isinstance(_mget(ci, "paths"), set):
                        ci["paths"].discard(cloudPath)
                    elif isinstance(_mget(ci, "paths"), list):
                        ci["paths"] = [x for x in ci["paths"] if _js_str(x) != cloudPath]
                ci["at"] = now_ms()
                removed = before - len(ci["files"])
                if removed > 0:
                    self.recordLog(
                        f"云媒体索引已就地更新：移除 {removed} 条（{cloudPath or pickcode}）",
                        "DEBUG", "SYNC",
                    )
        except Exception:
            # 忽略
            pass
        try:
            file = os.path.join(_store_raw_dir(self.store), "cloud_index_state.json")
            if not os.path.exists(file):
                return
            with open(file, "r", encoding="utf-8") as fh:
                st = json.loads(fh.read())
            if _truthy(st) and isinstance(_mget(st, "files"), list):
                files = _mget(st, "files")
                st["files"] = [f for f in files if not hit(f)]
                # 落盘的 picks/paths 是数组：delete arr[key] 只会留空洞（undefined），
                # 必须用 filter 真正移除（P1-9）。
                if pickcode and isinstance(_mget(st, "picks"), list):
                    st["picks"] = [p for p in st["picks"] if _js_str(p) != pickcode]
                if cloudPath and isinstance(_mget(st, "paths"), list):
                    st["paths"] = [p for p in st["paths"] if _js_str(p) != cloudPath]
                st["at"] = now_ms()
                tmp = file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(json_dumps_compact(st))
                os.replace(tmp, file)
        except Exception:
            # 落盘失败下一轮全量扫描会校正
            pass

    def _scheduleEmptyDirPrune(self, strmPath):
        cfg = self.store.getConfig() or {}
        raw_mappings = _mget(cfg, "strm_mappings") or []
        roots = [_mget(m, "target_dir") for m in raw_mappings if _truthy(m) and _mget(m, "target_dir")]
        root = None
        for r in roots:
            try:
                rel = os.path.relpath(strmPath, r)
                if rel == ".":
                    rel = ""
                if rel and not rel.startswith("..") and not os.path.isabs(rel):
                    root = r
                    break
            except Exception:
                continue
        if not root:
            return
        store_dir = _store_dir(self.store)
        raw_upload = _mget(cfg, "upload_mappings") or []
        upload_sources = [
            _mget(m, "source") for m in raw_upload
            if _truthy(m) and _mget(m, "source")
        ]
        forbidden = [
            store_dir,
            os.path.normpath(os.path.join(store_dir, "..")),
            *roots,
            *upload_sources,
        ]

        def logger(lvl, msg):
            self.recordLog(msg, "WARN" if lvl == "WARN" else "INFO", "STRM")

        def ledger(directory):
            try:
                path = os.path.join(store_dir, "strm_pruned_dirs.ndjson")
                line = json_dumps_compact({
                    "at": iso_now(),
                    "dir": directory,
                    "by": strmPath,
                }) + "\n"
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except Exception:
                # 台账写失败忽略
                pass

        async def _run_prune():
            try:
                await pruneEmptyDirs(strmPath, {
                    "root": root,
                    "forbidden": forbidden,
                    "logger": logger,
                    "ledger": ledger,
                })
            except Exception:
                pass

        _spawn_coro(_run_prune())

    def watcherStatus(self):
        try:
            config = self.store.getConfig()
            # 常驻化后：running 反映 watcher 真实运行态；enabled 保留兼容字段（watch_enabled）。
            running_status = self._fileWatcher.status()
            running = _mget(running_status, "running")
            return ok({
                # enabled 与 running 同源：界面只可能看到真实状态，不会「显示监听中其实停着」
                "enabled": running,
                "running": running,
                "wanted": _truthy(_mget(config, "enabled")) and self._hasWatchableMappings(config),
                "has_mappings": self._hasWatchableMappings(config),
                "watch": running_status,
                "mapping_errors": _mget(running_status, "mapping_errors") or [],
                "risk": self._riskStatus(),
            })
        except Exception as err:
            print(f"读取文件监听状态失败：{_err_text(err)}", flush=True)
            return error(f"读取文件监听状态失败：{_err_text(err)}")

    # 协作取消：上传任务只响应安全检查点，不强杀正在执行的请求
    def taskCancel(self, payload=None):
        kind_raw = _mget(payload, "kind") if payload is not None else None
        kind = _s(kind_raw).strip()
        if kind and kind != "upload":
            return error("这类任务不能取消")
        wasRunning = self._uploadWorker.cancel()
        pending = self._uploadWorker.pending()
        if not wasRunning:
            return ok(
                {"cancelled": False, "active": False, "pending": pending},
                "当前没有正在执行的上传任务（队列已保留，如有）",
            )
        return ok(
            {"cancelled": True, "active": self._uploadWorker.active(), "pending": pending},
            "已请求当前上传任务在下一个安全检查点停止（其余队列保留）",
        )

    def uploadSweep(self, payload=None):
        try:
            config = self.store.getConfig()
            # 总开关由运行设置唯一权威；不再隐式开启（2026-09-18）。
            if not _truthy(_mget(config, "enabled")):
                return error("应用未启用，请在应用设置 → 运行设置开启「启用」后再上传")
            mappings = _mget(config, "upload_mappings") or []
            enabled = [
                m for m in mappings
                if _truthy(m) and isinstance(m, dict) and _mget(m, "enabled") is not False
            ]
            if not enabled:
                return error("没有已启用的配对")
            ids = []
            for mapping in enabled:
                mappingId = _s(_mget(mapping, "id")) or "default"
                ids.append(mappingId)
                self._uploadWorker.submit(mappingId)
            try:
                # 用户主动点了扫描上传 → 首次基线的「存量未上传」提示随之解除
                self._fileWatcher.confirmBaseline(ids)
            except Exception:
                pass
            self.recordLog(f"上传扫描已开始（{len(enabled)} 个配对加入）", "INFO", "UPLOAD")
            return ok({"queued": len(enabled)}, "上传扫描已开始")
        except Exception as err:
            print(f"开始上传扫描失败：{_err_text(err)}", flush=True)
            return error(f"开始上传扫描失败：{_err_text(err)}")

    async def _runUploadScanOnce(self, mappingId):
        config = self.store.getConfig()
        mapping = None
        for m in (_mget(config, "upload_mappings") or []):
            if (
                _truthy(m)
                and isinstance(m, dict)
                and _s(_mget(m, "id")) == mappingId
            ):
                mapping = m
                break
        if not _truthy(mapping):
            return f"配对不存在：{_js_str(mappingId)}"
        result = self._runUploadMapping(mapping, config)
        if inspect.isawaitable(result):
            result = await result
        return result
