"""STRM 同步、后台队列与账本身份维护（server.js 6837-8864 行移植）。

对应 `class Server` 的 `strmSync` / `_strmRunLoop` / `_runStrmMapping` 等一组方法，
拼装为 `StrmRunMixin`；其余 self 方法/属性由 CoreMixin / IntentsMixin / ManageMixin /
MiscMixin 等提供，方法名与返回结构保持 Node 版原名与逐字文案。
"""

from __future__ import annotations

import asyncio
import errno
import html
import inspect
import math
import os
import posixpath
import re
import stat as stat_lib
import traceback

from server_common import *  # noqa: F401,F403  (公共常量/工具/setTimeout/setInterval 等)
from client import (
    U115Client,
    U115AccessLimitError,
    U115AuthError,
    U115IncompleteListingError,
    sleep,
)
from strm_dir_state import StrmDirState, fingerprintOf

# 事件循环延迟监控（Node perf_hooks.monitorEventLoopDelay 的对应位；Python 侧未启用时为 None，
# `_loopStats()` 返回 None，等价 JS 的「监控不可用」分支）。
_loopHist = None


#: 云端侧车 NFO 拒答标题识别（多字组合，避免裸词「敏感/抱歉/无法」误伤正常片名）。
#: 与 teaching title_translate._REFUSAL_PATTERNS 对齐，命中时拒绝覆盖本地好版本。
_NFO_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_NFO_REFUSAL_PATTERNS = (
    re.compile(r"(?:系统|内容)(?:检测|审核|安全).{0,20}(?:敏感|违规|不当|不符合)"),
    re.compile(r"(?:输入|内容|请求).{0,20}(?:敏感|违规|不当).{0,12}(?:无法|不能|拒绝)"),
    re.compile(r"(?:抱歉|对不起|很抱歉).{0,20}(?:无法|不能|拒绝).{0,12}(?:翻译|协助|回答|提供|处理|完成)"),
    re.compile(r"(?:无法|不能)(?:为您)?(?:翻译|协助|回答|提供翻译|翻译该|翻译这)"),
    re.compile(r"(?:内容|请求).{0,12}(?:违反|不符合|触犯).{0,12}(?:政策|规定|准则|安全)"),
    re.compile(r"(?:出于|根据).{0,10}(?:安全|内容|政策|合规).{0,10}(?:无法|不能|拒绝)"),
    re.compile(r"作为(?:一个)?(?:AI|人工智能|语言模型).{0,20}(?:无法|不能|不便)", re.IGNORECASE),
    re.compile(r"I(?:'m| am) sorry.{0,30}(?:can(?:'t|not)|unable|cannot)", re.IGNORECASE),
    re.compile(r"I (?:can(?:'t|not)|cannot|am unable to|won't).{0,25}(?:translate|assist|help|comply|provide)", re.IGNORECASE),
    re.compile(r"(?:content|input|request).{0,25}(?:sensitive|inappropriate|violates?|policy)", re.IGNORECASE),
    re.compile(r"申し訳(?:ありません|ございません).{0,20}(?:翻訳|お答え|対応).{0,10}(?:でき|致し)"),
    re.compile(r"(?:翻訳|お答え)(?:できません|いたしかねます|することができません)"),
)


def _nfo_refusal_title(path: str) -> bool:
    """NFO <title> 命中上游拒答文本时返回 True；读取失败或正常标题返回 False。"""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(16384)
    except Exception:
        return False
    match = _NFO_TITLE_RE.search(raw.decode("utf-8", "replace"))
    if not match:
        return False
    title = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
    if len(title) < 8:
        return False
    return any(rx.search(title) for rx in _NFO_REFUSAL_PATTERNS)


# ── JS 语义小工具 ────────────────────────────────────────────────────────────


def _truthy(value):
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return not (value == 0 or value != value)
    if isinstance(value, str):
        return len(value) > 0
    return True


def _js_str(value):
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
    if isinstance(value, (list, tuple)):
        return ",".join("" if x is None else _js_str(x) for x in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _s(value):
    """JS `String(value || "")`。"""
    return _js_str(value) if _truthy(value) else ""


def _mget(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _maybe_call(obj, name, *args):
    fn = getattr(obj, name, None)
    if callable(fn):
        return fn(*args)
    return None


def _err_msg(err):
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if msg is not None:
        return str(msg)
    return str(err)


def _err_or_self(err):
    """JS `(err && err.message) || err` 的字符串化。"""
    if err is None:
        return "null"
    msg = getattr(err, "message", None)
    if _truthy(msg):
        return str(msg)
    return _js_str(err)


def _err_has_code(err, code):
    if err is None:
        return False
    if getattr(err, "code", None) == code:
        return True
    err_no = getattr(err, "errno", None)
    if code == "ENOENT":
        return isinstance(err, FileNotFoundError) or err_no == errno.ENOENT
    if code == "EISDIR":
        return isinstance(err, IsADirectoryError) or err_no == errno.EISDIR
    return False


def _js_round(value):
    try:
        return int(math.floor(float(value) + 0.5))
    except Exception:
        return 0


def _to_fixed(value, digits):
    try:
        number = float(value)
        if math.isnan(number):
            return "NaN"
        if math.isinf(number):
            return "Infinity" if number > 0 else "-Infinity"
        return f"{number:.{digits}f}"
    except Exception:
        return "NaN"


def _set_has(container, item):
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


def _set_size(container):
    if container is None:
        return 0
    size = getattr(container, "size", None)
    if isinstance(size, int) and not callable(size):
        return size
    try:
        return len(container)
    except Exception:
        return 0


def _err_frame(err):
    """模拟 `String(err && err.stack || "").split("\\n").find((line) => /\\bat .*\\(?\\//.test(line))`。"""
    try:
        tb = getattr(err, "__traceback__", None)
        if tb is None:
            return ""
        for frame_summary in traceback.extract_tb(tb):
            line = f"at {frame_summary.name} ({frame_summary.filename}:{frame_summary.lineno})"
            if re.search(r"\bat .*\(?/", line):
                return line
    except Exception:
        return ""
    return ""


def _url_encode_component(value):
    """WHATWG application/x-www-form-urlencoded（与 URLSearchParams.toString 一致）。"""
    raw = _js_str(value).encode("utf-8")
    out = []
    for byte in raw:
        if byte == 0x20:
            out.append("+")
        elif (
            0x30 <= byte <= 0x39
            or 0x41 <= byte <= 0x5A
            or 0x61 <= byte <= 0x7A
            or byte in (0x2A, 0x2D, 0x2E, 0x5F)
        ):
            out.append(chr(byte))
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def _url_search_params(params):
    return "&".join(
        f"{_url_encode_component(key)}={_url_encode_component(value)}"
        for key, value in params.items()
    )


class _FsStat:
    """把 os.stat/os.lstat 结果包装成 JS Stats 常见字段与方法。"""

    __slots__ = ("_st", "size", "mtimeMs", "mtime")

    def __init__(self, st):
        self._st = st
        self.size = st.st_size
        self.mtimeMs = st.st_mtime_ns / 1_000_000.0
        self.mtime = st.st_mtime

    def __getattr__(self, name):
        return getattr(self._st, name)

    def isDirectory(self):
        return stat_lib.S_ISDIR(self._st.st_mode)

    def isFile(self):
        return stat_lib.S_ISREG(self._st.st_mode)

    def isSymbolicLink(self):
        return stat_lib.S_ISLNK(self._st.st_mode)

    is_directory = isDirectory
    is_file = isFile
    is_symbolic_link = isSymbolicLink


class _FsOpTimeoutError(Exception):
    name = "Error"

    def __init__(self, ms, label):
        self.code = "FS_TIMEOUT"
        self.message = f"文件操作超时（{ms}ms）：{label}"
        super().__init__(self.message)


async def _async_mkdir(path, recursive=True):
    if recursive:
        await asyncio.to_thread(os.makedirs, path, exist_ok=True)
    else:
        await asyncio.to_thread(os.mkdir, path)


async def _async_read_file(path, encoding="utf-8"):
    def _read():
        with open(path, "r", encoding=encoding, errors="replace") as fh:
            return fh.read()

    return await asyncio.to_thread(_read)


async def _async_write_file(path, text, encoding="utf-8"):
    def _write():
        with open(path, "w", encoding=encoding) as fh:
            fh.write(text)

    await asyncio.to_thread(_write)


async def _async_rename(src, dst):
    await asyncio.to_thread(os.replace, src, dst)


async def _async_unlink(path):
    await asyncio.to_thread(os.unlink, path)


def _spawn_strm_loop(server):
    async def _runner():
        try:
            await server._strmRunLoop()
        except Exception as err:  # noqa: BLE001
            server._strmWorkerActive = False
            print(f"STRM 队列执行异常：{_err_msg(err)}", flush=True)

    try:
        loop = asyncio.get_running_loop()
        return loop.create_task(_runner())
    except RuntimeError:
        # 没有运行中的事件循环（极少数同步调用场景）：退回定时器线程启动
        def _fire():
            try:
                asyncio.run(server._strmRunLoop())
            except Exception as err:  # noqa: BLE001
                server._strmWorkerActive = False
                print(f"STRM 队列执行异常：{_err_msg(err)}", flush=True)

        setTimeout(_fire, 0)
        return None


class StrmRunMixin:
    async def strmSync(self, payload=None):
        payload = payload or {}
        self._strmTraceT0 = now_ms()
        self._strmTraceFiles = 0
        try:
            self.recordLog(
                f"[同步跟踪] 本轮开始（{'全量' if payload.get('force') else '增量'}）",
                "INFO", "STRM",
            )
        except Exception:
            pass
        config = self.store.getConfig() or {}
        baseUrl = self._resolveStrmBaseUrl()
        if not baseUrl:
            return error("无法确定 STRM 基础地址（请通过应用页面访问后再生成）")
        raw_mappings = config.get("strm_mappings")
        mappings = list(raw_mappings) if isinstance(raw_mappings, list) else []
        mappingId = _s(payload.get("mapping_id")).strip()
        if mappingId:
            mappings = [
                m for m in mappings
                if isinstance(m, dict) and _s(m.get("id")) == mappingId
            ]
        mappings = [
            m for m in mappings
            if isinstance(m, dict) and m.get("enabled") is not False
        ]
        if not mappings:
            return error("没有已启用的配对")
        # P2：全量只允许手动按钮触发；自动路径（定时/事件/补齐）请求 full 一律降级并告警
        modeRaw = _s(payload.get("mode")).strip().lower()
        mode = "full" if modeRaw == "full" else "incremental"
        if mode == "full" and payload.get("confirm_full") is not True:
            mode = "incremental"
            self.recordLog(
                "自动路径请求全量扫描已被降级为增量（全量只允许点「立即生成」触发）",
                "WARN", "STRM",
            )
        # 排队允许并发提交：不再用 _strmBusy 拒绝，改为串行队列
        job = self._strmCreateJob(mappings)
        self._strmJobCtx[job["id"]] = {
            "mappings": mappings,
            "baseUrl": baseUrl,
            "mode": mode,
            "incremental": config.get("strm_incremental") is not False,
            "mediaExts": extensionSet(config.get("upload_media_extensions")),
            # 1.6.8：强制放行本轮清理安全阀（仅由 strm_cleanup_force 置 true）
            "forceCleanup": payload.get("force_cleanup") is True,
        }
        self._strmQueue.append(job)
        queueLength = len(self._strmQueue)
        self.recordLog(
            f"[STRM] 已加入生成队列 → 任务 #{str(job['id']).split('-')[-1]}（前面 {max(0, queueLength - 1)} 个）",
            "INFO", "STRM",
        )
        if not self._strmWorkerActive:
            self._strmWorkerActive = True
            _spawn_strm_loop(self)
        return ok({"queued": True, "job_id": job["id"], "queue": queueLength}, "已加入生成队列")

    def _strmDirsTotals(self):
        try:
            store_dir = (
                getattr(self.store, "dir", None)
                or getattr(self.store, "_dir", None)
                or ""
            )
            data = read_json_file(os.path.join(store_dir, "strm_dirs_total.json"), {})
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _strmRememberDirsTotal(self, mappingId, total):
        try:
            store_dir = (
                getattr(self.store, "dir", None)
                or getattr(self.store, "_dir", None)
                or ""
            )
            file_path = os.path.join(store_dir, "strm_dirs_total.json")
            cur = self._strmDirsTotals()
            cur[_js_str(mappingId)] = js_number(total, 0) or 0
            atomic_write_text(file_path, json_dumps_compact(cur))
        except Exception:
            # 记录失败不影响同步
            pass

    def _strmCreateJob(self, mappings):
        self._strmJobSeq += 1
        return {
            "id": f"{now_ms()}-{self._strmJobSeq}",
            "state": "queued",
            "createdAt": now_ms(),
            "startedAt": None,
            "finishedAt": None,
            "mappingTotal": len(mappings),
            "mappingIndex": 0,
            "mappingName": "",
            "phase": "scan",
            "dirsScanned": 0,
            "filesFound": 0,
            "added": 0,
            "updated": 0,
            "removed": 0,
            "skipped": 0,
            "errors": 0,
            "subtitles": 0,
            "subtitles_skipped": 0,
            "subtitles_errors": 0,
            "scrapes": 0,
            "scrapes_skipped": 0,
            "scrapes_errors": 0,
            "message": "",
        }

    # 串行消费队列：一个任务执行完再取下一个。取消只影响当前任务，后续排队任务照常执行。
    async def _strmRunLoop(self):
        try:
            while len(self._strmQueue):
                job = self._strmQueue.pop(0)
                ctx = self._strmJobCtx.pop(job["id"], None)
                if ctx is None:
                    continue
                # 上一个已结束任务让位：清掉它的延迟清理定时器，由本任务接管 _strmJob
                if self._strmJob and self._strmJob.get("id") != job.get("id"):
                    prevTimer = self._strmJobClearTimers.get(self._strmJob.get("id"))
                    if prevTimer:
                        clearTimeout(prevTimer)
                        self._strmJobClearTimers.pop(self._strmJob.get("id"), None)
                self._strmJob = job
                job["state"] = "running"
                job["startedAt"] = now_ms()
                try:
                    if getattr(self, "_strmHeartbeat", None):
                        clearInterval(self._strmHeartbeat)

                    def _heartbeat():
                        j = self._strmJob
                        if not j or j.get("state") != "running":
                            return
                        print(
                            f"[HEARTBEAT] phase={j.get('phase')} 目录 {j.get('dirsScanned') or 0} 媒体 {j.get('filesFound') or 0} "
                            f"已用时 {_js_round((now_ms() - (j.get('startedAt') or now_ms())) / 1000)}s",
                            flush=True,
                        )

                    self._strmHeartbeat = setInterval(_heartbeat, 5000)
                except Exception:
                    # 心跳失败不影响任务
                    pass
                # SYNC-TRACE：只观测，不影响任何判定
                job["_trace"] = {
                    "t0": job["startedAt"],
                    "lastFiles": 0,
                    "lastChangeAt": job["startedAt"],
                    "cacheHits": 0,
                    "cacheMiss": 0,
                }
                try:
                    totals = self._strmDirsTotals()
                    first = (self._strmJobCtx.get(job["id"]) or {}).get("mappings") or []
                    mid = (
                        _js_str(first[0].get("id"))
                        if first and first[0] and first[0].get("id")
                        else ""
                    )
                    total_val = totals.get(mid) if isinstance(totals, dict) else None
                    job["dirsTotal"] = js_number(total_val or 0, 0) or 0
                except Exception:
                    # 没有历史就不显示总数
                    pass
                self.recordLog(
                    f"[同步跟踪] 本轮开始 job={job['id']} 配对={job['mappingTotal']} 个",
                    "INFO", "STRM",
                )
                self._lastCleanupBlockedMessage = ""   # 1.7.8：每个任务开始清一次，避免串消息
                job["finishedAt"] = None
                self._strmCancelFlag = False   # 每个任务独立取消语义
                self._strmBusy = True
                self._currentTaskId = _js_str(job["id"]) if job.get("id") else None
                try:
                    # P1 方案 A：整批共用一份访问上限状态，首个 429 即中止本批，
                    # 不再让每个请求各自重试。作用域结束由 runWithAccessLimitState 的 finally 还原。
                    limitClient = self._getClient()
                    await limitClient.runWithAccessLimitState(
                        limitClient.newAccessLimitState(),
                        lambda: self._strmExecuteJob(job, ctx),
                    )
                except Exception as err:
                    job["state"] = "error"
                    job["message"] = f"STRM 生成异常：{_err_msg(err)}"
                    print(f"[STRM] 任务 {job['id']} 异常：{_err_msg(err)}", flush=True)
                finally:
                    self._strmBusy = False
                    self._strmCancelFlag = False
                    self._currentTaskId = None
                    if not job.get("finishedAt"):
                        job["finishedAt"] = now_ms()
                    self._strmScheduleJobClear(job)
        finally:
            self._strmWorkerActive = False
            # 收尾竞态：入队恰发生在 finally 之前时，strmSync 看到 worker 活跃不会启动 → 这里补启
            if len(self._strmQueue):
                self._strmWorkerActive = True
                _spawn_strm_loop(self)

    async def _strmExecuteJob(self, job, ctx):
        self._currentTaskId = _js_str(job["id"]) if job and job.get("id") else self._currentTaskId
        totals = {
            "added": 0, "updated": 0, "removed": 0, "skipped": 0, "errors": 0,
            "subtitles": 0, "subtitles_skipped": 0, "subtitles_errors": 0,
            "scrapes": 0, "scrapes_skipped": 0, "scrapes_errors": 0,
        }
        # 已完成配对的精确累计：进度回调负责实时展示，配对返回后再按返回值对账
        settled = {
            "added": 0, "updated": 0, "removed": 0, "skipped": 0, "errors": 0,
            "subtitles": 0, "subtitles_skipped": 0, "subtitles_errors": 0,
            "scrapes": 0, "scrapes_skipped": 0, "scrapes_errors": 0,
        }
        riskMessage = ""
        client = self._getClient()
        fnosSyncRoots = []
        for i in range(len(ctx["mappings"])):
            if self._strmCancelled():
                break
            mapping = ctx["mappings"][i]
            job["mappingIndex"] = i + 1
            job["mappingName"] = _s(mapping.get("name"))
            job["phase"] = "scan"
            sourceCid = _s(mapping.get("source_cid"))
            targetDir = _s(mapping.get("target_dir"))
            targetResolved, targetErr = self._authorizedLocalPath(targetDir)
            if targetResolved is None or not sourceCid:
                totals["errors"] += 1
                job["errors"] += 1
                settled["errors"] += 1
                print(
                    f"[STRM] 配对 {mapping.get('name')} 无效：{targetErr or '源目录缺失'}",
                    flush=True,
                )
                continue
            print(
                f"[STRM] 开始同步 {mapping.get('name')}: {sourceCid} -> {targetDir}",
                flush=True,
            )
            try:
                result = await self._runStrmMapping(
                    client, mapping, sourceCid, targetResolved, ctx["baseUrl"],
                    ctx["incremental"], ctx["mediaExts"],
                    lambda delta: self._strmApplyProgress(job, delta),
                    {"forceCleanup": ctx.get("forceCleanup") is True, "mode": ctx.get("mode") or "incremental"},
                )
                res = result if isinstance(result, dict) else {}
                for key in STRM_COUNT_KEYS:
                    value = js_number(res.get(key), 0)
                    totals[key] += value
                    settled[key] += value
                # 以配对最终计数对账（覆盖进度回调的瞬时偏差：失败写入、sidecar 等）
                for key in STRM_COUNT_KEYS:
                    job[key] = settled[key]
                # 有新写入/更新的 .strm：同步完成后延迟兜底把本地 NFO/海报同步进飞牛影视
                try:
                    if (js_number(res.get("added"), 0) + js_number(res.get("updated"), 0)) > 0:
                        fnosSyncRoots.append(targetResolved)
                except Exception:
                    pass
            except Exception as err:
                if isinstance(err, U115AccessLimitError):
                    riskMessage = _err_msg(err)
                    # 限流上抛时 _runStrmMapping 已把「本配对已完成部分」附在 err.partialCounts：
                    # 先并回 totals/settled，再统一计 1 次限流错误，避免 totals 丢掉 added/errors 等部分计数。
                    raw_partial = getattr(err, "partialCounts", None)
                    partial = raw_partial if isinstance(raw_partial, dict) else None
                    if partial is not None:
                        for key in STRM_COUNT_KEYS:
                            value = js_number(partial.get(key), 0)
                            totals[key] += value
                            settled[key] += value
                    # P0-1：限流是「没做完」，不是「做完了」——必须计入错误，否则 job/历史都说 0 错误
                    totals["errors"] += 1
                    job["errors"] += 1
                    settled["errors"] += 1
                    if partial is not None:
                        # 以本配对权威计数对账 job，保证 job 与 totals/历史口径一致（errors 仍为 N+1）。
                        for key in STRM_COUNT_KEYS:
                            job[key] = settled[key]
                    self._riskPause(_err_msg(err))
                    break
                totals["errors"] += 1
                job["errors"] += 1
                # 保留该配对已上报的部分进度，作为后续配对的对账基线
                for key in STRM_COUNT_KEYS:
                    settled[key] = js_number(job.get(key), 0)
                print(
                    f"[STRM] 配对 {mapping.get('name')} 同步异常：{_err_msg(err)}",
                    flush=True,
                )
        job["phase"] = "finalize"
        cancelled = self._strmCancelled()
        job["state"] = "cancelled" if cancelled else ("error" if riskMessage else "done")
        job["message"] = (
            "STRM 生成已取消"
            if cancelled
            else (riskMessage or getattr(self, "_lastCleanupBlockedMessage", "") or "")
        )
        job["finishedAt"] = now_ms()
        try:
            if getattr(self, "_strmHeartbeat", None):
                clearInterval(self._strmHeartbeat)
                self._strmHeartbeat = None
        except Exception:
            # 忽略
            pass
        sideSummary = (
            f"字幕 {totals['subtitles']}/{totals['subtitles_skipped']}/{totals['subtitles_errors']}，"
            f"刮削 {totals['scrapes']}/{totals['scrapes_skipped']}/{totals['scrapes_errors']}"
        )
        detail = (
            f"{'已取消，' if cancelled else ('限流中止（未完成），' if riskMessage else '')}"
            f"新增 {totals['added']}，更新 {totals['updated']}，删除 {totals['removed']}，"
            f"跳过 {totals['skipped']}，错误 {totals['errors']}；{sideSummary}"
        )
        okFlag = (not cancelled) and totals["errors"] == 0
        self._appendHistory({
            "ts": now_ms(), "type": "strm", "title": "STRM 生成",
            "detail": detail, "ok": okFlag,
        })
        stateWord = "已取消" if cancelled else ("中止（未完成）" if riskMessage else "完成")
        if job.get("_trace"):
            tr = job["_trace"]
            totalMs = now_ms() - tr["t0"]
            self.recordLog(
                f"[同步跟踪] 队列任务结束 用时 {_js_round(totalMs / 1000)}s 目录 {job.get('dirsScanned')} 文件 {job.get('filesFound')}"
                f" filesFound 最后变化 {_js_round((tr.get('lastChangeAt', 0) - tr.get('t0', 0)) / 1000)}s"
                f" 90s缓存 命中 {tr.get('cacheHits')} / 未命中 {tr.get('cacheMiss')}",
                "INFO", "STRM",
            )
        self.recordLog(
            f"STRM 同步{stateWord}：{detail}",
            "INFO" if okFlag else "WARN", "STRM",
        )
        _maybe_call(self, "_flushSkipTrace", "STRM 同步")
        if fnosSyncRoots:
            try:
                import fnos_meta as _fnos_meta
                _fnos_meta.auto_sync_bg(
                    fnosSyncRoots,
                    log=lambda msg: self.recordLog(msg, "INFO", "STRM"),
                )
            except Exception as err:
                print(f"[STRM] 飞牛影视兜底同步调度失败：{_err_msg(err)}", flush=True)
        self._currentTaskId = None
        return totals

    # 保留已结束任务 10 分钟供前端轮询；下一个任务启动或超时后清理。
    # 定时器放在独立 Map（不挂 job 上），否则会被 strmJob() 的 JSON 响应序列化出去。
    def _strmScheduleJobClear(self, job):
        if not job or not job.get("id"):
            return

        def _clear():
            self._strmJobClearTimers.pop(job["id"], None)
            if self._strmJob and self._strmJob.get("id") == job["id"]:
                self._strmJob = None

        timer = setTimeout(_clear, 10 * 60 * 1000)
        unref = getattr(timer, "unref", None)
        if callable(unref):
            unref()
        self._strmJobClearTimers[job["id"]] = timer

    # 进度回调入口：只累加增量，任务对象是唯一事实源
    def _strmApplyProgress(self, job, delta):
        if not job or not delta or not isinstance(delta, dict):
            return
        if delta.get("phase"):
            job["phase"] = _s(delta.get("phase"))
        if delta.get("dirsTotal") is not None:
            job["dirsTotal"] = js_number(delta.get("dirsTotal"), 0) or 0
        for key in STRM_COUNT_KEYS:
            value = js_number(delta.get(key), 0)
            if value != 0:
                job[key] = js_number(job.get(key), 0) + value
        dirs = js_number(delta.get("dirsScanned"), 0)
        if dirs != 0:
            job["dirsScanned"] = js_number(job.get("dirsScanned"), 0) + dirs
        files = js_number(delta.get("filesFound"), 0)
        if files != 0:
            job["filesFound"] = js_number(job.get("filesFound"), 0) + files
            tr = job.get("_trace")
            if tr and job["filesFound"] != tr.get("lastFiles"):
                tr["lastFiles"] = job["filesFound"]
                tr["lastChangeAt"] = now_ms()
                self.recordLog(
                    f"[同步跟踪] filesFound={job['filesFound']}（+{files}） 用时 {now_ms() - tr['t0']}ms",
                    "INFO", "STRM",
                )

    # 协作式取消：仅响应 strm_cancel 的后台任务取消标记
    def _strmCancelled(self):
        return self._strmCancelFlag is True

    def strmJob(self):
        return ok({"job": self._strmJob, "queue": len(self._strmQueue)})

    def strmCancel(self):
        running = bool(self._strmJob and self._strmJob.get("state") == "running")
        # C8：排在后面还没开始的任务也没必要再跑——一起取消，别让用户以为点了取消还会继续
        dropped = 0
        if isinstance(self._strmQueue, list) and self._strmQueue:
            for job in self._strmQueue:
                try:
                    job["state"] = "cancelled"
                    job["message"] = "已取消（排队时未开始执行）"
                    job["finishedAt"] = now_ms()
                except Exception:
                    # 单个失败不影响整体
                    continue
            dropped = len(self._strmQueue)
            self._strmQueue.clear()
        if running:
            self._strmCancelFlag = True
            self.recordLog(
                "收到 STRM 同步取消请求，正在停止…" + (f"（同时取消排队中的 {dropped} 个任务）" if dropped else ""),
                "WARN", "STRM",
            )
            return ok(
                {"cancelling": True, "dropped": dropped},
                "正在取消 STRM 生成…" + (f"（另有 {dropped} 个排队任务已取消）" if dropped else ""),
            )
        if dropped:
            self.recordLog(
                f"已取消排队中的 {dropped} 个 STRM 任务（没有正在执行的任务）",
                "INFO", "STRM",
            )
            return ok({"cancelling": False, "dropped": dropped}, f"已取消排队中的 {dropped} 个任务")
        return ok({"cancelling": False, "dropped": 0}, "当前没有正在执行的 STRM 任务")

    # 启动完成后重置事件循环直方图：启动期的初始化开销不该算进服务期指标。
    def resetLoopStats(self):
        try:
            if _loopHist:
                _loopHist.reset()
        except Exception:
            pass

    # M0：事件循环延迟（毫秒，自监控启动以来）。返回 None 表示监控不可用。
    def _loopStats(self):
        try:
            if not _loopHist:
                return None

            def toMs(ns):
                return (js_number(ns, 0) or 0) / 1e6

            return {
                "p50": toMs(_loopHist.percentile(50)),
                "p99": toMs(_loopHist.percentile(99)),
                "max": toMs(_loopHist.max),
                "mean": toMs(_loopHist.mean),
            }
        except Exception:
            return None

    def _strmTiming(self):
        try:
            if (self.store.getConfig() or {}).get("strm_timing") is False:
                PERF["on"] = False   # 1.6.14：关掉时连明细计数器一起停（零开销）
                return None
        except Exception:
            # 配置读不到 → 按开启处理
            pass
        PERF["on"] = True   # 1.6.14：开启全局明细计数器（关闭时所有 perfAdd 直接 return）
        return {
            "t0": now_ms(),
            "perf0": perfSnapshot(),   # "其他"明细的基线（差值 = 本轮期间发生的明细耗时）
            "scanMs": 0, "scanN": 0,     # 扫描：getDirList
            "writeMs": 0, "writeN": 0,   # 写：stat + read + 比较 + 写入
            "sideMs": 0, "sideN": 0,     # 侧车：本地 stat 比对
            "dlMs": 0, "dlN": 0,         # 侧车：下载
            "cleanMs": 0, "cleanN": 0,   # 清理：walkRemove + 安全阀 + 删除 + 固定名
        }

    # 写文件阶段的文件操作超时（毫秒）。超时 = 存储卡住，跳过该文件、下一轮再处理。
    def _strmFsTimeoutMs(self):
        config = self.store.getConfig() or {}
        raw = js_number(config.get("strm_fs_timeout_ms"), math.nan)
        if (
            isinstance(raw, (int, float))
            and not isinstance(raw, bool)
            and math.isfinite(raw)
            and 200 <= raw <= 60000
        ):
            return _js_round(raw)
        return 5000

    # 异步文件操作 + 超时。超时抛 code=FS_TIMEOUT 的错误，由调用方跳过该文件。
    # 注意：底层调用无法真正取消（线程池里的那次 IO 还会跑完），但事件循环不再被堵。
    async def _fsOp(self, promise, label):
        ms = self._strmFsTimeoutMs()
        try:
            return await asyncio.wait_for(promise, timeout=ms / 1000.0)
        except asyncio.TimeoutError:
            raise _FsOpTimeoutError(ms, label) from None

    # 只负责把一个媒体条目对应的附件（字幕/刮削）落盘；由写 .strm 之前的预扫调用。
    # 口径与原来逐个文件处理时完全一致：字幕按媒体名匹配、刮削按目录去重。
    async def _copySidecarsForTarget(
        self, client, target, outName, sidecarMap, counts, sidecarFailed,
        sidecarScrapeDone, timing, report,
    ):
        # 附带网盘 sidecar（字幕 + 刮削）：同目录匹配 → 下载/跳过/计数，播放器自动加载。
        # 无论 .strm 本次是否重写（内容一致跳过）都会检查 sidecar 自身状态：
        # 既有的 size 一致 → 跳过计数；缺失/不同 → 补下载（覆盖上次失败或后添加的附件）。
        cfg = self.store.getConfig() or {}
        copy_sidecar_raw = cfg.get("strm_copy_sidecar")
        copySidecar = (
            copy_sidecar_raw
            if copy_sidecar_raw is not None
            else (cfg.get("strm_add_subtitles") is not False)
        )
        if copySidecar:
            relOut = str(outName).replace("\\", "/")
            relDir = posixpath.dirname(relOut)
            dirKey = "" if relDir == "." else relDir
            sidecars = sidecarMap.get(dirKey) or []
            if sidecars:
                # 附属文件下载/跳过/失败同样计入任务进度（1.4.9 修复前端字幕/刮削数一直为 0）。
                before = {
                    "subtitles": counts["subtitles"],
                    "subtitles_skipped": counts["subtitles_skipped"],
                    "subtitles_errors": counts["subtitles_errors"],
                    "scrapes": counts["scrapes"],
                    "scrapes_skipped": counts["scrapes_skipped"],
                    "scrapes_errors": counts["scrapes_errors"],
                }
                base = re.sub(
                    r"\.strm$", "", os.path.basename(relOut), flags=re.IGNORECASE
                ).lower()
                outDir = os.path.dirname(target["outputPath"])
                for sidecar in sidecars:
                    if sidecar.get("kind") == "subtitle":
                        stem = re.sub(r"\.[^.]+$", "", os.path.basename(sidecar["name"])).lower()
                        if stem != base:
                            continue
                        counts["subtitles_skipped"] += await self._copySidecarFile(
                            client, sidecar, outDir, counts, "字幕", sidecarFailed, timing
                        )
                    else:
                        # 同一目录下所有媒体文件的 outDir 相同，刮削件的落盘路径也相同 → 每轮只处理一次。
                        # 判据不影响"哪些文件会被复制"：原来命中过的，改完仍由该目录的第一个媒体文件复制。
                        scrapeKey = f"{dirKey}\u0000{sidecar.get('pickcode') or sidecar.get('name')}"
                        if scrapeKey in sidecarScrapeDone:
                            continue
                        sidecarScrapeDone.add(scrapeKey)
                        counts["scrapes_skipped"] += await self._copySidecarFile(
                            client, sidecar, outDir, counts, "刮削", sidecarFailed, timing
                        )
                delta = {
                    "subtitles": counts["subtitles"] - before["subtitles"],
                    "subtitles_skipped": counts["subtitles_skipped"] - before["subtitles_skipped"],
                    "subtitles_errors": counts["subtitles_errors"] - before["subtitles_errors"],
                    "scrapes": counts["scrapes"] - before["scrapes"],
                    "scrapes_skipped": counts["scrapes_skipped"] - before["scrapes_skipped"],
                    "scrapes_errors": counts["scrapes_errors"] - before["scrapes_errors"],
                }
                if report and any(value != 0 for value in delta.values()):
                    patch = {"phase": "write"}
                    patch.update(delta)
                    report(patch)
                # 附件后补到（上传顺序导致 .strm 先生成 / 旧条目后补刮削）：
                # 飞牛影视对「首次扫到时没有 poster/nfo」的条目不会自动回补，只改 mtime
                # 也不够 —— 需要把 .strm 删除后重新落盘，让它当作新文件重新刮削。
                # ⚠️ 联动删网盘：删除前先登记应用自删（noteSelfUnlink/noteSelfCleaned），
                #    否则删 .strm 会把网盘里的媒体也删掉；重建内容用本轮 expectedByRel 里
                #    已算好的 content（同一 pickcode 签名），不重新请求网盘。
                need_rebuild = delta["scrapes"] > 0 or delta["subtitles"] > 0
                outPath = str(target.get("outputPath") or "")
                if not need_rebuild and outPath and os.path.isfile(outPath):
                    try:
                        strm_mtime = os.stat(outPath).st_mtime
                        out_dir = os.path.dirname(outPath)
                        for nm in os.listdir(out_dir):
                            if nm.lower().endswith((".strm", ".tmp")):
                                continue
                            fp = os.path.join(out_dir, nm)
                            try:
                                if not os.path.isfile(fp):
                                    continue
                                if os.stat(fp).st_mtime > strm_mtime:
                                    need_rebuild = True
                                    break
                            except Exception:
                                continue
                    except Exception:
                        need_rebuild = False
                if need_rebuild and outPath and os.path.isfile(outPath):
                    content = str(target.get("content") or "")
                    if content:
                        try:
                            self._noteSelfDelete(outPath, "sync_cleanup")
                        except Exception:
                            pass
                        tmp_rebuild = outPath + ".rebuild.tmp"
                        wrote_tmp = False
                        try:
                            os.makedirs(os.path.dirname(outPath), exist_ok=True)
                            with open(tmp_rebuild, "w", encoding="utf-8") as fh:
                                fh.write(content)
                            wrote_tmp = True
                        except Exception as err:
                            print(
                                f"[STRM] 重建 .strm 写临时文件失败 {os.path.basename(outPath)}：{_err_msg(err)}",
                                flush=True,
                            )
                        if wrote_tmp:
                            try:
                                # 先原子替换（路径始终存在、inode 变更 → 触发重新刮削）；
                                # 删除由 os.replace 一步完成，不存在「删了没写回」的空窗，
                                # 联动删网盘的对象始终是存在的文件。
                                os.replace(tmp_rebuild, outPath)
                                print(
                                    f"[STRM] 刮削资料后补，重建 .strm 以触发重新刮削：{os.path.basename(outPath)}",
                                    flush=True,
                                )
                            except Exception as err:
                                try:
                                    os.remove(tmp_rebuild)
                                except Exception:
                                    pass
                                print(
                                    f"[STRM] 重建 .strm 失败 {os.path.basename(outPath)}：{_err_msg(err)}",
                                    flush=True,
                                )

    # 毫秒 → 人类可读（保留 1 位小数，够判断量级）
    def _fmtMs(self, ms):
        v = max(0, js_number(ms, 0))
        if v < 1000:
            return f"{_js_round(v)}ms"
        if v < 60000:
            return f"{v / 1000:.1f}s"
        return f"{math.floor(v / 60000)}m{_js_round((v % 60000) / 1000)}s"

    # 输出一条汇总行（耗时 / 次数 / 单次均值），并原样返回 counts（便于替换 `return counts`）。
    def _strmTimingDone(self, mapping, timing, counts):
        if not timing:
            return counts
        try:
            total = now_ms() - timing["t0"]

            def avg(ms, n):
                return _js_round(ms / n) if n > 0 else 0

            name_text = _s(_mget(mapping, "name"))
            parts = []
            parts.append(f"总计 {self._fmtMs(total)}")
            parts.append(
                f"扫描 {self._fmtMs(timing['scanMs'])}/{timing['scanN']}次/{avg(timing['scanMs'], timing['scanN'])}ms"
            )
            parts.append(
                f"写 {self._fmtMs(timing['writeMs'])}/{timing['writeN']}个/{avg(timing['writeMs'], timing['writeN'])}ms"
            )
            parts.append(
                f"侧车stat {self._fmtMs(timing['sideMs'])}/{timing['sideN']}次/{avg(timing['sideMs'], timing['sideN'])}ms"
            )
            parts.append(
                f"侧车下载 {self._fmtMs(timing['dlMs'])}/{timing['dlN']}次/{avg(timing['dlMs'], timing['dlN'])}ms"
            )
            parts.append(
                f"清理 {self._fmtMs(timing['cleanMs'])}/{timing['cleanN']}轮/{avg(timing['cleanMs'], timing['cleanN'])}ms"
            )
            known = (
                timing["scanMs"] + timing["writeMs"] + timing["sideMs"]
                + timing["dlMs"] + timing["cleanMs"]
            )
            p0c = timing.get("perf0") or {}
            cloudMs = max(0, (CLOUD.get("ms") or 0) - (p0c.get("cloudMs") or 0))
            cloudN = max(0, (CLOUD.get("n") or 0) - (p0c.get("cloudN") or 0))
            parts.append(f"网盘等待 {self._fmtMs(cloudMs)}/{cloudN}次(⊂扫描)")
            parts.append(f"其他 {self._fmtMs(total - known)}")
            loop = self._loopStats()
            if loop:
                parts.append(
                    f"事件循环 p99 {_js_round(loop.get('p99', 0))}ms/最大 {_js_round(loop.get('max', 0))}ms"
                )
            line = f"[STRM][timing] 配对 {name_text} | {' | '.join(parts)}"
            print(line, flush=True)

            # 1.6.14：把"其他"拆开。"账本/快照"是同步阻塞工作（可能来自定时器），会直接抬高墙钟时间；
            # "内容解析"⊂ 写段、"日志"可能与其它段重叠 —— 这两项只用于定位，不参与下面的求差。
            p0 = timing.get("perf0") or {}

            def d(k):
                return max(0, (PERF.get(k) or 0) - (p0.get(k) or 0))

            def dn(k):
                return max(0, (PERF.get(k) or 0) - (p0.get(k) or 0))

            books = d("recordsReadMs") + d("recordsWriteMs")
            snaps = d("snapReadMs") + d("snapWriteMs")
            matches = d("matchMs")
            detail = [
                f"记录读 {self._fmtMs(d('recordsReadMs'))}/{dn('recordsReadN')}次",
                f"记录写 {self._fmtMs(d('recordsWriteMs'))}/{dn('recordsWriteN')}次",
                f"快照读 {self._fmtMs(d('snapReadMs'))}/{dn('snapReadN')}次",
                f"快照写 {self._fmtMs(d('snapWriteMs'))}/{dn('snapWriteN')}次",
                f"侧车匹配 {self._fmtMs(matches)}/{dn('matchN')}次",
                f"日志 {self._fmtMs(d('logMs'))}/{dn('logN')}次",
                f"内容解析 {self._fmtMs(d('parseMs'))}/{dn('parseN')}次(⊂写)",
            ]
            residual = max(0, (total - known) - (books + snaps + matches))
            detail.append(f"JSON合计 {self._fmtMs(books + snaps)}")
            detailLine = (
                f"[STRM][timing] 明细 配对 {name_text} | "
                + " | ".join(detail)
                + f" | 其他未归类 {self._fmtMs(residual)}"
            )
            print(detailLine, flush=True)
            self.recordLog(
                f"其他明细：{'；'.join(detail)}；其他未归类 {self._fmtMs(residual)}"
                f"（配对 {name_text}）",
                "INFO", "STRM",
            )
            self.recordLog(
                f"分段计时：{'；'.join(parts)}（配对 {name_text}）",
                "INFO", "STRM",
            )
        except Exception as err:
            print(f"[STRM] 分段计时输出失败（不影响同步）：{_err_msg(err)}", flush=True)
        return counts

    async def _runStrmMapping(
        self, client, mapping, sourceCid, targetDir, baseUrl, incremental,
        mediaExts, progress=None, options=None,
    ):
        # 本轮同步开始时刻：清理时晚于它的 .strm（或晚于它记账的记录）都算「本轮新增」，
        # 不参与失效清理——防止扫描 08:48 开始、09:32 秒传生成的新 .strm 被同一轮清理误删。
        syncStartedAt = now_ms()
        # B3/R3-1：本轮开始时快照一次「正在重传的路径」，后续清理/记账统一跳过
        busyPaths = self._retransferBusyPaths()
        # 事件循环让出：同步里有大量同步文件调用，连续跑会把接口一起堵住
        lastYieldAt = now_ms()

        async def yieldIfDue():
            nonlocal lastYieldAt
            if now_ms() - lastYieldAt < 25:
                return
            lastYieldAt = now_ms()
            await asyncio.sleep(0)

        timing = self._strmTiming()   # 1.6.13：None = 关闭，后续全部 if (timing) 跳过
        counts = {
            "added": 0, "updated": 0, "removed": 0, "skipped": 0, "errors": 0,
            "fs_timeout_skipped": 0, "cleanup_skipped": 0,
            "sidecars_removed": 0, "sidecars_errors": 0,
            "fixed_scrapes_removed": 0, "fixed_scrapes_errors": 0,
            "subtitles": 0, "subtitles_skipped": 0, "subtitles_errors": 0,
            "scrapes": 0, "scrapes_skipped": 0, "scrapes_errors": 0,
        }
        mappingId = _js_str(mapping.get("id") or sourceCid or "default")
        # 进度回调（可选）：只报增量，由调用方累计；回调异常绝不影响同步主流程
        if callable(progress):
            def report(patch):
                try:
                    progress(patch)
                except Exception as err:
                    print(f"[STRM] 进度回调异常：{_err_msg(err)}", flush=True)
        else:
            report = None
        # 源目录的云路径：账本核对要靠它把本地 .strm 对回云上的目录
        sourcePath = await self._resolveSourcePath(client, mapping, sourceCid)
        # 1) 递归收集 115 目录树中的媒体文件（不依赖 cache，直接走 getDirList）
        cloudFiles = []   # { relPath, pickcode, name, size, mtime, cloudPath, cloudDir }
        # 网盘同目录附件收集（dirPrefix -> [{ name, pickcode, size }]）：字幕 → 播放器自动加载；
        # 刮削元数据（nfo/海报/背景等）→ 供播放器建立媒体库封面与简介。写 .strm 后按需下载。
        sidecarMap = {}   # dirPrefix -> [{ name, pickcode, size, kind: "subtitle"|"scrape" }]
        seenDirs = set()
        stack = [{"cid": sourceCid, "prefix": "", "uet": 0}]
        seenDirs.add(_js_str(sourceCid))
        # P2 增量：本轮真正列过的网盘目录前缀（清理只在这些目录里动手）
        mode = _s(_mget(options, "mode")) or "incremental"
        fullMode = mode == "full"
        scannedPrefixes = {""}
        skippedPrefixes = set()   # 因 uet 未变被跳过的网盘目录（其下不改判失效）
        dirState = self._strmDirState
        stateKey = _js_str(mappingId or sourceCid)
        skippedCloudDirs = 0
        # 1.6.3 W1：分页可能「静默不完整」（空 batch / 中途短页）。一旦客户端显式抛
        # U115IncompleteListingError，本轮必须整体放弃：不写回、不进清理、不删除任何东西。
        # 因为清理判定是「网盘没扫到 = 已失效」，拿部分列表当全集就是删有效 .strm 的入口。
        try:
            while stack:
                if self._strmCancelled():
                    break
                current = stack.pop()
                tScan = now_ms() if timing else 0
                items = await client.getDirList(current["cid"])
                if timing:
                    timing["scanMs"] += now_ms() - tScan
                    timing["scanN"] += 1
                scannedPrefixes.add(_s(current.get("prefix")))
                # P2：人账本轮看到的目录状态（uet + 子项数 + 清单指纹），供下一轮收敛
                try:
                    fp = fingerprintOf(
                        items,
                        lambda it: U115Client._itemName(it),
                        lambda it: U115Client._itemSize(it) or 0,
                        lambda it: U115Client._itemMtime(it) or 0,
                    )
                    prevFp = dirState.fingerprintOfPrev(stateKey, current["cid"])
                    if not fullMode and prevFp and prevFp != fp and current.get("uet"):
                        # uet 说没变但我们仍然进来了，且清单指纹变了 → 改名/移动，照常处理本目录
                        print(
                            f"[STRM] 增量：目录清单指纹变化（uet 未变）→ 按已变更处理 cid={current.get('cid')}",
                            flush=True,
                        )
                    dirState.remember(stateKey, current["cid"], {
                        "uet": current.get("uet") or 0,
                        "childCount": len(items),
                        "fingerprint": fp,
                    })
                except Exception:
                    _maybe_call(
                        self, "_skipTrace", "STRM", "记录目录状态", "",
                        "S_STRM_DIR_STATE", "目录状态记录失败，本轮按已变更处理",
                    )
                    # 状态记录失败不影响同步
                if report:
                    mediaFound = 0
                    for it in (items if isinstance(items, list) else []):
                        if not it or not isinstance(it, dict):
                            continue
                        if U115Client._isDirectory(it):
                            continue
                        nm = _s(U115Client._itemName(it))
                        ext = os.path.splitext(nm)[1].lower()
                        if mediaExts and ext in mediaExts:
                            mediaFound += 1
                    report({"phase": "scan", "dirsScanned": 1, "filesFound": mediaFound})
                if getattr(self, "_strmTraceT0", 0) and len(cloudFiles) > (getattr(self, "_strmTraceFiles", 0) or 0):
                    self._strmTraceFiles = len(cloudFiles)
                    try:
                        self.recordLog(
                            f"[同步跟踪] filesFound={len(cloudFiles)} 用时 {now_ms() - self._strmTraceT0}ms 目录={current.get('prefix') or '/'}",
                            "INFO", "STRM",
                        )
                    except Exception:
                        pass
                for raw in items:
                    if not raw or not isinstance(raw, dict):
                        continue
                    name = _s(U115Client._itemName(raw)).strip()
                    if not name:
                        continue
                    itemId = U115Client._itemId(raw)
                    if U115Client._isDirectory(raw):
                        if itemId and itemId not in seenDirs:
                            seenDirs.add(itemId)
                            childPrefix = f"{current.get('prefix')}/{name}" if current.get("prefix") else name
                            childUet = U115Client._itemMtime(raw) or 0
                            enter = True
                            try:
                                enter = dirState.shouldEnter(stateKey, itemId, childUet, None, fullMode)
                            except Exception:
                                enter = True
                            if enter:
                                stack.append({"cid": itemId, "prefix": childPrefix, "uet": childUet})
                            else:
                                skippedCloudDirs += 1
                                skippedPrefixes.add(childPrefix)
                        continue
                    pickcode = _s(
                        raw.get("pc") or raw.get("pickcode") or raw.get("pick_code") or ""
                    ).strip()
                    if not pickcode:
                        continue
                    suffix = os.path.splitext(name)[1].lower()
                    # 字幕/刮削附件单独收集：生成 STRM 时按同目录匹配，下载到本地供播放器加载
                    if suffix in SUBTITLE_EXT:
                        dirKey = _s(current.get("prefix"))
                        sidecarMap.setdefault(dirKey, []).append({
                            "name": name,
                            "pickcode": pickcode,
                            "size": js_int(U115Client._itemSize(raw) or 0, 0) or 0,
                            "kind": "subtitle",
                        })
                        continue
                    # 刮削附件无条件收集为候选（不做匹配），待 cloudFiles 收集完成后统一过滤，
                    # 消除对 getDirList 返回顺序的依赖（刮削先于媒体列出也不漏收集）。
                    if suffix in (".nfo", ".jpg", ".png", ".webp"):
                        dirKey = _s(current.get("prefix"))
                        sidecarMap.setdefault(dirKey, []).append({
                            "name": name,
                            "pickcode": pickcode,
                            "size": js_int(U115Client._itemSize(raw) or 0, 0) or 0,
                            "kind": "scrape",
                        })
                        continue
                    if not suffix or suffix not in mediaExts:
                        continue
                    relPath = f"{current.get('prefix')}/{name}" if current.get("prefix") else name
                    cloudPath = (
                        (f"/{relPath}" if sourcePath == "/" else f"{sourcePath}/{relPath}")
                        if sourcePath
                        else ""
                    )
                    cloudFiles.append({
                        "relPath": relPath,
                        "name": name,
                        "pickcode": pickcode,
                        "size": js_int(U115Client._itemSize(raw) or 0, 0) or 0,
                        "mtime": js_int(U115Client._itemMtime(raw) or 0, 0) or 0,
                        "cloudPath": cloudPath,
                        "cloudDir": posixDirname(cloudPath) if cloudPath else "",
                    })
        except Exception as err:
            if isinstance(err, U115IncompleteListingError):
                print(
                    f"[STRM] 配对 {mapping.get('name')} 网盘目录分页不完整，本轮整体放弃判定（不写回/不清理/不删除）：{_err_msg(err)}",
                    flush=True,
                )
                self.recordLog(
                    f"STRM 同步：配对 {mapping.get('name')} 网盘列表不完整，本轮已整体放弃（未删除任何文件）",
                    "WARN", "STRM",
                )
                counts["errors"] += 1
                return self._strmTimingDone(mapping, timing, counts)
            # 限流上抛时把本阶段已完成的计数带给上层合并，避免 totals 丢掉整个配对的部分成果。
            if isinstance(err, U115AccessLimitError):
                err.partialCounts = dict(counts)
            raise
        # 扫描阶段被取消：不进入写入/清理，避免取消后仍产生新文件
        if self._strmCancelled():
            return self._strmTimingDone(mapping, timing, counts)

        # 刮削候选统一过滤：cloudFiles 已收集完毕，按同目录媒体 base 匹配（isScrapeSidecar），
        # 任一媒体命中即保留，全不匹配则移除。dirKey 语义：空字符串 = 根目录。
        tMatch = now_ms() if PERF.get("on") else 0
        print(
            f"[TRANS] scan-done dirs={len(scannedPrefixes)} files={len(cloudFiles)} t={now_ms()}",
            flush=True,
        )
        mediaBaseByDir = {}
        for f in cloudFiles:
            rp = f["relPath"]
            d = rp[:rp.rfind("/")] if "/" in rp else ""
            base = re.sub(r"\.[^.]+$", "", os.path.basename(f["name"])).lower()
            mediaBaseByDir.setdefault(d, set()).add(base)
        print(
            f"[TRANS] media-index t={now_ms()} dirs={len(mediaBaseByDir)}",
            flush=True,
        )
        for dirKey, candidates in list(sidecarMap.items()):
            kept = []
            for candidate in candidates:
                if candidate.get("kind") != "scrape":
                    kept.append(candidate)
                    continue
                bases = mediaBaseByDir.get(dirKey) or set()
                if any(isScrapeSidecar(candidate["name"], base) for base in bases):
                    kept.append(candidate)
            if len(kept) != len(candidates):
                sidecarMap[dirKey] = kept
        if tMatch:
            perfAdd("matchMs", "matchN", tMatch)

        # 2) 生成 STRM 内容并写入目标目录（保持相对路径、.iso 特例对齐插件）
        # TOP4：文件名先 sanitize（防路径穿越）；同名不同扩展（a.mp4 / a.mkv → a.strm）
        # 会互相覆盖并被增量清理误删 → 冲突时保留原扩展（a.mp4.strm / a.mkv.strm），
        # 仍冲突再追加 -N 序号，保证一网盘文件对应唯一 .strm，绝不静默覆盖。
        print(f"[TRANS] sidecar-filter t={now_ms()}", flush=True)
        expectedByRel = {}
        # 预处理：sanitize + 统计基础输出名出现次数（判定是否需要保留扩展去冲突）
        __tPrep0 = now_ms()
        prepared = []
        for file in cloudFiles:
            sanRel = sanitizeStrmRel(file["relPath"])
            prepared.append({"file": file, "sanRel": sanRel, "base": strmOutName(sanRel, False)})
        print(f"[TRANS] prep-map {now_ms() - __tPrep0}ms", flush=True)
        baseCount = {}
        for p in prepared:
            baseCount[p["base"]] = baseCount.get(p["base"], 0) + 1
        # 稳定顺序：按 sanRel + pickcode 排序，保证冲突去重结果与遍历顺序无关（可复现）
        # 4096 条路径排序用 localeCompare 极慢（全量实测该段约 7.9 秒）；
        # 这里只需稳定可复现的顺序，直接用码点比较即可（同一进程内结果一致）。
        prepared.sort(key=lambda p: (p["sanRel"], str(p["file"]["pickcode"])))
        print(f"[TRANS] prep-sort-after {now_ms() - __tPrep0}ms", flush=True)
        __nameMs = 0
        for p in prepared:
            file = p["file"]
            sanRel = p["sanRel"]
            base = p["base"]
            if not sanRel:   # 名称清洗后为空，跳过
                counts["errors"] += 1
                if report:
                    report({"phase": "write", "errors": 1})
                continue
            # 同基础名多文件 → 保留原扩展以区分（a.mp4.strm / a.mkv.strm）
            __tn = now_ms()
            outName = strmOutName(sanRel, True) if baseCount.get(base, 0) > 1 else base
            __nameMs += now_ms() - __tn
            # 仍冲突（sanitize 后完全同名）→ 追加 -N 序号，杜绝静默覆盖
            if outName in expectedByRel:
                stem = re.sub(r"\.strm$", "", outName, flags=re.IGNORECASE)
                n = 1
                while f"{stem}-{n}.strm" in expectedByRel:
                    n += 1
                outName = f"{stem}-{n}.strm"
            outputPath = os.path.join(targetDir, outName)
            # 防路径穿越兜底：输出必须落在 targetDir 内，否则丢弃
            resolved = os.path.abspath(outputPath)
            resolvedTarget = os.path.abspath(targetDir)
            if resolved != resolvedTarget and not resolved.startswith(resolvedTarget + os.sep):
                counts["errors"] += 1
                if report:
                    report({"phase": "write", "errors": 1})
                print(f"[STRM] 丢弃越界输出路径：{outName}", flush=True)
                continue
            expires = self._redirectSignExpires()   # TTL（v2）
            sign = self.buildRedirectSignature(file["pickcode"], expires)
            qs = _url_search_params({
                "pickcode": file["pickcode"],
                "file_name": file["name"],
                "expires": expires,
                "sign": sign,
            })
            # STRM 内容完全对齐插件 115 轻量助手（strm.py build_strm_url）：
            #   {base}/api/v1/plugin/P115LiteAssistant/redirect?pickcode=..&file_name=..&sign=..
            content = f"{baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?{qs}\n"
            expectedByRel[outName] = {
                "content": content,
                "outputPath": outputPath,
                "sign": sign,
                "file": file,
            }

        # 2.5) P0-4/P0-1：写回之前先对账。判据必须窄，否则会把「目录临时不可读」
        #      误判成「用户删除」，从而永久阻止重建：
        #        ① 只认本配对、本轮网盘确实扫描到的输出（expectedByRel）；
        #        ② 账本里有这条记录（首次生成不算删除）；
        #        ③ 输出根目录本轮可读（不可读=未挂载，整段跳过）；
        #        ④ 磁盘上确实没有这个文件。
        #      命中即落盘删除意图；写回循环据此跳过（关闭态同样生效）。
        #      必须在第 3 步之前做：一旦先写回，文件又「存在」了，第 5 步的
        #      existsSync 清理就再也发现不了这次删除（现象②的成因）。
        intentBlocked = 0
        try:
            targetDirReadable = True
            try:
                os.listdir(targetDir)
            except Exception:
                targetDirReadable = False
            if targetDirReadable:
                recordsBeforeWrite = self._getStrmRecords() or {}
                recordByPath = {}
                for record in recordsBeforeWrite.values():
                    if not record or not isinstance(record, dict):
                        continue
                    if _s(record.get("mapping_id")) != mappingId:
                        continue
                    recordPath = _s(record.get("path")).strip()
                    if not recordPath:
                        continue
                    try:
                        recordByPath[os.path.abspath(recordPath)] = record
                    except Exception:
                        # 忽略
                        pass
                # 性能：逐文件 existsSync 在 FUSE 上约 2.5ms/次，3067 个文件≈8 秒同步阻塞。
                # 改成 64 并发异步 access + 每批让出事件循环，页面不再被这段卡住。
                # 性能：3067 次逐文件 stat 在 FUSE 上约 8 秒；改为整树一次 readdir 建集合（约 70ms）。
                existingPaths = set()

                def walkExisting(dir_path):
                    try:
                        with os.scandir(dir_path) as it:
                            entries = list(it)
                    except Exception:
                        return
                    for ent in entries:
                        p = os.path.join(dir_path, ent.name)
                        try:
                            is_dir = ent.is_dir(follow_symlinks=False)
                        except Exception:
                            is_dir = False
                        if is_dir:
                            walkExisting(p)
                        else:
                            existingPaths.add(os.path.abspath(p))

                walkExisting(targetDir)
                for target in expectedByRel.values():
                    if self._strmCancelled():
                        break
                    outputPath = os.path.abspath(target["outputPath"])
                    if outputPath in existingPaths:
                        continue
                    record = recordByPath.get(outputPath)
                    if not record:
                        continue   # 首次生成，不是删除
                    if self._projectionBlocked(outputPath):
                        intentBlocked += 1
                        continue
                    if self._recordDeleteIntent(outputPath, record, "sync"):
                        intentBlocked += 1
        except Exception as err:
            print(
                f"[STRM] 同步前删除意图对账失败（本轮按原逻辑写回）：{_err_msg(err)}",
                flush=True,
            )
        if intentBlocked > 0:
            print(
                f"[STRM] 同步前对账：{intentBlocked} 个投影已被删除，本轮不写回",
                flush=True,
            )

        # 3) 写文件（增量：内容一致或签名仍新鲜 → 跳过）
        tombstoneSkipLogged = set()
        # 1.7.8：写失败明细（最多 20 条），供清理安全阀说明「为什么不能清理」。
        writeFailures = []
        writeFailureCount = 0
        # 1.6.5：本轮由 walkRemove（同步自身的失效清理）删掉的路径。它们是本应用删的，
        # 不是用户删的 —— 第 5 步的账本清理不得据此写删除意图（否则 revoff 被自清理污染）。
        removedByCleanup = set()
        # 1.6.4 性能：刮削侧车每轮同步内按 (目录, 侧车) 去重。侧车落盘路径只由「同目录 + 文件名」
        # 决定，与触发它的媒体文件无关；原来每个媒体文件都把同目录全部侧车 stat/下载一遍
        # （O(媒体数 × 侧车数)），同一文件被反复 stat 并反复排队 download_link（1 QPS）。
        sidecarScrapeDone = set()
        # 1.6.4 性能：失败负缓存（作用域＝本次同步，Set 随函数返回即失效，不落盘、不跨会话）。
        sidecarFailed = set()
        # 1.10.x：先把封面/刮削/字幕全部落盘，再写 .strm。
        # 这样播放器扫到 STRM 时，同目录附件已经就位，不会出现「先有壳、后补图」。
        createdDirs = set()
        sidecarLimitErr = None
        cfgCopy = self.store.getConfig() or {}
        copy_raw = cfgCopy.get("strm_copy_sidecar")
        copySidecarConfig = (
            copy_raw
            if copy_raw is not None
            else (cfgCopy.get("strm_add_subtitles") is not False)
        )
        if copySidecarConfig:
            for sideOutName, sideTarget in list(expectedByRel.items()):
                if self._strmCancelled() or sidecarLimitErr is not None:
                    break
                await yieldIfDue()
                # 联动删网盘一致性：该 .strm 已有删除意图/墓碑（用户删了，待删网盘），
                # 不补刮削/字幕附件，避免把刮削资料重新落盘成孤儿或误触重建。
                try:
                    if self._projectionBlocked(sideTarget["outputPath"]):
                        continue
                except Exception:
                    pass
                try:
                    await self._copySidecarsForTarget(
                        client, sideTarget, sideOutName, sidecarMap, counts,
                        sidecarFailed, sidecarScrapeDone, timing, report,
                    )
                except Exception as err:
                    # 上游限流不是「附件失败」：必须原样上抛，由任务终态统一记 error（与写 .strm 同口径）
                    if isinstance(err, U115AccessLimitError):
                        # 限流不在预扫阶段立即中断：.strm 写入是本地操作，跑完再统一上抛，
                        # 这样计数口径与改造前一致（普通写失败照常累计，限流最后记 1 次）。
                        sidecarLimitErr = err
                        break
                    # 其它附件失败只影响附件，不挡 .strm 写入（与原行为一致：逐文件 try 里也是单独计数）
                    counts["errors"] += 1
                    if report:
                        report({"phase": "write", "errors": 1})
                    print(
                        f"[STRM] 附件写入失败 {sideTarget['outputPath']}：{_err_msg(err)}",
                        flush=True,
                    )
        print(
            f"[TRANS] write-start expected={len(expectedByRel)} nameMs={__nameMs} t={now_ms()}",
            flush=True,
        )
        for outName, target in expectedByRel.items():
            if self._strmCancelled():
                break
            await yieldIfDue()
            try:
                # 删除意图优先（墓碑 + 台账，四条重建通道共用同一判定）：
                # 用户删掉的 .strm 绝不写回，否则删除意图被同步复活。
                if self._projectionBlocked(target["outputPath"]):
                    counts["skipped"] += 1
                    _maybe_call(
                        self, "_skipTrace", "STRM", "生成 STRM", target["outputPath"],
                        "S_TOMBSTONE_OR_INTENT", "有删除意图/墓碑，不写回",
                    )
                    if report:
                        report({"phase": "write", "skipped": 1})
                    if target["outputPath"] not in tombstoneSkipLogged:
                        tombstoneSkipLogged.add(target["outputPath"])
                        self._noteProjectionBlocked(target["outputPath"], outName)
                    continue
                tWrite = now_ms() if timing else 0
                current = ""
                try:
                    dirKey = os.path.dirname(target["outputPath"])
                    if dirKey not in createdDirs:
                        await self._fsOp(_async_mkdir(dirKey, True), "mkdir")
                        createdDirs.add(dirKey)
                    # 直接读：不存在（ENOENT）按空内容处理，省掉一次 stat
                    current = await self._fsOp(
                        _async_read_file(target["outputPath"], "utf-8"), "read"
                    )
                    if len(current) >= 8192:
                        current = ""   # 与原实现一致：超大内容视为无效，按需重写
                except Exception as err:
                    if err is not None and (
                        _err_has_code(err, "ENOENT") or _err_has_code(err, "EISDIR")
                    ):
                        current = ""
                    if err is not None and _err_has_code(err, "FS_TIMEOUT"):
                        # 存储卡住：跳过这个文件，下一轮同步再处理（不写、不删、不记账）
                        counts["fs_timeout_skipped"] += 1
                        _maybe_call(
                            self, "_skipTrace", "STRM", "生成 STRM", target["outputPath"],
                            "S_FS_TIMEOUT", "存储读取超时，下一轮再处理",
                        )
                        if timing:
                            timing["writeMs"] += now_ms() - tWrite
                            timing["writeN"] += 1
                        print(
                            f"[STRM] 文件操作超时，跳过 {target['outputPath']}：{_err_msg(err)}（下一轮再处理）",
                            flush=True,
                        )
                        self.recordLog(
                            "读取超时，已跳过该文件、下一轮同步再处理：" + os.path.basename(str(target.get("outputPath") or "")),
                            "WARN", "STRM",
                        )
                        continue
                    # 不存在或其它错误：按原逻辑当空内容处理
                # 1.4.9：pickcode/基址一致且 expires 仍 >3 天 → 视为未变化。
                # 每日 expires 漂移不再触发全量重写，避免同步期间把用户删除的 .strm 复活。
                writeSkip = (
                    current == target["content"]
                    or self._strmContentFresh(current, target["file"]["pickcode"], baseUrl)
                )
                if timing:
                    timing["writeMs"] += now_ms() - tWrite
                    timing["writeN"] += 1
                if writeSkip:
                    counts["skipped"] += 1
                    _maybe_call(
                        self, "_skipTrace", "STRM", "生成 STRM", target["outputPath"],
                        "S_UNCHANGED", "内容未变化",
                    )
                    if report:
                        report({"phase": "write", "skipped": 1})
                else:
                    if incremental and current:
                        counts["updated"] += 1
                        if report:
                            report({"phase": "write", "updated": 1})
                    elif not current:
                        counts["added"] += 1
                        if report:
                            report({"phase": "write", "added": 1})
                    else:
                        # 全量同步 + 关增量：文件已存在且内容需重写，同样计为更新，避免漏计
                        counts["updated"] += 1
                        if report:
                            report({"phase": "write", "updated": 1})
                    tmp = f"{target['outputPath']}.{os.getpid()}.tmp"
                    try:
                        __tw = now_ms()
                        await self._fsOp(
                            _async_write_file(tmp, target["content"], "utf-8"), "write"
                        )
                        __wMs = now_ms() - __tw
                        if __wMs > 2000:
                            print(f"[BLOCK] write {target['outputPath']} {__wMs}ms", flush=True)
                        __tr = now_ms()
                        await self._fsOp(
                            _async_rename(tmp, target["outputPath"]), "rename"
                        )
                        __rMs = now_ms() - __tr
                        if __rMs > 2000:
                            print(f"[BLOCK] rename {target['outputPath']} {__rMs}ms", flush=True)
                    except Exception as writeErr:
                        try:
                            await _async_unlink(tmp)
                        except Exception:
                            _maybe_call(self, "_probe", "tmp_cleanup")
                            # 清理失败忽略
                        if _err_has_code(writeErr, "FS_TIMEOUT"):
                            counts["fs_timeout_skipped"] += 1
                            print(
                                f"[STRM] 写入超时，跳过 {target['outputPath']}（下一轮再处理）",
                                flush=True,
                            )
                            self.recordLog(
                                "写入超时，已跳过该文件、下一轮同步再处理：" + os.path.basename(str(target.get("outputPath") or "")),
                                "WARN", "STRM",
                            )
                            continue
                        raise writeErr
                # 1.7.7：该路径已存在于磁盘 → 重建完成，清掉「待重建」标记。
                if self._isRebuildPending(target["outputPath"]):
                    existsNow = False
                    try:
                        existsNow = os.path.exists(target["outputPath"])
                    except Exception:
                        existsNow = False
                    if existsNow:
                        self._clearRebuildPending(target["outputPath"])
            except Exception as err:
                counts["errors"] += 1
                if report:
                    report({"phase": "write", "errors": 1})
                # P0-2 B1：上游限流不是「单个文件写入失败」。上面刚按普通失败记的 1 个错误
                # 必须先回退（净增 0），再上抛；否则 _strmExecuteJob 的限流分支会再 +1 → 双计。
                # 回退后由上层统一计一次：job.errors / totals.errors 各 +1，任务终态落 error。
                if isinstance(err, U115AccessLimitError):
                    counts["errors"] -= 1
                    if report:
                        report({"phase": "write", "errors": -1})
                    # 回退后再快照：本配对已完成的计数（含普通写失败）由上层并回 totals。
                    err.partialCounts = dict(counts)
                    raise
                # 1.9.10：写入失败的报错带上出错位置（栈第一帧），否则「name is not defined」这类
                #  ReferenceError 只有一句话，完全看不出是哪个变量在哪一行。
                frame = _err_frame(err)
                print(
                    f"[STRM] 写入失败 {target['outputPath']}：{_err_msg(err)}"
                    + (f"（{frame.strip()}）" if frame else ""),
                    flush=True,
                )
                writeFailureCount += 1
                if len(writeFailures) < 20:
                    writeFailures.append(f"{outName}：{_err_msg(err)}")
        # 审查第 1 条：写入失败按批聚合成一条 WARN 进记录（console 早就不入库，界面看不到）
        if writeFailureCount > 0:
            reasons = {}
            for line in writeFailures:
                parts = line.split("：")
                msg = "：".join(parts[1:]) if len(parts) > 1 else ""
                if not msg:
                    msg = str(line)
                reasons[msg] = reasons.get(msg, 0) + 1
            top = "；".join(
                f"{msg}" + (f"（{n} 次）" if n > 1 else "")
                for msg, n in sorted(
                    reasons.items(), key=lambda kv: kv[1], reverse=True
                )[:3]
            )
            self.recordLog(
                f"STRM 写入失败 {writeFailureCount} 个（配对 {mapping.get('name')}）：{top}"
                + (
                    f"；另有 {writeFailureCount - len(writeFailures)} 个同类未列出"
                    if len(writeFailures) < writeFailureCount
                    else ""
                ),
                "WARN", "STRM",
            )

        # 预扫阶段的限流：等 .strm 循环跑完再上抛（计数口径与改造前一致）
        if sidecarLimitErr is not None:
            sidecarLimitErr.partialCounts = dict(counts)
            raise sidecarLimitErr
        # 写入阶段被取消：跳过失效清理与记账，已写文件由下次同步修正
        if self._strmCancelled():
            return self._strmTimingDone(mapping, timing, counts)

        # 4) 增量清理：删除目标目录中本配对产生的、网盘已不存在的 .strm。
        #    只碰「本配对拥有」的文件（记录里没有，或记录就属于本配对）：多条配对共用一个输出
        #    目录时，不能把别人生成的 STRM 当失效删掉。
        records = self._getStrmRecords() or {}
        ownedByOthers = set()
        for record in records.values():
            if not record or not isinstance(record, dict):
                continue
            if _s(record.get("mapping_id")) == mappingId:
                continue
            owned = _s(record.get("path")).strip()
            if owned:
                ownedByOthers.add(owned)
        recordsByPath = {}
        for record in records.values():
            if not record or not isinstance(record, dict):
                continue
            recordPath = _s(record.get("path")).strip()
            if not recordPath:
                continue
            try:
                recordsByPath[os.path.abspath(recordPath)] = record
            except Exception:
                # 忽略非法路径
                pass
        if report:
            report({"phase": "finalize"})
        tClean = now_ms() if timing else 0
        if incremental:
            # 1.6.8：把"边扫边删"改成"先收集候选 → 过三道安全阀 → 再统一删除"。
            # 未触发阀门时，下面的删除循环与 1.6.7 **逐条等价**（同一遍历顺序、同一计数、
            # 同一 noteSelfUnlink/noteSelfCleaned 登记、同一失败处理）。
            cleanupCandidates = []

            def walkCollect(directory):
                if self._strmCancelled():
                    return
                try:
                    names = os.listdir(directory)
                except Exception:
                    return
                for name in names:
                    if self._strmCancelled():
                        return
                    fullPath = os.path.join(directory, name)
                    try:
                        st = _FsStat(os.stat(fullPath))
                    except Exception:
                        continue
                    if st.isDirectory():
                        walkCollect(fullPath)
                        continue
                    if not st.isFile():
                        continue
                    if not name.lower().endswith(".strm"):
                        continue
                    relPart = os.path.relpath(fullPath, targetDir).replace(os.sep, "/")
                    if relPart in expectedByRel:
                        continue
                    # P2 增量：本轮「因 uet 未变被跳过」的网盘目录，其下的文件不改判失效；
                    # 网盘已经不存在、或从没出现在列表里的目录不算跳过 → 照旧按失效清理。
                    if not fullMode and len(skippedPrefixes):
                        relDir = posixpath.dirname(str(relPart).replace("\\", "/"))
                        dirKey = "" if relDir == "." else relDir
                        underSkipped = False
                        for pfx in skippedPrefixes:
                            if dirKey == pfx or dirKey.startswith(pfx + "/"):
                                underSkipped = True
                                break
                        if underSkipped:
                            continue
                    if fullPath in ownedByOthers:
                        continue   # 别的配对的地盘，不碰
                    # 本轮新增保护：本次同步开始前 5 秒内写入的 .strm，或本轮刚记账的记录，一律跳过。
                    record = recordsByPath.get(os.path.abspath(fullPath))
                    recordSyncedMs = (
                        (js_int(record.get("synced_at"), 0) or 0) * 1000
                        if record
                        else 0
                    )
                    if (
                        st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS
                        or recordSyncedMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS
                    ):
                        counts["cleanup_skipped"] += 1
                        if report:
                            report({"phase": "finalize", "cleanup_skipped": 1})
                        _maybe_call(
                            self, "_skipTrace", "STRM", "清理失效 STRM", fullPath,
                            "S_NEW_FILE_PROTECTION", "本轮新增，保护 5 秒",
                        )
                        print(f"[STRM] 清理跳过（本轮新增）：{relPart}", flush=True)
                        continue
                    cleanupCandidates.append({"fullPath": fullPath, "relPart": relPart})

            __twc = now_ms()
            walkCollect(targetDir)
            if now_ms() - __twc > 2000:
                print(f"[BLOCK] cleanup-walk {now_ms() - __twc}ms", flush=True)

            # 1.6.8 清理安全阀：① 本轮有 .strm 写失败 → 不清理；② 删除比例超阈值 → 不清理；
            # ③ 连续三次删除量 CV 不稳 → 不清理。三者任一触发都只"拦住并暴露"，绝不擅自删除。
            guard = self._cleanupGuard(mappingId, {
                "candidateCount": len(cleanupCandidates),
                "expectedCount": len(expectedByRel),
                "errors": counts["errors"],
                "failures": writeFailures[:5],
                "force": bool(_mget(options, "forceCleanup")),
                "sample": [item["relPart"] for item in cleanupCandidates[:20]],
            })
            sidecarCtx = None
            # D6 统计（强制清理的独立核对结果），在下面的 else 分支里累加
            verifiedGone = 0
            verifySkipped = 0
            # 1.6.10：本轮"确实删掉过 .strm"的目录（去重）——只有这些目录才可能触发固定名清理
            touchedDirs = set()
            if _mget(guard, "trip"):
                # ⚠️ 绝不能把这些条目塞进 pending_confirm / tombstones：
                #    那个队列的语义是「本地 .strm 已消失 → 人工确认后删【网盘】」；
                #    而清理要删的是【本地】.strm，方向完全相反。复用它 = 用户点"确认"就删网盘文件。
                # 1.7.8：写失败时 force 也放不过 —— 明确告诉用户「先排查再清理」，并带上失败样例。
                raw_sample = _mget(guard, "failure_sample")
                failSample = raw_sample[:3] if isinstance(raw_sample, list) else []
                guard_reason = _mget(guard, "reason")
                guard_removed = _mget(guard, "removed")
                guard_ratio = _mget(guard, "ratio")
                failNote = (
                    "本轮有写操作失败，请先排查后再清理"
                    + ("（" + "；".join(str(x) for x in failSample) + "）" if failSample else "")
                    if guard_reason == "fail_writes"
                    else "可调 strm_cleanup_force 强制放行"
                )
                self._lastCleanupBlockedMessage = (
                    "本轮有写操作失败，请先排查后再清理"
                    if guard_reason == "fail_writes"
                    else ""
                )
                pct = _to_fixed(float(guard_ratio or 0) * 100, 2)
                print(
                    f"[STRM] 清理被安全阀拦下：配对 {mapping.get('name')}，候选 {guard_removed} 个（{pct}%），"
                    f"原因 {guard_reason}；本轮未删除任何文件；{failNote}",
                    flush=True,
                )
                self.recordLog(
                    f"清理被安全阀拦下：候选 {guard_removed} 个（{pct}%），原因 {guard_reason}；"
                    f"未删除任何文件；{failNote}",
                    "WARN", "STRM",
                )
                try:
                    self._appendHistory({
                        "ts": now_ms(), "type": "strm", "title": "清理被安全阀拦下",
                        "detail": f"配对 {mapping.get('name')}：候选 {guard_removed} 个（{pct}%），原因 {guard_reason}（未删除任何文件；{failNote}）",
                        "ok": False,
                    })
                except Exception as err:
                    print(f"[STRM] 清理审计历史写入失败：{_err_msg(err)}", flush=True)
            else:
                if _mget(guard, "forced") and _mget(guard, "reason"):
                    # 强制放行但仍记录"本应被拦"的理由与量级，供事后判断阀门是否误配
                    pct = _to_fixed(float(_mget(guard, "ratio") or 0) * 100, 2)
                    self.recordLog(
                        f"强制放行清理：配对 {mapping.get('name')}，候选 {_mget(guard, 'removed')} 个（{pct}%），"
                        f"本应因 {_mget(guard, 'reason')} 被拦；本次已跳过安全阀",
                        "WARN", "STRM",
                    )
                # 1.6.9：连带清理侧车（默认关）。只影响"删不删侧车"，**不影响安全阀口径**（仍只数 .strm）。
                cleanupSidecars = (
                    (self.store.getConfig() or {}).get("strm_cleanup_sidecars") is True
                )
                sidecarCtx = (
                    {
                        "targetDir": targetDir,
                        "syncStartedAt": syncStartedAt,
                        "counts": counts,
                        "mediaExts": mediaExts,
                        "recordsByPath": recordsByPath,
                        "candidateSet": {
                            os.path.abspath(item["fullPath"]) for item in cleanupCandidates
                        },
                        "survivingBasesByDir": {},
                        "stats": {"total": 0, "maxPerMedia": 0, "maxName": ""},
                    }
                    if cleanupSidecars
                    else None
                )
                # D6：强制清理跳过安全阀后，删哪些不能只信"本轮扫描没看到它"。
                # 每个候选都独立回查网盘：确认网盘确实没有这个媒体才删本地；查不到/查不动一律不删（fail-closed）。
                forceVerify = bool(_mget(options, "forceCleanup"))
                verifyBudget = 200 if forceVerify else 0
                verifiedGone = 0
                verifySkipped = 0
                for candidate in cleanupCandidates:
                    await yieldIfDue()
                    fullPath = candidate["fullPath"]
                    relPart = candidate["relPart"]
                    if forceVerify:
                        rec = recordsByPath.get(os.path.abspath(fullPath))
                        cloudPath = _s(rec.get("cloud_path")).strip() if rec else ""
                        if not cloudPath:
                            verifySkipped += 1
                            counts["cleanup_skipped"] += 1
                            if report:
                                report({"phase": "finalize", "cleanup_skipped": 1})
                            self.recordLog(
                                "强制清理跳过（记录里没有网盘坐标，无法独立核对）：" + relPart,
                                "WARN", "STRM",
                            )
                            continue
                        if verifyBudget <= 0:
                            verifySkipped += 1
                            counts["cleanup_skipped"] += 1
                            if report:
                                report({"phase": "finalize", "cleanup_skipped": 1})
                            continue   # 超出本轮核对额度：剩下的留到下一轮
                        verifyBudget -= 1
                        exists = None
                        try:
                            item = await client.getItem(cloudPath)
                            exists = True if _truthy(item) else False
                        except Exception:
                            exists = None    # 查不动 → 不删
                        if exists is True:
                            verifySkipped += 1
                            counts["cleanup_skipped"] += 1
                            if report:
                                report({"phase": "finalize", "cleanup_skipped": 1})
                            self.recordLog(
                                "强制清理跳过（网盘文件还在）：" + relPart,
                                "WARN", "STRM",
                            )
                            continue
                        if exists is None:
                            verifySkipped += 1
                            counts["cleanup_skipped"] += 1
                            if report:
                                report({"phase": "finalize", "cleanup_skipped": 1})
                            self.recordLog(
                                "强制清理跳过（网盘核对失败，按不删处理）：" + relPart,
                                "WARN", "STRM",
                            )
                            continue
                        verifiedGone += 1
                    # B3/R3-1：正在重传的路径不算「网盘已删」，本轮清理跳过它
                    if _set_size(busyPaths) > 0 and _set_has(busyPaths, fullPath):
                        counts["cleanup_skipped"] += 1
                        if report:
                            report({"phase": "finalize", "cleanup_skipped": 1})
                        print("[STRM] 重传进行中，跳过失效清理：" + relPart, flush=True)
                        continue
                    try:
                        # ⚠️ 顺序不能反：**先删侧车、再删 .strm**。
                        #    反过来的话，一旦侧车删失败就再也找不到这个媒体的文件名线索 → 永久残留；
                        #    而先删侧车失败时 .strm 还在，下一轮还会重试。
                        if sidecarCtx is not None:
                            self._removeMediaSidecars(sidecarCtx, candidate)
                        # 本应用自己的增量清理：先打「应用自删（同步清理）」标签再删；
                        # 同时登记给 _tick 的快照推断，并把路径记进本轮集合供账本清理豁免。
                        self._noteSelfDelete(fullPath, "sync_cleanup")
                        os.unlink(fullPath)
                        removedByCleanup.add(os.path.abspath(fullPath))
                        touchedDirs.add(os.path.dirname(fullPath))
                        counts["removed"] += 1
                        if report:
                            report({"phase": "finalize", "removed": 1})
                        if getattr(self, "_cleanupSamples", None) is None:
                            self._cleanupSamples = []
                        if len(self._cleanupSamples) < 3:
                            self._cleanupSamples.append(relPart)
                    except Exception as err:
                        self._clearSelfDelete(fullPath)
                        counts["errors"] += 1
                        if report:
                            report({"phase": "finalize", "errors": 1})
                        print(f"[STRM] 删除失败 {relPart}：{_err_msg(err)}", flush=True)
            cleanup_samples = getattr(self, "_cleanupSamples", None)
            if cleanup_samples and len(cleanup_samples):
                self.recordLog(
                    f"[STRM] 失效清理：本轮删除 {counts['removed']} 个"
                    + (
                        f"（样本：{'、'.join(str(x) for x in cleanup_samples)}）"
                        if cleanup_samples
                        else ""
                    ),
                    "INFO", "STRM",
                )
                self._cleanupSamples = None
            if bool(_mget(options, "forceCleanup")) and (verifiedGone or verifySkipped):
                self.recordLog(
                    f"强制清理：独立核对通过 {verifiedGone} 个、跳过 {verifySkipped} 个（网盘还在/核对失败/超出本轮额度）",
                    "INFO" if verifiedGone else "WARN", "STRM",
                )
            if self._strmCancelled():
                # 1.6.5：取消恰好落在清理之后、第 5 步之前时，已删文件的记录还只在内存里。
                # 直接返回 → 记录不落盘 → 下一次关闭态扫描（每 30s）把「记录在、文件不在」补记成
                # source=sweep 意图（等于缺陷从另一条通道复现）。这里先按第 5 步同一口径清掉这些记录再落盘：
                # 只删记录、不写意图。
                if len(removedByCleanup):
                    for key in list(records.keys()):
                        rec = records.get(key)
                        p = _s(rec.get("path")) if isinstance(rec, dict) else ""
                        if p and os.path.abspath(p) in removedByCleanup:
                            del records[key]
                    try:
                        self._saveStrmRecords(records)
                    except Exception as err:
                        print(
                            f"[STRM] 取消后清理记录失败（下次同步会补清）：{_err_msg(err)}",
                            flush=True,
                        )
                return self._strmTimingDone(mapping, timing, counts)
            # 1.6.10：固定名刮削件（poster.jpg / fanart.jpg / movie.nfo / season*）
            # **只在「该目录（含子树）已经一个媒体都不剩」时才删**。放在这里是因为
            # "最后一个媒体"只有整个删除循环结束后才知道；上面取消分支已 return，故取消时整段跳过。
            if sidecarCtx is not None and len(touchedDirs):
                mediaExtSuperset = set(DEFAULT_MEDIA_EXT_SUPERSET)
                if mediaExts:
                    mediaExtSuperset.update(mediaExts)
                dirsCleared = 0
                for dir_path in touchedDirs:
                    try:
                        budget = {"n": 0, "errors": 0}
                        if self._subtreeHasMedia(dir_path, mediaExtSuperset, 0, budget):
                            # 判定中遇到读不动/stat 失败：计入 errors（可见），并且**不删**（fail-closed）
                            if budget.get("errors"):
                                counts["fixed_scrapes_errors"] += budget["errors"]
                            continue
                        n = self._removeFixedScrapes(dir_path, {
                            "counts": counts,
                            "syncStartedAt": syncStartedAt,
                            "targetDir": targetDir,
                        })
                        if n > 0:
                            dirsCleared += 1
                    except Exception as err:
                        counts["fixed_scrapes_errors"] += 1
                        print(
                            f"[STRM] 固定名清理异常（不影响已删的 .strm）：{_err_msg(err)}",
                            flush=True,
                        )
                if counts["fixed_scrapes_removed"] > 0 or counts["fixed_scrapes_errors"] > 0:
                    print(
                        f"[STRM] 固定名清理：删除{counts['fixed_scrapes_removed']}，失败{counts['fixed_scrapes_errors']}"
                        f"（涉及{dirsCleared} 个目录）",
                        flush=True,
                    )
                    if (
                        dirsCleared > FIXED_SCRAPE_MAX_DIRS
                        or counts["fixed_scrapes_removed"] > FIXED_SCRAPE_MAX_FILES
                    ):
                        print(
                            f"[STRM] 本轮在{dirsCleared} 个目录删除了固定名刮削件（共{counts['fixed_scrapes_removed']} 个）；"
                            f"若不符合预期，请检查配对路径与挂载状态",
                            flush=True,
                        )
            if counts["removed"] > 0 or counts["cleanup_skipped"] > 0:
                print(
                    f"[STRM] 失效清理：删除 {counts['removed']}，跳过本轮新增 {counts['cleanup_skipped']}",
                    flush=True,
                )
            if counts["sidecars_removed"] > 0 or counts["sidecars_errors"] > 0:
                print(
                    f"[STRM] 连带清理侧车：删除 {counts['sidecars_removed']}，失败 {counts['sidecars_errors']}",
                    flush=True,
                )
                if sidecarCtx is not None and (
                    counts["sidecars_removed"] > 50
                    or sidecarCtx["stats"]["maxPerMedia"] > 20
                ):
                    print(
                        f"[STRM] 连带清理侧车数量偏多：本轮 {counts['sidecars_removed']} 个"
                        f"（单条最多 {sidecarCtx['stats']['maxPerMedia']} 个：{sidecarCtx['stats']['maxName']}）；"
                        f"若不符合预期请检查 strm_cleanup_sidecars",
                        flush=True,
                    )

        if timing:
            timing["cleanMs"] += now_ms() - tClean
            timing["cleanN"] += 1

        # 5) 记账：每个生成出来的 .strm 一条记录，媒体账本与网盘核对都读它。
        #    文件没换过（同一 pickcode）就保留上一轮的核对结果，不必重问 115。
        nowSec = now_ms() // 1000
        for outName, target in expectedByRel.items():
            await yieldIfDue()
            # B3/R3-1：正在重传的路径不写回（避免半轮同步把旧身份写回去）
            # P0-6：原代码误用了未定义的 outPath（busyPaths 非空时抛 ReferenceError），改用本轮输出绝对路径
            if _set_size(busyPaths) > 0 and _set_has(busyPaths, target["outputPath"]):
                counts["skipped"] += 1
                if report:
                    report({"phase": "finalize", "skipped": 1})
                continue
            self._upsertStrmRecord(records, {
                "mapping_id": mappingId,
                "mapping_name": _s(mapping.get("name")),
                "rel": outName,
                "path": target["outputPath"],
                "name": target["file"]["name"],
                "size": target["file"]["size"],
                "mtime": target["file"]["mtime"],
                "pickcode": target["file"]["pickcode"],
                "cloud_path": target["file"]["cloudPath"],
                "cloud_dir": target["file"]["cloudDir"],
                "source_cid": _js_str(sourceCid),
                "source_path": _s(mapping.get("source_path") or mapping.get("source_name") or ""),
                "target_dir": _js_str(targetDir),
                "synced_at": nowSec,
            })
        # 磁盘上已经不存在的记录：P0-1 先写删除意图（落盘成功），再清账本。
        # 反序（先清账本再记）会在中途失败时同时丢掉「文件没了」和「该删网盘」的证据。
        # 输出目录不可读（未挂载/权限变更）时整段跳过：existsSync 为 false 不代表用户删了。
        __tSave0 = now_ms()
        outDirReadable = True
        try:
            os.listdir(targetDir)
        except Exception:
            outDirReadable = False
        if not outDirReadable:
            print(
                f"[STRM] 输出目录不可读，跳过记录清理与意图记录：{targetDir}",
                flush=True,
            )
        for key in (list(records.keys()) if outDirReadable else []):
            record = records.get(key)
            if not record or not isinstance(record, dict):
                del records[key]
                continue
            if _s(record.get("mapping_id")) != mappingId:
                continue
            owned = _s(record.get("path"))
            if not owned:
                continue
            exists = True
            try:
                exists = os.path.exists(owned)
            except Exception:
                exists = True
            if exists:
                continue
            # 1.6.5：同步自身的失效清理已经处理过这个文件 —— 只清账本记录，绝不写「用户删除」意图。
            if os.path.abspath(owned) in removedByCleanup:
                del records[key]
                continue
            if not self._recordDeleteIntent(owned, record, "sync"):
                continue   # 记账失败 → 保留记录
            del records[key]
        self._saveStrmRecords(records)
        if now_ms() - __tSave0 > 500:
            print(
                f"[BLOCK] 记录保存 {now_ms() - __tSave0}ms（{len(records)} 条）",
                flush=True,
            )
        __tFlush0 = now_ms()
        try:
            if fullMode:
                dirState.markFull(now_ms())
            if fullMode:
                self._strmRememberDirsTotal(mappingId, len(scannedPrefixes))
            if now_ms() - __tFlush0 > 500:
                print(
                    f"[BLOCK] 目录状态落盘 {now_ms() - __tFlush0}ms",
                    flush=True,
                )
            # 硬规则：全量生成结束后对齐两个账本的身份（只改 pickcode，以云端列目录为准）
            if fullMode:
                __tAlign = now_ms()
                try:
                    self._alignLedgerIdentities()
                except Exception:
                    # 对齐失败不影响同步结果
                    pass
                if now_ms() - __tAlign > 500:
                    print(f"[BLOCK] 身份对齐 {now_ms() - __tAlign}ms", flush=True)
            dirState.flush()
        except Exception:
            _maybe_call(self, "_probe", "strm_dir_state_flush")
            # 状态落盘失败不影响同步
        print(
            f"[STRM][sync] mode={mode} 目录 扫 {len(scannedPrefixes)}/跳 {skippedCloudDirs}"
            f" 文件 {len(expectedByRel)}",
            flush=True,
        )
        if getattr(self, "_strmTraceT0", 0):
            ms = now_ms() - self._strmTraceT0
            try:
                self.recordLog(
                    f"[同步跟踪] 本轮结束 用时 {_js_round(ms / 1000)}s 目录 {len(scannedPrefixes)} 文件 {len(expectedByRel)}"
                    f" filesFound 最后变化 {getattr(self, '_strmTraceFiles', 0) or 0} 90s缓存 命中 {getattr(self, '_browseTraceHit', 0) or 0} / 未命中 {getattr(self, '_browseTraceMiss', 0) or 0}",
                    "INFO", "STRM",
                )
            except Exception:
                pass
            self._strmTraceT0 = 0
        return self._strmTimingDone(mapping, timing, counts)

    # 1.6.9：从一条 .strm 反推它对应的媒体 base（小写）。推不出来返回 ""（调用方必须放弃删侧车）。
    # 优先级：① 账本 record.name（网盘真实文件名）→ 去最后一个扩展名；
    #         ② 磁盘名去 .strm 后，若仍以「已知媒体扩展名」结尾，再剥一层。
    def _mediaBaseFromStrm(self, strmPath, record, mediaExts):
        fromRecord = _s(_mget(record, "name")).strip()
        if fromRecord:
            dot = fromRecord.rfind(".")
            return fromRecord[:dot].lower() if dot > 0 else fromRecord.lower()
        fileName = os.path.basename(_s(strmPath))
        if not re.search(r"\.strm$", fileName, re.IGNORECASE):
            return ""
        stem = re.sub(r"\.strm$", "", fileName, flags=re.IGNORECASE)
        dot = stem.rfind(".")
        if dot > 0:
            ext = stem[dot:].lower()
            if not mediaExts or ext not in mediaExts:
                return ""   # 剥不出来 → 不猜
            stem = stem[:dot]
        return stem.strip().lower()

    # 1.6.9：从 .strm 推「完整媒体文件名」（如 影片.mkv），用于"完整前缀"匹配。
    # 账本优先；磁盘名只在"去 .strm 后仍带媒体扩展名"时可用，否则返回 ""（单扩展名推不出）。
    def _mediaFullNameFromStrm(self, strmPath, record, mediaExts):
        fromRecord = _s(_mget(record, "name")).strip()
        if fromRecord:
            return fromRecord.lower()
        fileName = os.path.basename(_s(strmPath))
        if not re.search(r"\.strm$", fileName, re.IGNORECASE):
            return ""
        stem = re.sub(r"\.strm$", "", fileName, flags=re.IGNORECASE)
        dot = stem.rfind(".")
        if dot > 0 and mediaExts and stem[dot:].lower() in mediaExts:
            return stem.lower()
        return ""

    # 1.6.9：连带删除「只属于这个媒体」的侧车。
    def _removeMediaSidecars(self, ctx, candidate):
        counts = ctx["counts"]
        targetDir = ctx["targetDir"]
        syncStartedAt = ctx["syncStartedAt"]
        strmPath = candidate["fullPath"]
        try:
            record = ctx["recordsByPath"].get(os.path.abspath(strmPath))
            base = self._mediaBaseFromStrm(strmPath, record, ctx["mediaExts"])
            fullName = self._mediaFullNameFromStrm(strmPath, record, ctx["mediaExts"])
            if not base and not fullName:
                return 0      # 推不出来 → 一个都不删

            dir_path = os.path.abspath(os.path.dirname(strmPath))
            root = os.path.abspath(targetDir)
            if dir_path != root and not dir_path.startswith(root + os.sep):
                return 0   # 防越界

            # 同 base 仍存活的 .strm（本轮要删的都不算存活）→ base 级匹配禁用
            surviving = ctx["survivingBasesByDir"].get(dir_path)
            if surviving is None:
                surviving = set()
                try:
                    all_names = os.listdir(dir_path)
                except Exception:
                    all_names = []
                for name in all_names:
                    if not name.lower().endswith(".strm"):
                        continue
                    full = os.path.abspath(os.path.join(dir_path, name))
                    if full in ctx["candidateSet"]:
                        continue
                    sibBase = self._mediaBaseFromStrm(
                        full, ctx["recordsByPath"].get(full), ctx["mediaExts"]
                    )
                    if sibBase:
                        surviving.add(sibBase)
                ctx["survivingBasesByDir"][dir_path] = surviving

            try:
                names = os.listdir(dir_path)
            except Exception as err:
                counts["sidecars_errors"] += 1
                print(
                    f"[STRM] 连带清理侧车：目录不可读 {dir_path}：{_err_msg(err)}",
                    flush=True,
                )
                return 0

            removed = 0
            for name in names:
                lower = name.lower()
                if lower.endswith(".strm"):
                    continue                       # 绝不碰别的投影
                if any(regex.search(name) for regex in FIXED_SCRAPE_NAMES):
                    continue                       # 固定名永远赢
                ext = os.path.splitext(name)[1].lower()
                isSub = ext in SUBTITLE_EXT
                isScrapeExt = ext in (".nfo", ".jpg", ".png", ".webp")
                if not isSub and not isScrapeExt:
                    continue                       # 白名单外不删

                full = os.path.join(dir_path, name)
                try:
                    st = _FsStat(os.stat(full))
                except Exception:
                    continue
                if not st.isFile():
                    continue                       # 目录/符号链接不碰
                if st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS:
                    continue                       # 5 秒宽限

                stem = name[:len(name) - len(ext)].lower()
                isImageExt = ext in (".jpg", ".png", ".webp")

                def suffixOf(prefix):
                    return stem[len(prefix):] if stem.startswith(prefix) else None

                # ③ 完整媒体名前缀：影片.mkv.nfo / 影片.mp4-poster.jpg（无歧义，永远放行）
                byFullName = False
                if fullName:
                    if stem == fullName:
                        byFullName = True
                    else:
                        sfx = suffixOf(f"{fullName}-")
                        if sfx is not None and isImageExt and sfx in SCRAPE_SUFFIXES:
                            byFullName = True

                # ①② base 级匹配：仅当同 base 没有存活投影时才允许
                byBase = False
                if base not in surviving:
                    if stem == base:
                        byBase = True
                    else:
                        sfx = suffixOf(f"{base}-")
                        if sfx is not None and isImageExt and sfx in SCRAPE_SUFFIXES:
                            byBase = True

                if not byFullName and not byBase:
                    continue

                try:
                    os.unlink(full)
                    counts["sidecars_removed"] += 1
                    removed += 1
                    print(
                        f"[STRM] 连带删除侧车：{os.path.relpath(full, targetDir)}",
                        flush=True,
                    )
                except Exception as err:
                    if _err_has_code(err, "ENOENT"):
                        counts["sidecars_removed"] += 1   # 并发/重试：已不存在视为成功
                        removed += 1
                    else:
                        counts["sidecars_errors"] += 1
                        print(
                            f"[STRM] 连带删除侧车失败 {name}：{_err_msg(err)}",
                            flush=True,
                        )
            if removed > 0:
                ctx["stats"]["total"] += removed
                if removed > ctx["stats"]["maxPerMedia"]:
                    ctx["stats"]["maxPerMedia"] = removed
                    ctx["stats"]["maxName"] = os.path.relpath(strmPath, targetDir)
            return removed
        except Exception as err:
            counts["sidecars_errors"] += 1
            print(
                f"[STRM] 连带清理侧车异常（不影响 .strm 删除）：{_err_msg(err)}",
                flush=True,
            )
            return 0

    # 1.6.10：判断目录（含子树）里是否还存在媒体。**fail-closed**：
    # readdir 抛错 / 符号链接 / 超深度 / 超条目 / lstat 失败 —— 一律返回 True（当作还有媒体）。
    def _subtreeHasMedia(self, dir_path, mediaExt, depth, budget):
        if depth > FIXED_SCRAPE_SCAN_MAX_DEPTH:
            return True         # 超深度 → 当作还有
        try:
            names = os.listdir(dir_path)
        except Exception:
            budget["errors"] = (budget.get("errors") or 0) + 1   # 读不动：计数 + 当作还有
            return True
        for name in names:
            budget["n"] = (budget.get("n") or 0) + 1
            if budget["n"] > FIXED_SCRAPE_SCAN_MAX_ENTRIES:
                return True   # 超条目 → 当作还有
            full = os.path.join(dir_path, name)
            try:
                st = _FsStat(os.lstat(full))   # lstat：不跟随符号链接
            except Exception:
                budget["errors"] = (budget.get("errors") or 0) + 1   # stat 失败：计数 + 当作还有
                return True
            if st.isSymbolicLink():
                return True                       # 符链 → 当作还有（不猜）
            if st.isDirectory():
                if self._subtreeHasMedia(full, mediaExt, depth + 1, budget):
                    return True
                continue
            if not st.isFile():
                continue
            lower = name.lower()
            if lower.endswith(".strm"):
                return True                       # 投影 = 网盘还有这个媒体
            if os.path.splitext(lower)[1] in mediaExt:
                return True                       # 真实媒体文件也算
        return False

    # 1.6.10：删除某个目录**本层**的固定名刮削件（poster.jpg / fanart.jpg / movie.nfo / season*）。
    # 只在"该目录子树已无媒体"时由调用方触发；不递归、不删目录、失败只计数不抛。
    def _removeFixedScrapes(self, dir_path, ctx):
        counts = ctx["counts"]
        syncStartedAt = ctx["syncStartedAt"]
        targetDir = ctx["targetDir"]
        try:
            names = os.listdir(dir_path)
        except Exception as err:
            counts["fixed_scrapes_errors"] += 1
            print(
                f"[STRM] 固定名清理：目录不可读 {dir_path}：{_err_msg(err)}",
                flush=True,
            )
            return 0
        removed = 0
        for name in names:
            if not any(regex.search(name) for regex in FIXED_SCRAPE_NAMES):
                continue   # 只认白名单
            full = os.path.join(dir_path, name)
            try:
                st = _FsStat(os.lstat(full))
            except Exception:
                counts["fixed_scrapes_errors"] += 1
                continue
            if not st.isFile():
                continue                                     # 目录/符链不碰
            if st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS:
                continue                                     # 5 秒宽限
            try:
                os.unlink(full)
                counts["fixed_scrapes_removed"] += 1
                removed += 1
                print(
                    f"[STRM] 目录已无媒体，清理固定名刮削件：{os.path.relpath(full, targetDir)}",
                    flush=True,
                )
            except Exception as err:
                if _err_has_code(err, "ENOENT"):
                    counts["fixed_scrapes_removed"] += 1      # 并发/重试：已不存在视为成功
                    removed += 1
                else:
                    counts["fixed_scrapes_errors"] += 1
                    print(
                        f"[STRM] 固定名清理失败 {name}：{_err_msg(err)}",
                        flush=True,
                    )
        return removed

    async def _copySidecarFile(self, client, sidecar, outDir, counts, label, failed, timing):
        # 1.6.4：失败负缓存（`failed` 由调用方按「单次同步」持有，同步结束即丢弃，绝不跨会话）。
        # 键取 pickcode + 期望大小，而不是路径：网盘同名文件被替换后（pickcode / size 变）必须重试。
        failKey = f"{sidecar.get('pickcode') or ''}\u0000{sidecar.get('size') or 0}"
        outPath = os.path.join(outDir, sidecar["name"])
        is_nfo = sidecar["name"].lower().endswith(".nfo")
        oldBytes = None
        if is_nfo:
            try:
                with open(outPath, "rb") as fh:
                    oldBytes = fh.read()
            except Exception:
                oldBytes = None
        skip = False
        tSide = now_ms() if timing else 0
        try:
            st = _FsStat(os.stat(outPath))
            if st.isFile() and st.size == sidecar.get("size"):
                skip = True
        except Exception:
            # 不存在则下载
            pass
        if timing:
            timing["sideMs"] += now_ms() - tSide
            timing["sideN"] += 1
        if skip:
            return 1
        # 本地已一致 → 照常计「跳过」（上面的分支先返回），不受失败缓存影响；
        # 只有"这次同步已经下载失败过"才跳过重试，避免占住 download_link 的 1 QPS。
        if failed is not None and failKey in failed:
            return 0
        tDl = now_ms() if timing else 0
        try:
            __td = now_ms()
            await client.downloadFile(sidecar["pickcode"], outPath, True, sidecar.get("size"))
            __dMs = now_ms() - __td
            if __dMs > 2000:
                print(f"[BLOCK] sidecar-download {outPath} {__dMs}ms", flush=True)
            if timing:
                timing["dlMs"] += now_ms() - tDl
                timing["dlN"] += 1
            # 2026-12-30：云端坏侧车曾把翻译拒答文本覆盖回本地已修好的 NFO；
            # 下载后校验 <title>，命中拒答则原子恢复本地好版本，无好版本则删除坏文件。
            if is_nfo and _nfo_refusal_title(outPath):
                tmpPath = outPath + ".tmp-refusal"
                try:
                    restored = False
                    if oldBytes is not None:
                        with open(tmpPath, "wb") as fh:
                            fh.write(oldBytes)
                        if not _nfo_refusal_title(tmpPath):
                            os.replace(tmpPath, outPath)
                            restored = True
                        else:
                            os.unlink(tmpPath)
                    if not restored:
                        os.unlink(outPath)
                    print(f"[STRM] 拒绝云端拒答 NFO 覆盖 {outPath}", flush=True)
                except Exception as err:
                    try:
                        if os.path.exists(tmpPath):
                            os.unlink(tmpPath)
                    except Exception:
                        pass
                    print(f"[STRM] 恢复本地 NFO 失败 {outPath}：{_err_msg(err)}", flush=True)
                return 0
            if sidecar.get("kind") == "subtitle":
                counts["subtitles"] += 1
            else:
                counts["scrapes"] += 1
            return 0
        except Exception as err:
            # P0-2 B1：上游限流不是「单个附件下载失败」。这里吞掉会让整轮限流伪装成
            # 普通失败（任务 done），必须原样上抛给写回阶段与任务终态统一处理。
            if isinstance(err, U115AccessLimitError):
                raise
            if failed is not None:
                failed.add(failKey)
            if sidecar.get("kind") == "subtitle":
                counts["subtitles_errors"] += 1
            else:
                counts["scrapes_errors"] += 1
            print(
                f"[STRM] {label}下载失败 {sidecar['name']}: {_err_msg(err)}",
                flush=True,
            )
            return 0

    async def _resolveSourcePath(self, client, mapping, sourceCid):
        stored = _s(
            (mapping or {}).get("source_path") or (mapping or {}).get("source_name") or ""
        ).strip()
        if stored.startswith("/"):
            return re.sub(r"/+$", "", stored) or "/"
        if _js_str(sourceCid) == "0":
            return "/"
        try:
            item = await client.getItemById(_js_str(sourceCid))
            resolved = _s(_mget(item, "path")).strip() if item else ""
            if resolved.startswith("/"):
                return re.sub(r"/+$", "", resolved) or "/"
        except Exception as err:
            print(
                f"[STRM] 解析源目录云路径失败（{sourceCid}）：{_err_msg(err)}",
                flush=True,
            )
        return ""

    # 硬规则：全量生成结束后，上传台账与 strm_records 的 pickcode 必须一致。
    # 以 strm_records（= 云端列目录拿到的真实身份）为准，回写上传台账里过期的身份。
    # 只改 pickcode 字段，不动大小/时间/路径。
    def _alignLedgerIdentities(self):
        changed = 0
        samples = []
        try:
            config = self.store.getConfig() or {}
            strm = self.store.getStrmRecords() or {}
            upStore = self.store.getUploadRecords()
            up = None
            if upStore is not None:
                to_dict = getattr(upStore, "toDict", None) or getattr(upStore, "to_dict", None)
                if callable(to_dict):
                    up = to_dict()
            if up is None:
                return {"changed": 0, "samples": samples}
            raw_maps = config.get("upload_mappings") or []
            srcRoots = []
            for m in raw_maps:
                if isinstance(m, dict) and m.get("enabled") is not False:
                    s = re.sub(r"/+$", "", _s(m.get("source")))
                    if s:
                        srcRoots.append(s)
            byLocalPath = {}
            byNameSize = {}   # 兜底：同名+同大小（唯一时才用）
            for rec in strm.values():
                if not rec or not isinstance(rec, dict):
                    continue
                pc = _s(rec.get("pickcode"))
                rel = _s(rec.get("rel"))
                name = _s(rec.get("name"))
                if not pc or not rel or not name:
                    continue
                relDir = rel[:rel.rfind("/")] if "/" in rel else ""
                for root in srcRoots:
                    byLocalPath[root + "/" + (relDir + "/" if relDir else "") + name] = pc
                nk = name.lower() + "|" + str(js_number(rec.get("size"), 0) or 0)
                if nk in byNameSize:
                    byNameSize[nk] = None   # 多个同名同大小 → 不猜
                else:
                    byNameSize[nk] = pc
            stamp = iso_now()
            for filePath, rec in up.items():
                if not rec or not isinstance(rec, dict):
                    continue
                want = byLocalPath.get(filePath)
                if not want:
                    nk = os.path.basename(str(filePath)).lower() + "|" + str(js_number(rec.get("size"), 0) or 0)
                    want = byNameSize.get(nk) or ""
                if not want:
                    continue
                if _s(rec.get("pickcode")) == want:
                    continue
                if len(samples) < 5:
                    samples.append({
                        "path": filePath,
                        "from": _s(rec.get("pickcode")),
                        "to": want,
                    })
                upStore.updateMetadata(filePath, {
                    "pickcode": want,
                    "identity_status": "aligned",
                    "identity_aligned_at": stamp,
                })
                changed += 1
            if changed:
                self.store.saveUploadRecords(upStore)
                self.recordLog(
                    f"全量生成后身份对齐：回写 {changed} 条上传记录的文件编号（以云端列目录为准）",
                    "WARN", "UPLOAD",
                )
        except Exception as err:
            self.recordLog("全量生成后身份对齐失败：" + _err_msg(err), "WARN", "UPLOAD")
        return {"changed": changed, "samples": samples}

    # 上传响应里的 pickcode 有两种编码：17 位（与列目录一致）和 24 位十六进制（对不上）。
    # 只有 17 位才写台账；24 位留空，等下一次列目录按「同名 + 同大小」回填，避免身份永远对不上。
    def _pickcodeForLedger(self, raw):
        pc = _s(raw).strip()
        if not pc:
            return ""
        if re.match(r"^[0-9a-fA-F]{24}$", pc):
            return ""
        return pc if re.match(r"^[0-9A-Za-z]{17}$", pc) else ""

    # 用一次已有的目录列表，把台账里「身份为空/24 位」的记录按 同名+同大小 回填成真实 17 位 id。
    def _reconcileRecordIdentity(self, records, filePath, localName, items, localSize):
        if not records or not isinstance(items, list):
            return False
        rec = records.get(filePath) if hasattr(records, "get") else None
        if not rec or not isinstance(rec, dict):
            return False
        cur = _s(rec.get("pickcode"))
        if cur and not re.match(r"^[0-9a-fA-F]{24}$", cur):
            return False   # 已经是正常身份
        size = js_number(localSize or rec.get("size") or 0, 0)
        local_name = _s(localName)
        same = []
        for it in items:
            if not it or not isinstance(it, dict):
                continue
            if U115Client._isDirectory(it) is True:
                continue
            if U115Client._itemName(it) != local_name:
                continue
            if size and js_number(U115Client._itemSize(it) or 0, 0) != size:
                continue
            same.append(it)
        if len(same) != 1:
            return False   # 多个候选不猜
        pc = self._pickcodeForLedger(itemPickcode(same[0]))
        if not pc:
            return False
        records.updateMetadata(filePath, {"pickcode": pc})
        return True

    async def _parkCloudDuplicate(self, client, dirId, localName, options=None):
        name = _s(localName)
        if not dirId or not name:
            return {"ok": True, "dirId": "", "parked": None, "skipped": True}
        items = await client.getDirList(dirId)
        same = [
            it for it in (items if isinstance(items, list) else [])
            if it and isinstance(it, dict)
            and U115Client._isDirectory(it) is not True
            and U115Client._itemName(it) == name
        ]
        if len(same) == 0:
            return {
                "ok": True,
                "dirId": dirId,
                "parked": None,
                "listing": items if isinstance(items, list) else [],
            }
        # 复用这次目录列表做身份冲突判定（不再多发一次请求，保证上传不变慢）：
        # 调用方给 onSameName 时，先问一句再决定要不要让位。
        onSameNameRaw = _mget(options, "onSameName")
        onSameName = onSameNameRaw if callable(onSameNameRaw) else None
        if onSameName and len(same) >= 1:
            remote = same[0] if len(same) == 1 else None
            remotePickcode = _s(itemPickcode(remote)) if remote else ""
            verdict = None
            try:
                res = onSameName(remote, remotePickcode, len(same))
                if inspect.isawaitable(res):
                    res = await res
                verdict = res
            except Exception as err:
                # 判定本身出错时不再无条件放行，交给冲突策略处理（默认挂起询问），
                # 避免身份不明时直接覆盖网盘同名文件。
                verdict = {
                    "proceed": False,
                    "reason": "identity_check_failed",
                    "policy": "error",
                }
                _ = err
            if verdict and _mget(verdict, "proceed") is False:
                return {
                    "ok": False,
                    "deferred": True,
                    "dirId": dirId,
                    "parked": None,
                    "reason": _s(_mget(verdict, "reason")) or "identity_conflict",
                    "remotePickcode": remotePickcode,
                    "policy": _s(_mget(verdict, "policy")),
                }
        if len(same) > 1:
            return {
                "ok": False,
                "dirId": dirId,
                "parked": None,
                "reason": "目录里已有 " + str(len(same)) + " 个同名文件，无法确定要换哪个，已中止（未删除任何文件）",
            }
        target = same[0]
        target_id = _s(U115Client._itemId(target))
        if not target_id:
            return {"ok": False, "dirId": dirId, "parked": None, "reason": "同名文件缺少文件 ID"}
        backupName = f"{name}.p115-old-{now_ms()}.tmp"
        await client.renameItem(target_id, backupName)
        return {
            "ok": True,
            "dirId": dirId,
            "parked": {
                "id": target_id,
                "backupName": backupName,
                "pickcode": _s(itemPickcode(target)),
            },
            "listing": items if isinstance(items, list) else [],
        }

    # 上传失败 → 把让位的旧文件改回原名（新文件已出现时不动，避免反而造出同名两份）。
    async def _restoreParkedDuplicate(self, client, dirId, parked, localName):
        parked_id = _mget(parked, "id")
        if not parked or not parked_id:
            return {"restored": False, "reason": "no_parked"}
        try:
            items = await client.getDirList(dirId)
            local_name = _s(localName)
            occupied = any(
                it and isinstance(it, dict)
                and U115Client._isDirectory(it) is not True
                and U115Client._itemName(it) == local_name
                for it in (items if isinstance(items, list) else [])
            )
            if occupied:
                self.recordLog(
                    "上传失败但目录里已存在同名文件，旧文件保持改名状态 "
                    + _s(_mget(parked, "backupName")) + "（未删除）",
                    "ERROR", "UPLOAD",
                )
                return {"restored": False, "reason": "occupied"}
            await client.renameItem(parked_id, _s(localName))
            return {"restored": True}
        except Exception as err:
            self.recordLog(
                "恢复旧文件名失败：" + _s(_mget(parked, "backupName"))
                + "（" + _err_or_self(err) + "），文件未删除，请手工改回",
                "ERROR", "UPLOAD",
            )
            return {"restored": False, "reason": _err_or_self(err)}

    # 上传成功 → 删掉让位的旧文件，并自校验「该目录下只有一个同名文件」。
    async def _finalizeParkedDuplicate(self, client, dirId, parked, localName, result):
        name = _s(localName)
        parked_id = _mget(parked, "id")
        if parked and parked_id:
            try:
                await client.deleteFile([parked_id])
            except Exception as err:
                self.recordLog(
                    "旧文件删除失败：" + _s(_mget(parked, "backupName"))
                    + "（" + _err_or_self(err) + "）；新文件已上传，旧文件仍以改名形式保留",
                    "ERROR", "UPLOAD",
                )
        if not dirId or not name:
            return {"verified": False, "reason": "no_dir"}
        try:
            items = await client.getDirList(dirId)
            same = [
                it for it in (items if isinstance(items, list) else [])
                if it and isinstance(it, dict)
                and U115Client._isDirectory(it) is not True
                and U115Client._itemName(it) == name
            ]
            file_item = _mget(result, "fileItem") if result else None
            newPick = _s(_mget(file_item, "pickcode")) if _truthy(file_item) else ""
            if len(same) != 1:
                self.recordLog(
                    "上传后自校验失败：" + name + " 在网盘有 " + str(len(same))
                    + " 个同名文件（应为 1），已保留现场未删除任何文件",
                    "ERROR", "UPLOAD",
                )
                return {"verified": False, "reason": "count=" + str(len(same))}
            only = _s(itemPickcode(same[0]))
            # 115 上传接口与列目录返回的标识是两种编码，不能直接字面比较：
            # 同形才比身份；不同形只按「同名数量」判定，并留一条 WARN 便于排障。
            if newPick and only and only != newPick:
                self.recordLog(
                    "上传后自校验：" + name + " 同名数量正确（1 个），但两种接口的身份编码不同（" + only + " / " + newPick
                    + "），按数量判定通过",
                    "WARN", "UPLOAD",
                )
                return {"verified": True, "count": 1, "pickcode_forms_differ": True}
            return {"verified": True, "count": 1}
        except Exception as err:
            self.recordLog(
                "上传后自校验无法执行：" + name + "（" + _err_or_self(err) + "），未做任何删除",
                "WARN", "UPLOAD",
            )
            return {"verified": False, "reason": _err_or_self(err)}

    def _uploadedFileFacts(self, filePath, result):
        item = (_mget(result, "fileItem") if result else None) or {}
        size = js_int(_mget(item, "size") or 0, 0) or 0
        mtime = js_int(_mget(item, "mtime") or 0, 0) or 0
        if not size or not mtime:
            try:
                st = _FsStat(os.stat(str(filePath or "")))
                if not size:
                    size = js_number(st.size, 0) or 0
                if not mtime:
                    mtime = _js_round(js_number(st.mtimeMs, 0) or 0)
            except Exception:
                # 源文件已被删（如上传后删源）：保持 0，等下次同步补
                pass
        return {
            "name": os.path.basename(str(filePath or "")),
            "pickcode": _s(_mget(item, "pickcode")),
            "size": size,
            "mtime": mtime,
        }

    def _syncStrmIdentityForPath(self, localPath, identity):
        info = (
            identity
            if identity is not None and not isinstance(identity, (str, int, float, bool, list))
            else {}
        )
        target = ""
        try:
            target = os.path.abspath(_s(localPath))
        except Exception:
            target = ""
        if not target:
            return {"updated": 0, "reason": "no_path"}
        nextPick = _s(_mget(info, "pickcode"))
        if not nextPick:
            return {"updated": 0, "reason": "no_pickcode"}
        updated = 0
        try:
            records = self._getStrmRecords() or {}
            nowSec = now_ms() // 1000
            for key in list(records.keys()):
                rec = records.get(key)
                if not rec or not isinstance(rec, dict):
                    continue
                recPath = ""
                try:
                    recPath = os.path.abspath(_s(rec.get("path")))
                except Exception:
                    recPath = ""
                if recPath != target:
                    continue
                # 只比较身份字段：synced_at 参与比较会让重跑永远「有变化」，破坏幂等
                want = {
                    "pickcode": nextPick,
                    "cloud_dir": _s(_mget(info, "cloud_dir") or rec.get("cloud_dir") or ""),
                    "cloud_path": _s(_mget(info, "cloud_path") or rec.get("cloud_path") or ""),
                    "source_cid": _s(_mget(info, "source_cid") or rec.get("source_cid") or ""),
                    "size": (
                        js_int(_mget(info, "size"), 0)
                        or js_int(rec.get("size"), 0)
                        or 0
                    ),
                    "mtime": js_int(_mget(info, "mtime"), 0) or 0,
                }
                changed = False
                for field in list(want.keys()):
                    before = rec[field] if field in rec else ""
                    if _js_str(before) != _js_str(want[field]):
                        rec[field] = want[field]
                        changed = True
                if not changed:
                    continue
                rec["synced_at"] = nowSec
                rec["identity_synced_at"] = nowSec
                updated += 1
            if updated > 0:
                self._saveStrmRecords(records)
        except Exception as err:
            self.recordLog(
                "上传后更新 STRM 身份失败：" + os.path.basename(target)
                + "（" + _err_or_self(err) + "）；原记录保持不变",
                "WARN", "STRM",
            )
            return {"updated": 0, "error": _err_or_self(err)}
        try:
            self._strmDeleteWatcher.updateSnapshotIdentity(target, info)
        except Exception:
            _maybe_call(
                self, "_skipTrace", "STRM", "同步 STRM 身份", "",
                "S_STRM_IDENTITY", "快照身份更新失败，记录照常写入",
            )
            # 快照失败不影响台账
        return {"updated": updated}

    def _upsertStrmRecord(self, records, entry):
        mappingId = _s(entry.get("mapping_id"))
        rel = _s(entry.get("rel"))
        key = f"{mappingId}:{rel}"
        previous = records.get(key)
        prev_dict = previous if isinstance(previous, dict) else None
        sameFile = bool(
            prev_dict
            and _s(prev_dict.get("pickcode")) == _s(entry.get("pickcode"))
        )
        record = {
            "mapping_id": mappingId,
            "mapping_name": _s(entry.get("mapping_name")),
            "rel": rel,
            "path": _s(entry.get("path")),
            "name": _s(entry.get("name")),
            "size": js_int(entry.get("size"), 0) or 0,
            "mtime": js_int(entry.get("mtime"), 0) or 0,
            "pickcode": _s(entry.get("pickcode")),
            "cloud_path": _s(entry.get("cloud_path")),
            "cloud_dir": _s(entry.get("cloud_dir")),
            "source_cid": _s(entry.get("source_cid")),
            # 1.7.10：记录自带「源根路径」，一次性生成（once:<cid>）没有配置配对时可据此解析网盘坐标。
            # 旧记录没有这个字段 → 空串，解析逻辑自动退回配对（向后兼容）。
            "source_path": _s(
                entry.get("source_path")
                or (prev_dict.get("source_path") if prev_dict else None)
                or ""
            ),
            "target_dir": _s(entry.get("target_dir")),
            "synced_at": js_int(entry.get("synced_at"), 0) or (now_ms() // 1000),
            "verify_state": _s(prev_dict.get("verify_state")) if sameFile and prev_dict else "",
            "verify_at": (
                (js_int(prev_dict.get("verify_at") or 0, 0) or 0)
                if sameFile and prev_dict
                else 0
            ),
        }
        records[key] = record
        return record


__all__ = ["StrmRunMixin"]
