"""文件监听与后台上传队列（移植自 server.js 的 FileWatcher / UploadWorker）。

保持与 JS 版相同的行为、日志文案、字段名与 watcher_state.json 格式。
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import stat as stat_lib
import threading

from server_common import *  # noqa: F401,F403  (公共常量/工具/setInterval/setImmediate/now_ms 等)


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


def _err_msg(err) -> str:
    msg = getattr(err, "message", None)
    if msg is not None:
        return str(msg)
    return str(err)


def _num_text(v) -> str:
    """近似 JS 模板字符串数字格式（30.0 → "30"，1.5 → "1.5"）。"""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _redact_log_text(text) -> str:
    """去掉日志/状态里可能携带的 cookie、token、密码或 URL query 值。"""
    s = str(text or "")
    s = re.sub(
        r"(?i)(cookie|token|password|passwd|secret|authorization|api[_-]?key)=([^&\s]+)",
        r"\1=***",
        s,
    )
    s = re.sub(r"(?i)(https?://[^\s?]+)\?[^\s]+", r"\1?***", s)
    return s


class _FsStat:
    """把 os.stat_result 包装成 JS Stats 风格：同时提供 .size 与 .st_size。"""

    __slots__ = ("_st", "size", "st_size", "mtimeMs", "mtime")

    def __init__(self, st: os.stat_result):
        self._st = st
        self.size = st.st_size
        self.st_size = st.st_size
        self.mtimeMs = st.st_mtime_ns / 1_000_000.0
        self.mtime = st.st_mtime

    def __getattr__(self, name):
        return getattr(self._st, name)

    def isDirectory(self) -> bool:
        return stat_lib.S_ISDIR(self._st.st_mode)

    def isFile(self) -> bool:
        return stat_lib.S_ISREG(self._st.st_mode)

    def is_directory(self) -> bool:
        return self.isDirectory()

    def is_file(self) -> bool:
        return self.isFile()


class FileWatcher:
    def __init__(self, server):
        self._server = server
        self._interval = None
        self._intervalMs = 30000          # 轮询间隔
        self._stabilityMs = 60000         # 文件稳定等待期（需保持 size 不变）
        self._snapshots = {}              # mappingId → { ts, snapshot: Map<relPath,size>, pending: Map<relPath,{firstSeen,stabilizing,size}> }
        self._started = False
        self._tickBusy = False
        self._nextTimer = None
        # 持久化监听状态：区分「真正首次配置（只建基线）」与「重启恢复（补传未记录文件）」
        store_dir = getattr(getattr(self._server, "store", None), "_dir", None) or "."
        self._statePath = os.path.join(store_dir, "watcher_state.json")
        self._state = self._loadState()
        self._mappingErrors = {}
        self._mappingMeta = {}
        self._errorLogged = {}

    def _loadState(self):
        try:
            data = read_json_file(self._statePath, None)
            if not _js_truthy(data):
                return {}
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _saveState(self):
        try:
            write_text_file(self._statePath, json_dumps_compact(self._state))
        except Exception:
            probe = getattr(self, "_probe", None)
            if callable(probe):
                try:
                    probe("watch_state_save")  # 状态保存失败不影响监听
                except Exception:
                    pass

    def _set_mapping_error(self, mapping_id, mapping, reason):
        text = _redact_log_text(reason) or "配对目录不可访问"
        name = (mapping or {}).get("name") or "?"
        source = _redact_log_text((mapping or {}).get("source") or "")
        self._mappingErrors[str(mapping_id)] = {
            "id": str(mapping_id),
            "name": name,
            "source": source,
            "error": text,
            "ts": now_ms(),
        }
        prev = self._errorLogged.get(str(mapping_id))
        if prev != text:
            self._errorLogged[str(mapping_id)] = text
            msg = f"配对 {name} 无法监听：{text}"
            print(f"[FileWatcher] {msg}", flush=True)
            try:
                self._server.recordLog(msg, "WARN", "UPLOAD")
            except Exception:
                pass

    def _clear_mapping_error(self, mapping_id, mapping=None):
        key = str(mapping_id)
        prev = self._mappingErrors.pop(key, None)
        self._errorLogged.pop(key, None)
        if prev:
            name = (mapping or {}).get("name") or prev.get("name") or "?"
            msg = f"配对 {name} 已恢复可访问"
            print(f"[FileWatcher] {msg}", flush=True)
            try:
                self._server.recordLog(msg, "INFO", "UPLOAD")
            except Exception:
                pass

    def confirmBaseline(self, mapping_ids=None):
        """用户主动触发扫描上传后，清除对应配对的「仅建基线」提示。"""
        if not isinstance(self._state, dict):
            return
        if mapping_ids is None:
            targets = list(self._state.keys())
        elif isinstance(mapping_ids, (str, int)):
            targets = [str(mapping_ids)]
        else:
            targets = [str(x) for x in mapping_ids]
        changed = False
        for mid in targets:
            entry = self._state.get(mid)
            if isinstance(entry, dict) and entry.get("baseline_only"):
                entry["baseline_only"] = False
                entry["baseline_confirmed_at"] = now_ms()
                changed = True
        if changed:
            self._saveState()

    confirm_baseline = confirmBaseline

    def _scheduleNext(self, delayMs=None):
        """P2-3：链式调度——本轮扫描完成后再排下一轮，避免慢扫描重叠。"""
        if not self._started:
            return
        if self._nextTimer is not None:
            try:
                clearTimeout(self._nextTimer)
            except Exception:
                pass
        delay = self._intervalMs if delayMs is None else delayMs
        self._nextTimer = setTimeout(self._scheduledTick, delay)

    async def _scheduledTick(self):
        if not self._started:
            return
        try:
            await self._tick()
        finally:
            if self._started:
                self._scheduleNext()

    def start(self):
        if self._started:
            return
        self._started = True
        self._interval = True
        self._tickBusy = False
        self._scheduleNext(0)  # 立即跑第一轮
        # P1 断点续跑：上次没传成功的文件所在配对，启动后立刻补跑一轮
        try:
            self._server._uploadDirty.prune_missing()
            ids = self._server._uploadDirty.mappingIds()
            if ids:
                for mapping_id in ids:
                    self._server._uploadWorker.submit(mapping_id)
                print(f"[FileWatcher] 发现 {len(ids)} 个配对有未完成上传，已续跑", flush=True)
        except Exception:
            pass  # 续跑失败由下一轮轮询兜底
        print(f"[FileWatcher] 已启动，轮询间隔 {_num_text(self._intervalMs / 1000)}s", flush=True)

    def stop(self):
        self._started = False
        if self._nextTimer is not None:
            try:
                clearTimeout(self._nextTimer)
            except Exception:
                pass
            self._nextTimer = None
        if self._interval:
            clearInterval(self._interval)
            self._interval = None
        self._snapshots.clear()
        print("[FileWatcher] 已停止", flush=True)

    def status(self):
        entries = []
        seen = set()
        for mapping_id, snap in self._snapshots.items():
            status = self._watcherMappingStatus(mapping_id, snap)
            entries.append(status)
            seen.add(str(mapping_id))
        # 已启用、已配源目录、但还没跑到第一轮扫描 → starting（前端显示「启动中」，不显示「未监听」）
        config = self._server.store.getConfig()
        for m in (config.get("upload_mappings") or []):
            if (not m or not isinstance(m, dict)
                    or m.get("enabled") is False or not m.get("source")):
                continue
            mapping_id = str(m.get("id") or "")
            if not mapping_id or mapping_id in seen:
                continue
            err = self._mappingErrors.get(mapping_id)
            state_entry = (
                self._state.get(mapping_id) if isinstance(self._state, dict) else None
            )
            if not isinstance(state_entry, dict):
                state_entry = {}
            base_entry = {
                "id": mapping_id,
                "name": m.get("name") or "?",
                "source": m.get("source"),
                "enabled": True,
                "files": 0,
                "files_total": 0,
                "pending": 0,
                "skipped_dirs": 0,
                "baseline_only": bool(state_entry.get("baseline_only")),
                "baseline_count": int(state_entry.get("baseline_count") or 0),
                "last_error": err.get("error") if err else "",
                "last_error_at": err.get("ts") if err else 0,
            }
            if err:
                base_entry["starting"] = False
                base_entry["error"] = err.get("error")
            else:
                base_entry["starting"] = True
            entries.append(base_entry)
        mapping_errors = [
            {
                "id": e.get("id"),
                "name": e.get("name"),
                "source": e.get("source"),
                "error": e.get("last_error"),
                "ts": e.get("last_error_at") or 0,
            }
            for e in entries if e.get("last_error")
        ]
        return {
            "running": self._started,
            "interval_ms": self._intervalMs,
            "mappings": entries,
            "mapping_errors": mapping_errors,
            "last_error": mapping_errors[-1]["error"] if mapping_errors else "",
        }

    def pruneSnapshots(self, activeIds):
        """清掉已不存在/已停用配对的快照（删配对、停用配对时调用）。"""
        if isinstance(activeIds, (set, frozenset)):
            keep = activeIds
        else:
            keep = {str(x) for x in (activeIds or [])}
        for key in list(self._snapshots.keys()):
            if str(key) not in keep:
                del self._snapshots[key]
        for key in list(self._mappingErrors.keys()):
            if str(key) not in keep:
                self._mappingErrors.pop(key, None)
                self._errorLogged.pop(key, None)
        for key in list(self._mappingMeta.keys()):
            if str(key) not in keep:
                self._mappingMeta.pop(key, None)

    def _watcherMappingStatus(self, mappingId, snap):
        config = self._server.store.getConfig()
        mapping = None
        for m in (config.get("upload_mappings") or []):
            if str(m.get("id") or "") == mappingId:
                mapping = m
                break
        pending = []  # {path, firstSeen}
        for rel_path, p in snap["pending"].items():
            pending.append({"path": rel_path, "first_seen": p.get("firstSeen")})
        meta = self._mappingMeta.get(mappingId) or {}
        state_entry = (
            self._state.get(mappingId) if isinstance(self._state, dict) else None
        )
        if not isinstance(state_entry, dict):
            state_entry = {}
        err = self._mappingErrors.get(mappingId)
        return {
            "id": mappingId,
            "name": mapping.get("name") if mapping else "?",
            "source": mapping.get("source") if mapping else "?",
            "enabled": (mapping.get("enabled") is not False) if mapping else False,
            "files": len(snap["snapshot"]),
            "files_total": len(snap["snapshot"]),
            "pending": len(pending),
            "pending_details": pending[:5],
            "skipped_dirs": int(meta.get("skipped_dirs") or 0),
            "last_scan_at": meta.get("last_scan_at") or 0,
            "baseline_only": bool(state_entry.get("baseline_only")),
            "baseline_count": int(state_entry.get("baseline_count") or 0),
            "last_error": err.get("error") if err else "",
            "last_error_at": err.get("ts") if err else 0,
        }

    async def _tick(self):
        if not self._started:
            return
        # P2-3：防重入（定时调度与 _syncWatcher 的 _kick_tick 并发触发时只跑一轮）
        if self._tickBusy:
            return
        self._tickBusy = True
        try:
            await self._tickInner()
        finally:
            self._tickBusy = False

    async def _tickInner(self):
        if self._server._riskLimited():
            if not getattr(self, "_riskSkipLogged", False):
                self._riskSkipLogged = True
                print("[FileWatcher] 风控冷却中，暂停扫描（冷却结束后自动恢复）", flush=True)
            return
        self._riskSkipLogged = False
        config = self._server.store.getConfig()
        mappings = [m for m in (config.get("upload_mappings") or [])
                    if m.get("enabled") is not False]
        for mapping in mappings:
            mapping_id = str(mapping.get("id") or "")
            if not mapping_id:
                continue
            try:
                __mT0 = now_ms()
                __mPerf0 = perfSnapshot()
                await self._scanMapping(mapping, config)
                __mTotal = now_ms() - __mT0
                if __mTotal >= 2000:
                    def d(k):
                        return max(0, (PERF.get(k) or 0) - (__mPerf0.get(k) or 0))

                    print(
                        f"[文件监听] {mapping.get('name')} 本轮偏慢：用时 {self._server._fmtMs(__mTotal)}，"
                        f"记录读取 {self._server._fmtMs(d('recordsReadMs'))}，"
                        f"清单写入 {self._server._fmtMs(d('snapWriteMs'))}",
                        flush=True,
                    )
            except Exception as err:
                print(f"[FileWatcher] 扫描配对 {mapping.get('name')} 异常：{_err_msg(err)}", flush=True)

    async def _scanMapping(self, mapping, config):
        mapping_id = str(mapping.get("id") or "")
        source, sourceErr = self._server._authorizedLocalPath(mapping.get("source"))
        if source is None:
            self._set_mapping_error(
                mapping_id, mapping,
                sourceErr or "配对目录不可访问",
            )
            return
        if not os.path.exists(source):
            self._set_mapping_error(
                mapping_id, mapping, f"配对目录不可访问：目录不存在: {source}"
            )
            return
        if not os.access(source, os.R_OK | os.X_OK):
            self._set_mapping_error(
                mapping_id, mapping, f"配对目录不可访问：没有读取权限: {source}"
            )
            return
        if not str(mapping.get("target_cid") or "").strip():
            self._set_mapping_error(
                mapping_id, mapping, "配对未选择网盘目标目录"
            )
            return  # 1.6.6：缺 target_cid 不再默认上传到根

        # 创建当前快照
        now = now_ms()
        currentSnapshot = {}
        mediaExts = extensionSet(config.get("upload_media_extensions"))
        sidecarExts = extensionSet(config.get("upload_sidecar_extensions"))
        includeSidecars = config.get("upload_include_sidecars") is not False

        self._skippedDirs = 0
        scanErrors = []

        def _on_file(relPath, stat):
            suffix = os.path.splitext(relPath)[1].lower()
            if not suffix:
                return
            if suffix not in mediaExts and not (includeSidecars and suffix in sidecarExts):
                return
            currentSnapshot[relPath] = stat.size

        def _on_scan_error(path, err):
            if not scanErrors:
                scanErrors.append(
                    f"配对目录不可访问：扫描失败 {path}: {_err_msg(err)}"
                )

        await self._scanDirAsync(source, source, _on_file, {
            "mappingId": mapping_id,
            "onError": _on_scan_error,
        })
        if scanErrors:
            self._set_mapping_error(mapping_id, mapping, scanErrors[0])
            return
        self._clear_mapping_error(mapping_id, mapping)
        self._mappingMeta[mapping_id] = {
            "skipped_dirs": int(self._skippedDirs or 0),
            "files_total": len(currentSnapshot),
            "last_scan_at": now,
        }

        # 获取或初始化该配对的快照状态
        if mapping_id not in self._snapshots:
            self._snapshots[mapping_id] = {
                "ts": now,
                "snapshot": {},
                "pending": {},
                "baseline": True,
            }
        snap = self._snapshots[mapping_id]
        prevSnapshot = snap["snapshot"]
        pending = snap["pending"]
        isBaseline = snap.get("baseline")
        hasNewFiles = False

        if isBaseline:
            # 基线：区分首次配置与重启恢复。
            #  - 首次配置（watcher_state 无该配对）→ 只建快照，避免把目录历史文件突击上传
            #  - 重启恢复（watcher_state 已 active）→ 用持久化上传记录核对，把「无记录」文件
            #    视为待上传（补传），防止上传任务执行期间应用重启后剩余文件被基线吞掉
            stateEntry = self._state.get(mapping_id) if isinstance(self._state, dict) else None
            isFirst = not stateEntry or not _js_truthy(stateEntry.get("active") if isinstance(stateEntry, dict) else None)
            if not isFirst:
                records = self._server.store.getUploadRecords()
                targetCid = str(mapping.get("target_cid") or "0")
                for relPath, size in currentSnapshot.items():
                    # TOP6：必须用绝对路径核对账本——records 以绝对路径为键（上传扫描用
                    # path.join(source, name) 落键），watcher 快照键是相对路径，直接用相对路径
                    # 会让 statSync 相对 cwd 解析失败、pathKey 相对 homedir 解析错位，
                    # 重启恢复时把「已上传文件」全部误判为待上传（整目录重传）。
                    absolutePath = os.path.join(source, relPath)
                    try:
                        if not records.hasChanged(absolutePath, targetCid):
                            skipTrace = getattr(self, "_skipTrace", None)
                            if callable(skipTrace):
                                skipTrace("UPLOAD", "上传", absolutePath, "S_ALREADY_UPLOADED",
                                          "记录里已有（大小/时间未变）")
                            continue  # 已有记录：已上传过，跳过
                    except Exception:
                        pass  # 记录异常按待上传处理
                    if relPath not in pending:
                        pending[relPath] = {"firstSeen": now, "size": size}
            # 本轮基线后标记已监听，重启后即为「恢复」而非「首次」
            # 首次配置只建基线，不上传存量文件；保留 baseline_only 让前端明确提示，
            # 由用户点「立即扫描上传」后再清除。
            prevEntry = self._state.get(mapping_id) if isinstance(self._state, dict) else None
            prevBaselineOnly = bool(prevEntry.get("baseline_only")) if isinstance(prevEntry, dict) else False
            baselineOnly = bool(isFirst or prevBaselineOnly)
            prevCount = prevEntry.get("baseline_count") if isinstance(prevEntry, dict) else 0
            self._state[mapping_id] = {
                "active": True,
                "ts": now,
                "baseline_only": baselineOnly,
                "baseline_count": len(currentSnapshot) if baselineOnly else int(prevCount or 0),
            }
            self._saveState()
        else:
            # diff：新增/修改文件 → pending（等稳定）
            for relPath, size in currentSnapshot.items():
                if relPath in prevSnapshot:
                    prevSize = prevSnapshot[relPath]
                    if prevSize != size and relPath not in pending:
                        # 文件被修改：重置稳定期
                        pending[relPath] = {"firstSeen": now, "size": size}
                    continue
                # 新文件：首次发现
                if relPath not in pending:
                    pending[relPath] = {"firstSeen": now, "size": size}

        # 稳定性检查：pending 里的大小连续不变且超过稳定期 → 触发上传
        for relPath, p in list(pending.items()):
            if relPath not in currentSnapshot:
                # 文件已消失（被移动/删除），放弃追踪
                del pending[relPath]
                continue
            size = currentSnapshot[relPath]
            if p.get("size") != size:
                # 还在写：重置
                p["firstSeen"] = now
                p["size"] = size
                continue
            if now - p.get("firstSeen") >= self._stabilityMs:
                # 稳定 → 记入脏集合（落盘，重启后可续传），再触发上传
                try:
                    self._server._uploadDirty.add(os.path.join(source, relPath), {
                        "size": size,
                        "mappingId": str(mapping_id),
                        "targetCid": str(mapping.get("target_cid") or ""),
                        "reason": "watch",
                    })
                except Exception:
                    pass  # 脏集合写失败不影响上传
                del pending[relPath]
                hasNewFiles = True

        # 更新快照（基线扫描后标记完成）
        snap["ts"] = now
        snap["snapshot"] = currentSnapshot
        snap["baseline"] = False

        # P1：本轮扫描结束把目录状态与脏集合落盘（下一轮/重启后据此跳过未变目录）
        try:
            self._server._uploadDirState.flush()
            self._server._uploadDirty.flush()
        except Exception:
            pass  # 状态落盘失败不影响上传

        # 有稳定新文件 → 触发一次扫描
        if hasNewFiles:
            print(f"[FileWatcher] 配对 {mapping.get('name')} 检测到新增文件，触发上传扫描", flush=True)
            self._server._uploadWorker.submit(mapping_id)

    def _scanDir(self, baseDir, directory, callback):
        try:
            with os.scandir(directory) as it:
                names = list(it)
        except Exception:
            return
        names.sort(key=lambda dirent: dirent.name)
        for dirent in names:
            if dirent.name.startswith("."):
                continue  # 跳过隐藏文件/目录
            fullPath = os.path.join(directory, dirent.name)
            relPath = os.path.relpath(fullPath, baseDir)
            try:
                is_dir = dirent.is_dir(follow_symlinks=False)
            except Exception:
                is_dir = False
            if is_dir:
                self._scanDir(baseDir, fullPath, callback)
            else:
                try:
                    is_file = dirent.is_file(follow_symlinks=False)
                except Exception:
                    is_file = False
                if is_file:
                    try:
                        st = os.stat(fullPath)
                    except Exception:
                        continue
                    callback(relPath, _FsStat(st))

    async def _scanDirAsync(self, baseDir, directory, callback, options=None):
        """与 _scanDir 同规则（跳过隐藏项、只回调普通文件、同样的排序），
        但改用异步读取并每 25ms 让出事件循环：上传监听器每 30 秒要遍历整个媒体库目录，
        同步版本会把后端整段堵住。"""
        opts = options or {}
        mappingId = str(opts.get("mappingId") or "")
        lastYieldAt = now_ms()

        async def yieldIfDue():
            nonlocal lastYieldAt
            if now_ms() - lastYieldAt < 25:
                return
            lastYieldAt = now_ms()
            await asyncio.sleep(0)

        async def walk(dir_path, isRoot=False):
            try:
                with os.scandir(dir_path) as it:
                    names = list(it)
            except Exception as err:
                cb = opts.get("onError")
                if callable(cb):
                    try:
                        cb(dir_path, err)
                    except Exception:
                        pass
                return
            names.sort(key=lambda dirent: dirent.name)
            # P1：目录 mtime + 直接子项数都没变、且没到深扫周期 → 整目录跳过逐文件 stat。
            # 依据：目录 mtime 只在新增/删除/改名时变（内容改写不变），所以内容级改动由
            # 周期深扫（默认 6 小时）与上传记录指纹兜底。
            if mappingId:
                dirStat = None
                try:
                    dirStat = os.stat(dir_path)
                except Exception:
                    dirStat = None
                dirInfo = {
                    "mtimeMs": (dirStat.st_mtime_ns / 1_000_000.0) if dirStat else 0,
                    "childCount": len(names),
                }
                # 只有「叶子目录」才能整段跳过：父目录的 mtime 不会因为深层新增文件而变化，
                # 跳过父目录会把整棵子树一起跳过（新文件永远发现不了、也不留日志）。
                hasSubdir = False
                for d in names:
                    try:
                        if d.is_dir(follow_symlinks=False):
                            hasSubdir = True
                            break
                    except Exception:
                        pass
                if not hasSubdir and self._server._uploadDirState.canSkip(mappingId, dir_path, dirInfo):
                    self._skippedDirs = (self._skippedDirs or 0) + 1
                    return
                self._server._uploadDirState.remember(mappingId, dir_path, dirInfo)
            for dirent in names:
                if dirent.name.startswith("."):
                    continue  # 跳过隐藏文件/目录
                fullPath = os.path.join(dir_path, dirent.name)
                relPath = os.path.relpath(fullPath, baseDir)
                try:
                    is_dir = dirent.is_dir(follow_symlinks=False)
                except Exception:
                    is_dir = False
                if is_dir:
                    await yieldIfDue()
                    await walk(fullPath, False)
                else:
                    try:
                        is_file = dirent.is_file(follow_symlinks=False)
                    except Exception:
                        is_file = False
                    if is_file:
                        await yieldIfDue()
                        try:
                            st = os.stat(fullPath)
                        except Exception:
                            continue
                        callback(relPath, _FsStat(st))

        await walk(directory, True)


class UploadWorker:
    """后台上传：串行消费一次扫描请求，避免与 HTTP 请求互相阻塞。"""

    def __init__(self, runOnce, onIdle=None):
        self._runOnce = runOnce
        self._onIdle = onIdle or None
        self._queue = []
        self._queuedKeys = set()
        self._activeKey = None
        self._running = False
        self._cancelRequested = False
        self._progress = None

    def _job_key(self, scope):
        if isinstance(scope, str):
            return ("mapping", scope)
        if isinstance(scope, dict):
            if scope.get("kind") == "upload-once":
                mp = scope.get("mapping") if isinstance(scope.get("mapping"), dict) else {}
                mid = str(mp.get("id") or scope.get("mappingId") or "")
                path = str(scope.get("path") or scope.get("source") or mp.get("source") or "")
                return ("upload-once", mid, path, str(scope.get("targetPath") or ""))
            if "path" in scope or "mappingId" in scope:
                return ("path-mapping", str(scope.get("path") or ""),
                        str(scope.get("mappingId") or ""))
            try:
                return ("dict", json_dumps_compact(scope))
            except Exception:
                return ("id", id(scope))
        try:
            return ("json", json_dumps_compact(scope))
        except Exception:
            return ("id", id(scope))

    def setProgress(self, progress=None):
        self._progress = progress if isinstance(progress, dict) else None

    def progress(self):
        return dict(self._progress) if isinstance(self._progress, dict) else None

    def _schedule_drain(self):
        """在可用事件循环上调度 _drain（无循环时退回后台线程）。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            try:
                loop.create_task(self._drain())
                return
            except Exception:
                pass
        shared = get_event_loop()
        if shared is not None and shared.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._drain(), shared)
                return
            except Exception:
                pass
        t = threading.Thread(target=lambda: asyncio.run(self._drain()), daemon=True)
        t.start()

    def submit(self, scope):
        # 同一扫描请求（同配对/同路径）已在队列或执行中时不重复入队
        key = self._job_key(scope)
        if key == self._activeKey or key in self._queuedKeys:
            return False
        self._queuedKeys.add(key)
        self._queue.append(scope)
        if self._running:
            return True
        self._running = True
        # 与 JS 一致：进入 _drain 后首个任务开始前会清除取消标记（JS 的 _drain 同步执行到这里）
        self._cancelRequested = False
        # Node 单线程事件循环天然串行：这里不能同步跑完整个队列（会阻塞网关），
        # 用微任务/Promise 链让出事件循环，真正的工作逐项执行。
        self._schedule_drain()
        return True

    def cancel(self):
        # 协作取消：只对「当前正在执行的任务」置标记，队列中其余任务保留、继续执行。
        # TOP6：空闲时不置粘滞标记——否则该标记会在下一次 submit 时被 _drain 消费，
        # 把新入队的整个队列误当作「已取消」丢空。返回是否确有任务被取消。
        if not self._running:
            return False
        self._cancelRequested = True
        return True

    def cancelled(self):
        return self._cancelRequested

    async def _drain(self):
        first = True
        try:
            while self._queue:
                scope = self._queue.pop(0)
                key = self._job_key(scope)
                self._queuedKeys.discard(key)
                self._activeKey = key
                # 每个任务开始前清除取消标记：取消只作用于「当前任务」，不波及后续队列。
                # 首个任务的标记已在 submit() 里清除（模拟 JS _drain 同步进入首个任务）。
                if not first:
                    self._cancelRequested = False
                first = False
                try:
                    res = self._runOnce(scope)
                    if inspect.isawaitable(res):
                        await res
                except Exception as err:
                    print(f"上传扫描异常：{_err_msg(err)}", flush=True)
                finally:
                    self._activeKey = None
        finally:
            self._running = False
            self._activeKey = None
            self._cancelRequested = False
            # 队列自然清空 → 通知整轮上传完成（供「上传后生成 STRM」接线）
            if callable(self._onIdle):
                try:
                    res = self._onIdle()
                    if inspect.isawaitable(res):
                        await res
                except Exception as err:
                    print(f"上传完成回调异常：{_err_msg(err)}", flush=True)

    def active(self):
        return self._running

    def pending(self):
        return len(self._queue)
