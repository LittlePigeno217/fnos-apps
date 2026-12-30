"""server.js 第 10421-12170 行的 Python 移植：MiscMixin。

包含清理安全阀、一次性任务台、上传后自动生成 STRM、302 取链与播放签名、
stream 本地流代理、执行历史 / 统一记录 / 运行日志、签到状态与定时调度。
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import hmac
import inspect
import json
import math
import os
import re
import sys
import time
import urllib.parse

import httpx

from server_common import *
from server_common import (
    PERF,
    STRM_CLEANUP_ABS_FLOOR,
    STRM_CLEANUP_CV_MAX,
    STRM_CLEANUP_CV_MIN_MEAN,
    STRM_CLEANUP_GUARD_FILE,
    STRM_CLEANUP_RATIO_MAX,
    STRM_CLEANUP_WINDOW,
    STRM_FRESHNESS_MIN_SECONDS,
    UI_LOG_SOURCES,
    atomic_write_text,
    clearTimeout,
    error,
    extensionSet,
    hashString,
    inCheckinWindow,
    iso_from_ms,
    json_dumps_compact,
    local_date_key,
    local_day_range,
    normalizeUploadOnceTargetPath,
    now_ms,
    ok,
    perfAdd,
    posixDirname,
    sanitizeStrmRel,
    setTimeout,
    strmOutName,
)

from client import U115Client, U115AccessLimitError
import record_model
from checkin_ledger import CheckinLedger, is_checkin, isCheckin, FILE_NAME as CHECKIN_LEDGER_FILE
from logs import LogStore


# ── JS 语义小工具 ───────────────────────────────────────────────────────────


class _AwaitableDict(dict):
    """可被 await 的 dict：兼容同步调用（JS 原 sync）与异步调用方。"""

    def __await__(self):
        if False:  # pragma: no cover - 让本方法成为生成器
            yield None
        return self

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _js_truthy(v) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return not (v == 0 or v != v)
    if isinstance(v, str):
        return len(v) > 0
    return True


def _jstr(value) -> str:
    """近似 JS String(value)（None → "null"）。"""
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
        return repr(value)
    if isinstance(value, list):
        return ",".join("" if x is None else _jstr(x) for x in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _ostr(value) -> str:
    """近似 JS String(value == null ? "" : value)。"""
    return "" if value is None else _jstr(value)


def _orstr(value, default="") -> str:
    """近似 JS String(value || default)。"""
    return _jstr(value) if _js_truthy(value) else default


def _err_msg(err) -> str:
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if msg is not None:
        return str(msg)
    if isinstance(err, dict):
        m = err.get("message")
        if m is not None:
            return str(m)
    return str(err)


def _parse_int(value):
    """近似 parseInt(value, 10)；解析失败返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return int(value)
    m = re.match(r"^\s*([+-]?\d+)", _jstr(value))
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _num_js(value):
    """近似 JS Number(value)；无法解析返回 NaN。"""
    if value is None:
        return 0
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
    if isinstance(value, list):
        if len(value) == 0:
            return 0
        if len(value) == 1:
            return _num_js(value[0])
        return float("nan")
    return float("nan")


def _num_or0(value):
    n = _num_js(value)
    if isinstance(n, float) and (math.isnan(n) or math.isinf(n)):
        return 0
    return n


def _number_parse(text: str):
    """JS Number(string)（用于签名 expires 校验）。"""
    s = _ostr(text).strip()
    if s == "":
        return 0.0
    low = s.lower()
    try:
        if low.startswith("0x") or low.startswith("-0x") or low.startswith("+0x"):
            return float(int(s, 16))
        if low.startswith("0b") or low.startswith("0o"):
            return float(int(s, 0))
        return float(s)
    except ValueError:
        return float("nan")


def _date_parse_ms(value):
    """近似 JS Date.parse：仅接受字符串；解析失败返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    probe = text
    if probe.endswith("Z") or probe.endswith("z"):
        probe = probe[:-1] + "+00:00"
    try:
        d = _dt.datetime.fromisoformat(probe)
    except ValueError:
        return None
    try:
        if d.tzinfo is None:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                d = d.replace(tzinfo=_dt.timezone.utc)
            else:
                d = d.astimezone()
        return int(round(d.timestamp() * 1000))
    except (OverflowError, OSError, ValueError):
        return None


def _ts_ms(value) -> int:
    ms = _date_parse_ms(value)
    return ms if ms is not None else 0


def _unpadded_local_day(ms: int) -> str:
    d = _dt.datetime.fromtimestamp(ms / 1000).astimezone()
    return f"{d.year}-{d.month}-{d.day}"


def _dt_from_ms(ms: int) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(ms / 1000).astimezone()


def _epoch_ms_of(now) -> int:
    if isinstance(now, _dt.datetime):
        if now.tzinfo is None:
            now = now.astimezone()
        return int(round(now.timestamp() * 1000))
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return int(now)
    return now_ms()


def _store_dir(store) -> str:
    if store is None:
        return ""
    if isinstance(store, dict):
        return store.get("dir") or store.get("_dir") or ""
    d = getattr(store, "dir", None)
    if d:
        return str(d)
    return str(getattr(store, "_dir", None) or "")


def _getv(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _opt_call(obj, name, *args):
    fn = getattr(obj, name, None)
    if callable(fn):
        try:
            return fn(*args)
        except Exception:
            return None
    return None


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


def _client_method(client, camel, snake):
    fn = None
    try:
        fn = getattr(client, camel, None)
    except Exception:
        fn = None
    if fn is None:
        fn = getattr(client, snake, None)
    if fn is None:
        raise AttributeError(f"client 缺少方法 {camel}")
    return fn


_URI_COMPONENT_SAFE = set(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.!~*'()"
)


def _encode_uri_component(text) -> str:
    out = []
    for b in _jstr(text).encode("utf-8"):
        if b in _URI_COMPONENT_SAFE:
            out.append(chr(b))
        else:
            out.append(f"%{b:02X}")
    return "".join(out)


_SEARCH_PARAM_SAFE = set(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789*-._"
)


def _urlencoded(text) -> str:
    """WHATWG application/x-www-form-urlencoded 序列化单值（对齐 URLSearchParams）。"""
    out = []
    for b in _jstr(text).encode("utf-8"):
        if b == 0x20:
            out.append("+")
        elif b in _SEARCH_PARAM_SAFE:
            out.append(chr(b))
        else:
            out.append(f"%{b:02X}")
    return "".join(out)


def _search_params(pairs) -> str:
    return "&".join(f"{_urlencoded(k)}={_urlencoded(v)}" for k, v in pairs)


class MiscMixin:
    def _cleanupGuardFile(self):
        directory = _store_dir(getattr(self, "store", None))
        return os.path.join(directory, f"{STRM_CLEANUP_GUARD_FILE}.json") if directory else ""

    def _readCleanupGuard(self):
        file = self._cleanupGuardFile()
        blank = {"schema": 1, "updated_at": 0, "mappings": {}}
        if not file:
            return blank
        try:
            with open(file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            return blank
        try:
            parsed = json.loads(raw)
            mappings = {}
            if isinstance(parsed, dict) and isinstance(parsed.get("mappings"), dict):
                mappings = parsed.get("mappings")
            updated = _parse_int(parsed.get("updated_at")) if isinstance(parsed, dict) else None
            return {
                "schema": 1,
                "updated_at": updated if updated is not None else 0,
                "mappings": mappings,
            }
        except Exception as err:
            try:
                os.replace(file, f"{file}.corrupt-{now_ms()}")
            except Exception:
                pass
            print(
                f"[STRM] 清理安全阀状态损坏，已留档并按空状态继续（本轮不拦）：{_err_msg(err)}",
                flush=True,
            )
            return blank

    def _writeCleanupGuard(self, data):
        file = self._cleanupGuardFile()
        if not file:
            return
        tmp_path = ""
        payload = {"schema": 1}
        if isinstance(data, dict):
            payload.update(data)
        payload["updated_at"] = now_ms()
        tmp = f"{file}.tmp"
        tmp_path = tmp
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(json_dumps_compact(payload))
            os.replace(tmp, file)
            tmp_path = ""
        except Exception as err:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    _opt_call(self, "_probe", "tmp_cleanup")
            print(
                f"[STRM] 清理安全阀状态写入失败（本轮结论不落盘）：{_err_msg(err)}",
                flush=True,
            )

    def _cleanupForcedCount24h(self, entry):
        item = entry if isinstance(entry, dict) else {}
        at = _num_or0(item.get("forced_at"))
        if not at or now_ms() - at > 24 * 3600 * 1000:
            return 0
        parsed = _parse_int(item.get("forced_count_24h"))
        return max(0, parsed if parsed is not None else 0)

    def _cleanupGuard(self, mappingId, opts=None):
        o = opts if isinstance(opts, dict) else {}
        removed = max(0, _parse_int(o.get("candidateCount")) or 0)
        expected = max(0, _parse_int(o.get("expectedCount")) or 0)
        errors = max(0, _parse_int(o.get("errors")) or 0)
        force = o.get("force") is True
        key = _jstr(mappingId) if _js_truthy(mappingId) else "default"
        data = self._readCleanupGuard()
        mappings = data.get("mappings") if isinstance(data.get("mappings"), dict) else {}
        data["mappings"] = mappings
        prevRaw = mappings.get(key)
        prev = prevRaw if isinstance(prevRaw, dict) else {}
        prevWindow = prev.get("window")
        windowPrev = (
            [w for w in prevWindow if isinstance(w, dict)][-STRM_CLEANUP_WINDOW:]
            if isinstance(prevWindow, list)
            else []
        )

        total = expected + removed
        ratio = removed / total if total > 0 else 0
        reason = ""
        mean = 0
        cv = 0
        if removed > 0:
            if errors > 0:
                reason = "fail_writes"
            elif removed > STRM_CLEANUP_ABS_FLOOR and ratio > STRM_CLEANUP_RATIO_MAX:
                reason = "ratio"
            else:
                series = [
                    max(0, _parse_int(w.get("removed")) or 0) for w in windowPrev
                ]
                series = (series + [removed])[-STRM_CLEANUP_WINDOW:]
                if removed > STRM_CLEANUP_ABS_FLOOR and len(series) >= STRM_CLEANUP_WINDOW:
                    mean = sum(series) / len(series)
                    if mean >= STRM_CLEANUP_CV_MIN_MEAN:
                        variance = sum((b - mean) * (b - mean) for b in series) / len(series)
                        cv = math.sqrt(variance) / mean
                        if cv > STRM_CLEANUP_CV_MAX:
                            reason = "cv"
        forceAccepted = force and reason != "fail_writes"
        forceRejected = force and reason == "fail_writes"
        trip = reason != "" and not forceAccepted

        window = (list(windowPrev) + [{"at": now_ms(), "removed": removed, "expected": expected}])[
            -STRM_CLEANUP_WINDOW:
        ]
        if forceRejected:
            verdict = "fail_writes_force_rejected"
        elif force:
            verdict = f"forced_{reason}" if reason else "forced"
        else:
            verdict = reason if trip else "pass"
        nxt = {"window": window, "last_verdict": verdict}
        if trip:
            rounded = float(f"{ratio:.4f}")
            if rounded.is_integer():
                rounded = int(rounded)
            sample = o.get("sample")
            failures = o.get("failures")
            nxt["held"] = {
                "at": now_ms(),
                "count": removed,
                "ratio": rounded,
                "reason": reason,
                "sample": list(sample[:20]) if isinstance(sample, list) else [],
                "failures": list(failures[:5]) if isinstance(failures, list) else [],
                "force_rejected": forceRejected,
            }
        if force:
            nxt["forced_at"] = now_ms()
            nxt["forced_count_24h"] = self._cleanupForcedCount24h(prev) + 1
        elif _js_truthy(prev.get("forced_at")):
            nxt["forced_at"] = _num_or0(prev.get("forced_at"))
            nxt["forced_count_24h"] = self._cleanupForcedCount24h(prev)
        mappings[key] = nxt
        self._writeCleanupGuard(data)

        failures = o.get("failures")
        return {
            "trip": trip,
            "reason": reason,
            "removed": removed,
            "expected": expected,
            "ratio": ratio,
            "mean": mean,
            "cv": cv,
            "forced": reason != "" and forceAccepted,
            "force_rejected": forceRejected,
            "failure_sample": list(failures[:5]) if isinstance(failures, list) else [],
        }

    # ── 一次性任务台 ──────────────────────────────────────────────────────

    async def strmOnce(self, payload=None):
        data = payload if isinstance(payload, dict) else {}
        config = self.store.getConfig() or {}
        if config.get("enabled") is not True:
            return error("应用未启用：请先在设置 →「运行」里打开总开关，再生成 STRM")
        try:
            sourceCid = _orstr(data.get("source_cid")).strip()
            if not sourceCid:
                return error("先选一个 115 目录")
            targetResolved, targetErr = self._authorizedLocalPath(data.get("target_dir"))
            if targetResolved is None:
                return error(f"STRM 输出目录不可用：{targetErr}")
            config = self.store.getConfig() or {}
            baseUrl = self._resolveStrmBaseUrl()
            if not baseUrl:
                return error("无法确定 STRM 基础地址（请通过应用页面访问后再生成）")
            if getattr(self, "_strmBusy", False):
                return error("已有 STRM 任务在执行中，请稍候")

            label = _orstr(data.get("source_name")).strip() or sourceCid
            mapping = {
                "id": f"once:{sourceCid}",
                "name": f"一次性生成 {label}",
                "source_cid": sourceCid,
                "source_name": _orstr(data.get("source_name")).strip(),
                "target_dir": targetResolved,
                "enabled": True,
            }
            self._strmBusy = True
            print(f"[STRM] 一次性生成：{sourceCid} -> {targetResolved}", flush=True)
            counts = await _maybe_await(
                self._runStrmMapping(
                    self._getClient(),
                    mapping,
                    sourceCid,
                    targetResolved,
                    baseUrl,
                    True,
                    extensionSet(config.get("upload_media_extensions")),
                )
            )
            summary = (
                f"一次性 STRM：新增 {counts.get('added')}，更新 {counts.get('updated')}，"
                f"删除 {counts.get('removed')}，跳过 {counts.get('skipped')}，错误 {counts.get('errors')}"
            )
            print(f"[STRM] {summary}", flush=True)
            self._appendHistory({
                "ts": now_ms(),
                "type": "strm",
                "title": f"STRM 一次性生成：{label}",
                "detail": summary,
                "ok": counts.get("errors") == 0,
            })
            resp = ok(counts, summary)
            if (counts.get("errors") or 0) > 0:
                resp["success"] = False
            return resp
        except Exception as err:
            if isinstance(err, U115AccessLimitError):
                self._riskPause(_err_msg(err))
            msg = _err_msg(err)
            print(f"一次性 STRM 生成失败：{msg}", flush=True)
            self._appendHistory({
                "ts": now_ms(),
                "type": "strm",
                "title": "STRM 一次性生成",
                "detail": msg,
                "ok": False,
            })
            return error(f"一次性 STRM 生成失败：{msg}")
        finally:
            self._strmBusy = False

    def uploadOnce(self, payload=None):
        data = payload if isinstance(payload, dict) else {}
        config = self.store.getConfig() or {}
        if config.get("enabled") is not True:
            return _AwaitableDict(error("应用未启用：请先在设置 →「运行」里打开总开关，再手动上传"))
        sourceInput = _orstr(data.get("source")).strip()
        if not sourceInput:
            return _AwaitableDict(error("缺少必填参数 source：请指定要上传的本地目录，不使用默认路径"))
        targetCid = _orstr(data.get("target_cid")).strip()
        if not targetCid or not targetCid.isdigit():
            return _AwaitableDict(error("缺少或无效的必填参数 target_cid：请指定 115 目标目录 cid（根目录为 0）"))
        try:
            source, sourceErr = self._authorizedLocalPath(sourceInput)
            if source is None:
                return _AwaitableDict(error(f"本地目录不可用：{sourceErr}"))
            targetPath = (
                normalizeUploadOnceTargetPath(data.get("target_path"))
                if "target_path" in data else ""
            )
            mapping = {
                "id": f"once-upload:{hashString(f'{source}|{targetCid}')}",
                "name": f"一次性上传 {os.path.basename(source)}",
                "source": source,
                "target_cid": targetCid,
                "target_path": targetPath or "/",
                "enabled": True,
            }
            self._uploadWorker.submit({
                "kind": "upload-once",
                "mapping": mapping,
                "targetPath": targetPath,
            })
            return _AwaitableDict(ok(
                {"queued": True, "source": source, "target_cid": targetCid},
                f"已开始把 {source} 上传到 {targetPath or '115 根目录'}，完成后可在「历史」查看结果",
            ))
        except Exception as err:
            msg = _err_msg(err)
            print(f"一次性上传启动失败：{msg}", flush=True)
            return _AwaitableDict(error(f"一次性上传启动失败：{msg}"))

    async def _runWorkerJob(self, job):
        if isinstance(job, str):
            job_text = job
        else:
            base = job if _js_truthy(job) else {}
            job_text = json.dumps(base, ensure_ascii=False, separators=(",", ":"))
        taskId = f"upload-{now_ms()}-{hashString(job_text)}"
        self._currentTaskId = taskId
        try:
            if isinstance(job, str):
                limitClient = self._getClient()
                newState = _client_method(
                    limitClient, "newAccessLimitState", "new_access_limit_state"
                )
                runWith = _client_method(
                    limitClient, "runWithAccessLimitState", "run_with_access_limit_state"
                )
                result = runWith(newState(), lambda: self._runUploadScanOnce(job))
                return await _maybe_await(result)
            if isinstance(job, dict) and job.get("kind") == "upload-once":
                limitClient = self._getClient()
                newState = _client_method(
                    limitClient, "newAccessLimitState", "new_access_limit_state"
                )
                runWith = _client_method(
                    limitClient, "runWithAccessLimitState", "run_with_access_limit_state"
                )
                result = runWith(
                    newState(),
                    lambda: self._runUploadMapping(
                        job.get("mapping"), None, job.get("targetPath")
                    ),
                )
                return await _maybe_await(result)
            return f"未知任务: {json.dumps(job, ensure_ascii=False, separators=(',', ':'))}"
        finally:
            self._currentTaskId = None
            try:
                self._uploadWorker.setProgress(None)
            except Exception:
                pass

    def _noteAutoStrmSkip(self, reason, hint):
        try:
            if getattr(self, "_autoStrmSkipLogged", None) is None:
                self._autoStrmSkipLogged = set()
            if reason in self._autoStrmSkipLogged:
                return
            self._autoStrmSkipLogged.add(reason)
            self.recordLog(
                "上传后生成 STRM 已开启，但本次没有生成：" + hint + "（同一原因只提示一次）",
                "WARN",
                "STRM",
            )
        except Exception:
            pass

    def _copyAutoStrmSidecars(self, uploadMapping, cloudRelPath, outDir, config):
        """上传后自动生成 STRM 时，就近复制同目录本地 sidecar（nfo/海报/字幕）。

        上传成功后 upload_delete_source 会删除本地归档硬链接，sidecar 必须在
        删源之前复制；否则只能等 STRM 同步从 115 网盘回拉，而增量剪枝在父
        目录 uet 未变时会跳过新目录，导致飞牛影视首扫读不到 nfo/海报，条目
        定格成「文件名.strm」。
        """
        if config.get("strm_copy_sidecar") is False:
            return 0
        if config.get("upload_include_sidecars") is False:
            return 0
        source = _orstr(
            uploadMapping.get("source") or uploadMapping.get("sourceDir") or ""
        ).strip()
        if not source:
            return 0
        baseDir, _dirErr = self._authorizedLocalPath(source)
        if baseDir is None:
            return 0
        localDir = os.path.dirname(os.path.join(baseDir, cloudRelPath))
        if not localDir or not os.path.isdir(localDir):
            return 0
        try:
            realBase = os.path.realpath(baseDir)
            realDir = os.path.realpath(localDir)
            if realDir != realBase and not realDir.startswith(realBase + os.sep):
                return 0
        except Exception:
            return 0
        sidecarExts = extensionSet(config.get("upload_sidecar_extensions"))
        copied = 0
        for fn in sorted(os.listdir(localDir)):
            if os.path.splitext(fn)[1].lower() not in sidecarExts:
                continue
            src = os.path.join(localDir, fn)
            dst = os.path.join(outDir, fn)
            try:
                if not os.path.isfile(src):
                    continue
                size = os.path.getsize(src)
                if os.path.isfile(dst) and os.path.getsize(dst) == size:
                    continue
                tmp = f"{dst}.{os.getpid()}.tmp"
                with open(src, "rb") as f_in, open(tmp, "wb") as f_out:
                    while True:
                        chunk = f_in.read(1024 * 1024)
                        if not chunk:
                            break
                        f_out.write(chunk)
                os.replace(tmp, dst)
                copied += 1
            except Exception as err:
                print(f"[STRM] 上传后 sidecar 复制失败 {fn}：{_err_msg(err)}", flush=True)
        return copied

    def _maybeAutoStrmForFile(self, uploadMapping, cloudRelPath, fileInfo, txId=None):
        outName = ""
        tmpPath = ""
        try:
            config = self.store.getConfig() or {}
            if config.get("upload_generate_strm") is not True:
                return
            config = self.store.getConfig() or {}
            targetCid = _jstr(
                _getv(uploadMapping, "targetCid") or _getv(uploadMapping, "target_cid") or ""
            )
            if not targetCid:
                self._noteAutoStrmSkip("no_target_cid", "上传配对没有目标目录")
                return
            rawMappings = config.get("strm_mappings")
            mappings = rawMappings if isinstance(rawMappings, list) else []
            mapping = None
            for m in mappings:
                if not isinstance(m, dict):
                    continue
                if (
                    m.get("enabled") is not False
                    and _jstr(m.get("sourceCid") or m.get("source_cid") or "") == targetCid
                ):
                    mapping = m
                    break
            if mapping is None:
                self._noteAutoStrmSkip(
                    "no_mapping",
                    "上传目标目录不是任何 STRM 配对的源目录（去设置 → STRM 配对，把源目录选成这个上传目标目录）",
                )
                return
            targetDir = _orstr(
                mapping.get("target_dir") or mapping.get("targetDir") or ""
            ).strip()
            if not targetDir:
                self._noteAutoStrmSkip("no_target_dir", "STRM 配对没有填输出目录")
                return
            dirOK, dirErr = self._authorizedLocalPath(targetDir)
            if dirOK is None:
                self._noteAutoStrmSkip("bad_target_dir", "STRM 配对的输出目录不可用：" + _jstr(dirErr))
                print(
                    f"上传后生成 STRM 失败：输出目录无效 {targetDir}：{_jstr(dirErr)}",
                    flush=True,
                )
                return
            name = _jstr(_getv(fileInfo, "name") or "")
            suffix = os.path.splitext(name)[1].lower()
            mediaExts = extensionSet(config.get("upload_media_extensions"))
            if suffix == "" or suffix not in mediaExts:
                return
            baseUrl = self._resolveStrmBaseUrl()
            if not baseUrl:
                self._noteAutoStrmSkip(
                    "no_base_url",
                    "没填播放地址，也自动检测不到（去设置 → STRM 生成 → 播放地址）",
                )
                print("上传后生成 STRM 失败：无法确定 STRM 基础地址", flush=True)
                return
            rel = sanitizeStrmRel(cloudRelPath)
            if not rel:
                return
            outName = strmOutName(rel, False)
            outPath = os.path.join(dirOK, outName)
            resolvedOut = os.path.abspath(outPath)
            resolvedRoot = os.path.abspath(dirOK)
            if resolvedOut != resolvedRoot and not resolvedOut.startswith(resolvedRoot + os.sep):
                print(f"上传后生成 STRM 失败：越界输出路径 {outName}", flush=True)
                return
            if self._projectionBlocked(outPath):
                self._noteProjectionBlocked(outPath, outName)
                return
            cloudRel = re.sub(
                r"^/+", "", _orstr(cloudRelPath).replace("\\", "/")
            )
            cloudRelDir = posixDirname(cloudRel)
            sourceRaw = _orstr(
                mapping.get("source_path") or mapping.get("source_name") or ""
            ).replace("\\", "/")
            if sourceRaw != "/":
                sourceRaw = re.sub(r"/+$", "", sourceRaw)
            cloudDir = ""
            if sourceRaw:
                if not cloudRelDir:
                    cloudDir = sourceRaw
                elif sourceRaw == "/":
                    cloudDir = f"/{cloudRelDir}"
                else:
                    cloudDir = f"{sourceRaw}/{cloudRelDir}"
            cloudPath = (
                (f"/{name}" if cloudDir == "/" else f"{cloudDir}/{name}")
                if cloudDir and name else ""
            )

            def accountStrm():
                try:
                    records = self._getStrmRecords()
                    self._upsertStrmRecord(records, {
                        "mapping_id": _jstr(mapping.get("id") or targetCid or "default"),
                        "mapping_name": _jstr(mapping.get("name") or ""),
                        "rel": outName,
                        "path": outPath,
                        "name": name,
                        "size": _parse_int(_getv(fileInfo, "size")) or 0,
                        "mtime": _parse_int(_getv(fileInfo, "mtime")) or 0,
                        "pickcode": _jstr(_getv(fileInfo, "pickcode") or ""),
                        "cloud_path": cloudPath,
                        "cloud_dir": cloudDir,
                        "source_cid": targetCid,
                        "source_path": _jstr(
                            mapping.get("source_path") or mapping.get("source_name") or ""
                        ),
                        "target_dir": _jstr(targetDir),
                        "synced_at": now_ms() // 1000,
                    })
                    return self._saveStrmRecords(records)
                except Exception as err:
                    print(f"[STRM] 上传后记账失败：{_err_msg(err)}", flush=True)
                    return False

            def syncIdentity():
                self._syncStrmIdentityForPath(outPath, {
                    "pickcode": _jstr(_getv(fileInfo, "pickcode") or ""),
                    "name": name,
                    "size": _parse_int(_getv(fileInfo, "size")) or 0,
                    "mtime": _parse_int(_getv(fileInfo, "mtime")) or 0,
                    "cloud_dir": cloudDir,
                    "cloud_path": cloudPath,
                    "source_cid": _jstr(targetCid or ""),
                })

            expires = self._redirectSignExpires()
            sign = self.buildRedirectSignature(
                _jstr(_getv(fileInfo, "pickcode") or ""), expires
            )
            pickRaw = _getv(fileInfo, "pickcode")
            pickText = _jstr(pickRaw) if (
                not isinstance(fileInfo, dict) or "pickcode" in fileInfo
            ) else "undefined"
            qs = _search_params([
                ("pickcode", pickText),
                ("file_name", name),
                ("expires", expires),
                ("sign", sign),
            ])
            content = f"{baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?{qs}\n"
            current = ""
            try:
                if os.path.isfile(outPath) and os.path.getsize(outPath) < 8192:
                    with open(outPath, "r", encoding="utf-8") as fh:
                        current = fh.read()
            except Exception:
                pass
            journalTx = bool(_js_truthy(txId)) and self._journalEnabled()
            if journalTx:
                self._noteSelfDelete(outPath, "retransfer")
            if journalTx:
                if not accountStrm():
                    self._stageRetransfer(
                        txId, "committed_pending", {"reason": "ledger_write_failed"}
                    )
                    self.recordLog(
                        "重传：记录写入失败，事务停在提交未完成（committed_pending），未改写 STRM",
                        "ERROR",
                        "STRM",
                    )
                    return
                self._stageRetransfer(txId, "committed", {})
                try:
                    self._clearRebuildGuard(outPath)
                except Exception:
                    pass
            if current == content or self._strmContentFresh(
                current, _jstr(_getv(fileInfo, "pickcode") or ""), baseUrl
            ):
                if not journalTx:
                    accountStrm()
                if journalTx:
                    self._finishRetransfer(txId, {"ok": True, "strm": "unchanged"})
                return
            outDir = os.path.dirname(outPath)
            if not os.path.exists(outDir):
                os.makedirs(outDir, exist_ok=True)
            tmp = f"{outPath}.{os.getpid()}.tmp"
            tmpPath = tmp
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp, outPath)
            tmpPath = ""
            if not journalTx:
                accountStrm()
            if journalTx:
                self._finishRetransfer(txId, {"ok": True, "strm": "written"})
            print(f"[上传] {outName} 已生成 STRM", flush=True)
            # 在 upload_delete_source 删掉本地归档硬链接之前，就近把同目录
            # nfo/海报/字幕复制到 STRM 目录，避免等 STRM 同步回拉时被增量剪枝跳过
            try:
                copied = self._copyAutoStrmSidecars(
                    uploadMapping, cloudRelPath, outDir, config
                )
                if copied:
                    print(f"[上传] {outName} 已复制 {copied} 个刮削/字幕附件", flush=True)
            except Exception as err:
                print(f"[STRM] 上传后 sidecar 复制调度失败：{_err_msg(err)}", flush=True)
            # 上传后直接生成的 .strm 不经 STRM 同步任务，飞牛影视首扫时机
            # 可能早于本地 nfo/海报到位 -> 条目定格旧资料。延迟后台幂等
            # 兜底写回飞牛（只补空海报/与 nfo 不一致的标题），仅扫本目录。
            try:
                import fnos_meta as _fnos_meta
                _fnos_meta.auto_sync_bg(
                    [outDir],
                    log=lambda msg: self.recordLog(msg, "INFO", "STRM"),
                    delay=45,
                )
            except Exception as err:
                print(f"[STRM] 飞牛影视兜底同步调度失败：{_err_msg(err)}", flush=True)
        except Exception as err:
            if tmpPath:
                try:
                    os.unlink(tmpPath)
                except Exception:
                    _opt_call(self, "_probe", "tmp_cleanup")
            self.recordLog(
                f"上传后自动生成 STRM 失败：{outName}（{_err_msg(err)}）",
                "WARN",
                "STRM",
            )

    def _scheduleUploadStrmSync(self):
        try:
            config = self.store.getConfig() or {}
            if config.get("upload_generate_strm") is not True:
                return
            mappings = config.get("strm_mappings")
            has_enabled = isinstance(mappings, list) and any(
                _js_truthy(m) and _getv(m, "enabled") is not False for m in mappings
            )
            if not has_enabled:
                self._noteAutoStrmSkip(
                    "no_enabled_mapping",
                    "没有任何启用的 STRM 配对，上传后不会生成 STRM",
                )
                return
            existing = getattr(self, "_uploadStrmSyncTimer", None)
            if existing:
                clearTimeout(existing)

            async def _fire():
                self._uploadStrmSyncTimer = None
                if getattr(self, "_strmBusy", False):
                    return
                if self._riskLimited():
                    if getattr(self, "_strmRiskRetryUsed", False):
                        self.recordLog(
                            "风控冷却中：延后补跑已用尽（每轮冷却最多补跑一次），本次不再发起",
                            "WARN",
                            "STRM",
                        )
                        return
                    self._strmRiskRetryUsed = True
                    remaining = self._riskCooldownRemaining()
                    delayMs = max(1, remaining)
                    self.recordLog(
                        f"风控冷却中：本轮上传后自动 STRM 同步未发起，将在 {math.ceil(delayMs / 1000)} 秒后延后补跑一次",
                        "WARN",
                        "STRM",
                    )
                    retryTimer = getattr(self, "_uploadStrmRiskRetryTimer", None)
                    if retryTimer:
                        clearTimeout(retryTimer)
                    self._uploadStrmRiskRetryTimer = setTimeout(
                        lambda: self._scheduleUploadStrmSync(), delayMs
                    )
                    unref = getattr(self._uploadStrmRiskRetryTimer, "unref", None)
                    if callable(unref):
                        try:
                            unref()
                        except Exception:
                            pass
                    return
                try:
                    res = self.strmSync({})
                    if inspect.isawaitable(res):
                        await res
                except Exception as err:
                    print(f"上传后自动 STRM 同步失败：{_err_msg(err)}", flush=True)

            self._uploadStrmSyncTimer = setTimeout(_fire, 5000)
            unref = getattr(self._uploadStrmSyncTimer, "unref", None)
            if callable(unref):
                try:
                    unref()
                except Exception:
                    pass
        except Exception as err:
            print(f"调度上传后 STRM 同步失败：{_err_msg(err)}", flush=True)

    # ── 302 取链 ─────────────────────────────────────────────────────────

    async def link(self, payload=None):
        data = payload if isinstance(payload, dict) else {}
        pickcode = _orstr(data.get("pickcode")).strip()
        if not pickcode:
            return error("该文件缺少网盘标识，请重新扫描后再试")
        userAgent = _orstr(data.get("ua") or data.get("user_agent")).strip() or None
        mode = _orstr(data.get("mode")).strip() or None
        try:
            client = self._getClient()
            fn = _client_method(client, "getDownloadUrl", "get_download_url")
            url = await _maybe_await(fn(pickcode, userAgent, mode))
            if not url:
                self.recordLog(
                    "302 取链失败：115 未返回下载地址（文件编号="
                    + _orstr(pickcode)[:4] + "***）",
                    "WARN",
                    "LINK",
                )
                return error("取链失败，115 未返回下载地址")
            expires = self._redirectSignExpires()
            sign = self.buildRedirectSignature(pickcode, expires)
            app_name = getattr(self, "_appName", None) or "p115assistant"
            redirectUrl = (
                f"/app/{app_name}/redirect?pickcode={_encode_uri_component(pickcode)}"
                f"&expires={expires}&sign={sign}"
            )
            return ok({"url": url, "pickcode": pickcode, "redirect_url": redirectUrl})
        except Exception as err:
            msg = _err_msg(err)
            print(f"取链失败：{msg}", flush=True)
            self.recordLog("302 取链失败：" + msg, "WARN", "LINK")
            return error(f"取链失败：{msg}")

    def buildRedirectSignature(self, pickcode, expires=None):
        secret = self.store.getRedirectSecret()
        normalized = _orstr(pickcode).strip().lower()
        payload = (
            f"p115liteassistant:v2:{normalized}:{_jstr(expires)}"
            if _js_truthy(expires)
            else f"p115liteassistant:v1:{normalized}"
        )
        return hmac.new(
            _jstr(secret).encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _redirectSignExpires(self):
        days = 7
        now = _dt.datetime.now().astimezone()
        endOfToday = _dt.datetime(now.year, now.month, now.day, 23, 59, 59)
        return math.floor(endOfToday.timestamp()) + days * 86400

    def _strmContentFresh(self, current, pickcode, baseUrl):
        tPerf = now_ms() if PERF.get("on") else 0
        try:
            return self._strmContentFreshInner(current, pickcode, baseUrl)
        finally:
            if tPerf:
                perfAdd("parseMs", "parseN", tPerf)

    def _strmContentFreshInner(self, current, pickcode, baseUrl):
        text = (_jstr(current) if _js_truthy(current) else "").strip()
        if not text:
            return False
        marker = "/api/v1/plugin/P115LiteAssistant/redirect?"
        idx = text.find(marker)
        if idx < 0:
            return False
        if text[:idx] != _orstr(baseUrl):
            return False
        try:
            parsed = urllib.parse.urlsplit(text)
            if not parsed.scheme:
                return False
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        except Exception:
            return False

        def first(name):
            vals = params.get(name)
            return vals[0] if vals else ""

        if first("pickcode") != _orstr(pickcode):
            return False
        expires = _parse_int(first("expires"))
        if expires is None:
            return False
        return expires > (now_ms() // 1000) + STRM_FRESHNESS_MIN_SECONDS

    def verifyRedirectSignature(self, pickcode, sign, expires=None):
        candidate = _orstr(sign).strip().lower()
        normalized = _orstr(pickcode).strip().lower()
        if not candidate or not _js_truthy(pickcode):
            return False

        def safeEq(expected):
            if len(candidate) != len(expected):
                return False
            try:
                return hmac.compare_digest(candidate, expected)
            except Exception:
                return False

        if expires is not None and expires != "":
            expText = _jstr(expires).strip()
            exp = _number_parse(expText)
            if not math.isfinite(exp) or exp <= 0:
                return False
            if now_ms() / 1000 > exp:
                return False
            return safeEq(self.buildRedirectSignature(normalized, expText))
        allowV1 = False
        try:
            allowV1 = (self.store.getConfig() or {}).get("redirect_allow_v1") is True
        except Exception:
            allowV1 = False
        if allowV1:
            return safeEq(self.buildRedirectSignature(normalized))
        if not getattr(self, "_v1RejectLogged", False):
            self._v1RejectLogged = True
            self.recordLog(
                "已拒绝无过期时间的旧播放签名（v1）。旧 STRM 会在下一轮同步自动重写为带 TTL 的新签名。",
                "WARN",
                "LINK",
            )
        return False

    async def redirectTarget(self, pickcode, sign, file_name, userAgent, expires=None):
        normalized = _orstr(pickcode).strip()
        if not normalized or not _js_truthy(sign):
            return {"code": 400, "message": "缺少 pickcode 或签名"}
        if not self.verifyRedirectSignature(normalized, sign, expires):
            return {
                "code": 403,
                "message": "播放签名已过期或无效" if _js_truthy(expires) else "无效播放签名",
            }
        ua = _orstr(userAgent).strip()
        cacheKey = f"{normalized}|{ua}"
        cache = getattr(self, "_redirectUrlCache", None)
        cached = cache.get(cacheKey) if isinstance(cache, dict) else None
        if isinstance(cached, dict) and cached.get("expireAt", 0) > now_ms():
            return {
                "code": 302,
                "url": cached.get("url"),
                "file_name": _orstr(file_name).strip(),
            }
        inflight_map = getattr(self, "_redirectInflight", None)
        if isinstance(inflight_map, dict) and cacheKey in inflight_map:
            try:
                pending = inflight_map.get(cacheKey)
                url = await pending if inspect.isawaitable(pending) else pending
                return {"code": 302, "url": url, "file_name": _orstr(file_name).strip()}
            except Exception as err:
                return {"code": 502, "message": f"取链失败：{_err_msg(err)}"}

        async def resolveUrl():
            try:
                url = await _maybe_await(self._fetchRedirectUrlWithRetry(normalized, ua))
                if url and isinstance(cache, dict):
                    ttlMs = self._redirectUrlTtlMs(url)
                    cache[cacheKey] = {"url": url, "expireAt": now_ms() + ttlMs}
                    maxSize = getattr(self, "_redirectCacheMax", None) or 2048
                    if len(cache) > maxSize:
                        now = now_ms()
                        for k in list(cache.keys()):
                            v = cache.get(k)
                            if isinstance(v, dict) and v.get("expireAt", 0) <= now:
                                cache.pop(k, None)
                        while len(cache) > maxSize:
                            oldestKey = next(iter(cache))
                            cache.pop(oldestKey, None)
                return url
            finally:
                if isinstance(inflight_map, dict):
                    inflight_map.pop(cacheKey, None)

        if isinstance(inflight_map, dict):
            task = asyncio.ensure_future(resolveUrl())
            inflight_map[cacheKey] = task
            pending = task
        else:
            pending = resolveUrl()
        try:
            url = await pending
            if not url:
                return {"code": 502, "message": "取链失败，115 未返回下载地址"}
            return {"code": 302, "url": url, "file_name": _orstr(file_name).strip()}
        except Exception as err:
            print(f"匿名取链失败：{_err_msg(err)}", flush=True)
            return {"code": 502, "message": f"取链失败：{_err_msg(err)}"}

    async def _fetchRedirectUrlWithRetry(self, pickcode, ua):
        lastErr = None
        for attempt in range(1, 4):
            try:
                client = self._getClient()
                fn = _client_method(client, "getDownloadUrl", "get_download_url")
                return await _maybe_await(fn(pickcode, ua or None))
            except Exception as err:
                lastErr = err
                msg = _err_msg(err)
                if re.search(r"限流|Access|认证|登录|Auth|Rate|frequency|频繁", msg, re.IGNORECASE):
                    raise
                if attempt < 3:
                    await asyncio.sleep(attempt * 1000 / 1000.0)
        if lastErr is not None:
            raise lastErr
        raise RuntimeError("取链失败")

    def _redirectUrlTtlMs(self, url):
        try:
            parsed = urllib.parse.urlsplit(url)
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            vals = params.get("t")
            t = vals[0] if vals else ""
            if t:
                parsedT = _parse_int(t)
                if parsedT is not None:
                    remaining = parsedT * 1000 - now_ms() - 300 * 1000
                    if remaining > 0:
                        return remaining
        except Exception:
            pass
        return 15 * 60 * 1000

    # ── stream 本地流代理 ────────────────────────────────────────────────

    async def streamProxy(self, pickcode, sign, file_name, userAgent, expires, rangeHeader, isHead):
        normalized = _orstr(pickcode).strip()
        if not normalized or not _js_truthy(sign):
            return {"code": 400, "message": "缺少 pickcode 或签名"}
        if not self.verifyRedirectSignature(normalized, sign, expires):
            return {
                "code": 403,
                "message": "播放签名已过期或无效" if _js_truthy(expires) else "无效播放签名",
            }
        ua = _orstr(userAgent).strip()
        hasRange = _js_truthy(rangeHeader) or _js_truthy(isHead)
        url = ""
        linkErr = None
        try:
            if hasRange:
                cache = getattr(self, "_streamUrlCache", None)
                cached = cache.get(normalized) if isinstance(cache, dict) else None
                if isinstance(cached, dict) and cached.get("expireAt", 0) > now_ms():
                    url = cached.get("url") or ""
                else:
                    url = await _maybe_await(self._fetchRedirectUrlWithRetry(normalized, ua))
                    if url and isinstance(cache, dict):
                        cache[normalized] = {"url": url, "expireAt": now_ms() + 12000}
                        maxSize = getattr(self, "_streamCacheMax", None) or 512
                        if len(cache) > maxSize:
                            now = now_ms()
                            for k in list(cache.keys()):
                                v = cache.get(k)
                                if isinstance(v, dict) and v.get("expireAt", 0) <= now:
                                    cache.pop(k, None)
                            while len(cache) > maxSize:
                                oldestKey = next(iter(cache))
                                cache.pop(oldestKey, None)
            else:
                url = await _maybe_await(self._fetchRedirectUrlWithRetry(normalized, ua))
        except Exception as err:
            linkErr = err
        if not url:
            if linkErr is not None:
                return {"code": 502, "message": f"取链失败：{_err_msg(linkErr)}"}
            return {"code": 502, "message": "取链失败，115 未返回下载地址"}
        try:
            proxyRes = await _maybe_await(self._proxyHttpRequest(url, rangeHeader, ua))
            headers = _getv(proxyRes, "headers", {}) or {}
            headerMap = {}
            if hasattr(headers, "items"):
                try:
                    for k, v in headers.items():
                        headerMap[str(k).lower()] = v
                except Exception:
                    headerMap = {}
            outHeaders = {}
            for k in [
                "content-type", "content-length", "content-range",
                "accept-ranges", "etag", "last-modified",
            ]:
                v = headerMap.get(k)
                if v is not None:
                    outHeaders[k] = v
            body = _getv(proxyRes, "body")
            if body is None:
                body = _getv(proxyRes, "body_iter")
            if body is None and (
                hasattr(proxyRes, "__aiter__") or isinstance(proxyRes, (bytes, bytearray))
            ):
                body = proxyRes
            if _js_truthy(isHead):
                closer = _getv(proxyRes, "aclose") or _getv(proxyRes, "close")
                if callable(closer):
                    try:
                        res = closer()
                        if inspect.isawaitable(res):
                            await res
                    except Exception:
                        pass
            statusCode = _getv(proxyRes, "statusCode") or _getv(proxyRes, "status") or _getv(proxyRes, "status_code") or 200
            return {
                "code": 200,
                "status": statusCode,
                "headers": outHeaders,
                "body": body,
            }
        except Exception as err:
            print(f"stream 代理转发失败：{_err_msg(err)}", flush=True)
            return {"code": 502, "message": f"代理转发失败：{_err_msg(err)}"}

    async def _proxyHttpRequest(self, url, rangeHeader=None, ua=None):
        try:
            parsed = urllib.parse.urlsplit(_jstr(url))
        except Exception:
            raise RuntimeError("非法下载地址")
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RuntimeError("非法下载地址")
        headers = {
            "User-Agent": ua or "curl/8.0",
            "Connection": "close",
            "Accept-Encoding": "identity",
        }
        if rangeHeader:
            headers["Range"] = rangeHeader
        client = httpx.AsyncClient(timeout=httpx.Timeout(20.0), follow_redirects=False)
        resp = None
        closed = False

        async def _close_once():
            nonlocal closed
            if closed:
                return
            closed = True
            if resp is not None:
                try:
                    await resp.aclose()
                except Exception:
                    pass
            try:
                await client.aclose()
            except Exception:
                pass

        try:
            req = client.build_request("GET", url, headers=headers)
            resp = await client.send(req, stream=True)
        except httpx.TimeoutException as err:
            await _close_once()
            raise RuntimeError("115 响应超时") from err
        except Exception as err:
            await _close_once()
            raise err
        status = resp.status_code
        outHeaders = {}
        try:
            for k, v in resp.headers.items():
                outHeaders[str(k).lower()] = v
        except Exception:
            pass

        async def _iter():
            try:
                async for chunk in resp.aiter_raw():
                    if chunk:
                        yield chunk
            except httpx.TimeoutException as err:
                raise RuntimeError("115 响应超时") from err
            finally:
                await _close_once()

        gen = _iter()
        return {
            "status": status,
            "statusCode": status,
            "headers": outHeaders,
            "body": gen,
            "body_iter": gen,
            "aclose": _close_once,
        }

    # ── 执行历史 ─────────────────────────────────────────────────────────

    def history(self, payload=None):
        try:
            params = payload if isinstance(payload, dict) else {}
            limit = _parse_int(params.get("limit"))
            if limit is None or limit <= 0:
                limit = 50
            if limit > 2000:
                limit = 2000
            self._ensureRecordsMigrated()
            if self._recordsTableActive():
                res = self.records({
                    "scope": "task",
                    "limit": limit,
                    "type": params.get("type"),
                    "source": params.get("source"),
                })
                if not res.get("success"):
                    return error(res.get("message"))
                items = [it.get("legacy") for it in res["data"]["items"]]
                return ok({"items": items, "source": "records"})
            items = self.store.getHistory()
            return ok({"items": items})
        except Exception as err:
            msg = _err_msg(err)
            print(f"读取执行历史失败：{msg}", flush=True)
            return error(f"读取执行历史失败：{msg}")

    def _ensureRecordsMigrated(self):
        if getattr(self, "_recordsMigrateDone", False):
            return getattr(self, "_recordsFrozenFlag", False)
        self._recordsMigrateDone = True
        if not getattr(self, "_recordsSink", None):
            return False
        try:
            historyPathFn = getattr(self.store, "historyFilePath", None)
            historyPath = (
                historyPathFn() if callable(historyPathFn)
                else os.path.join(_store_dir(self.store), "p115assistant_history.json")
            )
            tMigrate = now_ms()

            def runMigrate():
                return record_model.migrate_legacy({
                    "dir": _store_dir(self.store),
                    "historyPath": historyPath,
                    "runLogPath": getattr(self, "_logFile", None),
                    "max": getattr(self, "_logMax", None),
                })

            legacyNonEmpty = False
            try:
                with open(historyPath, "r", encoding="utf-8") as fh:
                    parsed = json.load(fh)
                legacyNonEmpty = isinstance(parsed, list) and len(parsed) > 0
            except Exception:
                try:
                    legacyNonEmpty = (
                        os.path.exists(historyPath) and os.path.getsize(historyPath) > 2
                    )
                except Exception:
                    _opt_call(
                        self, "_skipTrace", "SYSTEM", "记录迁移", "",
                        "S_RECORDS_MARKER", "迁移标记读不到，按未知处理（保守不拦）",
                    )

            res = runMigrate()
            markerPath = getattr(self, "_recordsMarker", None) or record_model.recordsMarkerPath(
                _store_dir(self.store)
            )
            if res.get("skipped") and legacyNonEmpty:
                poisoned = False
                try:
                    with open(markerPath, "r", encoding="utf-8") as fh:
                        mk = json.load(fh)
                    poisoned = _num_or0(
                        mk.get("from_history") if isinstance(mk, dict) else None
                    ) == 0
                except Exception:
                    _opt_call(
                        self, "_skipTrace", "SYSTEM", "记录迁移", "",
                        "S_RECORDS_MARKER", "迁移标记不可读，保持 skipped",
                    )
                if poisoned:
                    try:
                        os.unlink(markerPath)
                    except Exception:
                        pass
                    res = runMigrate()
            self._recordsMigrate = res
            self._recordsFrozenFlag = res.get("ok") is not False
            if (
                self._recordsFrozenFlag
                and not _js_truthy(res.get("skipped"))
                and legacyNonEmpty
                and _num_or0(res.get("fromHistory")) == 0
            ):
                self._recordsFrozenFlag = False
                merged = dict(res)
                merged["ok"] = False
                merged["reason"] = "history_not_found"
                self._recordsMigrate = merged
                try:
                    os.unlink(markerPath)
                except Exception:
                    pass
                print(
                    f"记录迁移：旧历史文件非空但未迁出任何条目（{historyPath}），本次不切换读路径",
                    flush=True,
                )
            self._recordsMigrateMs = now_ms() - tMigrate
            if not _js_truthy(res.get("skipped")) and _num_or0(res.get("fromHistory")) > 0:
                try:
                    frozenText = "true" if self._recordsFrozenFlag else "false"
                    sys.stdout.write(
                        f"[records] 迁移完成：历史 {_num_or0(res.get('fromHistory'))} 条、"
                        f"日志 {_num_or0(res.get('fromLog'))} 条，"
                        f"新表 {_num_or0(res.get('total'))} 条，"
                        f"冻结={frozenText}，耗时 {self._recordsMigrateMs} ms\n"
                    )
                    sys.stdout.flush()
                except Exception:
                    _opt_call(
                        self, "_skipTrace", "SYSTEM", "记录迁移", "",
                        "S_RECORDS_MIGRATE", "迁移输出失败，保留原记录",
                    )
        except Exception as err:
            self._recordsMigrate = {
                "ok": False,
                "reason": "exception",
                "error": _err_msg(err) or _jstr(err),
            }
            self._recordsSinkErr = True
            self._recordsFrozenFlag = False
        return self._recordsFrozenFlag

    def _taskRecords(self):
        records = record_model.read_records({"dir": _store_dir(self.store)})
        out = [
            rec for rec in records
            if isinstance(rec, dict) and record_model.is_task_event(rec.get("event"))
        ]
        out.sort(key=lambda r: _ts_ms(r.get("ts")), reverse=True)
        return out

    def _logRecords(self):
        source = None
        if getattr(self, "_recordsSink", None) and self._recordsTableActive():
            try:
                ensureLoaded = getattr(self._recordsSink, "_ensureLoaded", None)
                if callable(ensureLoaded):
                    ensureLoaded()
                ring = getattr(self._recordsSink, "ring", None)
                if isinstance(ring, list) and ring:
                    source = ring
            except Exception:
                pass
        if not source:
            source = record_model.read_records({"dir": _store_dir(self.store)})
        out = [
            rec for rec in source
            if isinstance(rec, dict) and not record_model.is_task_event(rec.get("event"))
        ]
        out.sort(key=lambda r: _ts_ms(r.get("ts")))
        return out

    def clearHistory(self, payload=None):
        try:
            self._ensureRecordsMigrated()
            if self._recordsTableActive():
                res = self.recordsClear({"scope": "task"})
                if not res.get("success"):
                    return error(res.get("message"))
                return ok({
                    "removed": res["data"].get("cleared"),
                    "kept": res["data"].get("kept"),
                    "source": "records",
                })
            removed = self.store.clearHistory()
            return ok({"removed": removed})
        except Exception as err:
            msg = _err_msg(err)
            print(f"清空执行历史失败：{msg}", flush=True)
            return error(f"清空执行历史失败：{msg}")

    def _clearTaskRecords(self):
        try:
            dayKey = _unpadded_local_day(now_ms())
            allRecords = record_model.read_records({"dir": _store_dir(self.store)})
            kept = []
            removed = 0
            for rec in allRecords:
                if not isinstance(rec, dict) or not record_model.is_task_event(rec.get("event")):
                    kept.append(rec)
                    continue
                d = _ts_ms(rec.get("ts"))
                recDay = _unpadded_local_day(d)
                keepCheckin = (
                    rec.get("source") == "CHECKIN"
                    and rec.get("status") == "ok"
                    and recDay == dayKey
                )
                if keepCheckin:
                    kept.append(rec)
                else:
                    removed += 1
            sink = getattr(self, "_recordsSink", None)
            if sink is not None and callable(getattr(sink, "replaceAll", None)):
                res = sink.replaceAll(kept)
                if isinstance(res, dict) and res.get("written") is False:
                    self._recordsSinkErr = True
                    raise RuntimeError(
                        f"清空记录（新表）写盘失败：{res.get('reason') or 'io_error'}"
                    )
            else:
                body = "\n".join(
                    json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
                    for rec in kept
                )
                file = os.path.join(_store_dir(self.store), "records.ndjson")
                tmp = file + ".tmp"
                try:
                    with open(tmp, "w", encoding="utf-8") as fh:
                        fh.write(body + "\n" if body else "")
                    os.replace(tmp, file)
                except Exception as writeErr:
                    try:
                        os.unlink(tmp)
                    except Exception:
                        _opt_call(self, "_probe", "tmp_cleanup")
                    raise writeErr
            return removed
        except Exception as err:
            self._recordsSinkErr = True
            print(f"清空记录（新表）失败：{_err_msg(err)}", flush=True)
            raise

    def _checkinLedger(self):
        if not getattr(self, "_checkinLedgerInstance", None):
            directory = _store_dir(self.store)
            self._checkinLedgerInstance = CheckinLedger({"dir": directory})
        return self._checkinLedgerInstance

    def _ensureCheckinLedgerMigrated(self):
        if getattr(self, "_checkinLedgerMigrated", False):
            return
        self._checkinLedgerMigrated = True
        try:
            directory = _store_dir(self.store)
            res = self._checkinLedger().migrateFromRecords(
                os.path.join(directory, "records.ndjson")
            )
            if res and res.get("migrated", 0) > 0:
                print(
                    "签到记录迁移：" + str(res.get("migrated"))
                    + " 条（原有 " + str(res.get("seen")) + " 条签到记录）",
                    flush=True,
                )
        except Exception as err:
            print(
                "签到记录迁移失败（不影响签到）：" + (_err_msg(err) or _jstr(err)),
                flush=True,
            )

    def _appendHistory(self, item, taskId=None):
        raw_tid = taskId or (
            item.get("taskId") if isinstance(item, dict) else None
        ) or getattr(self, "_currentTaskId", None) or ""
        tid = _jstr(raw_tid).strip() or None
        if isinstance(item, dict):
            entry = dict(item)
            if tid:
                entry["taskId"] = tid
        else:
            entry = item
        if isinstance(entry, dict) and _jstr(entry.get("type") or "") == "checkin":
            try:
                self._ensureCheckinLedgerMigrated()
                self._checkinLedger().append(
                    record_model.from_legacy_history(entry, {"id": ""})
                )
            except Exception as err:
                print(
                    "写签到记录失败（不影响签到）：" + (_err_msg(err) or _jstr(err)),
                    flush=True,
                )
        self._ensureRecordsMigrated()
        if getattr(self, "_recordsFrozenFlag", False) and getattr(self, "_recordsSink", None):
            try:
                self._recordsSeq += 1
                rec = record_model.from_legacy_history(entry, {
                    "id": f"{self._recordsProcStart}-{self._recordsSeq}",
                })
                rec["taskId"] = tid
                res = self._recordsSink.record(rec)
                if isinstance(res, dict) and res.get("written") is False:
                    self._recordsWriteFallback += 1
                    title = entry.get("title") if isinstance(entry, dict) else None
                    print(
                        f"写记录（新表）未成功（{res.get('reason') or 'unknown'}），"
                        f"回退旧表：{_jstr(title)}",
                        flush=True,
                    )
                    return self.store.appendHistory(entry)
                return
            except Exception as err:
                self._recordsSinkErr = True
                print(
                    f"写记录（新表）失败，回退旧路径：{_err_msg(err)}",
                    flush=True,
                )
        return self.store.appendHistory(entry)

    def _recordsTableActive(self):
        if not getattr(self, "_recordsSink", None):
            return False
        if getattr(self, "_recordsFrozenFlag", False):
            return True
        try:
            return os.path.exists(os.path.join(_store_dir(self.store), "records.ndjson"))
        except Exception:
            return False

    def _legacyRecords(self, scope):
        out = []
        if scope == "task":
            items = self.store.getHistory()
            for i, item in enumerate(items):
                rec = record_model.from_legacy_history(item, {"id": f"legacy-h-{i}"})
                rec["taskId"] = (
                    _jstr(item.get("taskId"))
                    if isinstance(item, dict) and _js_truthy(item.get("taskId"))
                    else None
                )
                if record_model.is_task_event(rec.get("event")):
                    out.append(rec)
            return out
        lines = list(getattr(self, "_logTail", []))
        now = _dt.datetime.now().astimezone()
        for i, line in enumerate(lines):
            out.append(record_model.from_legacy_log(line, {
                "id": f"legacy-l-{i}",
                "date": now,
            }))
        return out

    def _clearLegacyRecords(self, scope):
        rangeInfo = self._recordsLocalDayRange(_dt.datetime.now().astimezone())
        cleared = 0
        kept = 0
        if scope == "task" or scope == "all":
            items = self.store.getHistory()
            for it in items:
                if not isinstance(it, dict):
                    continue
                if it.get("type") != "checkin" or it.get("ok") is not True:
                    continue
                ms = _num_or0(it.get("ts"))
                if ms >= rangeInfo["start"] and ms < rangeInfo["end"]:
                    kept += 1
            cleared += self.store.clearHistory()
        if scope == "log" or scope == "all":
            cleared += len(getattr(self, "_logTail", []))
            self._logTail = []
            self._compactLog()
        return ok({"cleared": cleared, "kept": kept, "scope": scope})

    def records(self, payload=None):
        try:
            params = payload if isinstance(payload, dict) else {}
            scopeRaw = _orstr(params.get("scope")).strip().lower()
            scope = scopeRaw or "log"
            if scope != "task" and scope != "log":
                return error("记录范围不合法：只能是 log 或 task")

            defaultLimit = 50 if scope == "task" else 300
            limit = _parse_int(params.get("limit"))
            if limit is None or limit <= 0:
                limit = defaultLimit
            if limit > 2000:
                limit = 2000

            offset = _parse_int(params.get("offset"))
            if offset is None or offset < 0:
                offset = 0
            cursor = (
                "" if params.get("cursor") is None
                else _jstr(params.get("cursor")).strip()
            )
            before = (
                "" if params.get("before") is None
                else _jstr(params.get("before")).strip()
            )

            sinceRaw = (
                "" if params.get("since") is None
                else _jstr(params.get("since")).strip()
            )
            sinceMs = None
            if sinceRaw:
                if re.fullmatch(r"\d+", sinceRaw):
                    ms = int(sinceRaw)
                else:
                    ms = _date_parse_ms(sinceRaw)
                if ms is None:
                    return error("时间范围不合法，请重新选择")
                sinceMs = ms

            self._ensureRecordsMigrated()
            wantCheckin = (
                _orstr(params.get("type")).strip().lower() == "checkin"
                or _orstr(params.get("source")).strip().upper() == "CHECKIN"
            )
            if wantCheckin:
                self._ensureCheckinLedgerMigrated()
                lst = self._checkinLedger().items()
            else:
                if self._recordsTableActive():
                    lst = self._taskRecords() if scope == "task" else self._logRecords()
                else:
                    lst = self._legacyRecords(scope)

            event = (
                "" if params.get("event") is None
                else _jstr(params.get("event")).strip().upper()
            )
            level = (
                "" if params.get("level") is None
                else _jstr(params.get("level")).strip().upper()
            )
            source = (
                "" if params.get("source") is None
                else _jstr(params.get("source")).strip().upper()
            )
            taskId = (
                "" if params.get("taskId") is None
                else _jstr(params.get("taskId")).strip()
            )
            baseList = list(lst)

            def keep(rec):
                if not isinstance(rec, dict):
                    return False
                if event and _orstr(rec.get("event")).upper() != event:
                    return False
                if level and _orstr(rec.get("level")).upper() != level:
                    return False
                if source and _orstr(rec.get("source")).upper() != source:
                    return False
                if taskId and _ostr(rec.get("taskId")) != taskId:
                    return False
                if sinceMs is not None and _ts_ms(rec.get("ts")) < sinceMs:
                    return False
                return True

            taskIdFallback = False
            if event or level or source or taskId or sinceMs is not None:
                lst = [rec for rec in lst if keep(rec)]
                if scope == "log" and taskId and len(lst) == 0:
                    taskIdFallback = True

                    def keepNoTask(rec):
                        if not isinstance(rec, dict):
                            return False
                        if event and _orstr(rec.get("event")).upper() != event:
                            return False
                        if level and _orstr(rec.get("level")).upper() != level:
                            return False
                        if source and _orstr(rec.get("source")).upper() != source:
                            return False
                        if sinceMs is not None and _ts_ms(rec.get("ts")) < sinceMs:
                            return False
                        return True

                    lst = [rec for rec in baseList if keepNoTask(rec)]

            beforeIdx = -1
            if not cursor and before:
                if scope != "log":
                    return error("该操作只适用于运行日志")
                beforeIdx = -1
                for i, rec in enumerate(lst):
                    if _orstr(rec.get("id") if isinstance(rec, dict) else None) == before:
                        beforeIdx = i
                        break
                if beforeIdx < 0:
                    beforeMs = None
                    if re.fullmatch(r"\d+", before):
                        beforeMs = int(before)
                    else:
                        ms = _date_parse_ms(before)
                        if ms is not None:
                            beforeMs = ms
                    if beforeMs is None:
                        return error("这条记录已过期，请点「刷新」重新加载")
                    for i, rec in enumerate(lst):
                        ts = _ts_ms(rec.get("ts") if isinstance(rec, dict) else None)
                        if ts >= beforeMs:
                            beforeIdx = i
                            break
                    if beforeIdx < 0:
                        beforeIdx = len(lst)

            if cursor:
                idx = -1
                for i, rec in enumerate(lst):
                    if _orstr(rec.get("id") if isinstance(rec, dict) else None) == cursor:
                        idx = i
                        break
                if idx < 0:
                    return error("分页位置已失效，请点「刷新」重新加载")
                offset = idx + 1

            if beforeIdx >= 0:
                end = beforeIdx
                start = max(0, end - limit)
            else:
                start = offset
                end = min(len(lst), start + limit)
            page = lst[start:end]
            hasMore = (start > 0) if beforeIdx >= 0 else (end < len(lst))
            nextCursor = (
                _orstr(page[-1].get("id") if isinstance(page[-1], dict) else "")
                if hasMore and page else None
            )
            prevCursor = (
                _orstr(page[0].get("id") if isinstance(page[0], dict) else "")
                if start > 0 and page else None
            )
            items = []
            for rec in page:
                legacy = record_model.to_legacy(rec)
                item = dict(legacy)
                if isinstance(rec, dict):
                    item.update(rec)
                item["legacy_ts"] = legacy.get("ts")
                item["legacy"] = legacy
                items.append(item)
            data = {"items": items, "has_more": hasMore, "next_cursor": nextCursor}
            if scope == "log":
                data["prev_cursor"] = prevCursor
            if taskIdFallback:
                data["task_id_fallback"] = True
            if scope == "task":
                data["total"] = len(lst)
            return ok(data)
        except Exception as err:
            msg = _err_msg(err) or _jstr(err)
            return error(f"读取记录失败：{msg}")

    def _recordsLocalDayRange(self, now=None):
        if isinstance(now, _dt.datetime):
            ms = _epoch_ms_of(now)
        elif isinstance(now, (int, float)) and not isinstance(now, bool):
            ms = int(now)
        else:
            ms = now_ms()
        start, end = local_day_range(ms)
        return {"start": start, "end": end}

    def _isTodayCheckinRecord(self, rec, rangeInfo):
        if not isinstance(rec, dict):
            return False
        if rec.get("source") != "CHECKIN" or rec.get("status") != "ok":
            return False
        ms = _ts_ms(rec.get("ts"))
        return ms >= rangeInfo["start"] and ms < rangeInfo["end"]

    def recordsCount(self):
        try:
            allRecords = record_model.read_records({"dir": _store_dir(self.store)})
            lst = allRecords if isinstance(allRecords, list) else []
            logCount = 0
            for rec in lst:
                if isinstance(rec, dict) and not record_model.is_task_event(rec.get("event")):
                    logCount += 1
            return ok({
                "log": logCount,
                "task": len(lst) - logCount,
                "total": len(lst),
            })
        except Exception as err:
            print(f"统计记录条数失败：{_err_msg(err)}", flush=True)
            return error("统计记录条数失败")

    def strmMappingStats(self, payload=None):
        try:
            idText = _orstr(_getv(payload, "id") if payload is not None else None).strip()
            if not idText:
                return error("请先选择要查看的 STRM 配对")
            records = self._getStrmRecords()
            count = 0
            values = records.values() if isinstance(records, dict) else []
            for rec in values:
                if isinstance(rec, dict) and _orstr(rec.get("mapping_id")) == idText:
                    count += 1
            return ok({"id": idText, "records": count})
        except Exception as err:
            print(f"统计 STRM 配对记录失败：{_err_msg(err)}", flush=True)
            return error("统计 STRM 配对记录失败")

    def recordsClear(self, payload=None):
        try:
            params = payload if isinstance(payload, dict) else {}
            scope = _orstr(params.get("scope")).strip().lower()
            if scope not in ("task", "log", "all"):
                return error("记录范围不合法，请刷新页面后重试")

            self._ensureRecordsMigrated()
            if not self._recordsTableActive():
                return self._clearLegacyRecords(scope)
            allRecords = record_model.read_records({"dir": _store_dir(self.store)})
            rangeInfo = self._recordsLocalDayRange(_dt.datetime.now().astimezone())
            kept = []
            cleared = 0
            keptCheckin = 0
            for rec in allRecords:
                isTask = isinstance(rec, dict) and record_model.is_task_event(rec.get("event"))
                targeted = (
                    scope == "all"
                    or (isTask if scope == "task" else not isTask)
                )
                keepCheckin = self._isTodayCheckinRecord(rec, rangeInfo)
                if targeted and not keepCheckin:
                    cleared += 1
                    continue
                if targeted and keepCheckin:
                    keptCheckin += 1
                kept.append(rec)

            sink = getattr(self, "_recordsSink", None)
            if sink is not None and callable(getattr(sink, "replaceAll", None)):
                res = sink.replaceAll(kept)
                if isinstance(res, dict) and res.get("written") is False:
                    self._recordsSinkErr = True
                    return error("清空记录失败：文件写入出错，请稍后重试")
            else:
                body = "\n".join(
                    json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
                    for rec in kept
                )
                file = os.path.join(_store_dir(self.store), "records.ndjson")
                tmp = file + ".tmp"
                try:
                    with open(tmp, "w", encoding="utf-8") as fh:
                        fh.write(body + "\n" if body else "")
                    os.replace(tmp, file)
                except Exception as writeErr:
                    try:
                        os.unlink(tmp)
                    except Exception:
                        _opt_call(self, "_probe", "tmp_cleanup")
                    raise writeErr
            return ok({"cleared": cleared, "kept": keptCheckin, "scope": scope})
        except Exception as err:
            msg = _err_msg(err) or _jstr(err)
            return error(f"清空记录失败：{msg}")

    # ── 日志 ─────────────────────────────────────────────────────────────

    def logTail(self, offset=None, limit=None):
        # P2-2：GET 查询字典整体作为单参传入（offset={"offset":..,"limit":..}）；
        # 同时兼容直接位置/关键字调用 logTail(offset, limit)。
        if isinstance(offset, dict):
            params = offset
            offset = params.get("offset")
            limit = params.get("limit")
        raw_limit = limit if _js_truthy(limit) else 300
        parsed_limit = _parse_int(raw_limit)
        limit = min(parsed_limit if parsed_limit else 300, 500)
        raw_offset = offset if _js_truthy(offset) else 0
        parsed_offset = _parse_int(raw_offset)
        offset = parsed_offset if parsed_offset else 0
        try:
            self._ensureRecordsMigrated()
            if self._recordsTableActive():
                res = self.records({"scope": "log", "limit": 2000})
                if not res.get("success"):
                    return error(res.get("message"))
                lines = [it.get("legacy") for it in res["data"]["items"]]
                if not lines:
                    lines = list(getattr(self, "_logTail", []))
            else:
                lines = list(getattr(self, "_logTail", []))
            if offset:
                lines = lines[offset:]
            return ok({
                "lines": lines[-limit:],
                "records_sink": self.recordsSinkStatus(),
                "records_migration": self.recordsMigrationStatus(),
            })
        except Exception as err:
            msg = _err_msg(err) or _jstr(err)
            return error(f"读取运行日志失败：{msg}")

    def recordsSinkStatus(self):
        sink = getattr(self, "_recordsSink", None)
        return {
            "enabled": bool(sink),
            "invalidCount": getattr(self, "_recordsSinkInvalid", 0),
            "lastInvalid": getattr(self, "_recordsSinkLastError", None),
            "writeErrors": getattr(self, "_recordsSinkWriteErrors", 0),
            "persistErr": bool(getattr(sink, "persistErr", False)) if sink else False,
            "error": getattr(self, "_recordsSinkErr", False),
        }

    def recordsMigrationStatus(self):
        m = getattr(self, "_recordsMigrate", None) or {}
        if not isinstance(m, dict):
            m = {}
        return {
            "frozen": bool(getattr(self, "_recordsFrozenFlag", False)),
            "writeFallback": getattr(self, "_recordsWriteFallback", 0),
            "migratedCount": _num_or0(m.get("fromHistory")) + _num_or0(m.get("fromLog")),
            "fromHistory": _num_or0(m.get("fromHistory")),
            "fromLog": _num_or0(m.get("fromLog")),
            "total": _num_or0(m.get("total")),
            "skipped": bool(_js_truthy(m.get("skipped"))),
            "reason": _orstr(m.get("reason")),
            "ms": _num_or0(getattr(self, "_recordsMigrateMs", 0) or 0),
            "migration": m,
        }

    def _inferType(self, text):
        s = _jstr(text) if _js_truthy(text) else ""
        if re.search(r"\[STRM\]|STRM", s):
            return "STRM"
        if re.search(r"FileWatcher|监听|watch_enabled", s, re.IGNORECASE):
            return "WATCH"
        if re.search(r"签到|checkin", s, re.IGNORECASE):
            return "CHECKIN"
        if re.search(r"风控|限流|冷却", s):
            return "RISK"
        if re.search(r"上传|秒传|目录上传|upload", s, re.IGNORECASE):
            return "UPLOAD"
        if re.search(r"配置|设置|已保存|config", s, re.IGNORECASE):
            return "CONFIG"
        if re.search(r"取链|redirect|link", s, re.IGNORECASE):
            return "LINK"
        return "SYSTEM"

    def logsList(self, params=None):
        p = params if isinstance(params, dict) else {}
        mv = getattr(self, "_logV2Migrate", None) or {"ok": True}
        logStore = getattr(self, "_logStore", None)
        if not logStore:
            return ok({
                "items": [],
                "latestId": 0,
                "degraded": True,
                "reason": _orstr(mv.get("error") or "日志记录未初始化"),
            })
        items = logStore.list(
            since=p.get("since"),
            limit=p.get("limit"),
            level=p.get("level") or "",
            source=p.get("source") or "",
            q=p.get("q") or "",
        )
        total = 0
        for e in logStore.entries:
            if isinstance(e, dict) and _orstr(e.get("level")).upper() != "DEBUG":
                total += 1
        degraded = mv.get("ok") is False
        data = {
            "items": items,
            "latestId": logStore.latestId(),
            "total": total,
            "degraded": degraded,
        }
        if degraded:
            data["reason"] = _orstr(mv.get("error") or "")
        return ok(data)

    def logsClear(self, payload=None):
        logStore = getattr(self, "_logStore", None)
        if not logStore:
            return error("日志记录未初始化")
        p = payload if isinstance(payload, dict) else {}
        fromLabel = _orstr(p.get("from") or p.get("source")).strip() or "接口"
        before = len(logStore.entries)
        logStore.clear()
        after = len(logStore.entries)
        self.recordLog(
            f"日志已清空：来源={fromLabel}，清空前 {before} 条，清空后 {after} 条，"
            f"时间={iso_from_ms(now_ms())}",
            "INFO",
            "SYSTEM",
        )
        return ok({"cleared": True, "before": before, "after": after, "from": fromLabel})

    def recordLog(self, text, level="INFO", source="", event="", taskId=None):
        epochMs = now_ms()
        now = _dt_from_ms(epochMs)
        lvl = level if (isinstance(level, str) and level in record_model.LEVELS) else "INFO"
        hasExplicitSource = _ostr(source).strip() != ""
        src = self._resolveSource(source)
        if hasExplicitSource:
            y = record_model.SOURCE_TO_LEGACY_TYPE.get(src) or "SYSTEM"
        else:
            y = self._inferType(text)
        entry = {
            "t": f"{now.hour:02d}:{now.minute:02d}:{now.second:02d}",
            "l": lvl,
            "y": y,
            "x": _jstr(text),
        }
        if not hasattr(self, "_logTail") or self._logTail is None:
            self._logTail = []
        self._logTail.append(entry)
        logMax = getattr(self, "_logMax", 2000)
        if len(self._logTail) > logMax:
            self._logTail = self._logTail[-logMax:]
        logStore = getattr(self, "_logStore", None)
        if logStore:
            try:
                rawSource = _ostr(source).strip().upper()
                if hasExplicitSource and rawSource in UI_LOG_SOURCES:
                    srcName = rawSource
                else:
                    srcName = _orstr(src or "SYSTEM").upper()
                logStore.push(lvl, srcName, _jstr(text), epochMs)
            except Exception:
                pass
        if getattr(self, "_recordsSink", None) and lvl != "DEBUG":
            self._recordSinkWrite(text, level, source, event, now, taskId)

    def _resolveSource(self, source):
        raw = _ostr(source).strip()
        if not raw:
            return None
        if raw in record_model.SOURCES:
            return raw
        return record_model.legacy_source_from_type(raw)

    def _recordSinkWrite(self, text, level, source, event, now, taskId):
        try:
            rawLevel = _ostr(level)
            resolved = self._resolveSource(source)
            rawSource = _ostr(source).strip()
            rawEvent = _ostr(event).strip()
            self._recordsSeq += 1
            seq = self._recordsSeq
            epochMs = _epoch_ms_of(now)
            nowDt = _dt_from_ms(epochMs)
            currentTid = getattr(self, "_currentTaskId", None)
            tid = _orstr(taskId or currentTid or "").strip() or None
            rec = {
                "id": f"{self._recordsProcStart}-{seq}",
                "seq": seq,
                "ver": record_model.SCHEMA_VERSION,
                "ts": iso_from_ms(epochMs),
                "tz": record_model.localTzOffset(nowDt),
                "level": rawLevel,
                "source": resolved or rawSource or "SYSTEM",
                "event": rawEvent or "SYSTEM_CONSOLE",
                "status": "unknown",
                "taskId": tid,
                "mappingId": None,
                "counts": record_model.zeroCounts(),
                "durationMs": None,
                "error": None,
                "paths": [],
                "message": re.sub(r"^[⚠✗]\s*", "", _jstr(text)),
                "originId": None,
                "legacy": not rawEvent,
            }
            res = self._recordsSink.record(rec)
            if not isinstance(res, dict):
                raise TypeError("recordsSink.record 返回无效结果")
            if not res.get("written") and res.get("reason") == "invalid":
                errors = res.get("errors") or []
                badFields = set()
                for e in errors:
                    if isinstance(e, dict) and e.get("field") is not None:
                        badFields.add(e.get("field"))
                if "source" in badFields or "event" in badFields:
                    parts = []
                    if "source" in badFields:
                        parts.append("source=" + _jstr(rec["source"]))
                        rec["source"] = "SYSTEM"
                    if "event" in badFields:
                        parts.append("event=" + _jstr(rec["event"]))
                        rec["event"] = "SYSTEM_CONSOLE"
                        rec["legacy"] = True
                    rec["error"] = {
                        "name": "NORMALIZED",
                        "message": "非法字段已归一：" + "，".join(parts),
                    }
                    res = self._recordsSink.record(rec)
            if not res.get("written"):
                if res.get("reason") == "invalid":
                    self._recordsSinkInvalid += 1
                    errors = res.get("errors") or []
                    self._recordsSinkLastError = (
                        errors[0] if errors else {"code": "INVALID_RECORD"}
                    )
                elif res.get("reason") == "io_error":
                    self._recordsSinkWriteErrors += 1
                    self._recordsSinkErr = True
            return res
        except Exception:
            self._recordsSinkWriteErrors = getattr(self, "_recordsSinkWriteErrors", 0) + 1
            self._recordsSinkErr = True
            return {"written": False, "reason": "error"}

    def _persistLog(self, entry):
        logFile = getattr(self, "_logFile", None)
        if not logFile:
            return
        if isinstance(entry, dict) and entry.get("l") == "DEBUG":
            return
        if getattr(self, "_recordsFrozenFlag", False):
            return
        tPerf = now_ms() if PERF.get("on") else 0
        try:
            with open(logFile, "a", encoding="utf-8") as fh:
                fh.write(json_dumps_compact(entry) + "\n")
            self._logAppendCount = getattr(self, "_logAppendCount", 0) + 1
            if self._logAppendCount >= getattr(self, "_logMax", 2000):
                self._compactLog()
        except Exception:
            self._logPersistErr = True
        finally:
            if tPerf:
                perfAdd("logMs", "logN", tPerf)

    def _compactLog(self):
        logFile = getattr(self, "_logFile", None)
        if not logFile:
            return
        tmpPath = ""
        try:
            body = "\n".join(
                json.dumps(e, ensure_ascii=False, separators=(",", ":"))
                for e in getattr(self, "_logTail", [])
                if not (isinstance(e, dict) and e.get("l") == "DEBUG")
            )
            tmp = logFile + ".tmp"
            tmpPath = tmp
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body + "\n" if body else "")
            os.replace(tmp, logFile)
            tmpPath = ""
            self._logAppendCount = 0
        except Exception:
            if tmpPath:
                try:
                    os.unlink(tmpPath)
                except Exception:
                    _opt_call(self, "_probe", "tmp_cleanup")

    def _loadPersistedLog(self):
        logFile = getattr(self, "_logFile", None)
        if not logFile:
            return
        try:
            if not os.path.exists(logFile):
                return
            with open(logFile, "r", encoding="utf-8") as fh:
                raw = fh.read()
            out = []
            needsCompact = False
            for ln in raw.split("\n"):
                s = ln.strip()
                if not s:
                    continue
                try:
                    e = json.loads(s)
                    if isinstance(e, dict) and isinstance(e.get("x"), str):
                        rawLvl = e.get("l")
                        lvl = rawLvl
                        if not re.match(r"^(DEBUG|INFO|WARN|ERROR)$", str(lvl or "")):
                            lvl = "INFO"
                        if rawLvl == "DEBUG":
                            needsCompact = True
                        y = e.get("y")
                        if not re.match(
                            r"^(UPLOAD|STRM|WATCH|CHECKIN|RISK|CONFIG|LINK|SYSTEM)$",
                            str(y or ""),
                        ):
                            y = "SYSTEM"
                        out.append({
                            "t": _ostr(e.get("t")),
                            "l": lvl,
                            "y": y,
                            "x": str(e.get("x")),
                        })
                    else:
                        needsCompact = True
                except Exception:
                    needsCompact = True
            logMax = getattr(self, "_logMax", 2000)
            if len(out) > logMax:
                needsCompact = True
            self._logTail = out[-logMax:]
            if self._logTail and needsCompact:
                self._compactLog()
        except Exception:
            pass

    # ── 通知测试 ─────────────────────────────────────────────────────────

    async def testNotify(self):
        try:
            message = await _maybe_await(self._notifier.test())
            return ok(None, message)
        except Exception:
            return error("测试通知发送失败：请检查机器人地址和网络后重试")

    # ── 定时调度 ─────────────────────────────────────────────────────────

    def _checkinStatePath(self):
        return os.path.join(_store_dir(self.store), "checkin_state.json")

    def _localDateKey(self, date=None):
        if isinstance(date, _dt.datetime):
            ms = _epoch_ms_of(date)
        elif isinstance(date, (int, float)) and not isinstance(date, bool):
            ms = int(date)
        else:
            ms = now_ms()
        return local_date_key(ms)

    def _readCheckinState(self):
        try:
            with open(self._checkinStatePath(), "r", encoding="utf-8") as fh:
                raw = fh.read()
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    def _writeCheckinState(self, state):
        tmp_path = ""
        try:
            file = self._checkinStatePath()
            tmp = file + ".tmp"
            tmp_path = tmp
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(json_dumps_compact(state) + "\n")
            os.replace(tmp, file)
            tmp_path = ""
            return True
        except Exception as err:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    _opt_call(self, "_probe", "tmp_cleanup")
            print(f"签到状态写入失败：{_err_msg(err)}", flush=True)
            return False

    def _inferCheckinToday(self):
        startOfDay, endOfDay = local_day_range(now_ms())
        history = self.store.getHistory()
        if isinstance(history, list):
            for it in history:
                if not isinstance(it, dict):
                    continue
                ts = it.get("ts")
                if (
                    it.get("type") == "checkin"
                    and it.get("ok") is True
                    and isinstance(ts, (int, float))
                    and not isinstance(ts, bool)
                    and ts >= startOfDay
                    and ts < endOfDay
                ):
                    return {"lastAt": iso_from_ms(int(ts)), "source": "history"}
        self._ensureRecordsMigrated()
        for r in self._taskRecords():
            if (
                r.get("source") == "CHECKIN"
                and r.get("status") == "ok"
                and startOfDay <= _ts_ms(r.get("ts")) < endOfDay
            ):
                return {"lastAt": r.get("ts"), "source": "records"}
        return None

    def _checkinDoneToday(self):
        todayKey = self._localDateKey(_dt.datetime.now().astimezone())
        stateExists = os.path.exists(self._checkinStatePath())
        state = self._readCheckinState()
        if state and state.get("lastDate") == todayKey:
            return True
        if not stateExists:
            inferred = self._inferCheckinToday()
            if inferred:
                self._writeCheckinState({
                    "lastDate": todayKey,
                    "lastAt": inferred.get("lastAt"),
                    "source": "backfill",
                })
                self.recordLog(
                    "签到状态已回填：来源 "
                    + ("旧历史" if inferred.get("source") == "history" else "记录表"),
                    "INFO",
                    "CHECKIN",
                )
                return True
            self._writeCheckinState({"lastDate": "", "lastAt": None, "source": "backfill"})
            return False
        inferred = self._inferCheckinToday()
        if inferred:
            self._writeCheckinState({
                "lastDate": todayKey,
                "lastAt": inferred.get("lastAt"),
                "source": "backfill",
            })
            self.recordLog(
                "签到状态已回填：来源 "
                + ("旧历史" if inferred.get("source") == "history" else "记录表"),
                "INFO",
                "CHECKIN",
            )
            return True
        return False

    async def schedulerTick(self):
        config = self.store.getConfig() or {}
        if not _js_truthy(config.get("enabled")) or not _js_truthy(config.get("checkin_enabled")):
            self._checkinToday = None
            return
        dateKey = local_date_key(now_ms())
        if getattr(self, "_checkinCheckedDate", "") == dateKey and getattr(self, "_checkinToday", None) is not None:
            return
        if not inCheckinWindow(_orstr(config.get("checkin_time_range"), "06:00-09:00")):
            return
        self._checkinCheckedDate = dateKey
        if self._checkinDoneToday():
            self._checkinToday = True
            self.recordLog("每日签到：今日已签到，跳过", "INFO", "CHECKIN")
            return
        result = await _maybe_await(self.checkinNow("auto"))
        if isinstance(result, dict):
            success = bool(result.get("success"))
            message = result.get("message") or "完成"
        else:
            success = bool(getattr(result, "success", False))
            message = getattr(result, "message", None) or "完成"
        self._checkinToday = success
        self.recordLog(f"每日签到：{message}", "INFO", "CHECKIN")
