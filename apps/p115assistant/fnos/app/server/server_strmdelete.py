"""STRM 联动删网盘（移植自 server.js 第 772-2929 行 StrmDeleteWatcher）。"""

from __future__ import annotations

import asyncio
import errno as _errno_mod
import inspect
import json
import math
import os
import re
import stat as _stat_mod
import threading
import time

try:
    from watchfiles import watch as _wf_watch
except Exception:  # 缺少事件库时退回 60 秒兜底扫描，不空转
    _wf_watch = None

from server_common import *

# 依赖模块（与 JS 名称保持一致，便于 1:1 对照）
from intent_ledger import (  # noqa: F401
    DeleteIntentLedger,
    STATE_DELETED,
    STATE_ABSENT,
    STATE_UNRESOLVED,
    STATE_FAILED,
    TERMINAL_STATES,
)
from rebuild_pending import RebuildPending  # noqa: F401
from retransfer_journal import RetransferJournal  # noqa: F401
from auto_delete_runs import (  # noqa: F401
    FILE_NAME as _AUTO_DELETE_RUNS_FILE_NAME,
    MAX_ITEMS as _AUTO_DELETE_RUNS_MAX_ITEMS,
    append as _auto_delete_runs_append,
    makeRun as _auto_delete_runs_makeRun,
    report as _auto_delete_runs_report,
)

try:
    from client import U115Client
except Exception:  # client.py 尚未生成时保持可导入
    U115Client = None

MAX_SAFE_INTEGER = 9007199254740991


# ── JS 语义辅助 ──────────────────────────────────────────────────────────────

def _truthy(v) -> bool:
    """近似 JS 真值：None/False/0/NaN/"" 为假，对象/数组（含空）为真。"""
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return not (v == 0 or v != v)
    if isinstance(v, str):
        return len(v) > 0
    return True


def _or_empty(v) -> str:
    """JS: value == null ? "" : String(value)（用于 `v || ""` 的常见写法）。"""
    if not _truthy(v):
        return ""
    return js_string(v)


def _parse_int_js(v):
    """近似 parseInt(v, 10)；解析不出返回 None（对应 JS 的 NaN）。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (v != v or math.isinf(v)):
            return None
        return int(v)
    s = str(v).lstrip()
    m = re.match(r"^[+-]?\d+", s)
    if not m:
        return None
    try:
        return int(m.group(0))
    except Exception:
        return None


def _int_or0(v) -> int:
    r = _parse_int_js(v)
    return r if r is not None else 0


def _err_message(err) -> str:
    msg = getattr(err, "message", None)
    if msg is None:
        msg = str(err) if err is not None else "null"
    return str(msg)


def _err_code_or_message(err) -> str:
    code = getattr(err, "code", None)
    if code:
        return str(code)
    eno = getattr(err, "errno", None)
    if isinstance(eno, int):
        name = _errno_mod.errorcode.get(eno)
        if name:
            return name
    return _err_message(err)


def _resolve_path(value) -> str:
    return os.path.abspath(str(value))


def _js_number_or_now(now):
    if isinstance(now, bool):
        return 1 if now else now_ms()
    if isinstance(now, (int, float)):
        return int(now) if _truthy(now) else now_ms()
    if isinstance(now, str):
        try:
            n = float(now)
            if n == n and n != 0:
                return int(n) if n.is_integer() else n
        except Exception:
            pass
    return now_ms()


def _enabled_of(eff):
    if isinstance(eff, dict):
        return eff.get("enabled")
    return getattr(eff, "enabled", None)


def _set_has(container, item) -> bool:
    if container is None:
        return False
    fn = getattr(container, "has", None)
    if callable(fn):
        try:
            return bool(fn(item))
        except Exception:
            pass
    try:
        return item in container
    except Exception:
        return False


def _set_size(container) -> int:
    if container is None:
        return 0
    size = getattr(container, "size", None)
    if isinstance(size, int) and not callable(size):
        return size
    try:
        return len(container)
    except Exception:
        return 0


def _maybe_call(obj, name, *args):
    fn = getattr(obj, name, None)
    if fn is None:
        return None
    return fn(*args)


def _safe_call_optional(obj, name, *args):
    try:
        return _maybe_call(obj, name, *args)
    except Exception:
        return None


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


def _as_list(value):
    return list(value) if isinstance(value, (list, tuple)) else []


class _StatInfo:
    __slots__ = ("_st", "dev", "ino", "size", "mtimeMs")

    def __init__(self, st):
        self._st = st
        self.dev = st.st_dev
        self.ino = st.st_ino
        self.size = st.st_size
        self.mtimeMs = st.st_mtime * 1000.0

    def isDirectory(self) -> bool:
        return _stat_mod.S_ISDIR(self._st.st_mode)


def _stat_sync(path: str) -> _StatInfo:
    return _StatInfo(os.stat(path))


def _list_dir_entries(dir_path: str):
    out = []
    with os.scandir(dir_path) as it:
        for entry in it:
            try:
                is_symlink = entry.is_symlink()
                is_dir = False if is_symlink else entry.is_dir(follow_symlinks=False)
                is_file = False if is_symlink else entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            out.append({
                "name": entry.name,
                "isSymbolicLink": is_symlink,
                "isDirectory": is_dir,
                "isFile": is_file,
                "path": entry.path,
            })
    return out


def _snapshot_dir_files(dir_path, known=None):
    """读取目录下 .strm 文件快照：name -> (size, mtime_ns, ino)。

    目录 mtime 和子项数都没变时直接复用上次快照，省掉逐文件 stat；
    这样 852 个监听目录每轮只做一次目录读取，而不是几千次文件 stat。
    """
    with os.scandir(dir_path) as it:
        entries = [entry for entry in it if entry.name and not entry.name.startswith(".")]
    try:
        st = os.stat(dir_path)
        fp = (st.st_mtime_ns, len(entries))
    except OSError:
        fp = None
    if known is not None and fp is not None and known.get("fp") == fp:
        return fp, known.get("files") or {}
    out = {}
    for entry in entries:
        try:
            if entry.is_symlink():
                continue
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        if not entry.name.lower().endswith(".strm"):
            continue
        try:
            st = os.stat(entry.path)
            out[entry.name] = (st.st_size, st.st_mtime_ns, st.st_ino)
        except OSError:
            continue
    return fp, out


class _RootWatchHandle:
    """根目录监听句柄（兼容旧 watcher.close() 语义）。"""

    def __init__(self, watcher, root, info):
        self._watcher = watcher
        self._root = root
        self._info = info
        self._closed = False
        self._lock = threading.Lock()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._watcher.unregister(self._root, self)


class _RootEventWatcher:
    """单个后台线程递归监听输出根目录；文件系统没有变化时不读目录。

    只在真正发生文件/目录事件时才把路径交给 owner 处理；inotify 不可用
    时启用 60 秒兜底检查，绝不空转轮询。
    """

    WATCH_DEBOUNCE_MS = 200

    def __init__(self, owner):
        self._owner = owner
        self._lock = threading.Lock()
        self._roots = {}  # root -> {"info", "handle"}
        self._stop = threading.Event()
        self._gen = 0
        self._watch_stop = None
        self._thread = None
        self._failed = False

    def sync(self, roots):
        """批量替换监听根；只有根目录集合真的变化时才重建监听。"""
        desired = dict(roots or {})
        with self._lock:
            old = set(self._roots)
            new = set(desired)
            if old == new:
                for root, info in desired.items():
                    if root in self._roots:
                        self._roots[root]["info"] = info
                return
            self._roots = {
                root: {"info": info, "handle": _RootWatchHandle(self, root, info)}
                for root, info in desired.items()
            }
            self._gen += 1
        self._ensure_started()
        if self._watch_stop is not None:
            self._watch_stop.set()

    def unregister(self, root, handle=None):
        with self._lock:
            cur = self._roots.get(root)
            if cur is not None and (handle is None or cur.get("handle") is handle):
                self._roots.pop(root, None)
                self._gen += 1
        if self._watch_stop is not None:
            self._watch_stop.set()

    def active_count(self):
        with self._lock:
            return len(self._roots)

    def _ensure_started(self):
        with self._lock:
            if self._stop.is_set():
                self._stop.clear()
            t = self._thread
            if t is not None and t.is_alive():
                return
            t = threading.Thread(target=self._run, daemon=True, name="strm-event-watch")
            self._thread = t
            t.start()

    def stop(self):
        self._stop.set()
        with self._lock:
            self._gen += 1
        if self._watch_stop is not None:
            self._watch_stop.set()
        with self._lock:
            t = self._thread
            self._thread = None
            self._roots.clear()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=1.0)
            except Exception:
                pass

    def _onFailure(self, reason):
        self._failed = True
        try:
            self._owner._logWatchErrorThrottled(
                "<watcher>",
                f"[STRM] 文件系统事件监听不可用：{reason}；已启用兜底检查",
            )
            self._owner._activateFallback(reason)
        except Exception:
            pass

    def _run(self):
        if _wf_watch is None:
            self._onFailure("缺少文件事件库")
            while not self._stop.wait(60.0):
                pass
            return
        while not self._stop.is_set():
            with self._lock:
                gen = self._gen
                roots = [(root, entry["info"]) for root, entry in self._roots.items() if os.path.isdir(root)]
            if not roots:
                self._stop.wait(1.0)
                continue
            was_failed = self._failed
            self._failed = False
            if was_failed:
                try:
                    self._owner._deactivateFallback()
                except Exception:
                    pass
            wf_stop = threading.Event()
            self._watch_stop = wf_stop
            try:
                for changes in _wf_watch(
                    *[root for root, _ in roots],
                    recursive=True,
                    watch_filter=None,
                    debounce=self.WATCH_DEBOUNCE_MS,
                    stop_event=wf_stop,
                    force_polling=False,
                    raise_interrupt=False,
                ):
                    if self._stop.is_set() or self._gen != gen:
                        break
                    with self._lock:
                        current = [(root, entry["info"]) for root, entry in self._roots.items()]
                    for change, rawPath in changes:
                        try:
                            path = os.path.abspath(rawPath)
                        except Exception:
                            continue
                        matched = None
                        for root, info in current:
                            if pathWithinDirectory(root, path):
                                if matched is None or len(root) > len(matched[0]):
                                    matched = (root, info)
                        if matched is None:
                            continue
                        try:
                            kind = str(getattr(change, "name", change)).lower()
                            self._owner._dispatch_watch_event(matched[0], matched[1], kind, path)
                        except Exception:
                            pass
                if not self._stop.is_set() and self._gen == gen:
                    self._onFailure("事件监听意外结束")
            except Exception as err:  # noqa: BLE001
                self._onFailure(_err_message(err))
            finally:
                self._watch_stop = None
                wf_stop.set()
            if self._stop.is_set():
                return
            if self._gen != gen:
                continue
            self._stop.wait(5.0)


class StrmDeleteWatcher:
    def __init__(self, server):
        self._server = server
        self._timer = None
        self._running = False
        self._intervalMs = STRM_DELETE_DEFAULT_SECONDS * 1000
        self._snapshot = None
        self._tombstones = None
        self._execOwner = ""
        self._lastTickAt = 0
        self._lastResult = ""
        self._inflightPickcodes = set()
        self._deletedThisTick = set()
        self._runAcc = None
        self._runSeen = {}
        self._watchTargets = {}
        self._watchTimers = {}
        self._poller = None
        self._watchErrLogAt = {}
        self._selfUnlinks = {}
        self._selfCleaned = {}
        self._unresolvedLogged = set()
        self._baselineAt = 0
        self._lastResetReason = ""
        self._lastBaselineReset = None
        self._rootIdentities = {}
        self._rootGuardWarnAt = {}
        self._breaker = {}
        self._rootDrainTimers = {}
        self._guardDegraded = 0
        self._reconcileTimer = None
        self._fallbackTimer = None
        self._fallbackActive = False

    def _probe(self, name):
        try:
            fn = getattr(self._server, "_probe", None)
            if callable(fn):
                fn(name)
        except Exception:
            pass

    def _store_dir(self):
        try:
            store = getattr(self._server, "store", None)
        except Exception:
            store = None
        if isinstance(store, dict):
            return store.get("dir") or store.get("_dir") or None
        if store is None:
            return None
        try:
            d = getattr(store, "dir", None)
            if d:
                return d
        except Exception:
            pass
        try:
            return getattr(store, "_dir", None) or None
        except Exception:
            return None

    def _dataFile(self, name):
        d = self._store_dir()
        return os.path.join(d, name) if d else None

    def _snapshotPath(self):
        return self._dataFile("strm_watch_snapshot.json")

    def _tombstonePath(self):
        return self._dataFile("strm_delete_tombstones.json")

    def _baselineFilePath(self):
        return self._dataFile("strm_delete_baseline.json")

    def _loadBaseline(self):
        if self._baselineAt > 0:
            return self._baselineAt
        file = self._baselineFilePath()
        if not file:
            return self._baselineAt
        try:
            with open(file, "r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            at = _parse_int_js(parsed.get("baseline_at")) if isinstance(parsed, dict) else None
            if at is not None and at > 0:
                self._baselineAt = at
            if not self._lastBaselineReset and isinstance(parsed, dict) and _truthy(parsed.get("baseline_at")):
                self._lastBaselineReset = {
                    "at": at if at is not None else 0,
                    "reason": _or_empty(parsed.get("reason")),
                    "dropped_snapshot": _int_or0(parsed.get("dropped_snapshot")),
                    "disarmed_tombstones": _int_or0(parsed.get("disarmed_tombstones")),
                    "kept_watch_tombstones": _int_or0(parsed.get("kept_watch_tombstones")),
                }
        except Exception:
            self._probe("baseline_load")
        return self._baselineAt

    def _saveJsonAtomic(self, file, payload, label):
        if not file:
            return
        tmp_path = ""
        try:
            tmp = f"{file}.tmp"
            tmp_path = tmp
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            os.replace(tmp, file)
            tmp_path = ""
        except Exception as err:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    self._probe("tmp_cleanup")
            print(f"[STRM] {label}{_err_message(err)}", flush=True)

    def _saveBaseline(self, payload):
        self._saveJsonAtomic(self._baselineFilePath(), payload, "联动删网盘基准保存失败：")

    def resetBaseline(self, reason):
        why = _or_empty(reason) or "start"
        now = now_ms()
        snapshot = self._ensureSnapshot()
        droppedSnapshot = 0
        for filePath in list(snapshot.keys()):
            exists = False
            try:
                exists = os.path.exists(filePath)
            except Exception:
                exists = False
            if not exists:
                del snapshot[filePath]
                droppedSnapshot += 1
        self._saveSnapshot()
        tombstones = self._ensureTombstones()
        disarmed = 0
        kept = 0
        for key, tombstone in list(tombstones.items()):
            if not isinstance(tombstone, dict):
                continue
            fromWatch = tombstone.get("origin") == "watch"
            if why == "enable" or not fromWatch:
                if tombstone.get("armed") is not False:
                    tombstone["armed"] = False
                    tombstone["disarmed_at"] = now
                    tombstone["disarmed_reason"] = why
                    disarmed += 1
            elif tombstone.get("armed") is not False:
                kept += 1
            if not tombstone.get("baseline_at"):
                tombstone["baseline_at"] = now
            _ = key
        self._saveTombstones()
        self._baselineAt = now
        self._lastResetReason = why
        self._rootIdentities.clear()
        self._rootGuardWarnAt.clear()
        self._breaker.clear()
        self._selfCleaned.clear()
        self._saveBaseline({
            "baseline_at": now,
            "reason": why,
            "dropped_snapshot": droppedSnapshot,
            "disarmed_tombstones": disarmed,
            "kept_watch_tombstones": kept,
            "updated_at": now,
        })
        if droppedSnapshot or disarmed:
            print(
                f"[STRM] 联动删网盘基准已重置（{why}）：丢弃 {droppedSnapshot} 条历史差异快照，"
                f"冻结 {disarmed} 条历史删除意图（不执行，需手动确认）",
                flush=True,
            )
        else:
            print(f"[STRM] 联动删网盘基准已重置（{why}），无历史差异需要冻结", flush=True)
        self._lastBaselineReset = {
            "at": now,
            "reason": why,
            "dropped_snapshot": droppedSnapshot,
            "disarmed_tombstones": disarmed,
            "kept_watch_tombstones": kept,
        }
        return {"baseline_at": now, "dropped_snapshot": droppedSnapshot, "disarmed": disarmed}

    def _ensureSnapshot(self):
        if self._snapshot is not None:
            return self._snapshot
        tPerf = now_ms() if PERF.get("on") else 0
        self._snapshot = {}
        file = self._snapshotPath()
        if not file:
            return self._snapshot
        try:
            with open(file, "r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, dict):
                self._snapshot = parsed
        except Exception:
            self._probe("snapshot_load")
        if tPerf:
            perfAdd("snapReadMs", "snapReadN", tPerf)
        return self._snapshot

    def updateSnapshotIdentity(self, filePath, identity):
        try:
            snapshot = self._ensureSnapshot()
            key = ""
            try:
                key = _resolve_path(_or_empty(filePath))
            except Exception:
                key = ""
            if not key:
                return False
            entry = snapshot.get(key)
            if not isinstance(entry, dict):
                return False
            info = identity if isinstance(identity, dict) else {}
            if _truthy(info.get("pickcode")):
                entry["pickcode"] = _or_empty(info.get("pickcode"))
            if _truthy(info.get("name")):
                entry["name"] = _or_empty(info.get("name"))
            if _truthy(info.get("cloud_dir")):
                entry["cloud_dir"] = _or_empty(info.get("cloud_dir"))
            if _truthy(info.get("cloud_path")):
                entry["cloud_path"] = _or_empty(info.get("cloud_path"))
            if _truthy(info.get("source_cid")):
                entry["source_cid"] = _or_empty(info.get("source_cid"))
            size = _int_or0(info.get("size"))
            if size > 0:
                entry["size"] = size
            entry["seen_at"] = now_ms()
            entry["identity_synced_at"] = now_ms()
            self._saveSnapshot()
            return True
        except Exception:
            return False

    def _saveSnapshot(self):
        file = self._snapshotPath()
        if not file:
            return
        tPerf = now_ms() if PERF.get("on") else 0
        try:
            self._saveJsonAtomic(
                file, self._snapshot if self._snapshot else {}, "联动删网盘快照保存失败："
            )
        finally:
            if tPerf:
                perfAdd("snapWriteMs", "snapWriteN", tPerf)

    def _ensureTombstones(self):
        if self._tombstones is not None:
            return self._tombstones
        self._tombstones = {}
        file = self._tombstonePath()
        if not file:
            return self._tombstones
        try:
            with open(file, "r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, dict):
                self._tombstones = parsed
        except Exception:
            self._probe("tombstone_load")
        return self._tombstones

    def tombstonesSnapshot(self):
        return dict(self._ensureTombstones())

    def _saveTombstones(self):
        file = self._tombstonePath()
        if not file:
            return
        self._saveJsonAtomic(
            file, self._tombstones if self._tombstones else {}, "联动删网盘的待删除记录保存失败："
        )

    def _intervalSeconds(self, config=None):
        cfg = config if _truthy(config) else self._server.store.getConfig()
        raw = _parse_int_js(cfg.get("strm_delete_poll_seconds") if isinstance(cfg, dict) else None)
        if raw is None:
            return STRM_DELETE_DEFAULT_SECONDS
        return min(STRM_DELETE_MAX_SECONDS, max(STRM_DELETE_MIN_SECONDS, raw))

    # ── 墓碑条目 ──

    def _pickEntry(self, source):
        entry = source if isinstance(source, dict) else {}
        out = {
            "mapping_id": _or_empty(entry.get("mapping_id")),
            "name": _or_empty(entry.get("name")),
            "pickcode": _or_empty(entry.get("pickcode")),
            "cloud_dir": _or_empty(entry.get("cloud_dir")),
            "cloud_path": _or_empty(entry.get("cloud_path")),
            "source_cid": _or_empty(entry.get("source_cid")),
            "target_dir": _or_empty(entry.get("target_dir")),
        }
        if entry.get("dup_exact") is True:
            out["dup_exact"] = True
        return out

    def tombstoneFor(self, filePath):
        if not filePath:
            return None
        key = _resolve_path(_or_empty(filePath))
        tombstones = self._ensureTombstones()
        val = tombstones.get(key)
        return val if _truthy(val) else None

    def _addTombstone(self, filePath, entry, options=None):
        key = _resolve_path(_or_empty(filePath))
        opts = options if isinstance(options, dict) else {}
        if not _truthy(opts.get("explicit")) and self._server._isRebuildPending(key):
            print(f"[STRM] 待重建中，忽略自动删除推断：{os.path.basename(key)}", flush=True)
            return None
        tombstones = self._ensureTombstones()
        existing = tombstones.get(key)
        if isinstance(existing, dict):
            existing.update(self._pickEntry(entry))
            existing["path"] = key
            if not existing.get("ts"):
                existing["ts"] = now_ms()
            if not existing.get("origin"):
                existing["origin"] = _or_empty(opts.get("origin")) or "watch"
            if not existing.get("baseline_at"):
                existing["baseline_at"] = self._loadBaseline() or now_ms()
            return existing
        tombstone = self._pickEntry(entry)
        tombstone["path"] = key
        tombstone["ts"] = now_ms()
        origin = _or_empty(opts.get("origin")) or "watch"
        tombstone["state"] = _or_empty(opts.get("state")) or (
            "pending_confirm" if origin == "snapshot" else "pending"
        )
        tombstone["attempts"] = _int_or0(opts.get("attempts"))
        tombstone["origin"] = origin
        tombstone["armed"] = False if origin == "snapshot" else (opts.get("armed") is not False)
        tombstone["baseline_at"] = self._loadBaseline() or now_ms()
        tombstones[key] = tombstone
        self._saveTombstones()
        self._server._dualWriteProjection(filePath, "missing", {
            "reason": "扫描发现本地文件消失，等你处理" if origin == "snapshot" else "本地文件消失，等你处理",
            "identity": entry if _truthy(entry) else {},
        })
        return tombstone

    def _isPendingConfirm(self, tombstone):
        if not isinstance(tombstone, dict):
            return False
        if tombstone.get("state") == "pending_confirm":
            return True
        return tombstone.get("origin") == "snapshot" and tombstone.get("state") != "failed"

    def _deleteTombstone(self, key):
        tombstones = self._ensureTombstones()
        if key in tombstones:
            del tombstones[key]
            self._saveTombstones()

    def _lookupTrackedEntry(self, filePath):
        snapshot = self._ensureSnapshot()
        if filePath in snapshot and _truthy(snapshot.get(filePath)):
            return self._pickEntry(snapshot[filePath])
        try:
            records = self._server._getStrmRecords()
            values = records.values() if isinstance(records, dict) else []
            for record in values:
                if isinstance(record, dict) and _or_empty(record.get("path")) == filePath:
                    return self._pickEntry(record)
        except Exception:
            _safe_call_optional(
                self._server, "_skipTrace",
                "REVERSE", "查记录", "", "S_LEDGER_LOOKUP", "记录暂不可读，按未跟踪处理",
            )
        return None

    # ── 目录事件监听 ──

    def _enabledTargetDirs(self, config):
        mappings = (
            config.get("strm_mappings")
            if isinstance(config, dict) and isinstance(config.get("strm_mappings"), list)
            else []
        )
        dirs = []
        seen = set()
        for mapping in mappings:
            if not isinstance(mapping, dict) or mapping.get("enabled") is False:
                continue
            raw = _or_empty(mapping.get("target_dir")).strip()
            if not raw:
                continue
            try:
                dir_path = _resolve_path(raw)
            except Exception:
                continue
            if dir_path in seen:
                continue
            seen.add(dir_path)
            dirs.append(dir_path)
        return dirs

    def _mappingIdsInConfig(self, config):
        return mappingIdsInConfig(config)

    def _collectScanRoots(self, config, records):
        mappings = (
            config.get("strm_mappings")
            if isinstance(config, dict) and isinstance(config.get("strm_mappings"), list)
            else []
        )
        byId = {}
        for mapping in mappings:
            if not isinstance(mapping, dict) or mapping.get("enabled") is False:
                continue
            mid = _or_empty(mapping.get("id"))
            if mid:
                byId[mid] = mapping
        roots = {}

        def add(rawDir, mapping, mappingId):
            raw = _or_empty(rawDir).strip()
            if not raw:
                return
            try:
                dir_path = _resolve_path(raw)
            except Exception:
                return
            existing = roots.get(dir_path)
            if existing is not None:
                if existing.get("mapping") is None and _truthy(mapping):
                    existing["mapping"] = mapping
                    existing["mappingId"] = _or_empty(mappingId) or _or_empty(existing.get("mappingId"))
                return
            roots[dir_path] = {
                "dir": dir_path,
                "mapping": mapping if _truthy(mapping) else None,
                "mappingId": _or_empty(mappingId),
            }

        for mapping in mappings:
            if not isinstance(mapping, dict) or mapping.get("enabled") is False:
                continue
            add(
                mapping.get("target_dir") or mapping.get("targetDir"),
                mapping,
                _or_empty(mapping.get("id")),
            )
        knownIds = self._mappingIdsInConfig(config)
        values = list(records.values()) if isinstance(records, dict) else []
        for record in values:
            if not isinstance(record, dict):
                continue
            mappingId = _or_empty(record.get("mapping_id"))
            if mappingId and mappingId not in knownIds:
                continue
            add(record.get("target_dir"), byId.get(mappingId), mappingId)
        return list(roots.values())

    # ── 1.6.3 输出根守卫 + 事件级熔断 ──

    def _rememberRootIdentities(self, roots):
        live = set()
        for raw in roots or []:
            try:
                root = _resolve_path(_or_empty(raw))
            except Exception:
                continue
            if not root:
                continue
            live.add(root)
            if root in self._rootIdentities:
                continue
            try:
                st = _stat_sync(root)
            except Exception:
                continue
            if not st.isDirectory():
                continue
            try:
                real = os.path.realpath(root)
            except Exception:
                real = root
            self._rootIdentities[root] = {
                "dev": st.dev, "ino": st.ino, "real": real, "captured_at": now_ms(),
            }
        for root in list(self._rootIdentities.keys()):
            if root not in live:
                self._rootIdentities.pop(root, None)
        for key in list(self._rootGuardWarnAt.keys()):
            if key.split("\u0000")[-1] not in live:
                self._rootGuardWarnAt.pop(key, None)
        for root in list(self._breaker.keys()):
            if root not in live:
                self._breaker.pop(root, None)

    def _ownerRootFor(self, filePath):
        try:
            config = self._server.store.getConfig()
        except Exception:
            return ""
        best = ""
        for dir_path in self._enabledTargetDirs(config):
            if not pathWithinDirectory(dir_path, filePath):
                continue
            if len(dir_path) > len(best):
                best = dir_path
        return best

    def _verifyOutputRoot(self, root):
        key = _or_empty(root)
        if not key:
            return {"ok": False, "reason": "不属于任何启用的 STRM 输出根"}
        try:
            st = _stat_sync(key)
        except Exception as err:
            return {"ok": False, "reason": f"输出根不可访问（{_err_code_or_message(err)}）"}
        if not st.isDirectory():
            return {"ok": False, "reason": "输出根已不是目录（挂载点被替换）"}
        base = self._rootIdentities.get(key)
        if not base:
            return {"ok": False, "reason": "输出根缺少身份基线（未能可信观测到原始目录）"}
        if st.dev != base.get("dev") or st.ino != base.get("ino"):
            return {
                "ok": False,
                "reason": f"输出根身份已变化（dev:ino {base.get('dev')}:{base.get('ino')} → {st.dev}:{st.ino}）",
            }
        real = ""
        try:
            real = os.path.realpath(key)
        except Exception:
            return {"ok": False, "reason": "输出根无法解析真实路径（软链已断开）"}
        if base.get("real") and real != base.get("real"):
            return {"ok": False, "reason": f"输出根真实路径已变化（{base.get('real')} → {real}）"}
        try:
            with os.scandir(key) as it:
                next(it, None)
        except Exception as err:
            return {"ok": False, "reason": f"输出根不可读（{_err_code_or_message(err)}）"}
        return {"ok": True, "reason": ""}

    def _breakerActive(self, root, now=None):
        key = _or_empty(root)
        if not key:
            return True
        at = _js_number_or_now(now)
        state = self._breaker.get(key)
        return bool(
            state and _truthy(state.get("tripped_at")) and at - state["tripped_at"] < STRM_BREAKER_WINDOW_MS
        )

    def _freezeBatchForRoot(self, root, reason, now):
        key = _or_empty(root)
        if not key:
            return 0
        tombstones = self._ensureTombstones()
        windowStart = now - STRM_BREAKER_WINDOW_MS
        frozen = 0
        for pathKey, tombstone in list(tombstones.items()):
            if not isinstance(tombstone, dict):
                continue
            if tombstone.get("origin") != "watch":
                continue
            if tombstone.get("state") in ("failed", "pending_confirm"):
                continue
            if _truthy(tombstone.get("confirmed_at")):
                continue
            ts = _int_or0(tombstone.get("ts"))
            if ts < windowStart:
                continue
            if not pathWithinDirectory(key, pathKey):
                continue
            tombstone["state"] = "pending_confirm"
            tombstone["armed"] = False
            tombstone["guard_reason"] = _or_empty(reason)
            tombstone["guard_source"] = "watch-breaker"
            tombstone["guard_at"] = now
            tombstone["batch_cooled"] = True
            frozen += 1
        if frozen:
            self._guardDegraded += frozen
            self._saveTombstones()
        return frozen

    def _breakerTripped(self, root, now=None):
        key = _or_empty(root)
        if not key:
            return True
        at = _js_number_or_now(now)
        if self._breakerActive(key, at):
            return True
        state = self._breaker.get(key)
        if state is None:
            state = {"hits": [], "tripped_at": 0}
            self._breaker[key] = state
        state["hits"] = [ts for ts in state.get("hits", []) if at - ts < STRM_BREAKER_WINDOW_MS]
        state["hits"].append(at)
        if len(state["hits"]) > STRM_BREAKER_MAX_EVENTS:
            state["tripped_at"] = at
            windowSec = js_string(STRM_BREAKER_WINDOW_MS / 1000)
            reason = (
                f"批量冷却：同目录 {windowSec}s 内 {len(state['hits'])} 个 .strm 失效"
                f"（阈值 {STRM_BREAKER_MAX_EVENTS}）"
            )
            frozen = self._freezeBatchForRoot(key, reason, at)
            print(
                f"[STRM] 联动删网盘熔断：{key} 在 {windowSec}s 内出现 "
                f"{len(state['hits'])} 次疑似失效（阈值 {STRM_BREAKER_MAX_EVENTS}），"
                f"已停止自动删除并冻结 {frozen} 条等你决定",
                flush=True,
            )
            self._server.recordLog(
                f"联动删网盘暂停：{os.path.basename(key)} 短时间内 {len(state['hits'])} 个 .strm 失效，"
                f"已冻结 {frozen} 条待人工确认（网盘未改动）",
                "WARN", "STRM",
            )
            return True
        return False

    def _deferTombstone(self, tombstone, filePath, reason, source, ownerRoot):
        self._noteAutoDelete("pending", filePath, "guard:" + (_or_empty(source) or "defer"), reason)
        tombstone["state"] = "pending_confirm"
        tombstone["armed"] = False
        tombstone["guard_reason"] = _or_empty(reason)
        tombstone["guard_source"] = _or_empty(source)
        tombstone["guard_at"] = now_ms()
        self._saveTombstones()
        self._server._markDeleteIntent(filePath, "pending", {
            "source": _or_empty(source),
            "last_error": _or_empty(reason),
        })
        self._guardDegraded += 1
        warnKey = f"{_or_empty(source)}\u0000{_or_empty(ownerRoot)}"
        now = now_ms()
        if now - (self._rootGuardWarnAt.get(warnKey) or 0) >= STRM_ROOT_GUARD_LOG_MS:
            self._rootGuardWarnAt[warnKey] = now
            print(
                f"[STRM] 联动删网盘已拦截（{source}）：{reason} → 不删网盘，转人工确认",
                flush=True,
            )
            self._server.recordLog(
                f"联动删网盘已拦截：{os.path.basename(filePath)}（{reason}）；网盘未改动，已放进「等你决定」列表",
                "WARN", "STRM",
            )
        return "guard_blocked"

    def _degradeToConfirm(self, filePath, entry, reason, source):
        self._guardDegraded += 1
        tombstone = self._addTombstone(filePath, entry, {
            "origin": "watch",
            "armed": False,
            "state": "pending_confirm",
        })
        if not tombstone:
            return "rebuild_pending"
        tombstone["guard_reason"] = _or_empty(reason)
        tombstone["guard_source"] = _or_empty(source) or "watch-guard"
        tombstone["guard_at"] = now_ms()
        tombstone["origin"] = "watch"
        tombstone["state"] = "pending_confirm"
        tombstone["armed"] = False
        self._saveTombstones()
        self._server._markDeleteIntent(filePath, "pending", {
            "source": _or_empty(source) or "watch-guard",
            "last_error": _or_empty(reason),
        })
        self._removeEntry(filePath)
        warnKey = f"{_or_empty(source) or 'watch-guard'}\u0000{self._ownerRootFor(filePath) or ''}"
        now = now_ms()
        last = self._rootGuardWarnAt.get(warnKey) or 0
        if now - last >= STRM_ROOT_GUARD_LOG_MS:
            self._rootGuardWarnAt[warnKey] = now
            print(
                f"[STRM] 联动删网盘已拦截（{_or_empty(source) or 'watch-guard'}）：{reason} → 不删网盘，转人工确认",
                flush=True,
            )
            self._server.recordLog(
                f"联动删网盘已拦截：{os.path.basename(filePath)}（{reason}）；网盘未改动，已放进「等你决定」列表",
                "WARN", "STRM",
            )
        return tombstone

    async def _scanStrmRoot(self, rootInfo, recordsByPath, snapshot, diskPaths, scannedDirs):
        lastYieldAt = now_ms()

        async def yieldIfDue():
            nonlocal lastYieldAt
            if now_ms() - lastYieldAt < 25:
                return
            lastYieldAt = now_ms()
            await asyncio.sleep(0)

        root = rootInfo.get("dir")
        mapping = rootInfo.get("mapping")
        sourceBase = (
            _or_empty(mapping.get("source_path")) or _or_empty(mapping.get("source_name"))
            if isinstance(mapping, dict)
            else ""
        ).replace("\\", "/")
        if sourceBase != "/":
            sourceBase = re.sub(r"/+$", "", sourceBase)
        sourceCid = (
            (_or_empty(mapping.get("source_cid")) or _or_empty(mapping.get("sourceCid")))
            if isinstance(mapping, dict)
            else ""
        )
        defaultMappingId = _or_empty(rootInfo.get("mappingId")) or (
            _or_empty(mapping.get("id")) if isinstance(mapping, dict) else ""
        )
        stack = [root]
        while stack:
            dir_path = stack.pop()
            await yieldIfDue()
            try:
                entries = await asyncio.to_thread(_list_dir_entries, dir_path)
            except Exception:
                continue
            scannedDirs.add(dir_path)
            for entry in entries:
                name = entry.get("name")
                if not name:
                    continue
                fullPath = os.path.join(dir_path, name)
                if entry.get("isSymbolicLink"):
                    continue
                if entry.get("isDirectory"):
                    stack.append(fullPath)
                    continue
                if not entry.get("isFile"):
                    continue
                await yieldIfDue()
                lower = name.lower()
                if not lower.endswith(".strm") or lower.endswith(".tmp"):
                    continue
                diskPaths.add(fullPath)
                st = None
                try:
                    st = await asyncio.to_thread(_stat_sync, fullPath)
                except Exception:
                    st = None
                previous = snapshot.get(fullPath)
                record = recordsByPath.get(fullPath)
                coords = None
                mappingId = defaultMappingId
                if isinstance(record, dict):
                    mappingId = _or_empty(record.get("mapping_id")) or defaultMappingId
                    coords = {
                        "pickcode": _or_empty(record.get("pickcode")),
                        "name": _or_empty(record.get("name")),
                        "cloud_dir": _or_empty(record.get("cloud_dir")),
                        "cloud_path": _or_empty(record.get("cloud_path")),
                        "source_cid": _or_empty(record.get("source_cid")),
                    }
                if not coords or (not coords.get("pickcode") and not coords.get("name")):
                    text = ""
                    try:
                        text = await asyncio.to_thread(read_text_file, fullPath, "")
                    except Exception:
                        text = ""
                    parsed = parseStrmCoordinates(text or "")
                    if parsed:
                        relPath = os.path.relpath(fullPath, root).replace(os.sep, "/")
                        relDir = posixDirname(relPath)
                        cloudDir = ""
                        if sourceBase:
                            if not relDir:
                                cloudDir = sourceBase
                            elif sourceBase == "/":
                                cloudDir = f"/{relDir}"
                            else:
                                cloudDir = f"{sourceBase}/{relDir}"
                        coords = {
                            "pickcode": parsed.get("pickcode"),
                            "name": parsed.get("name"),
                            "cloud_dir": cloudDir,
                            "cloud_path": (
                                (f"/{parsed.get('name')}" if cloudDir == "/" else f"{cloudDir}/{parsed.get('name')}")
                                if cloudDir and parsed.get("name")
                                else ""
                            ),
                            "source_cid": sourceCid,
                        }
                if not coords or (not coords.get("pickcode") and not coords.get("name")):
                    snapshot[fullPath] = {
                        "path": fullPath,
                        "mapping_id": mappingId,
                        "name": "",
                        "pickcode": "",
                        "cloud_dir": "",
                        "cloud_path": "",
                        "source_cid": _or_empty(sourceCid),
                        "target_dir": _or_empty(
                            (record.get("target_dir") if isinstance(record, dict) else None) or root
                        ),
                        "unresolved": True,
                        "size": st.size if st else 0,
                        "mtime": st.mtimeMs if st else 0,
                        "first_seen": (
                            previous.get("first_seen")
                            if isinstance(previous, dict) and _truthy(previous.get("first_seen"))
                            else now_ms()
                        ),
                        "seen_at": now_ms(),
                    }
                    if fullPath not in self._unresolvedLogged:
                        self._unresolvedLogged.add(fullPath)
                        self._server._noteResolveFailure(
                            fullPath, "scan_no_coords",
                            {"detail": "无记录且内容缺 pickcode/file_name"}, "scan",
                        )
                    continue
                self._unresolvedLogged.discard(fullPath)
                snapshot[fullPath] = {
                    "path": fullPath,
                    "mapping_id": mappingId,
                    "name": _or_empty(coords.get("name")),
                    "pickcode": _or_empty(coords.get("pickcode")),
                    "cloud_dir": _or_empty(coords.get("cloud_dir")),
                    "cloud_path": _or_empty(coords.get("cloud_path")),
                    "source_cid": _or_empty(coords.get("source_cid")) or _or_empty(sourceCid),
                    "target_dir": _or_empty(
                        (record.get("target_dir") if isinstance(record, dict) else None) or root
                    ),
                    "size": st.size if st else 0,
                    "mtime": st.mtimeMs if st else 0,
                    "first_seen": (
                        previous.get("first_seen")
                        if isinstance(previous, dict) and _truthy(previous.get("first_seen"))
                        else now_ms()
                    ),
                    "seen_at": now_ms(),
                }

    def _deletionCovered(self, filePath, roots, scannedDirs):
        under = False
        for info in roots:
            if pathWithinDirectory(info.get("dir"), filePath):
                under = True
                break
        if not under:
            return False
        dir_path = os.path.dirname(filePath)
        for _ in range(64):
            exists = False
            try:
                exists = os.path.exists(dir_path)
            except Exception:
                exists = False
            if exists:
                return dir_path in scannedDirs
            up = os.path.dirname(dir_path)
            if up == dir_path:
                return False
            dir_path = up
        return False

    def _listWatchDirs(self, roots):
        dirs = []
        seen = set()
        stack = []
        for root in roots:
            if not root or root in seen:
                continue
            seen.add(root)
            stack.append(root)
        while stack and len(dirs) < STRM_WATCH_MAX_DIRS:
            dir_path = stack.pop()
            dirs.append(dir_path)
            try:
                entries = _list_dir_entries(dir_path)
            except Exception:
                continue
            children = []
            for entry in entries:
                name = entry.get("name")
                if not name:
                    continue
                if entry.get("isSymbolicLink"):
                    continue
                if not entry.get("isDirectory"):
                    continue
                children.append(os.path.join(dir_path, name))
            children.sort()
            for i in range(len(children) - 1, -1, -1):
                child = children[i]
                if child in seen:
                    continue
                seen.add(child)
                stack.append(child)
        if len(dirs) >= STRM_WATCH_MAX_DIRS:
            print(
                f"[STRM] 联动删网盘：监听目录超过 {STRM_WATCH_MAX_DIRS} 个，仅监听前 {STRM_WATCH_MAX_DIRS} 个（其余靠轮询兜底）",
                flush=True,
            )
        return dirs[:STRM_WATCH_MAX_DIRS]

    def syncWatchTargets(self):
        """只按配置/记录求根目录，不再枚举磁盘目录树。"""
        if not self._running:
            return
        try:
            config = self._server.store.getConfig()
        except Exception:
            return
        if config.get("strm_reverse_delete") is True:
            try:
                records = self._server._getStrmRecords()
            except Exception:
                records = {}
            roots = [r.get("dir") for r in self._collectScanRoots(config, records)]
        else:
            roots = []
        cleaned = []
        for raw in roots:
            try:
                root = _resolve_path(_or_empty(raw))
            except Exception:
                continue
            if not root:
                continue
            if any(root != other and pathWithinDirectory(other, root) for other in cleaned):
                continue
            cleaned = [other for other in cleaned if not pathWithinDirectory(root, other)]
            cleaned.append(root)
        self._rememberRootIdentities(cleaned)
        desired = {}
        for root in cleaned:
            info = {"watcher": None, "ok": True, "error": ""}
            try:
                st = _stat_sync(root)
                info["dev"] = st.dev
                info["ino"] = st.ino
            except Exception:
                info["dev"] = -1
                info["ino"] = -1
            desired[root] = info
        oldRoots = set(self._watchTargets)
        if oldRoots == set(desired) and self._poller is not None:
            for root, info in desired.items():
                if root in self._watchTargets:
                    self._watchTargets[root].update(info)
            return
        self._watchTargets = desired
        if self._poller is None:
            self._poller = _RootEventWatcher(self)
        self._poller.sync(desired)
        if oldRoots and oldRoots != set(desired):
            self._scheduleReconcile()

    def _logWatchErrorThrottled(self, dir_path, message):
        """目录监听错误日志 60s 节流，避免每 10s 刷屏。"""
        now = now_ms()
        last = self._watchErrLogAt.get(dir_path, 0)
        if last and now - last < 60000:
            return
        self._watchErrLogAt[dir_path] = now
        print(message, flush=True)

    def _activateFallback(self, reason=""):
        """事件监听不可用时才启用兜底全量对账；正常时绝不扫盘。"""
        if not self._running or self._fallbackTimer is not None:
            return
        self._fallbackActive = True

        async def fire():
            try:
                await self._tick(True)
            except Exception as err:
                print(f"[STRM] 兜底检查异常：{_err_message(err)}", flush=True)

        self._fallbackTimer = setInterval(fire, self._intervalMs)
        self._logWatchErrorThrottled(
            "<fallback>",
            f"[STRM] 已启用兜底检查（{_or_empty(reason) or '事件监听不可用'}）",
        )

    def _deactivateFallback(self):
        timer = self._fallbackTimer
        self._fallbackTimer = None
        self._fallbackActive = False
        if timer is not None:
            try:
                clearInterval(timer)
            except Exception:
                pass

    def _scheduleReconcile(self, delayMs=1000):
        """目录级变化、配置变化、监听恢复后做一次按需对账。"""
        previous = self._reconcileTimer
        if previous is not None:
            clearTimeout(previous)

        async def fire():
            self._reconcileTimer = None
            try:
                await self._tick(True)
            except Exception as err:
                print(f"[STRM] 按需对账异常：{_err_message(err)}", flush=True)

        self._reconcileTimer = setTimeout(fire, delayMs)

    def _closeWatchers(self):
        for timer in list(self._watchTimers.values()):
            clearTimeout(timer)
        self._watchTimers.clear()
        for timer in list(self._rootDrainTimers.values()):
            clearTimeout(timer)
        self._rootDrainTimers.clear()
        if self._reconcileTimer is not None:
            clearTimeout(self._reconcileTimer)
            self._reconcileTimer = None
        self._deactivateFallback()
        poller = self._poller
        self._poller = None
        if poller is not None:
            try:
                poller.stop()
            except Exception:
                pass
        self._watchTargets.clear()

    def _dispatch_watch_event(self, root, info, eventType, fullPath):
        loop = get_event_loop()
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(self._onWatchEvent, root, info, eventType, fullPath)
                return
            except Exception:
                pass
        self._onWatchEvent(root, info, eventType, fullPath)

    def _onWatchEvent(self, root, info, eventType, fullPath):
        if not self._running or not info or self._watchTargets.get(root) is not info:
            return
        try:
            st = _stat_sync(root)
            if info.get("ino") == -1 or info.get("dev") == -1:
                info["dev"] = st.dev
                info["ino"] = st.ino
            elif st.dev != info.get("dev") or st.ino != info.get("ino"):
                # 根目录被删后重建：重新建监听 + 一次对账，不按旧 inode 处理事件
                self.syncWatchTargets()
                self._scheduleReconcile()
                return
        except Exception:
            return
        try:
            path = _resolve_path(_or_empty(fullPath))
        except Exception:
            return
        lower = os.path.basename(path).lower()
        if lower.endswith(".strm") and not lower.endswith(".tmp"):
            previous = self._watchTimers.get(path)
            if previous is not None:
                clearTimeout(previous)

            def fire():
                self._watchTimers.pop(path, None)
                self._handleSettledPath(path)

            self._watchTimers[path] = setTimeout(fire, STRM_WATCH_DEBOUNCE_MS)
            return
        # 目录新增/删除/改名：递归监听已覆盖新目录，只需按需对账子树
        if str(eventType).lower() in ("added", "deleted", "modified"):
            self._scheduleReconcile()

    def _handleSettledPath(self, filePath):
        key = _resolve_path(_or_empty(filePath))
        exists = False
        try:
            exists = os.path.exists(key)
        except Exception:
            exists = False
        if exists:
            return
        if self._consumeSelfUnlink(key):
            return
        try:
            config = self._server.store.getConfig()
        except Exception:
            return
        dup = _maybe_call(self._server, "_dupSuppressedEntry", key)
        entry = None
        if _truthy(dup) and isinstance(dup, dict):
            if dup.get("selfDeleted") is True:
                self.noteSelfCleaned(key)
                return False
            coords = dup.get("coords") if isinstance(dup.get("coords"), dict) else None
            if (
                dup.get("cloudDelete") != "pending"
                or config.get("strm_reverse_delete") is not True
                or not (coords and _truthy(coords.get("pickcode")))
                or not (coords and _truthy(coords.get("source_cid")))
            ):
                return False
            if self.tombstoneFor(key) or self._server._intents().get(key):
                return True
            merged = dict(coords or {})
            merged["name"] = ""
            merged["dup_exact"] = True
            entry = self._pickEntry(merged)
        else:
            entry = self._lookupTrackedEntry(key)
        if self._isCloudDeletedByUser(key, entry):
            self.noteSelfCleaned(key)
            self._removeEntry(key)
            self._removeRecordByPath(key)
            self._server.recordLog(
                "跳过联动删网盘（网盘文件是你在网盘页删的）：" + os.path.basename(key), "INFO", "STRM"
            )
            return False
        if not entry or (
            not _truthy(entry.get("pickcode")) and not _truthy(entry.get("name"))
        ):
            reason = "missing_coords" if _truthy(entry) else "no_local_record"
            self._server._noteResolveFailure(key, reason, entry, "watch")
            recorded = self._server._recordDeleteIntent(key, entry if _truthy(entry) else {}, "watch-unresolved")
            if recorded:
                self._server._markDeleteIntent(key, "unresolved", {
                    "source": "watch-unresolved",
                    "last_error": f"网盘坐标解析失败：{reason}",
                })
            return
        recorded = self._server._recordDeleteIntent(key, entry, "watch")
        if config.get("strm_reverse_delete") is not True:
            if recorded:
                self._server.recordLog(
                    f"已记录删除标记（联动删网盘开关关闭，网盘未改动）：{os.path.basename(key)}",
                    "INFO", "STRM",
                )
            return
        if not recorded:
            print(
                f"[STRM] 联动删网盘：删除意图落盘失败，本次不改动网盘：{os.path.basename(key)}",
                flush=True,
            )
            return
        try:
            if not _enabled_of(self._server._autoDeleteEffective()):
                self._server.recordLog(
                    "自动删除未启用（旧配置）：本地 STRM 已删，网盘未改动（" + os.path.basename(key) + "）",
                    "INFO", "STRM",
                )
                return True
        except Exception:
            _safe_call_optional(
                self._server, "_skipTrace",
                "REVERSE", "已落定路径", "", "S_SETTLED_HANDLE", "状态读不到，按原流程处理",
            )
        ownerRoot = self._ownerRootFor(key)
        guard = self._verifyOutputRoot(ownerRoot)
        if not guard.get("ok"):
            self._degradeToConfirm(key, entry, guard.get("reason"), "watch-guard")
            return True
        if self._breakerTripped(ownerRoot, now_ms()):
            self._degradeToConfirm(
                key, entry,
                f"{js_string(STRM_BREAKER_WINDOW_MS / 1000)}s 内同目录失效数超过 {STRM_BREAKER_MAX_EVENTS}（熔断）",
                "watch-breaker",
            )
            return True
        if not self._addTombstone(key, entry, {"origin": "watch", "armed": True}):
            return False
        self._removeEntry(key)
        self._scheduleDrain(ownerRoot)
        return True

    def _scheduleDrain(self, root):
        key = _or_empty(root)
        previous = self._rootDrainTimers.get(key)
        if previous is not None:
            clearTimeout(previous)

        async def fire():
            self._rootDrainTimers.pop(key, None)
            try:
                await self._tick(False)
            except Exception as err:
                print(
                    f"[STRM] 联动删网盘事件处理异常：{_err_message(err)}",
                    flush=True,
                )

        timer = setTimeout(fire, STRM_WATCH_DRAIN_SETTLE_MS)
        self._rootDrainTimers[key] = timer

    def noteSelfUnlink(self, filePath):
        if not filePath:
            return
        key = _resolve_path(_or_empty(filePath))
        previous = self._selfUnlinks.get(key)
        if previous is not None:
            clearTimeout(previous)
        timer = setTimeout(lambda: self._selfUnlinks.pop(key, None), 15000)
        self._selfUnlinks[key] = timer

    def clearSelfUnlink(self, filePath):
        if not filePath:
            return
        key = _resolve_path(_or_empty(filePath))
        timer = self._selfUnlinks.get(key)
        if timer is not None:
            clearTimeout(timer)
        self._selfUnlinks.pop(key, None)

    def _selfCleanedKey(self, filePath):
        try:
            return _resolve_path(_or_empty(filePath))
        except Exception:
            return _or_empty(filePath)

    def noteSelfCleaned(self, filePath):
        if not filePath:
            return
        key = self._selfCleanedKey(filePath)
        interval = max(js_number(self._intervalMs, 0) or 0, 10000)
        self._selfCleaned[key] = now_ms() + max(interval * 3, 60000)
        if len(self._selfCleaned) > 2000:
            now = now_ms()
            for k, exp in list(self._selfCleaned.items()):
                if exp <= now:
                    self._selfCleaned.pop(k, None)
            while len(self._selfCleaned) > 2000:
                if not self._selfCleaned:
                    break
                oldest = next(iter(self._selfCleaned))
                self._selfCleaned.pop(oldest, None)

    def _consumeSelfCleaned(self, filePath):
        if not filePath:
            return False
        key = self._selfCleanedKey(filePath)
        if key not in self._selfCleaned:
            return False
        exp = self._selfCleaned.pop(key)
        return exp > now_ms()

    def _dropSelfCleaned(self, filePath):
        if not self._selfCleaned or not filePath:
            return
        self._selfCleaned.pop(self._selfCleanedKey(filePath), None)

    def _consumeSelfUnlink(self, key):
        return key in self._selfUnlinks

    # ── 生命周期 ──

    def start(self):
        if self._timer:
            return
        self._ensureSnapshot()
        self._ensureTombstones()
        self._loadBaseline()
        justReset = self._lastResetReason != "" and (now_ms() - self._baselineAt) < 10000
        if not justReset:
            self.resetBaseline("start")
        self._intervalMs = self._intervalSeconds() * 1000
        self._running = True

        async def poll_once():
            try:
                await self._tick(False)
            except Exception as err:
                print(
                    f"[STRM] 联动删网盘队列维护异常：{_err_message(err)}",
                    flush=True,
                )

        async def reconcile_once():
            try:
                await self._tick(True)
            except Exception as err:
                print(
                    f"[STRM] 联动删网盘基线对账异常：{_err_message(err)}",
                    flush=True,
                )

        # 常态只做轻量队列维护，不扫目录；全量对账只在启动/变化/异常时做
        self._timer = setInterval(poll_once, self._intervalMs)
        self.syncWatchTargets()
        try:
            self._server._warnMappingTargetOverlaps()
        except Exception:
            pass
        setImmediate(reconcile_once)
        print(
            f"[STRM] 联动删网盘已启动，事件监听 {len(self._watchTargets)} 个根目录（无变化不扫盘，异常时每 {js_string(self._intervalMs / 1000)}s 兜底）",
            flush=True,
        )

    def stop(self):
        if self._timer:
            clearInterval(self._timer)
            self._timer = None
        self._running = False
        self._closeWatchers()
        for timer in list(self._rootDrainTimers.values()):
            clearTimeout(timer)
        self._rootDrainTimers.clear()
        for timer in list(self._selfUnlinks.values()):
            clearTimeout(timer)
        self._selfUnlinks.clear()
        self._selfCleaned.clear()
        print("[STRM] 联动删网盘已停止", flush=True)

    def status(self):
        enabled = False
        try:
            enabled = self._server.store.getConfig().get("strm_reverse_delete") is True
        except Exception:
            self._probe("status_config_read")
        snapshot = self._ensureSnapshot()
        tombstones = self._ensureTombstones()
        pending = 0
        failed = 0
        frozen = 0
        pendingConfirm = 0
        for tombstone in tombstones.values():
            if not isinstance(tombstone, dict):
                continue
            if tombstone.get("state") == "failed":
                failed += 1
            elif self._isPendingConfirm(tombstone):
                pendingConfirm += 1
            else:
                pending += 1
            if (
                tombstone.get("armed") is False
                and tombstone.get("state") != "failed"
                and not self._isPendingConfirm(tombstone)
            ):
                frozen += 1
        watching = []
        for dir_path, info in self._watchTargets.items():
            watching.append({
                "dir": dir_path,
                "ok": bool(isinstance(info, dict) and info.get("ok") is True),
                "error": (info.get("error") if isinstance(info, dict) else None) or "",
            })
        return {
            "enabled": enabled,
            "running": self._running,
            "interval_s": int(math.floor(self._intervalMs / 1000 + 0.5)),
            "snapshot_count": len(snapshot),
            "pending": pending,
            "tombstones": {
                "pending": pending,
                "failed": failed,
                "frozen": frozen,
                "pending_confirm": pendingConfirm,
            },
            "baseline_at": self._baselineAt or 0,
            "baseline_reset": self._lastBaselineReset,
            "intents": self._server._intentStatus(),
            "rebuild_pending": self._server._rebuildPendingList(),
            "confirm_queue": self.pendingConfirmList(50),
            "watching": watching,
            "event_watch": self._poller is not None and not self._fallbackActive,
            "fallback": self._fallbackActive,
            "last_tick_at": self._lastTickAt,
            "last_result": self._lastResult,
            "guard_degraded": self._guardDegraded,
            "auto_delete": self._server._autoDeleteEffective(),
            "auto_delete_runs": self.autoDeleteRunsReport(8),
        }

    def _beginAutoDeleteRun(self, trigger):
        self._runAcc = {
            "trigger": "manual" if trigger == "manual" else "tick",
            "deleted": 0, "pending": 0, "absent": 0, "unresolved": 0, "failed": 0,
            "reasons": {}, "items": [],
        }
        self._runSeen = {}

    def _noteAutoDelete(self, kind, filePath, reasonKey, detail):
        if not self._runAcc:
            return
        p = _or_empty(filePath)
        seenKey = kind + "|" + p
        if seenKey in self._runSeen:
            return
        self._runSeen[seenKey] = True
        if kind == "deleted":
            self._runAcc["deleted"] += 1
        else:
            self._runAcc["pending"] += 1
        rk = _or_empty(reasonKey) or ("auto" if kind == "deleted" else "pending")
        if kind != "deleted":
            self._runAcc["reasons"][rk] = (self._runAcc["reasons"].get(rk) or 0) + 1
        if len(self._runAcc["items"]) < _AUTO_DELETE_RUNS_MAX_ITEMS:
            self._runAcc["items"].append({
                "path": p,
                "kind": kind,
                "reason": rk,
                "detail": _or_empty(detail)[:120],
            })

    def _bumpRun(self, field):
        if not self._runAcc:
            return
        if field not in ("absent", "unresolved", "failed"):
            return
        self._runAcc[field] += 1

    def _flushAutoDeleteRun(self):
        acc = self._runAcc
        self._runAcc = None
        self._runSeen = {}
        if not acc:
            return
        total = (
            acc["deleted"] + acc["pending"] + acc["absent"] + acc["unresolved"] + acc["failed"]
        )
        if not total:
            return
        effective = False
        try:
            effective = _enabled_of(self._server._autoDeleteEffective()) is True
        except Exception:
            pass
        try:
            self._server.recordLog(
                f"[STRM] 联动删网盘本轮：删除 {acc['deleted']}、待确认 {acc['pending']}、网盘已无 {acc['absent']}、解析失败 {acc['unresolved']}、失败 {acc['failed']}（自动删除{'开' if effective else '关'}）",
                "WARN" if acc["failed"] > 0 else "INFO", "STRM",
            )
        except Exception:
            pass
        runInput = dict(acc)
        runInput["tsMs"] = now_ms()
        runInput["auto_delete"] = effective
        run = _auto_delete_runs_makeRun(runInput)
        res = _auto_delete_runs_append(self._store_dir(), run)
        if not (isinstance(res, dict) and res.get("written")):
            reason = res.get("reason") if isinstance(res, dict) else ""
            print("[STRM] 自动处理记录写入失败：" + _or_empty(reason), flush=True)

    def autoDeleteRunsReport(self, limit):
        try:
            return _auto_delete_runs_report(self._store_dir(), {
                "limit": limit or 8,
                "summaryRuns": 100,
            })
        except Exception as err:
            return {
                "file": _AUTO_DELETE_RUNS_FILE_NAME,
                "total": 0,
                "runs": [],
                "summary": None,
                "error": _err_message(err),
            }

    # ── 执行器互斥（D1）──

    def _acquireExec(self, owner):
        if self._execOwner:
            return False
        self._execOwner = _or_empty(owner)
        return True

    def _releaseExec(self, owner):
        if self._execOwner == _or_empty(owner):
            self._execOwner = ""

    def execBusy(self):
        return self._execOwner != ""

    # ── 轮询（事件失败/停机兜底）──

    async def _pruneStalePendingConfirm(self):
        """人工已处理完的墓碑自动清退：本地 .strm 与网盘文件都不存在时不再占着「待处理」。

        只清明确已不存在的条目；网络/鉴权异常一律保留，避免误删还在网盘的文件。
        """
        now = now_ms()
        if now - _int_or0(getattr(self, "_lastStalePruneAt", 0)) < 60000:
            return 0
        self._lastStalePruneAt = now
        tombstones = self._ensureTombstones()
        candidates = []
        for key, tombstone in list(tombstones.items()):
            if not isinstance(tombstone, dict) or not self._isPendingConfirm(tombstone):
                continue
            try:
                if os.path.exists(key):
                    continue
            except Exception:
                continue
            pickcode = _or_empty(tombstone.get("pickcode"))
            if pickcode:
                candidates.append((key, tombstone, pickcode))
        try:
            ledger = self._server._intents()
            pending_intents = ledger.list({"state": "pending"}) or []
        except Exception:
            ledger = None
            pending_intents = []
        if not candidates and not pending_intents:
            return 0
        pruned = 0
        for key, tombstone, pickcode in candidates[:100]:
            try:
                if not await self._cloudPickcodeAbsent(pickcode):
                    continue
                filePath = _or_empty(tombstone.get("path")) or key
                self._deleteTombstone(key)
                self._removeEntry(filePath)
                self._removeRecordByPath(filePath)
                pruned += 1
            except Exception as err:
                print(f"[STRM] 清理失效待处理项失败 {os.path.basename(key)}：{_err_message(err)}", flush=True)
        # 台账类 pending 意图同样会进 confirm_queue：本地与网盘均不存在时降级为 absent 终态
        if ledger is not None:
            for entry in pending_intents[:100]:
                if not isinstance(entry, dict):
                    continue
                key = _or_empty(entry.get("path")).strip()
                pickcode = _or_empty(entry.get("pickcode"))
                if not key or not pickcode:
                    continue
                try:
                    if os.path.exists(key):
                        continue
                    if not await self._cloudPickcodeAbsent(pickcode):
                        continue
                    if ledger.mark(key, "absent", {"source": "stale_prune"}):
                        pruned += 1
                except Exception as err:
                    print(f"[STRM] 清理失效待处理台账失败 {os.path.basename(key)}：{_err_message(err)}", flush=True)
        if pruned:
            try:
                self._server._strmDeleteStatusCache = None
            except Exception:
                pass
            self._server.recordLog(
                f"已自动清除 {pruned} 条本地与网盘均已不存在的待处理记录（含台账）", "INFO", "STRM"
            )
        return pruned

    async def _cloudPickcodeAbsent(self, pickcode):
        """只读判定网盘文件是否已不存在；网络/鉴权异常返回 False（保守保留）。"""
        try:
            client = await _maybe_await(self._server._getClient())
            fn = getattr(client, "getDownloadUrl", None) or getattr(client, "get_download_url", None)
            if not callable(fn):
                return False
            try:
                url = await _maybe_await(fn(pickcode))
                return not _truthy(url)
            except Exception as err:
                msg = _err_message(err)
                return any(k in msg for k in ("文件不存在", "已删除", "不存在或已删除", "not exist", "not found"))
        except Exception:
            return False

    async def _tick(self, reconcile=False):
        if not self._running:
            return
        if not self._acquireExec("tick"):
            return
        self._deletedThisTick.clear()
        self._beginAutoDeleteRun("tick")
        lastTickYield = now_ms()

        def yieldTick():
            nonlocal lastTickYield
            if now_ms() - lastTickYield < 25:
                return False
            lastTickYield = now_ms()
            return True

        try:
            config = self._server.store.getConfig()
            if config.get("strm_reverse_delete") is not True:
                return
            await self._pruneStalePendingConfirm()
            if not reconcile:
                # 轻量维护：只处理待删除队列，不读目录树
                total = await self._drainTombstones(STRM_DELETE_MAX_PER_TICK, False, set())
                self._saveTombstones()
                self._lastTickAt = now_ms()
                self._lastResult = (
                    f"队列：删除 {total['deleted']}，跳过 {total['skipped']}，失败 {total['failed']}"
                )
                return
            snapshot = self._ensureSnapshot()
            tombstones = self._ensureTombstones()
            records = self._server._getStrmRecords()

            # 0) 本地 .strm 又出现（用户恢复）→ 撤销删除意图与墓碑，不碰网盘
            for key in list(tombstones.keys()):
                exists = False
                try:
                    exists = os.path.exists(key)
                except Exception:
                    exists = False
                if exists:
                    del tombstones[key]
                    self._server._reviveDeleteIntent(key)

            # 0.5) 解析失败留下的意图，只要文件重新出现在磁盘上就撤销
            self._server._reviveResolveFailedIfRestored()

            # 1) 以磁盘为准重建快照
            recordsByPath = {}
            values = records.values() if isinstance(records, dict) else []
            for record in values:
                if not isinstance(record, dict):
                    continue
                recordPath = _or_empty(record.get("path")).strip()
                if not recordPath:
                    continue
                try:
                    recordsByPath[_resolve_path(recordPath)] = record
                except Exception:
                    pass
            roots = self._collectScanRoots(config, records)
            scannedDirs = set()
            diskPaths = set()
            __tickT0 = now_ms()
            __tickPerf0 = perfSnapshot()
            for rootInfo in roots:
                try:
                    await self._scanStrmRoot(rootInfo, recordsByPath, snapshot, diskPaths, scannedDirs)
                except Exception as err:
                    print(
                        f"[STRM] 联动删网盘：扫描 {rootInfo.get('dir')} 失败（本轮不做删除推断）：{_err_message(err)}",
                        flush=True,
                    )

            # 2) 先处理已有墓碑
            attempted = set()
            total = await self._drainTombstones(STRM_DELETE_MAX_PER_TICK, False, attempted)

            # 3) 快照有、磁盘已无 → 转墓碑
            for filePath in list(snapshot.keys()):
                rawEntry = snapshot.get(filePath)
                entry = rawEntry if isinstance(rawEntry, dict) else {}
                if yieldTick():
                    await asyncio.sleep(0)
                exists = False
                try:
                    exists = os.path.exists(filePath)
                except Exception:
                    exists = False
                underRoots = False
                for info in roots:
                    if pathWithinDirectory(info.get("dir"), filePath):
                        underRoots = True
                        break
                if exists:
                    self._dropSelfCleaned(filePath)
                    parentScanned = False
                    try:
                        parentScanned = os.path.dirname(filePath) in scannedDirs
                    except Exception:
                        parentScanned = False
                    if not underRoots or (parentScanned and filePath not in diskPaths):
                        del snapshot[filePath]
                    elif entry.get("miss_count"):
                        entry.pop("miss_count", None)
                        entry.pop("last_miss_at", None)
                    continue
                if not underRoots:
                    del snapshot[filePath]
                    continue
                if self._consumeSelfCleaned(filePath) or _truthy(
                    _maybe_call(self._server, "_dupSuppressedEntry", filePath)
                ):
                    del snapshot[filePath]
                    continue
                if not self._deletionCovered(filePath, roots, scannedDirs):
                    continue
                self._unresolvedLogged.discard(filePath)
                if _truthy(entry.get("unresolved")) or (
                    not _or_empty(entry.get("pickcode")) and not _or_empty(entry.get("name"))
                ):
                    reason = "scan_unresolved" if _truthy(entry.get("unresolved")) else "missing_coords"
                    self._server._noteResolveFailure(filePath, reason, entry, "scan")
                    if self._server._recordDeleteIntent(filePath, entry, "scan-unresolved"):
                        self._server._markDeleteIntent(filePath, "unresolved", {
                            "source": "scan-unresolved",
                            "last_error": f"网盘坐标解析失败：{reason}",
                        })
                    del snapshot[filePath]
                    continue
                seenAt = _int_or0(entry.get("seen_at")) or _int_or0(entry.get("first_seen")) or 0
                if self._baselineAt > 0 and seenAt < self._baselineAt:
                    del snapshot[filePath]
                    continue
                prevMiss = _int_or0(entry.get("miss_count"))
                if prevMiss + 1 < 2:
                    newEntry = dict(entry)
                    newEntry["miss_count"] = prevMiss + 1
                    newEntry["last_miss_at"] = now_ms()
                    snapshot[filePath] = newEntry
                    continue
                if self._isCloudDeletedByUser(filePath, entry):
                    del snapshot[filePath]
                    self._removeRecordByPath(filePath)
                    self._server.recordLog(
                        "跳过联动删网盘（网盘文件是你在网盘页删的）：" + os.path.basename(filePath),
                        "INFO", "STRM",
                    )
                    continue
                try:
                    dupEntry = _maybe_call(self._server, "_dupSuppressedEntry", filePath)
                    if _truthy(dupEntry) and isinstance(dupEntry, dict) and dupEntry.get("selfDeleted") is True:
                        self.noteSelfCleaned(filePath)
                        del snapshot[filePath]
                        continue
                except Exception:
                    pass
                if not self._server._recordDeleteIntent(filePath, entry, "scan"):
                    continue
                del snapshot[filePath]
                try:
                    if not _enabled_of(self._server._autoDeleteEffective()):
                        self._server.recordLog(
                            "自动删除未启用（旧配置）：本地 STRM 不见了，网盘未改动（" + os.path.basename(filePath) + "）",
                            "INFO", "STRM",
                        )
                        continue
                except Exception:
                    pass
                self._addTombstone(filePath, entry, {"origin": "snapshot", "state": "pending_confirm"})

            # 4) 本轮剩余额度内处理刚转出来的墓碑
            remaining = STRM_DELETE_MAX_PER_TICK - total["processed"]
            if remaining > 0:
                second = await self._drainTombstones(remaining, False, attempted)
                total = {
                    "processed": total["processed"] + second["processed"],
                    "deleted": total["deleted"] + second["deleted"],
                    "skipped": total["skipped"] + second["skipped"],
                    "failed": total["failed"] + second["failed"],
                }

            self._saveSnapshot()
            self._saveTombstones()
            self._lastTickAt = now_ms()
            self._lastResult = (
                f"本轮：删除 {total['deleted']}，跳过 {total['skipped']}，失败 {total['failed']}"
            )
            try:
                __tickTotal = now_ms() - __tickT0
                if __tickTotal >= 2000:
                    cloudMs = max(0, (CLOUD.get("ms", 0) or 0) - (__tickPerf0.get("cloudMs", 0) or 0))
                    cloudN = max(0, (CLOUD.get("n", 0) or 0) - (__tickPerf0.get("cloudN", 0) or 0))
                    print(
                        f"[自动检查] 本轮偏慢：用时 {self._server._fmtMs(__tickTotal)}，"
                        f"检查 {len(scannedDirs)} 个目录 / {len(diskPaths)} 个文件，"
                        f"网盘请求 {cloudN} 次共 {self._server._fmtMs(cloudMs)}",
                        flush=True,
                    )
            except Exception:
                pass
        finally:
            self._flushAutoDeleteRun()
            self._releaseExec("tick")

    async def retryPending(self, onlyPaths=None):
        summary = {"processed": 0, "deleted": 0, "skipped": 0, "failed": 0, "confirmed": 0}
        if not self._acquireExec("manual"):
            out = dict(summary)
            out["busy"] = True
            out["message"] = "联动删网盘任务运行中，请稍后重试"
            return out
        self._beginAutoDeleteRun("manual")
        try:
            config = self._server.store.getConfig()
            if config.get("strm_reverse_delete") is not True:
                return summary
            tombstones = self._ensureTombstones()
            if isinstance(onlyPaths, (list, tuple)) and len(onlyPaths) > 0:
                wanted = set()
                for item in onlyPaths:
                    try:
                        wanted.add(_resolve_path(_or_empty(item)))
                    except Exception:
                        wanted.add(_or_empty(item))
            else:
                wanted = None
            unfrozen = 0
            confirmed = 0
            for key, tombstone in list(tombstones.items()):
                if not isinstance(tombstone, dict):
                    continue
                if wanted is not None and key not in wanted:
                    continue
                if wanted is not None and self._isPendingConfirm(tombstone):
                    tombstone["state"] = "pending"
                    tombstone["confirmed_at"] = now_ms()
                    confirmed += 1
                if tombstone.get("armed") is False and (
                    wanted is not None or not self._isPendingConfirm(tombstone)
                ):
                    tombstone["armed"] = True
                    tombstone["armed_at"] = now_ms()
                    unfrozen += 1
            if unfrozen > 0 or confirmed > 0:
                self._saveTombstones()
                self._server.recordLog(
                    f"手动处理：确认 {confirmed} 条扫描级删除，解冻 {unfrozen} 条历史标记",
                    "WARN", "STRM",
                )
            if wanted is not None:
                attempted = {key for key in tombstones.keys() if key not in wanted}
            else:
                attempted = None
            summary = await self._drainTombstones(
                MAX_SAFE_INTEGER, True, attempted, bool(wanted is not None)
            )
            summary["confirmed"] = confirmed
            self._lastTickAt = now_ms()
            self._lastResult = (
                f"手动处理：删除 {summary['deleted']}，跳过 {summary['skipped']}，失败 {summary['failed']}"
            )
        except Exception as err:
            print(f"[STRM] 联动删网盘手动处理异常：{_err_message(err)}", flush=True)
        finally:
            self._flushAutoDeleteRun()
            self._releaseExec("manual")
        return summary

    def dismissPending(self, onlyPaths=None):
        tombstones = self._ensureTombstones()
        if isinstance(onlyPaths, (list, tuple)) and len(onlyPaths) > 0:
            wanted = set()
            for item in onlyPaths:
                try:
                    wanted.add(_resolve_path(_or_empty(item)))
                except Exception:
                    wanted.add(_or_empty(item))
        else:
            wanted = None
        dismissed = 0
        dismissedPaths = []
        for key, tombstone in list(tombstones.items()):
            if not isinstance(tombstone, dict):
                continue
            if wanted is not None and key not in wanted:
                continue
            if not self._isPendingConfirm(tombstone):
                continue
            dismissedPaths.append(key)
            del tombstones[key]
            self._server._reviveDeleteIntent(key)
            self._removeRecordByPath(key)
            dismissed += 1
        if dismissed > 0:
            self._saveTombstones()
            if self._server._journalEnabled():
                try:
                    self._server._setRebuildGuard(dismissedPaths, 24)
                except Exception:
                    pass
            if self._server._journalEnabled():
                try:
                    self._server._setRebuildGuard(list(dismissedPaths), 24)
                except Exception:
                    pass
            self._server.recordLog(
                f"已放弃 {dismissed} 条待处理删除，下次同步会重建 STRM", "INFO", "STRM"
            )
        return {"dismissed": dismissed}

    def pendingConfirmList(self, limit=None):
        tombstones = self._ensureTombstones()
        rawLimit = _int_or0(limit)
        if not rawLimit:
            rawLimit = 50
        max_items = min(500, max(1, rawLimit))
        items = []
        tombKeys = set()
        for key, tombstone in tombstones.items():
            tombKeys.add(key)
            if not self._isPendingConfirm(tombstone):
                continue
            items.append({
                "kind": "tombstone",
                "path": key,
                "name": _or_empty(tombstone.get("name")),
                "pickcode": _or_empty(tombstone.get("pickcode")),
                "cloud_dir": _or_empty(tombstone.get("cloud_dir")),
                "cloud_path": _or_empty(tombstone.get("cloud_path")),
                "origin": _or_empty(tombstone.get("origin")) or "snapshot",
                "state": _or_empty(tombstone.get("state")),
                "source": "tombstone",
                "detected_at": _int_or0(tombstone.get("ts")),
                "miss_count": _int_or0(tombstone.get("miss_count")),
                "reason": _or_empty(tombstone.get("guard_reason")) or "扫描发现本地 .strm 缺失（非事件级）",
            })
        try:
            rawCache = getattr(self._server, "_confirmCloudCache", None)
            cache = rawCache if hasattr(rawCache, "get") else None
            for entry in self._server._intents().list({"state": "pending"}):
                if not isinstance(entry, dict):
                    continue
                key = _or_empty(entry.get("path")).strip()
                if not key or key in tombKeys:
                    continue
                cached = cache.get(key) if cache is not None else None
                cloud = None
                if _truthy(cached):
                    if isinstance(cached, dict):
                        cloud = cached.get("value")
                    else:
                        cloud = getattr(cached, "value", None)
                items.append({
                    "kind": "ledger",
                    "path": key,
                    "name": _or_empty(entry.get("name")) or os.path.basename(key),
                    "pickcode": _or_empty(entry.get("pickcode")),
                    "cloud_dir": _or_empty(entry.get("cloud_dir")),
                    "cloud_path": _or_empty(entry.get("cloud_path")),
                    "origin": "ledger",
                    "state": "pending",
                    "source": _or_empty(entry.get("source")),
                    "detected_at": _int_or0(entry.get("recorded_at")),
                    "miss_count": 0,
                    "attempts": _int_or0(entry.get("attempts")),
                    "last_error": _or_empty(entry.get("last_error")),
                    "cloud": cloud,
                    "reason": "记录里的删除意图（从未执行过）",
                })
        except Exception as err:
            print(f"[STRM] 读取待处理列表失败：{_err_message(err)}", flush=True)
        items.sort(key=lambda a: a.get("detected_at", 0), reverse=True)
        return {"total": len(items), "items": items[:max_items]}

    async def _drainTombstones(self, limit, includeFailed, attempted, includeConfirmed=False):
        summary = {
            "processed": 0, "deleted": 0, "skipped": 0, "failed": 0,
            "absent": 0, "unresolved": 0, "restored": 0, "frozen": 0,
            "confirmed": 0, "guard_blocked": 0,
        }
        tombstones = self._ensureTombstones()
        keys = []
        for key in list(tombstones.keys()):
            if attempted is not None and key in attempted:
                continue
            tombstone = tombstones.get(key)
            if not isinstance(tombstone, dict):
                continue
            if not includeConfirmed and self._isPendingConfirm(tombstone):
                continue
            if tombstone.get("armed") is False:
                continue
            if includeFailed is True or tombstone.get("state") != "failed":
                keys.append(key)
        keys = keys[:max(0, limit)]
        for key in keys:
            tombstone = tombstones.get(key)
            if not isinstance(tombstone, dict):
                continue
            if attempted is not None:
                attempted.add(key)
            pickcode = _or_empty(tombstone.get("pickcode"))
            if pickcode and (
                pickcode in self._inflightPickcodes or pickcode in self._deletedThisTick
            ):
                continue
            if pickcode:
                self._inflightPickcodes.add(pickcode)
            try:
                result = await self._processTombstone(key, tombstone)
                if result == "off":
                    break
                summary["processed"] += 1
                if result == "deleted":
                    if not _truthy(tombstone.get("confirmed_at")):
                        self._noteAutoDelete(
                            "deleted", _or_empty(tombstone.get("path")) or key, "auto", ""
                        )
                    summary["deleted"] += 1
                    if pickcode:
                        self._deletedThisTick.add(pickcode)
                    try:
                        self._server._scheduleEmptyDirPrune(
                            _or_empty(tombstone.get("path")) or key
                        )
                    except Exception:
                        pass
                    try:
                        self._server._noteReverseDeletedForIndex(tombstone)
                    except Exception:
                        pass
                    try:
                        self._server._confirmCloudCache.clear()
                    except Exception:
                        pass
                    try:
                        self._server._strmDeleteStatusCache = None
                    except Exception:
                        pass
                elif result == "absent":
                    summary["absent"] += 1
                    summary["skipped"] += 1
                    self._bumpRun("absent")
                elif result == "restored":
                    summary["restored"] += 1
                elif result == "guard_blocked":
                    summary["guard_blocked"] += 1
                    summary["skipped"] += 1
                else:
                    summary["unresolved"] += 1
                    summary["skipped"] += 1
                    self._bumpRun("unresolved")
            except Exception as err:
                summary["processed"] += 1
                summary["failed"] += 1
                self._bumpRun("failed")
                self._recordTombstoneFailure(key, tombstone, err)
            finally:
                if pickcode:
                    self._inflightPickcodes.discard(pickcode)
        self._saveTombstones()
        return summary

    async def _processTombstone(self, key, tombstone):
        filePath = _or_empty(tombstone.get("path")) or key
        if not _truthy(tombstone.get("confirmed_at")) and self._server._isRebuildPending(filePath):
            self._deleteTombstone(key)
            self._removeEntry(filePath)
            print(
                f"[STRM] 正在等重建：撤销旧的删除记录并跳过网盘删除：{os.path.basename(filePath)}",
                flush=True,
            )
            return "rebuild_pending"
        exists = False
        try:
            exists = os.path.exists(key)
        except Exception:
            exists = False
        if exists:
            self._server._reviveDeleteIntent(filePath)
            self._deleteTombstone(key)
            self._removeEntry(filePath)
            self._removeRecordByPath(filePath)
            return "restored"
        config = self._server.store.getConfig()
        if config.get("strm_reverse_delete") is not True:
            return "off"
        if not _truthy(tombstone.get("confirmed_at")):
            ownerRoot = self._ownerRootFor(filePath)
            if self._breakerActive(ownerRoot, now_ms()):
                return self._deferTombstone(
                    tombstone, filePath,
                    "批量冷却中：同目录短时间内失效过多，已转人工确认",
                    "exec-breaker", ownerRoot,
                )
            guard = self._verifyOutputRoot(ownerRoot)
            if not guard.get("ok"):
                return self._deferTombstone(
                    tombstone, filePath, guard.get("reason"), "exec-guard", ownerRoot
                )
        if not self._server._recordDeleteIntent(filePath, tombstone, "tombstone"):
            raise RuntimeError("删除记录写入失败，已中止本次删除")
        result = await self._deleteTrackedEntry(filePath, tombstone, config, {
            "allowNameFallback": _truthy(tombstone.get("confirmed_at")),
        })
        if result == "deferred":
            self._server.recordLog(
                "联动删网盘跳过（正在重传）：" + os.path.basename(filePath) + "，本次不删",
                "WARN", "STRM",
            )
            self._deleteTombstone(key)
            self._removeEntry(filePath)
            return "skipped"
        if result == "identity_mismatch":
            self._server.recordLog(
                "联动删网盘跳过（身份不一致，可能被重传覆盖换过）：" + os.path.basename(filePath) + "，未删除网盘",
                "WARN", "STRM",
            )
            self._deleteTombstone(key)
            self._removeEntry(filePath)
            return "skipped"
        if result == "notify":
            self._deleteTombstone(key)
            self._removeEntry(filePath)
            return "skipped"
        stateByResult = {"deleted": "deleted", "absent": "absent", "unresolved": "unresolved"}
        outcomeState = stateByResult.get(result, "unresolved")
        persisted = self._server._markDeleteIntent(filePath, outcomeState, {
            "source": "tombstone",
            "last_error": "网盘坐标无法解析，未执行删除" if result == "unresolved" else "",
        })
        if not persisted:
            raise RuntimeError("删除结果没能写入记录，保留待删除项等下次重试")
        try:
            self._server._dupSuppressMarkCloud(filePath, outcomeState)
        except Exception:
            _safe_call_optional(
                self._server, "_skipTrace",
                "REVERSE", "墓碑处理", "", "S_TOMBSTONE_SUPPRESS", "排除清单回写失败，删除结果不受影响",
            )
        self._deleteTombstone(key)
        self._removeEntry(filePath)
        if result in ("deleted", "absent"):
            self._removeRecordByPath(filePath)
        return result

    def _recordTombstoneFailure(self, key, tombstone, err):
        attempts = _int_or0(tombstone.get("attempts")) + 1
        tombstone["attempts"] = attempts
        tombstone["last_error"] = _err_message(err)[:300]
        tombstone["last_attempt_at"] = now_ms()
        filePath = _or_empty(tombstone.get("path")) or key
        lastError = tombstone["last_error"]
        print(
            f"[STRM] 联动删网盘失败（第 {attempts} 次）{filePath}：{lastError}",
            flush=True,
        )
        if attempts >= STRM_DELETE_TOMBSTONE_MAX_ATTEMPTS and tombstone.get("state") != "failed":
            tombstone["state"] = "failed"
            detail = f"已重试 {attempts} 次仍未成功：{os.path.basename(filePath)}（{lastError}）"
            self._server._markDeleteIntent(filePath, "failed", {
                "attempts": attempts,
                "last_error": lastError,
                "source": "tombstone",
            })
            try:
                self._server._appendHistory({
                    "ts": now_ms(), "type": "strm", "title": "联动删网盘失败",
                    "detail": detail, "ok": False,
                })
            except Exception as historyErr:
                print(
                    f"[STRM] 联动删网盘失败历史写入失败：{_err_message(historyErr)}",
                    flush=True,
                )
            self._server.recordLog(
                f"联动删网盘失败已达 {attempts} 次，保留待手动重试：{os.path.basename(filePath)}",
                "WARN", "STRM",
            )

    async def _deleteTrackedEntry(self, filePath, entry, config, options=None):
        allowNameFallback = bool(
            isinstance(options, dict) and options.get("allowNameFallback") is True
        )
        mappingId = _or_empty(entry.get("mapping_id"))
        busy = self._server._retransferBusyPaths()
        if _set_has(busy, filePath):
            self._server._skipTrace(
                "REVERSE", "联动删网盘", filePath, "S_RETRANSFER_BUSY", "该文件正在重传，稍后重试"
            )
            self._server.recordLog(
                "联动删网盘跳过（正在重传）：" + filePath + "，本次不删，稍后重试",
                "WARN", "STRM",
            )
            return "deferred"
        mappings = (
            config.get("strm_mappings")
            if isinstance(config, dict) and isinstance(config.get("strm_mappings"), list)
            else []
        )
        mapping = next(
            (
                item for item in mappings
                if isinstance(item, dict) and _or_empty(item.get("id")) == mappingId
            ),
            None,
        )
        recSourcePath = _or_empty(entry.get("source_path")).strip()
        recSourceCid = _or_empty(entry.get("source_cid")).strip()
        sourcePath = ""
        sourceCid = ""
        if mapping is not None:
            sourcePath = (
                _or_empty(mapping.get("source_path"))
                or _or_empty(mapping.get("source_name"))
                or "/"
            )
            sourceCid = (
                _or_empty(mapping.get("source_cid"))
                or _or_empty(entry.get("source_cid"))
                or "0"
            )
        elif recSourcePath and re.match(r"^[0-9]+$", recSourceCid):
            sourcePath = recSourcePath
            sourceCid = recSourceCid
            print(
                "[STRM] 联动删网盘：配对 " + mappingId + " 不存在，改用记录自带网盘坐标（" + recSourcePath + "）",
                flush=True,
            )
        else:
            print(
                "[STRM] 联动删网盘跳过 " + filePath + "：配对 " + (mappingId or "(空)") + " 不存在",
                flush=True,
            )
            self._server._noteResolveFailure(filePath, "mapping_missing", entry, "delete")
            return "unresolved"
        if not _or_empty(entry.get("cloud_dir")).strip():
            print(
                f"[STRM] 联动删网盘跳过 {filePath}：缺少 cloud_dir 坐标",
                flush=True,
            )
            self._server._noteResolveFailure(filePath, "cloud_dir_missing", entry, "delete")
            return "unresolved"
        segments = relativeCloudSegments(sourcePath, _or_empty(entry.get("cloud_dir")))
        if segments is None:
            print(
                f"[STRM] 联动删网盘跳过 {filePath}：云目录 {_or_empty(entry.get('cloud_dir')) or '(空)'} 不在配对源内",
                flush=True,
            )
            self._server._noteResolveFailure(filePath, "outside_mapping_source", entry, "delete")
            return "unresolved"
        client = await _maybe_await(self._server._getClient())
        chain = [{"cid": sourceCid, "name": None}]
        parentCid = sourceCid
        for name in segments:
            rawItems = await _maybe_await(client.getDirList(parentCid))
            dirItems = _as_list(rawItems)
            found = next(
                (
                    raw for raw in dirItems
                    if isinstance(raw, dict)
                    and U115Client._isDirectory(raw)
                    and U115Client._itemName(raw) == name
                ),
                None,
            )
            cid = _or_empty(U115Client._itemId(found)) if found is not None else ""
            if not cid:
                return "absent"
            parentCid = str(cid)
            chain.append({"cid": parentCid, "name": name})
        rawItems = await _maybe_await(client.getDirList(parentCid))
        items = _as_list(rawItems)
        pickcode = _or_empty(entry.get("pickcode"))
        media = None
        if pickcode:
            media = next(
                (
                    raw for raw in items
                    if isinstance(raw, dict)
                    and not U115Client._isDirectory(raw)
                    and itemPickcode(raw) == pickcode
                ),
                None,
            )
        if media is None and allowNameFallback is True and entry.get("dup_exact") is not True:
            name = _or_empty(entry.get("name"))
            if name:
                media = next(
                    (
                        raw for raw in items
                        if isinstance(raw, dict)
                        and not U115Client._isDirectory(raw)
                        and U115Client._itemName(raw) == name
                    ),
                    None,
                )
        if media is None and pickcode and entry.get("dup_exact") is not True:
            entryName = _or_empty(entry.get("name"))
            sameName = (
                next(
                    (
                        raw for raw in items
                        if isinstance(raw, dict)
                        and not U115Client._isDirectory(raw)
                        and U115Client._itemName(raw) == entryName
                    ),
                    None,
                )
                if entryName
                else None
            )
            if sameName is not None:
                self._server.recordLog(
                    "联动删网盘跳过（身份不一致，可能被重传覆盖换过）：" + os.path.basename(filePath) + "，未删除网盘",
                    "WARN", "STRM",
                )
                return "identity_mismatch"
        if media is None:
            return "absent"
        mediaName = U115Client._itemName(media)
        mediaId = _or_empty(U115Client._itemId(media))
        if not mediaId:
            raise RuntimeError("网盘媒体缺少文件 ID")
        deleteIds = [mediaId]
        sidecars = 0
        for raw in items:
            if not isinstance(raw, dict) or raw is media or U115Client._isDirectory(raw):
                continue
            name = U115Client._itemName(raw)
            rid = _or_empty(U115Client._itemId(raw))
            if not name or not rid or name == mediaName or rid in deleteIds:
                continue
            if not isStrmSidecar(name, mediaName):
                continue
            deleteIds.append(rid)
            sidecars += 1
        await _maybe_await(client.deleteFile(deleteIds))
        dirs = 0
        sharedScrape = 0
        try:
            cleaned = await self._cleanupCloudDirs(client, chain, deleteIds, config)
            dirs = cleaned.get("dirs") if isinstance(cleaned, dict) else cleaned
            sharedScrape = cleaned.get("shared", 0) if isinstance(cleaned, dict) else 0
        except Exception as err:
            print(
                f"[STRM] 联动删网盘：网盘媒体已删，目录清理失败 {filePath}：{_err_message(err)}",
                flush=True,
            )
        detail = (
            f"删除 1 个媒体 + {sidecars} 个附属"
            + (f" + {sharedScrape} 个目录共用刮削件" if sharedScrape else "")
            + f"，目录 {dirs} 个"
        )
        try:
            self._server._appendHistory({
                "ts": now_ms(),
                "type": "strm",
                "title": "联动删网盘",
                "detail": detail,
                "ok": True,
            })
        except Exception as err:
            print(f"[STRM] 联动删网盘历史写入失败：{_err_message(err)}", flush=True)
        self._server.recordLog(
            f"联动删网盘：{detail}（{os.path.basename(filePath)}）", "INFO", "STRM"
        )
        return "deleted"

    async def _cleanupCloudDirs(self, client, chain, deletedIds, config):
        sourceCid = str(chain[0].get("cid"))
        if _set_size(self._server._retransferBusyPaths()) > 0:
            print("[STRM] 有文件正在重传，跳过空目录清理", flush=True)
            return 0
        parentCid = str(chain[-1].get("cid"))
        if parentCid == sourceCid:
            return 0
        mediaExts = extensionSet(
            config.get("upload_media_extensions") if isinstance(config, dict) else None
        )
        gone = {js_string(x) for x in deletedIds}

        async def listDir(cid):
            rawItems = await _maybe_await(client.getDirList(cid))
            return _as_list(rawItems)

        async def hasMedia(cid, seen):
            items = await listDir(cid)
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                rid = _or_empty(U115Client._itemId(raw))
                if rid and rid in gone:
                    continue
                if U115Client._isDirectory(raw):
                    if not rid or rid in seen:
                        continue
                    seen.add(rid)
                    if await hasMedia(rid, seen):
                        return True
                    continue
                ext = os.path.splitext(U115Client._itemName(raw))[1].lower()
                if ext and ext in mediaExts:
                    return True
            return False

        sees = {parentCid}
        if await hasMedia(parentCid, sees):
            return {"dirs": 0, "shared": 0}
        shared = 0
        try:
            dirItems = await listDir(parentCid)
            sharedIds = []
            for raw in dirItems:
                if not isinstance(raw, dict) or U115Client._isDirectory(raw):
                    continue
                rid = _or_empty(U115Client._itemId(raw))
                name = U115Client._itemName(raw)
                if not rid or rid in gone or not name:
                    continue
                if not isDirectoryLevelScrape(name):
                    continue
                sharedIds.append(rid)
            if sharedIds:
                await _maybe_await(client.deleteFile(sharedIds))
                for rid in sharedIds:
                    gone.add(rid)
                shared = len(sharedIds)
        except Exception as err:
            print(
                f"[STRM] 目录共用刮削件清理失败 {parentCid}：{_err_message(err)}",
                flush=True,
            )
        await _maybe_await(client.deleteFile([parentCid]))
        dirs = 1
        for i in range(len(chain) - 2, 0, -1):
            ancestorCid = str(chain[i].get("cid"))
            if ancestorCid == sourceCid:
                break
            if len(await listDir(ancestorCid)) > 0:
                break
            await _maybe_await(client.deleteFile([ancestorCid]))
            dirs += 1
        return {"dirs": dirs, "shared": shared}

    def _isCloudDeletedByUser(self, filePath, entry):
        def marked(rec):
            if not isinstance(rec, dict):
                return False
            return rec.get("cloud_deleted_by_user") is True or rec.get("identity_stale") is True

        if marked(entry):
            return True
        try:
            records = self._server._getStrmRecords()
            values = records.values() if isinstance(records, dict) else []
            for rec in values:
                if not isinstance(rec, dict):
                    continue
                if _or_empty(rec.get("path")) != _or_empty(filePath):
                    continue
                if marked(rec):
                    return True
        except Exception:
            _safe_call_optional(
                self._server, "_skipTrace",
                "REVERSE", "判断云端删除", "", "S_CLOUD_DELETED_CHECK", "读不到记录，按原流程判断",
            )
        return False

    def _removeEntry(self, filePath):
        snapshot = self._ensureSnapshot()
        if filePath in snapshot:
            del snapshot[filePath]
            self._saveSnapshot()

    def _removeRecordByPath(self, filePath):
        try:
            records = self._server._getStrmRecords()
            changed = False
            target = ""
            try:
                target = _resolve_path(_or_empty(filePath)) if _truthy(filePath) else ""
            except Exception:
                target = ""

            def samePath(raw):
                text = _or_empty(raw)
                if not text:
                    return False
                if text == filePath:
                    return True
                if not target:
                    return False
                try:
                    return _resolve_path(text) == target
                except Exception:
                    return False

            keys = list(records.keys()) if isinstance(records, dict) else []
            for key in keys:
                record = records.get(key)
                if isinstance(record, dict) and samePath(record.get("path")):
                    del records[key]
                    changed = True
            if changed:
                self._server._saveStrmRecords(records)
        except Exception as err:
            print(
                f"[STRM] 联动删网盘记录清理失败 {filePath}：{_err_message(err)}",
                flush=True,
            )
