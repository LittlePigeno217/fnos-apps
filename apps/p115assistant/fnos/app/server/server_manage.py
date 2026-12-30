"""server.js 第 5562-6836 行的 Python 移植：ManageMixin。

包含上传配对扫描执行（_runUploadMapping）、上传身份冲突处理、功能热更新入口、
签到、STRM 配对管理、清理安全阀只读视图、待重建标记、联动删网盘状态与处理入口、
STRM 基础地址 / 中转端口推导等。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import random
import re
import socket
import stat as stat_mod
import struct
from urllib.parse import urlsplit

from server_common import *
from client import (
    U115Client,
    U115AccessLimitError,
    U115AuthError,
    U115IncompleteListingError,
    sleep,
)
from rebuild_pending import RebuildPending
import hotfix as hotfix_module
import fnos_meta


# ── 兼容 JS 语义的小工具 ─────────────────────────────────────────────────────

_MISSING = object()


def _truthy(value) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return not (value == 0 or value != value)
    if isinstance(value, str):
        return len(value) > 0
    return True


def _jsstr(value) -> str:
    """近似 JS String(value)。"""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        if value != value:
            return "NaN"
        if value == float("inf"):
            return "Infinity"
        if value == float("-inf"):
            return "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, list):
        return ",".join("" if x is None else _jsstr(x) for x in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _s(value) -> str:
    """JS: String(value || "")。"""
    return _jsstr(value) if _truthy(value) else ""


def _nullish_s(value) -> str:
    """JS: String(value ?? "")。"""
    return "" if value is None else _jsstr(value)


def _err_text(err) -> str:
    if err is None:
        return ""
    if isinstance(err, BaseException):
        return str(err)
    msg = getattr(err, "message", None)
    if msg is not None:
        return str(msg)
    return str(err)


def _jget(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    if obj is None:
        return default
    return getattr(obj, key, default)


def _jset(obj, key, value):
    if isinstance(obj, dict):
        obj[key] = value
    else:
        setattr(obj, key, value)


def _is_obj(value) -> bool:
    return value is not None and not isinstance(
        value, (str, bytes, int, float, bool, list, tuple)
    )


def _to_dict(obj) -> dict:
    if isinstance(obj, dict):
        return dict(obj)
    if obj is None:
        return {}
    try:
        return dict(vars(obj))
    except Exception:
        out = {}
        for name in dir(obj):
            if name.startswith("_"):
                continue
            try:
                value = getattr(obj, name)
            except Exception:
                continue
            if callable(value):
                continue
            out[name] = value
        return out


def _int_or0(value) -> int:
    parsed = js_int(value, None)
    return parsed if parsed is not None else 0


def _num_or0(value):
    n = js_number(value, 0)
    return 0 if n is None else n


def _js_round(value) -> int:
    try:
        return int(math.floor(float(value) + 0.5))
    except Exception:
        return 0


def _basename(path_value) -> str:
    """Node path.basename 的近似（忽略尾斜杠）。"""
    text = _s(path_value)
    if not text:
        return ""
    text = text.rstrip("/")
    if not text:
        return ""
    idx = text.rfind("/")
    return text[idx + 1:] if idx >= 0 else text


def _maybe_call(obj, name, *args):
    fn = getattr(obj, name, None)
    if callable(fn):
        try:
            return fn(*args)
        except Exception:
            return None
    return None


def _cache_get(cache, key):
    if cache is None:
        return None
    try:
        if hasattr(cache, "get"):
            return cache.get(key)
    except Exception:
        pass
    try:
        return cache[key]
    except Exception:
        return None


def _cache_set(cache, key, value):
    if cache is None:
        return
    if hasattr(cache, "set") and not isinstance(cache, dict):
        try:
            cache.set(key, value)
            return
        except Exception:
            pass
    try:
        cache[key] = value
    except Exception:
        pass


def _network_interfaces() -> dict:
    """近似 Node os.networkInterfaces()：返回 {name: [{family, address, internal}]}。"""
    result = {}
    try:
        names = [name for _, name in socket.if_nameindex()]
    except Exception:
        try:
            names = os.listdir("/sys/class/net")
        except Exception:
            names = []
    for name in names:
        infos = []
        try:
            import fcntl
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                req = struct.pack("256s", name.encode("utf-8")[:15])
                res = fcntl.ioctl(sock.fileno(), 0x8915, req)  # SIOCGIFADDR
                addr = socket.inet_ntoa(res[20:24])
                infos.append({
                    "family": "IPv4",
                    "address": addr,
                    "internal": addr.startswith("127.") or name == "lo" or name.startswith("lo"),
                })
            finally:
                try:
                    sock.close()
                except Exception:
                    pass
        except Exception:
            pass
        result[name] = infos
    return result


class ManageMixin:
    """
    上传扫描执行、上传冲突处理、热更新 / 签到入口、STRM 配对与状态管理。
    """

    def _setUploadProgress(self, index, total, name):
        """记录当前上传进度（供顶栏任务胶囊展示），异常一律忽略不影响上传。"""
        try:
            self._uploadWorker.setProgress({
                "index": int(index),
                "total": int(total),
                "name": str(name or ""),
            })
        except Exception:
            pass

    async def _runUploadMapping(self, mapping, config=None, requestedPath=""):
        config = config or self.store.getConfig()
        source, sourceErr = self._authorizedLocalPath(_jget(mapping, "source"))
        mapping_name = lambda: _s(_jget(mapping, "name"))
        if source is None:
            return f"配对「{mapping_name()}」的本地目录不可用：{_s(sourceErr)}"
        targetCid = _s(_jget(mapping, "target_cid")).strip()   # 1.6.6：不再兜底到网盘根
        if not requestedPath and not targetCid:
            return f"配对「{mapping_name()}」缺少 115 目标目录（target_cid），已跳过（不会上传到根目录）"
        includeSidecars = _jget(config, "upload_include_sidecars") is not False
        mediaExts = extensionSet(_jget(config, "upload_media_extensions"))
        sidecarExts = extensionSet(_jget(config, "upload_sidecar_extensions"))

        print(f"开始上传扫描：{source} -> {requestedPath or targetCid}", flush=True)
        try:
            client = self._getClient()

            # 显式目标路径仅从一次性任务传入，不改变已配置配对跟随 CID 的行为。
            async def resolve_explicit_dir(value):
                try:
                    cloudPath = normalizeUploadOnceTargetPath(value)
                    dir_obj = await client.ensureRemoteDir(cloudPath)
                    cid = _nullish_s(_jget(dir_obj, "fileid")).strip()
                    if (
                        _jget(dir_obj, "type") != "dir"
                        or _jget(dir_obj, "path") != cloudPath
                        or not re.fullmatch(r"\d+", cid)
                        or ((re.fullmatch(r"0+", cid) is not None) != (cloudPath == "/"))
                    ):
                        raise RuntimeError("返回的目录与上传目标不一致")
                    out = _to_dict(dir_obj)
                    out["fileid"] = cid
                    return out
                except Exception as err:
                    if isinstance(err, U115AccessLimitError):
                        self._riskPause(_err_text(err))
                    raise RuntimeError(
                        f"无法定位或创建 115 目标目录：{_err_text(err)}；本批上传已中止"
                    ) from None

            if requestedPath:
                targetDir = await resolve_explicit_dir(requestedPath)
            elif targetCid != "0":
                targetDir = await client.getItemById(targetCid)
            else:
                targetDir = {"fileid": "0", "path": "/", "type": "dir"}
            if requestedPath:
                targetCid = _jget(targetDir, "fileid")
                mapping = {
                    **_to_dict(mapping),
                    "target_cid": targetCid,
                    "target_path": _jget(targetDir, "path"),
                }
            if not _truthy(targetDir) or _jget(targetDir, "type") != "dir":
                return f"配对「{mapping_name()}」的输出目录不可用"
            records = self.store.getUploadRecords()
            # 清理本地文件早已不存在的孤儿脏条目，避免长期滞留重试
            try:
                removed_orphans = self._uploadDirty.prune_missing()
                if removed_orphans:
                    self._uploadDirty.flush()
                    self.recordLog(
                        f"已清理 {len(removed_orphans)} 条本地文件已删除的待重传记录",
                        "INFO", "UPLOAD",
                    )
            except Exception:
                pass
            uploaded = 0
            reused = 0
            failed = 0
            unchanged = 0
            conflicts = 0
            filesToUpload = []

            def walk(directory):
                try:
                    names = os.listdir(directory)
                except Exception:
                    return
                names.sort()
                for name in names:
                    filePath = os.path.join(directory, name)
                    try:
                        st = os.stat(filePath)
                    except Exception:
                        continue
                    if stat_mod.S_ISDIR(st.st_mode):
                        walk(filePath)
                        continue
                    if not stat_mod.S_ISREG(st.st_mode):
                        continue
                    suffix = os.path.splitext(name)[1].lower()
                    if suffix == "":
                        # 无扩展名文件按非媒体处理
                        continue
                    if suffix in mediaExts:
                        filesToUpload.append(filePath)
                    elif includeSidecars and suffix in sidecarExts:
                        filesToUpload.append(filePath)
                    else:
                        continue

            walk(source)

            # 刮削/字幕等附属文件先于媒体上传：
            # 上传完成后会立即触发 STRM 同步；飞牛影视/Emby 扫到新 .strm 时会立刻
            # 读取同目录 nfo/poster，若此时附件还没传上来会被标记「无封面/未刮削」
            # 且不会自动回补。把媒体文件排到最后 → 触发同步时附件已全部在网盘。
            filesToUpload.sort(
                key=lambda fp: 1 if os.path.splitext(fp)[1].lower() in mediaExts else 0
            )

            profile = self._riskProfileConfig()
            batchCount = 0
            abortedByRisk = False  # P0-1：本轮是否被「风控冷却」中止（区别于正常扫完）
            for fileIdx, filePath in enumerate(filesToUpload, 1):
                if self._uploadWorker.cancelled():
                    break
                if self._riskLimited():
                    abortedByRisk = True
                    print(
                        "【风控】风控冷却中，中止本次上传扫描（本轮未完成，历史记为失败）",
                        flush=True,
                    )
                    break
                if not records.hasChanged(filePath, targetCid):
                    # 增量未变化：仍要校验记录与网盘身份是否一致（参考插件同款语义）。
                    # 记录里没有 pickcode 就无从校验，直接跳过。
                    record = records.get(filePath)
                    recordedPickcode = _s(_jget(record, "pickcode")).strip()
                    unchanged += 1
                    if not recordedPickcode:
                        continue
                    fileTarget = (
                        re.sub(r"/+$", "", remapRelativePath(filePath, source, targetDir))
                        + "/" + _basename(filePath)
                    )
                    try:
                        remote = await client.getItem(fileTarget)
                        remotePickcode = (
                            _s(_jget(remote, "pickcode")) if _truthy(remote) else ""
                        )
                        if _truthy(remote) and remotePickcode and remotePickcode != recordedPickcode:
                            conflicts += 1
                            await self._handleIdentityConflict(
                                None, filePath, fileTarget, record,
                                {"pickcode": remotePickcode}, records,
                            )
                    except Exception as err:
                        # getItem 对不存在的路径返回 null；其余异常（限流/授权等）按参考插件
                        # 的兜底挂清单，不中断整个扫描。
                        conflicts += 1
                        await self._handleIdentityConflict(
                            err, filePath, fileTarget, record, None, records
                        )
                    continue
                # 显式目标的子目录也必须解析到正确位置；失败走批级异常，不发上传请求。
                explicitParent = None
                if requestedPath:
                    parentCloudPath = remapRelativePath(filePath, source, targetDir)
                    if parentCloudPath == _jget(targetDir, "path"):
                        explicitParent = targetDir
                    else:
                        explicitParent = await resolve_explicit_dir(parentCloudPath)
                    if (
                        parentCloudPath != _jget(targetDir, "path")
                        and _jget(explicitParent, "fileid") == targetCid
                    ):
                        raise RuntimeError(
                            "115 子目录解析回到目标根目录，本批上传已中止"
                        )
                try:
                    if _truthy(explicitParent):
                        parentDir = explicitParent
                    else:
                        parentDir = await client.ensureRemoteDir(
                            remapRelativePath(filePath, source, targetDir)
                        )
                    # 重传前先让位：同名旧文件改名备份，上传成功后再删（失败可回滚），
                    # 保证目录里最终只有一个同名文件，不依赖「内容不变」这个前提。
                    raw_dir_id = None
                    if _truthy(parentDir):
                        raw_dir_id = (
                            _jget(parentDir, "fileid")
                            or _jget(parentDir, "cid")
                            or _jget(parentDir, "id")
                        )
                    dirId = _s(raw_dir_id)
                    localName = _basename(filePath)
                    # 逐条读取当前记录与冲突策略：文件变化的重传路径也要走三档，
                    # 不能「未变化时才问、变化了就直接覆盖网盘」。
                    conflictPolicy = _s(_jget(config, "upload_conflict_policy") or "ask").strip()
                    currentRecord = (
                        records.get(filePath)
                        if callable(getattr(records, "get", None))
                        else None
                    )
                    recordedPickcode = _s(
                        _jget(currentRecord, "pickcode") if _truthy(currentRecord) else ""
                    ).strip()
                    fileTargetPath = (
                        re.sub(r"/+$", "", remapRelativePath(filePath, source, targetDir))
                        + "/" + localName
                    )
                    # B2：开关打开时先把事务落盘，落盘失败就放弃这次重传（不删、不传）
                    journalOn = self._journalEnabled()
                    txId = ""
                    if journalOn:
                        if isinstance(targetDir, str):
                            target_dir_val = targetDir
                        else:
                            parent_ref = None
                            if _truthy(parentDir):
                                parent_ref = (
                                    _jget(parentDir, "path") or _jget(parentDir, "name")
                                )
                            target_dir_val = _s(parent_ref or targetCid)
                        old_rec = {}
                        if callable(getattr(records, "get", None)):
                            old_rec = records.get(filePath) or {}
                        old_pickcode = _s(_jget(old_rec, "pickcode"))
                        begun = self._beginRetransfer(filePath, {
                            "mapping_id": _s(_jget(mapping, "id")),
                            "target_dir": target_dir_val,
                            "local_name": localName,
                            "old_pickcode": old_pickcode,
                        })
                        if not _truthy(begun) or _jget(begun, "ok") is False:
                            failed += 1
                            # C6：失败清单要能看见这一类，否则界面显示"失败 0"但实际没传
                            err_reason = (
                                _s(_jget(begun, "error")) if _truthy(begun) else ""
                            ) or "unknown"
                            self._recordUploadFailure(
                                mapping, filePath, "重传事务落盘失败：" + err_reason
                            )
                            self.recordLog(
                                "重传事务落盘失败，已放弃本次重传：" + localName +
                                "（" + err_reason + "）",
                                "ERROR", "STRM",
                            )
                            continue
                        txId = _jget(begun, "id")
                        self._stageRetransfer(txId, "deleting", {})
                    # 取消强耦合：重传窗口内自己标记「正在重传」，判定阶段据此不自动删（不依赖事务记录开关）
                    self._markRetransferBusy(filePath)
                    slot = {"ok": True, "parked": None, "skipped": True}

                    def _fingerprint_matches():
                        """pickcode 缺失/非法时，用文件名+大小+mtime 做保守指纹比对。"""
                        if not _truthy(remote) or not isinstance(remote, dict):
                            return False
                        try:
                            if U115Client._isDirectory(remote) is True:
                                return False
                            if U115Client._itemName(remote) != _basename(filePath):
                                return False
                            remote_size = U115Client._itemSize(remote)
                            if remote_size is None:
                                return False
                            st = os.stat(filePath)
                            if int(remote_size) != int(st.st_size):
                                return False
                            remote_mtime = int(U115Client._item_mtime(remote) or 0)
                            if remote_mtime <= 0:
                                return False
                            if remote_mtime > 10 ** 12:
                                remote_mtime = remote_mtime // 1000
                            return abs(remote_mtime - int(st.st_mtime)) <= 1
                        except Exception:
                            return False

                    def _on_same_name(remote=None, remotePickcode=None, sameCount=None, *_args):
                        # C7：同名文件多于一个 → 不猜、不删、不上传，交给用户处理
                        if js_number(sameCount, 0) > 1:
                            _maybe_call(
                                self, "_skipTrace", "UPLOAD", "上传", filePath,
                                "S_IDENTITY_MULTIPLE", "多候选",
                            )
                            return {
                                "proceed": False,
                                "reason": "identity_conflict_multiple",
                                "policy": "multiple",
                            }
                        recPc = recordedPickcode if re.match(r"^[0-9A-Za-z]{17}$", recordedPickcode or "") else ""
                        remPc = _s(remotePickcode).strip()
                        if not re.match(r"^[0-9A-Za-z]{17}$", remPc):
                            remPc = ""
                        if recPc and remPc:
                            if remPc == recPc:
                                return {"proceed": True}
                        elif _fingerprint_matches():
                            # 身份缺失/非法：指纹一致才视为同一文件，继续原路径上传
                            _maybe_call(
                                self, "_skipTrace", "UPLOAD", "上传", _s(filePath),
                                "S_IDENTITY_FINGERPRINT", "pickcode 缺失，指纹一致",
                            )
                            return {"proceed": True}
                        # 身份对不上或无法判定：不再无条件放行，按配置的冲突策略处理
                        if conflictPolicy == "ask":
                            _maybe_call(
                                self, "_skipTrace", "UPLOAD", "上传", _s(filePath),
                                "S_IDENTITY_ASK", "身份冲突，按「询问」挂起",
                            )
                            return {
                                "proceed": False,
                                "reason": "identity_conflict_ask",
                                "policy": "ask",
                            }
                        if conflictPolicy == "adopt":
                            _maybe_call(
                                self, "_skipTrace", "UPLOAD", "上传", _s(filePath),
                                "S_IDENTITY_ADOPT", "身份冲突，按「采用远端」跳过上传",
                            )
                            return {
                                "proceed": False,
                                "reason": "identity_conflict_adopt",
                                "policy": "adopt",
                            }
                        return {"proceed": True}   # reupload：照旧覆盖

                    try:
                        slot = await self._parkCloudDuplicate(
                            client, dirId, localName,
                            {"onSameName": _on_same_name},
                        )
                    except Exception as parkErr:
                        # 列目录/改名失败：不删除、不猜测，按原流程上传；自我校验会跳过
                        self.recordLog(
                            "上传前无法检查同名文件：" + localName + "（" +
                            _err_text(parkErr) + "），本次不删除任何文件，直接上传",
                            "WARN", "UPLOAD",
                        )
                        slot = {"ok": True, "parked": None, "skipped": True}
                    # 复用让位判定的目录列表：把台账里 24 位/空身份按 同名+同大小 回填成真实 17 位
                    slot_listing = _jget(slot, "listing") if _truthy(slot) else None
                    if _truthy(slot) and isinstance(slot_listing, list) and len(slot_listing):
                        try:
                            localSize = 0
                            try:
                                localSize = os.stat(filePath).st_size
                            except Exception:
                                pass
                            if self._reconcileRecordIdentity(
                                records, filePath, localName, slot_listing, localSize
                            ):
                                self.store.saveUploadRecords(records)
                        except Exception:
                            pass
                    # 三档把上传拦在这里：不上传、不删除、不改网盘（询问/采用远端两条）
                    if _truthy(slot) and _jget(slot, "deferred") is True:
                        conflicts += 1
                        if journalOn:
                            self._failRetransfer(
                                txId,
                                "identity_policy: " + (_s(_jget(slot, "policy")) or "ask"),
                            )
                        self._clearRetransferBusy(filePath)
                        remotePc = _s(_jget(slot, "remotePickcode"))
                        if _jget(slot, "policy") == "adopt":
                            try:
                                # 必须改本轮正在用的 records 实例：本轮结束会整体落盘，
                                # 另外开一份再存会被覆盖回去。
                                records.updateMetadata(filePath, {"pickcode": remotePc})
                                self.store.saveUploadRecords(records)
                            except Exception:
                                pass
                            self.recordLog(
                                "身份冲突（文件已变化）按「采用远端」处理：不上传、不删除，"
                                "记录里的身份已改成网盘现有文件：" + localName,
                                "INFO", "UPLOAD",
                            )
                        elif _jget(slot, "policy") == "multiple":
                            self.recordLog(
                                "上传前发现网盘同一目录有多个同名文件，无法安全让位："
                                "本次不上传、不删除任何文件，请先在网盘里清理重复项（" +
                                localName + "）",
                                "WARN", "UPLOAD",
                            )
                            await self._handleIdentityConflict(
                                RuntimeError("网盘同一目录有多个同名文件，无法确定要替换哪一个"),
                                filePath, fileTargetPath, currentRecord,
                                {"pickcode": ""}, records,
                            )
                        else:
                            await self._handleIdentityConflict(
                                RuntimeError("文件已变化，且网盘同名文件的身份与记录对不上"),
                                filePath, fileTargetPath, currentRecord,
                                {"pickcode": remotePc}, records,
                            )
                        continue
                    if not _truthy(slot) or _jget(slot, "ok") is not True:
                        self._failRetransfer(
                            txId, "park_failed: " + _s(_jget(slot, "reason"))
                        )
                        failed += 1
                        self._recordUploadFailure(
                            mapping, filePath,
                            "上传前检查失败：" + _s(_jget(slot, "reason")),
                        )
                        self.recordLog(
                            "上传前检查失败：" + localName + "（" +
                            _jsstr(_jget(slot, "reason")) +
                            "），本轮不上传、不删除任何文件",
                            "WARN", "UPLOAD",
                        )
                        continue
                    if journalOn:
                        parked_slot = _jget(slot, "parked")
                        self._stageRetransfer(txId, "uploading", {
                            "parked": (
                                _s(_jget(parked_slot, "backupName"))
                                if _truthy(parked_slot) else ""
                            ),
                        })
                    self._setUploadProgress(fileIdx, len(filesToUpload), localName)
                    try:
                        result = await client.uploadFile(parentDir, filePath)
                    except Exception as uploadErr:
                        self._failRetransfer(
                            txId, "upload_error: " + _err_text(uploadErr)
                        )
                        await self._restoreParkedDuplicate(
                            client, dirId, _jget(slot, "parked"), localName
                        )
                        raise
                    self._clearRetransferBusy(filePath)
                    if _truthy(_jget(result, "success")):
                        deletedSource = False
                        reused_flag = _truthy(_jget(result, "reused"))
                        if reused_flag:
                            reused += 1
                        else:
                            uploaded += 1
                        fileItem = _jget(result, "fileItem")
                        file_pickcode = (
                            _s(_jget(fileItem, "pickcode")) if _truthy(fileItem) else ""
                        )
                        records.markUploaded(
                            filePath, targetCid, None,
                            {
                                "method": "reused" if reused_flag else "upload",
                                "pickcode": self._pickcodeForLedger(file_pickcode),
                                "name": _basename(filePath),
                            },
                        )
                        _jset(self._riskState, "consecutiveFailures", 0)
                        self._clearUploadFailure(filePath)
                        try:
                            self._uploadDirty.remove(filePath)
                        except Exception:
                            _maybe_call(self, "_probe", "upload_dirty_remove")
                        # TOP5：先把账本落盘、再删源。markUploaded 只改内存，若在整批结束前
                        # （大目录 + 风控拖时窗口）崩溃或热升级被杀，会「源已删而账本未落盘」→
                        # 账本与网盘脱节。改为每项上传成功即增量落盘，崩溃最多丢最后一项。
                        # P1-10：落盘可能因坏文件保护返回 false，此时绝不能继续删源/删让位备份，
                        # 否则「源已删而账本没落盘」无从恢复。抛出后走下面的 catch：记失败、不删源，
                        # 下一轮增量会重试（记录仍在内存里，整轮结束还会再尝试落盘一次）。
                        if self.store.saveUploadRecords(records) is False:
                            raise RuntimeError("上传记录写盘失败，保留源文件不删除")
                        if journalOn:
                            self._stageRetransfer(txId, "uploaded", {
                                "new_pickcode": (
                                    _s(_jget(fileItem, "pickcode"))
                                    if _truthy(fileItem) else ""
                                ),
                                "new_fileid": (
                                    _s(_jget(fileItem, "fileid"))
                                    if _truthy(fileItem) else ""
                                ),
                            })
                        # 新文件已落地：删掉让位的旧文件，并自校验目录里只剩一个同名
                        parkedResult = await self._finalizeParkedDuplicate(
                            client, dirId, _jget(slot, "parked"), localName, result
                        )
                        if journalOn:
                            verified = (
                                bool(
                                    _truthy(parkedResult)
                                    and _jget(parkedResult, "verified") is not False
                                )
                            )
                            self._stageRetransfer(txId, "old_deleted", {
                                "old_deleted": verified,
                                "verify": (
                                    parkedResult if _truthy(parkedResult) else None
                                ),
                            })
                        # 上传后生成 STRM（单文件粒度）：媒体落盘后立即生成对应 .strm
                        # relPath 用本地相对源目录路径（remap 保持相对结构，网盘/本地一致）
                        self._maybeAutoStrmForFile(
                            mapping,
                            os.path.relpath(filePath, source),
                            self._uploadedFileFacts(filePath, result),
                            txId,
                        )
                        # upload_delete_source：上传成功后删除本地源文件（只删成功项）
                        # 此处执行时账本已落盘，删源后即便崩溃也不会丢失该项上传记录。
                        if _truthy(_jget(config, "upload_delete_source")):
                            try:
                                # 与本应用其它自删来源一致：先打「应用自删（上传后删源）」标签
                                self._noteSelfDelete(filePath, "upload_delete_source")
                                os.unlink(filePath)
                                deletedSource = True
                            except Exception as delErr:
                                self.recordLog(
                                    f"[上传] {_basename(filePath)} 删除源文件失败：{_err_text(delErr)}",
                                    "WARN", "UPLOAD",
                                )
                        # 一个文件只记一条：上传结果 + 是否顺带删源
                        self.recordLog(
                            f"[上传] {_basename(filePath)} → "
                            f"{'秒传' if reused_flag else '已上传'}"
                            f"{'，已删除源文件' if deletedSource else ''}",
                            "INFO", "UPLOAD",
                        )
                    else:
                        result_msg = _s(_jget(result, "message"))
                        self._failRetransfer(
                            txId, "upload_failed: " + result_msg
                        )
                        await self._restoreParkedDuplicate(
                            client, dirId, _jget(slot, "parked"), localName
                        )
                        failed += 1
                        self._recordUploadFailure(
                            mapping, filePath,
                            "上传失败：" + (result_msg or "网盘未给出原因"),
                        )
                        _jset(
                            self._riskState, "consecutiveFailures",
                            _num_or0(_jget(self._riskState, "consecutiveFailures")) + 1,
                        )
                        try:
                            self._uploadDirty.markAttempt(
                                filePath, result_msg or "上传失败"
                            )
                        except Exception:
                            pass
                        self._clearRetransferBusy(filePath)
                        self.recordLog(
                            f"[上传] {_basename(filePath)} 失败：{_jsstr(_jget(result, 'message'))}",
                            "WARN", "UPLOAD",
                        )
                    # 风控冷却：上传后等待文件级间隔
                    delayMs = (
                        _jget(profile, "instantIntervalMs")
                        if _truthy(_jget(result, "reused"))
                        else _jget(profile, "fileIntervalMs")
                    )
                    await self._riskSleep(delayMs)
                    # 批间暂停
                    batchCount += 1
                    batchSize = _jget(profile, "batchSize")
                    if _truthy(batchSize) and batchCount % batchSize == 0:
                        pause_ms = _jget(profile, "batchPauseMs")
                        print(
                            f"【风控】已上传 {batchCount} 个文件，"
                            f"批间暂停 {_js_round(_num_or0(pause_ms) / 1000)} 秒",
                            flush=True,
                        )
                        await self._riskSleep(pause_ms)
                except U115AccessLimitError as err:
                    # 参考插件 abort_on 模式：风控/授权错误立即中止整个扫描，不重试
                    failed += 1
                    try:
                        self._uploadDirty.markAttempt(filePath, _err_text(err))
                    except Exception:
                        pass
                    self._recordUploadFailure(
                        mapping, filePath, f"风控中止：{_err_text(err)}"
                    )
                    self._riskPause(_err_text(err))
                    self.store.saveUploadRecords(records)
                    summary = (
                        f"因风控中止：新增 {uploaded}，秒传 {reused}，失败 {failed}，"
                        f"冲突 {conflicts}，未变更 {unchanged}"
                    )
                    print(
                        f"配对 {mapping_name()} 扫描中止：{_err_text(err)}", flush=True
                    )
                    self._appendHistory({
                        "ts": now_ms(), "type": "upload",
                        "title": f"上传扫描中止：{mapping_name()}",
                        "detail": summary, "ok": False,
                    })
                    return summary
                except U115AuthError as err:
                    # 授权失效也中止
                    failed += 1
                    self._recordUploadFailure(
                        mapping, filePath, "授权失效：" + _err_text(err)
                    )
                    print(
                        f"上传授权失效 {_basename(filePath)}：{_err_text(err)}",
                        flush=True,
                    )
                    self.store.saveUploadRecords(records)
                    summary = (
                        f"因授权失效中止：新增 {uploaded}，秒传 {reused}，失败 {failed}，"
                        f"冲突 {conflicts}，未变更 {unchanged}"
                    )
                    self._appendHistory({
                        "ts": now_ms(), "type": "upload",
                        "title": f"上传扫描中止：{mapping_name()}",
                        "detail": summary, "ok": False,
                    })
                    return summary
                except Exception as err:
                    # 其他异常仅计数，不中断（参照插件支持：普通上传失败不中止扫描）
                    failed += 1
                    _jset(
                        self._riskState, "consecutiveFailures",
                        _num_or0(_jget(self._riskState, "consecutiveFailures")) + 1,
                    )
                    self._recordUploadFailure(mapping, filePath, _err_text(err))
                    self.recordLog(
                        f"[上传] {_basename(filePath)} 异常：{_err_text(err)}",
                        "WARN", "UPLOAD",
                    )
                    await self._riskSleep(_jget(profile, "fileIntervalMs"))
            self.store.saveUploadRecords(records)
            counts = (
                f"新增 {uploaded}，秒传 {reused}，失败 {failed}，"
                f"冲突 {conflicts}，未变更 {unchanged}"
            )
            _maybe_call(self, "_flushSkipTrace", "上传")
            if abortedByRisk:
                summary = f"因风控冷却中止（本轮未完成）：{counts}"
            elif self._uploadWorker.cancelled():
                summary = f"已按请求停止：{counts}"
            else:
                summary = counts
            print(
                f"配对 {mapping_name()} 扫描{'中止' if abortedByRisk else '完成'}：{summary}",
                flush=True,
            )
            self.recordLog(
                f"[上传] 配对「{mapping_name()}」本轮：{summary}",
                "WARN" if abortedByRisk else "INFO", "UPLOAD",
            )
            self._appendHistory({
                "ts": now_ms(),
                "type": "upload",
                "title": f"上传扫描：{mapping_name()}",
                "detail": summary,
                "ok": (False if abortedByRisk else failed == 0),
            })
            return summary
        except Exception as err:
            print(f"上传扫描异常：{_err_text(err)}", flush=True)
            self._appendHistory({
                "ts": now_ms(),
                "type": "upload",
                "title": f"上传扫描：{mapping_name()}",
                "detail": _err_text(err),
                "ok": False,
            })
            return f"上传扫描异常: {_err_text(err)}"

    # ── 上传身份冲突（与插件 upload_conflicts / resolve_upload_conflicts 对齐）──
    def uploadConflicts(self):
        try:
            conflicts = self.store.getUploadConflicts()
            config = self.store.getConfig()
            items = [
                item for item in (conflicts.values() if isinstance(conflicts, dict) else [])
                if _truthy(item) and isinstance(item, dict)
            ]
            items.sort(key=lambda a: _s(_jget(a, "first_seen")))
            return ok({
                "policy": _s(_jget(config, "upload_conflict_policy")) or "ask",
                "count": len(items),
                "items": items,
            })
        except Exception as err:
            print(f"读取上传冲突失败：{_err_text(err)}", flush=True)
            return error(f"读取上传冲突失败：{_err_text(err)}")

    async def resolveUploadConflicts(self, payload=None):
        payload = payload or {}
        action = _s(_jget(payload, "action")).strip()
        actionLabels = {"adopt": "采用远端", "reupload": "重传覆盖", "dismiss": "先不管"}
        if action not in actionLabels:
            return error("未知的处理方式")
        raw_paths = _jget(payload, "paths")
        paths = []
        for value in (raw_paths if isinstance(raw_paths, list) else []):
            item = _s(value).strip()
            if item:
                paths.append(item)
        if not paths:
            return error("没有选择要处理的冲突")
        conflicts = self.store.getUploadConflicts()
        if not isinstance(conflicts, dict):
            conflicts = {}
        try:
            records = self.store.getUploadRecords()
        except Exception as err:
            return error(f"读取上传记录失败：{_err_text(err)}")

        # 单个动作完成后再统一写回（插件语义：先处理完每个路径再持久化）。
        async def process_path(p):
            conflict = conflicts.get(p)
            if not _truthy(conflict) or not isinstance(conflict, dict):
                return {"failed": {"path": p, "message": "冲突不存在或已处理"}}
            target = _s(_jget(conflict, "target"))
            try:
                if action == "adopt":
                    record = records.get(p)
                    if not _truthy(record) or not len(record):
                        raise RuntimeError("上传记录不存在，无法采用远端")
                    remotePickcode = _s(_jget(conflict, "remote_pickcode")).strip()
                    if not remotePickcode:
                        raise RuntimeError(
                            "这条冲突里没有网盘文件标识，请选「重传覆盖」或等下一轮上传"
                        )
                    records.updateMetadata(p, {"pickcode": remotePickcode})
                elif action == "reupload":
                    # 与自动上传路径保持一致：这里不提前删除远端旧文件，只清掉本地记录，
                    # 交给上传流程「先改名备份 → 上传成功再删备份 → 失败恢复」。
                    # 若本地文件已不存在，远端旧文件保持原样，不会丢数据。
                    records.remove(p)
                # dismiss 不需要任何动作：只把条目摘掉
            except Exception as err:
                return {"failed": {"path": p, "message": _err_text(err)}}
            conflicts.pop(p, None)
            return {"resolved": p}

        try:
            resolved = []
            failed = []
            for p in paths:
                outcome = await process_path(p)
                if outcome.get("failed"):
                    failed.append(outcome["failed"])
                elif outcome.get("resolved"):
                    resolved.append(outcome["resolved"])
            self.store.saveUploadRecords(records)
            self.store.saveUploadConflicts(conflicts)
            label = actionLabels[action]
            if failed:
                return ok(
                    {"resolved": resolved, "failed": failed},
                    f"{label}完成 {len(resolved)} 个，{len(failed)} 个没成",
                )
            return ok(
                {"resolved": resolved, "failed": []},
                f"{label}完成 {len(resolved)} 个",
            )
        except Exception as err:
            return error(f"处理上传冲突失败：{_err_text(err)}")

    # 记录一条身份冲突（本地路径 → 冲突详情）；新发现返回 true。
    def _recordIdentityConflict(self, filePath, target, reason, recordedPickcode, remotePickcode, recordedSize):
        conflicts = self.store.getUploadConflicts()
        if not isinstance(conflicts, dict):
            conflicts = {}
        now = iso_now()[:19]
        isNew = not _truthy(conflicts.get(filePath))
        old_entry = conflicts.get(filePath)
        entry = dict(old_entry) if isinstance(old_entry, dict) else {}
        entry["path"] = filePath
        entry["target"] = _s(target)
        entry["reason"] = _s(reason)
        entry["recorded_pickcode"] = _s(recordedPickcode)
        entry["remote_pickcode"] = _s(remotePickcode)
        if recordedSize is _MISSING:
            entry.pop("recorded_size", None)
        else:
            entry["recorded_size"] = recordedSize
        entry["last_seen"] = now
        if isNew:
            entry["first_seen"] = now
        conflicts[filePath] = entry
        # 顺手清掉本地文件已经消失的旧冲突：文件都没了，分歧自然不存在。
        alive = {}
        for p, item in list(conflicts.items()):
            if p == filePath or os.path.exists(p):
                alive[p] = item
        self.store.saveUploadConflicts(alive)
        return isNew

    # 身份冲突默认策略处理（与插件 _handle_upload_conflict 对齐）：
    # ask 挂清单等拍板；adopt 认远端；reupload 删远端重传。
    async def _handleIdentityConflict(self, err, filePath, target, record, remote,
                                      records=None):
        filePath = _s(filePath)
        policy = _s(
            _jget(self.store.getConfig(), "upload_conflict_policy") or "ask"
        ).strip()
        if _truthy(remote):
            remotePickcode = _s(_jget(remote, "pickcode")).strip()
        elif remote is None:
            remotePickcode = "null"
        else:
            remotePickcode = _jsstr(remote).strip()
        recordedPickcode = _s(
            _jget(record, "pickcode") if _truthy(record) else ""
        ).strip()
        if _truthy(record):
            if isinstance(record, dict):
                recordedSize = (
                    record.get("size") if "size" in record else _MISSING
                )
            else:
                recordedSize = getattr(record, "size", _MISSING)
        else:
            recordedSize = None
        reason = (
            _err_text(err)
            if _truthy(err)
            else "上传记录和 115 上的文件对不上（这个位置的文件曾被换过）"
        )
        try:
            if policy == "adopt" and filePath:
                # 同名文件按「采用远端」处理：不是上传失败，要说清楚，避免用户以为没传上去
                self.recordLog(
                    "已存在相同文件，本次未重新上传，已采用网盘现有文件：" +
                    _basename(filePath),
                    "INFO", "UPLOAD",
                )
                # 远端是权威：把记录的 Pickcode 改成远端现状。
                # 必须复用调用方正在使用的 records 实例并在同一台账上落盘，
                # 否则本轮回写外层 records 时会把这次修改覆盖掉。
                adrecords = records if records is not None else self.store.getUploadRecords()
                adrecords.updateMetadata(filePath, {"pickcode": remotePickcode})
                self.store.saveUploadRecords(adrecords)
                print(
                    f"【目录上传】身份冲突已按默认策略采用远端：{_s(target)}，"
                    "下一轮增量会自动重新校验",
                    flush=True,
                )
                self.recordLog(
                    "已存在相同文件，本次未重新上传，已采用网盘现有文件：" +
                    _basename(_s(target)),
                    "INFO", "UPLOAD",
                )
                return
            if policy == "reupload" and filePath and _truthy(target):
                # 本地是权威：清掉本地记录，让下一轮增量重新上传。
                # 不再预先删除远端——上传时会先把同名旧文件改名备份，成功后再删、失败回滚，
                # 避免「旧的已经没了、新的又没传上去」的空窗。
                rurecords = records if records is not None else self.store.getUploadRecords()
                rurecords.remove(filePath)
                self.store.saveUploadRecords(rurecords)
                print(
                    f"【目录上传】身份冲突已按默认策略重传：{_s(target)}"
                    "（下一轮增量会先把旧文件改名备份再上传）",
                    flush=True,
                )
                return
        except Exception as handlerErr:
            print(
                f"【目录上传】身份冲突自动处理失败，改为挂清单：{_s(target)}，"
                f"原因：{_err_text(handlerErr)}",
                flush=True,
            )
        isNew = self._recordIdentityConflict(
            filePath, target, reason, recordedPickcode, remotePickcode, recordedSize
        )
        if isNew:
            print(
                f"【目录上传】发现上传身份冲突，已挂到清单待处理：{_s(target)}，"
                f"原因：{reason}",
                flush=True,
            )

    # 从上传记录里的 pickcode 恢复远端文件 ID。
    def _itemIdFromRecord(self, record):
        if not _truthy(record):
            return ""
        return _s(
            _jget(record, "pickcode_identity_fileid") or _jget(record, "fileid")
        ).strip()

    # ── 功能热更数据目录 ──
    # FPK 自更新（check_update/download_update/apply_update）已于 2026-09-21 下线（FP-4），
    # fpk 升级唯一通道为 App Center UI；本方法仅供 applyHotfix 落 patches/ 备份与 current.json。
    def _updateDataDir(self):
        return getattr(self.store, "_dir", None) or "/vol1/@appdata/p115assistant"

    # ── 功能热更新（不更新 fpk，直接热更运行时文件）──
    def _appDir(self):
        return os.environ.get("TRIM_APPDEST") or "/vol1/@appcenter/p115assistant"

    async def checkHotfix(self):
        try:
            res = await hotfix_module.checkHotfix(str(self._appDir()))
            return ok(res)
        except Exception as err:
            print(f"检查功能更新失败：{_err_text(err)}", flush=True)
            return error(f"检查功能更新失败：{_err_text(err)}")

    async def applyHotfix(self):
        if getattr(self, "_hotfixBusy", False):
            return error("功能更新正在执行中，请稍候")
        self._hotfixBusy = True
        try:
            cfg = self.store.getConfig()
            res = await hotfix_module.applyHotfix(
                str(self._appDir()),
                str(self._updateDataDir()),
                {
                    "username": _s(_jget(cfg, "fnos_username")),
                    "password": _s(_jget(cfg, "fnos_password")),
                },
            )
            applied = _jget(res, "applied") if _truthy(res) else None
            if isinstance(applied, (list, tuple)) and len(applied):
                version = _s(_jget(res, "version"))
                self.recordLog(
                    f"功能热更新：应用 {len(applied)} 个文件（v{version}）",
                    "INFO", "SYSTEM",
                )
            if _truthy(res) and _truthy(_jget(res, "restarting")):
                # 由 fnOS 进程管理器拉起（trim-cli 重启失败也走此路径，无需配置 fnOS 凭据）
                setTimeout(lambda: os._exit(0), 2500)
            return ok(res, _s(_jget(res, "message")) if _truthy(res) else "")
        except Exception as err:
            print(f"功能热更新失败：{_err_text(err)}", flush=True)
            return error(f"功能热更新失败：{_err_text(err)}")
        finally:
            self._hotfixBusy = False

    async def restartApp(self):
        """应用自主重启：root 优先 appcenter-cli，回退 trim-cli（用已配置的 fnOS 凭据）。"""
        if getattr(self, "_hotfixBusy", False):
            return error("功能更新正在执行中，请稍候")
        self._hotfixBusy = True
        try:
            cfg = self.store.getConfig()
            res = await hotfix_module.restartApp(
                str(self._updateDataDir()),
                {
                    "username": _s(_jget(cfg, "fnos_username")),
                    "password": _s(_jget(cfg, "fnos_password")),
                },
            )
            if _truthy(res) and _truthy(_jget(res, "ok")):
                try:
                    self.recordLog("收到重启请求，应用即将退出并由系统重新拉起", "INFO", "SYSTEM")
                except Exception:
                    pass
                # 与热更成功后同一条路径：退出进程，由 fnOS 进程管理器拉起
                setTimeout(lambda: os._exit(0), 2500)
                return ok({"restarting": True, "via": _s(_jget(res, "out"))}, "正在重启…")
            return error("重启失败：" + (_s(_jget(res, "err")) or "未知原因"))
        except Exception as err:
            return error("重启失败：" + _err_text(err))
        finally:
            self._hotfixBusy = False

    # ── 飞牛影视元数据修复（旧条目 NFO/封面不生效时写回）──
    async def fnosInspect(self, payload=None):
        try:
            root = str((payload or {}).get("root") or "").strip()
            limit = int((payload or {}).get("limit") or 60)
            if not root:
                return error("缺少 root")
            res = fnos_meta.inspect(root, limit=limit)
            return ok(res.get("data") or {}, "检查完成")
        except Exception as err:
            return error(f"检查失败：{_err_text(err)}")

    async def fnosRepair(self, payload=None):
        try:
            data = payload if isinstance(payload, dict) else {}
            root = str(data.get("root") or "").strip()
            if not root:
                return error("缺少 root")
            write = bool(data.get("write"))
            limit = int(data.get("limit") or 0)
            only_missing = data.get("only_missing", True) is not False
            import asyncio
            res = await asyncio.to_thread(fnos_meta.repair, root, write, limit, only_missing)
            if not res.get("success"):
                return error(str(res.get("message") or "修复失败"))
            return ok(res.get("data") or {}, str(res.get("message") or "完成"))
        except Exception as err:
            return error(f"修复失败：{_err_text(err)}")

    # ── 签到 ──
    def _markCheckinSuccess(self, source):
        ms = now_ms()
        self._writeCheckinState({
            "lastDate": local_date_key(ms),
            "lastAt": iso_from_ms(ms),
            "source": "auto" if source == "auto" else "manual",
        })

    async def checkinNow(self, source="manual"):
        # P2-5：忽略非字符串/非法 source（POST 请求体 {} 等一律按 manual 走开关校验）
        if not isinstance(source, str) or source not in ("auto", "manual"):
            source = "manual"
        if source == "manual":
            cfg = self.store.getConfig()
            if _jget(cfg, "enabled") is not True:
                return error("应用未启用：请先在设置 →「运行」里打开总开关，再手动签到")
            if _jget(cfg, "checkin_enabled") is False:
                return error("自动签到已关闭：手动签到也要先打开签到开关（设置 → 签到）")
        if getattr(self, "_checkinBusy", False):
            return error("签到正在执行中，请稍候")
        self._checkinBusy = True
        try:
            result = await self._getClient().checkin()
            self._checkinToday = True
            self._markCheckinSuccess(source)
            continuous_day = _jget(result, "continuous_day") or 0
            points_num = _jget(result, "points_num") or 0
            if _truthy(_jget(result, "already")):
                detail = (
                    f"今日已签到（跳过），连续 {_jsstr(continuous_day)} 天，"
                    f"已获 {_jsstr(points_num)} 点"
                )
                print(f"签到完成：{detail}", flush=True)
                self._appendHistory({
                    "ts": now_ms(),
                    "type": "checkin",
                    "title": "每日签到",
                    "detail": detail,
                    "skipped": True,
                    "ok": True,
                })
                return ok(result, _s(_jget(result, "message")) or "今日已签到")
            detail = (
                f"连续 {_jsstr(continuous_day)} 天，获得 {_jsstr(points_num)} 点"
            )
            print(f"签到完成：{detail}", flush=True)
            if _jget(self.store.getConfig(), "checkin_notify") is True:
                notified = self._notifier.notify("每日签到", detail)
                if inspect.isawaitable(notified):
                    await notified
            self._appendHistory({
                "ts": now_ms(),
                "type": "checkin",
                "title": "每日签到",
                "detail": detail,
                "ok": True,
            })
            return ok(result, _s(_jget(result, "message")) or "签到完成")
        except Exception as err:
            print(f"签到失败：{_err_text(err)}", flush=True)
            self._appendHistory({
                "ts": now_ms(),
                "type": "checkin",
                "title": "每日签到",
                "detail": _err_text(err),
                "ok": False,
            })
            return error(f"签到失败：{_err_text(err)}")
        finally:
            self._checkinBusy = False

    # ── STRM 配对管理 ──
    def strmMappings(self):
        config = self.store.getConfig()
        raw = _jget(config, "strm_mappings")
        if not _truthy(raw):
            raw = []
        mappings = json.loads(json.dumps(raw, ensure_ascii=False))
        return ok({"mappings": mappings})

    def _mappingTargetOverlaps(self, mappings):
        """输出目录重叠检查（B0/R10-1）：启用中的配对里，target_dir 相同或互为前缀都算冲突。
        返回 [{ idA, idB, dirA, dirB, same }]。"""
        def norm(p):
            return re.sub(r"/+$", "", _s(p).replace("\\", "/"))

        source = mappings if isinstance(mappings, list) else []
        items = [
            m for m in source
            if _truthy(m) and _jget(m, "enabled") is not False
            and norm(_jget(m, "target_dir"))
        ]
        out = []
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a = norm(_jget(items[i], "target_dir"))
                b = norm(_jget(items[j], "target_dir"))
                if not a or not b:
                    continue
                same = a == b
                nested = not same and (a.startswith(b + "/") or b.startswith(a + "/"))
                if not same and not nested:
                    continue
                out.append({
                    "idA": _s(_jget(items[i], "id")),
                    "idB": _s(_jget(items[j], "id")),
                    "nameA": _s(_jget(items[i], "name")),
                    "nameB": _s(_jget(items[j], "name")),
                    "dirA": a,
                    "dirB": b,
                    "same": same,
                })
        return out

    def _warnMappingTargetOverlaps(self):
        """启动时把"存量同目录"打成一条 WARN（不拦、不改配置、不写待确认）。"""
        try:
            config = self.store.getConfig()
            overlaps = self._mappingTargetOverlaps(_jget(config, "strm_mappings"))
            if not overlaps:
                return 0

            def describe(o):
                name_a = _s(_jget(o, "nameA")) or _s(_jget(o, "idA"))
                name_b = _s(_jget(o, "nameB")) or _s(_jget(o, "idB"))
                same = _truthy(_jget(o, "same"))
                kind = "（同一目录）" if same else "（嵌套）"
                where = (
                    _s(_jget(o, "dirA")) if same
                    else _s(_jget(o, "dirA")) + " / " + _s(_jget(o, "dirB"))
                )
                return f"{name_a} ↔ {name_b}{kind}：{where}"

            sample = "；".join(describe(o) for o in overlaps[:3])
            self.recordLog(
                f"检测到 {len(overlaps)} 组配对指向同一输出目录（存量配置，继续可用）："
                f"{sample}。"
                "这些路径上若同一 .strm 被多条记录引用，联动删网盘不会自动执行，"
                "会进「等你决定」列表。",
                "WARN", "STRM",
            )
            return len(overlaps)
        except Exception:
            return 0

    def saveStrmMapping(self, payload=None):
        payload = payload or {}
        try:
            config = self.store.getConfig()
            raw_mappings = _jget(config, "strm_mappings")
            mappings = (
                json.loads(json.dumps(raw_mappings, ensure_ascii=False))
                if isinstance(raw_mappings, list) else []
            )
            entryId = (
                _s(_jget(payload, "id")).strip()
                or f"{now_ms()}-{random.randint(10000, 99999)}"
            )
            sourceCid = _s(_jget(payload, "source_cid")).strip()
            targetDir = _s(_jget(payload, "target_dir")).strip()
            if not sourceCid:
                return error("115 目录不能为空")
            if not targetDir:
                return error("输出目录不能为空")
            # 输出目录必须可访问
            targetResolved, targetErr = self._authorizedLocalPath(targetDir)
            if targetResolved is None:
                return error(targetErr)
            existingIndex = -1
            for idx, m in enumerate(mappings):
                if _s(_jget(m, "id")) == entryId:
                    existingIndex = idx
                    break
            # 源路径留空会让反向删除判「云目录不在配对源内」直接跳过：不静默保存，明确要求补全。
            sourceName = _s(_jget(payload, "source_name")).strip()
            if not sourceName:
                return error(
                    "缺少源路径：请在上方「115 目录」里重新选择一次（选完会自动补全源路径）。"
                    "留空会导致联动删网盘跳过该配对，删本地 .strm 时不动网盘。"
                )
            entry = {
                "id": entryId,
                "name": _s(_jget(payload, "name") or "STRM 配对").strip() or "STRM 配对",
                "source_cid": sourceCid,
                "source_name": sourceName,
                "target_dir": targetResolved,
                "enabled": _jget(payload, "enabled") is not False,
            }
            if existingIndex >= 0:
                mappings[existingIndex] = entry
            else:
                mappings.append(entry)
            # B0/R10-1：只拦「这次保存新造出来的」同目录/嵌套冲突。
            # 存量已经是双配对同目录的，编辑时照旧放行（否则用户现有配置改不动）。
            def pairKey(o):
                ids = sorted([_s(_jget(o, "idA")), _s(_jget(o, "idB"))])
                return (
                    "|".join(ids) + "|"
                    + ("same" if _truthy(_jget(o, "same")) else "nested")
                    + "|" + _s(_jget(o, "dirA")) + "|" + _s(_jget(o, "dirB"))
                )

            beforePairs = {
                pairKey(o) for o in self._mappingTargetOverlaps(_jget(config, "strm_mappings"))
            }
            freshOverlaps = [
                o for o in self._mappingTargetOverlaps(mappings)
                if pairKey(o) not in beforePairs
            ]
            if freshOverlaps:
                o = freshOverlaps[0]
                other = (
                    _s(_jget(o, "nameB"))
                    if _s(_jget(o, "idA")) == entryId
                    else _s(_jget(o, "nameA"))
                )
                same = _truthy(_jget(o, "same"))
                where = (
                    _s(_jget(o, "dirA")) if same
                    else _s(_jget(o, "dirA")) + " / " + _s(_jget(o, "dirB"))
                )
                return error(
                    f"输出目录和配对「{other}」"
                    f"{'是同一个目录' if same else '有包含关系'}：{where}。"
                    "同一目录挂两个配对会让同一个 .strm 被两条记录引用，"
                    "删除时可能认错网盘文件；请换一个输出目录。"
                )
            # 1.6.3：新增/修改 STRM 输出目录同样要过重叠校验（同上：改配对不能绕过硬拦）。
            overlapError = self._uploadDeleteSourceConflict(
                {**_to_dict(config), "strm_mappings": mappings}
            )
            if overlapError:
                return error(overlapError)
            self.store.updateConfig({"strm_mappings": mappings})
            # 配对目录变化后立即对齐目录事件监听（幂等，失败只退回轮询）。
            self._strmDeleteWatcher.syncWatchTargets()
            return ok({"id": entryId}, "配对已保存")
        except Exception as err:
            print(f"保存 STRM 配对失败：{_err_text(err)}", flush=True)
            return error(f"保存配对失败：{_err_text(err)}")

    def deleteStrmMapping(self, payload=None):
        payload = payload or {}
        entryId = _s(_jget(payload, "id")).strip()
        if not entryId:
            return error("请先选择要删除的 STRM 配对")
        try:
            config = self.store.getConfig()
            raw_mappings = _jget(config, "strm_mappings")
            mappings = raw_mappings if isinstance(raw_mappings, list) else []
            next_list = [
                m for m in mappings
                if not (isinstance(m, dict) and _s(_jget(m, "id")) == entryId)
            ]
            if len(next_list) == len(mappings):
                return error("配对不存在")
            self.store.updateConfig({"strm_mappings": next_list})
            self._strmDeleteWatcher.syncWatchTargets()
            return ok(None, "配对已删除")
        except Exception as err:
            print(f"删除 STRM 配对失败：{_err_text(err)}", flush=True)
            return error(f"删除配对失败：{_err_text(err)}")

    def strmStatus(self):
        config = self.store.getConfig()
        incremental = _jget(config, "strm_incremental") is not False
        manual_base_url = _jget(config, "strm_base_url") or ""
        auto_base_url = not _truthy(_jget(config, "strm_base_url"))
        journal_enabled = self._journalEnabled()
        journal_stats = (
            self._journalStatsSafe()
            if journal_enabled
            else {"total": 0, "open": 0, "byState": {}, "load_error": ""}
        )
        return ok({
            "incremental": incremental,
            "base_url": self._resolveStrmBaseUrl(),
            "relay_port": self._relayPort(),
            "manual_base_url": manual_base_url,
            # 自动推导状态：true=未配置 strm_base_url（全部自动），false=用户手动填写了基础地址
            "auto_base_url": auto_base_url,
            # 后台任务快照（保留原有字段，仅追加）：前端轮询进度用
            "job": getattr(self, "_strmJob", None),
            # 1.6.8：清理安全阀状态（只读）。tripped=最近一轮是否被拦；held 里是原因/比例/样例。
            "cleanup_guard": self._cleanupGuardStatus(),
            # B1：台账写入可见性（失败次数/最近错误）与事务记录摘要（开关关闭时只报 enabled=false）
            "ledger_write": self._ledgerWriteStatus(),
            "journal": {"enabled": journal_enabled, "stats": journal_stats},
        })

    def _cleanupGuardStatus(self):
        """1.6.8：清理安全阀状态的只读视图（供 strmStatus 暴露，不写盘）。"""
        try:
            data = self._readCleanupGuard()
            raw_mappings = _jget(data, "mappings") if _truthy(data) else {}
            mappings = raw_mappings if isinstance(raw_mappings, dict) else {}
            out = {}
            tripped = False
            for mid, entry in mappings.items():
                if not isinstance(entry, dict):
                    continue
                held = _jget(entry, "held")
                if not isinstance(held, dict):
                    held = None
                if held is not None and _num_or0(_jget(held, "count")) > 0:
                    tripped = True
                window = _jget(entry, "window")
                sample = _jget(held, "sample") if held is not None else None
                failures = _jget(held, "failures") if held is not None else None
                out[mid] = {
                    "window": window if isinstance(window, list) else [],
                    "last_verdict": _s(_jget(entry, "last_verdict")),
                    "held": {
                        "at": _num_or0(_jget(held, "at")),
                        "count": _num_or0(_jget(held, "count")),
                        "ratio": _num_or0(_jget(held, "ratio")),
                        "reason": _s(_jget(held, "reason")),
                        "sample": sample if isinstance(sample, list) else [],
                        "failures": failures if isinstance(failures, list) else [],
                        "force_rejected": _jget(held, "force_rejected") is True,
                    } if held is not None else None,
                    "forced_at": _num_or0(_jget(entry, "forced_at")),
                    "forced_count_24h": self._cleanupForcedCount24h(entry),
                }
            return {
                "tripped": tripped,
                "thresholds": {
                    "abs_floor": STRM_CLEANUP_ABS_FLOOR,
                    "ratio_max": STRM_CLEANUP_RATIO_MAX,
                    "cv_max": STRM_CLEANUP_CV_MAX,
                    "cv_min_mean": STRM_CLEANUP_CV_MIN_MEAN,
                    "window": STRM_CLEANUP_WINDOW,
                },
                "mappings": out,
            }
        except Exception as err:
            return {"tripped": False, "error": _err_text(err), "mappings": {}}

    async def strmCleanupForce(self, payload=None):
        """1.6.8：强制放行本轮清理安全阀（整轮放行，不是逐条确认）。
        语义：我知道这批删除是正常的 → 立即触发一次同步，并对指定配对跳过三道闸。
        审计：run-log WARN + history（由 _runStrmMapping 在强制且本应被拦时写入）+ guard 里 forced_*。"""
        data = payload or {}
        mappingId = _s(_jget(data, "mapping_id")).strip()
        try:
            self.recordLog(
                f"收到强制清理请求（{mappingId or '全部配对'}）：本轮跳过清理安全阀",
                "WARN", "STRM",
            )
            result = self.strmSync({"mapping_id": mappingId, "force_cleanup": True})
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as err:
            print(f"强制清理失败：{_err_text(err)}", flush=True)
            return error(f"强制清理失败：{_err_text(err)}")

    # ── 1.7.7：待重建标记（只读判定 + 写入/清除）。标记存在期间：允许重建，禁止自动删网盘。──
    def _rebuildPending(self):
        store_obj = getattr(self, "_rebuildPendingStore", None)
        if not _truthy(store_obj):
            data_dir = (
                getattr(self.store, "dir", None)
                or getattr(self.store, "_dir", None)
                or ""
            )
            self._rebuildPendingStore = RebuildPending({"dataDir": data_dir})
            store_obj = self._rebuildPendingStore
        return store_obj

    def _rebuildPendingReason(self, filePath):
        """待重建标记的来源（dismiss=用户点过放弃；deleted_intent=仅界面提示用）。"""
        try:
            key = _s(filePath)
            for item in self._rebuildPendingList():
                if _s(_jget(item, "path")) == key:
                    return _s(_jget(item, "reason"))
            return ""
        except Exception:
            return ""

    def _isRebuildPending(self, filePath):
        try:
            return bool(self._rebuildPending().has(filePath))
        except Exception:
            return False

    def _markRebuildPending(self, paths, reason):
        try:
            added = self._rebuildPending().add(paths, reason)
            for p in (paths if isinstance(paths, list) else [paths]):
                self._dualWriteProjection(p, "held", {
                    "reason": "待重建（" + _s(reason) + "）",
                    "hold_until": now_ms() + 24 * 3600 * 1000,
                })
            return added
        except Exception as err:
            print(f"[STRM] 待重建标记写入失败：{_err_text(err)}", flush=True)
            return 0

    def _clearRebuildPending(self, filePath):
        try:
            cleared = self._rebuildPending().clear(filePath)
            if cleared:
                self._dualWriteProjection(filePath, "live", {"reason": "重建完成"})
            return cleared
        except Exception:
            return False

    def _rebuildPendingList(self):
        try:
            return self._rebuildPending().list()
        except Exception:
            return []

    # GET STRM 反向删除状态：前端状态行轮询（每 5s，仅 STRM 页签激活时）。
    async def strmDeleteStatus(self):
        # 两秒缓存：界面轮询很密，台账统计不必每次都全量重算（同步期间尤其明显）
        now = now_ms()
        cache = getattr(self, "_strmDeleteStatusCache", None)
        if _truthy(cache) and now - _num_or0(_jget(cache, "at")) < 2000:
            return _jget(cache, "data")
        try:
            status = self._strmDeleteWatcher.status()
            # 1.6.11（#18）：台账成分可见 —— pending 里有多少"从未尝试执行（attempts==0）"。
            # 1.7.6：台账类待确认条目补网盘实况（只读列目录 + 60s 缓存），
            # 让界面能直接显示「网盘还在/已不在 + 大小」。
            _jset(status, "intent_ledger", self._intentLedgerSummary())
            # E6：熔断阈值不再只写死在代码里——状态接口报出来，排查时知道为什么停
            _jset(status, "breaker", {
                "window_ms": STRM_BREAKER_WINDOW_MS,
                "max_events": STRM_BREAKER_MAX_EVENTS,
            })
            await self._enrichConfirmCloud(_jget(status, "confirm_queue"))
            result = ok(status)
            self._strmDeleteStatusCache = {"at": now_ms(), "data": result}
            return result
        except Exception as err:
            return error(f"读取联动删网盘状态失败：{_err_text(err)}")

    async def _enrichConfirmCloud(self, queue):
        """1.7.6：给确认队列里的「台账类」条目补网盘实况（只读，不触发任何删除）。

        网盘列目录很慢，状态接口不能串行查完所有条目；已缓存的立即回填，
        未缓存的每轮只并发补最多 CONFIRM_CLOUD_MAX_PER_STATUS 条并轮转游标，
        这样多次轮询后全部覆盖，且单次状态请求不会超时。
        """
        if not _truthy(queue):
            return
        items = _jget(queue, "items")
        if not isinstance(items, list):
            return
        cache = getattr(self, "_confirmCloudCache", None)
        uncached = []
        for item in items:
            if not _truthy(item) or _jget(item, "kind") != "ledger":
                continue
            pathKey = _jget(item, "path")
            hit = _cache_get(cache, pathKey)
            if _truthy(hit) and now_ms() - _num_or0(_jget(hit, "at")) < CONFIRM_CLOUD_TTL_MS:
                _jset(item, "cloud", _jget(hit, "value"))
            else:
                uncached.append(item)
        if not uncached:
            return
        start = _int_or0(getattr(self, "_confirmCloudCursor", 0)) % len(uncached)
        rotated = uncached[start:] + uncached[:start]
        batch = rotated[:CONFIRM_CLOUD_MAX_PER_STATUS]
        self._confirmCloudCursor = (start + len(batch)) % len(uncached)

        async def _stat_one(entry):
            try:
                return await asyncio.wait_for(
                    self._confirmCloudStat(_jget(entry, "path"), entry),
                    timeout=CONFIRM_CLOUD_STAT_TIMEOUT_S,
                )
            except Exception as err:
                return {"exists": None, "size": 0, "error": _err_text(err)}

        results = await asyncio.gather(*(_stat_one(entry) for entry in batch))
        for entry, cloud in zip(batch, results):
            _jset(entry, "cloud", cloud)

    async def _confirmCloudStat(self, pathKey, entry):
        """逐级列网盘目录，确认该意图对应的网盘文件是否还在、多大。只读。"""
        cache = getattr(self, "_confirmCloudCache", None)
        hit = _cache_get(cache, pathKey)
        if _truthy(hit) and now_ms() - _num_or0(_jget(hit, "at")) < CONFIRM_CLOUD_TTL_MS:
            return _jget(hit, "value")
        value = {"exists": None, "size": 0, "error": ""}
        try:
            config = self.store.getConfig()
            raw_mappings = _jget(config, "strm_mappings")
            mappings = raw_mappings if isinstance(raw_mappings, list) else []
            cloudDir = _s(_jget(entry, "cloud_dir"))
            cloudPath = _s(_jget(entry, "cloud_path"))

            def srcOf(m):
                if _truthy(m):
                    raw = _s(
                        _jget(m, "source_name") or _jget(m, "source_path")
                    ) or "/"
                else:
                    raw = "/"
                raw = re.sub(r"/+$", "", raw)
                return raw or "/"

            mapping = None
            for m in mappings:
                if cloudPath and cloudPath.startswith(srcOf(m) + "/"):
                    mapping = m
                    break
            if mapping is None:
                entry_source_cid = _s(_jget(entry, "source_cid"))
                for m in mappings:
                    if _s(_jget(m, "source_cid")) == entry_source_cid:
                        mapping = m
                        break
            if not _truthy(mapping):
                value = {"exists": None, "size": 0, "error": "找不到对应的 STRM 配对"}
            else:
                segments = relativeCloudSegments(srcOf(mapping), cloudDir)
                if segments is None:
                    value = {"exists": None, "size": 0, "error": "云目录不在配对源内"}
                else:
                    client = self._getClient()
                    cid = _s(
                        _jget(entry, "source_cid")
                        or _jget(mapping, "source_cid")
                        or "0"
                    )
                    missing = False
                    for name in segments:
                        rows = await client.getDirList(cid)
                        dir_row = None
                        for raw in (rows if isinstance(rows, list) else []):
                            if (
                                _is_obj(raw)
                                and U115Client._isDirectory(raw)
                                and U115Client._itemName(raw) == name
                            ):
                                dir_row = raw
                                break
                        if dir_row is None:
                            missing = True
                            break
                        cid = _s(U115Client._itemId(dir_row))
                    if missing:
                        value = {"exists": False, "size": 0, "error": ""}
                    else:
                        rows = await client.getDirList(cid)
                        pickcode = _s(_jget(entry, "pickcode"))
                        wantedName = (
                            _s(_jget(entry, "name")) or _basename(cloudPath)
                        )
                        file_row = None
                        for raw in (rows if isinstance(rows, list) else []):
                            if not _is_obj(raw):
                                continue
                            if U115Client._isDirectory(raw):
                                continue
                            if (
                                (pickcode and itemPickcode(raw) == pickcode)
                                or ((not pickcode) and U115Client._itemName(raw) == wantedName)
                            ):
                                file_row = raw
                                break
                        if file_row is not None:
                            size_val = U115Client._itemSize(file_row) or 0
                            value = {
                                "exists": True,
                                "size": js_int(size_val, 0) or 0,
                                "error": "",
                            }
                        else:
                            value = {"exists": False, "size": 0, "error": ""}
        except Exception as err:
            value = {
                "exists": None,
                "size": 0,
                "error": _err_text(err)[:120],
            }
        _cache_set(cache, pathKey, {"at": now_ms(), "value": value})
        return value

    def _intentLedgerSummary(self):
        """1.6.11（#18）：删除意图台账的成分摘要（只读，不做任何淘汰）。"""
        try:
            ledger = self._intents()
            now = now_ms()
            pending = ledger.list({"state": "pending"}) or []
            oldest = 0
            neverAttempted = 0
            for entry in pending:
                at = _int_or0(_jget(entry, "recorded_at"))
                if at and (oldest == 0 or at < oldest):
                    oldest = at
                if _int_or0(_jget(entry, "attempts")) == 0:
                    neverAttempted += 1
            total = len(ledger.list({}) or [])
            retention = _int_or0(
                _jget(self.store.getConfig(), "strm_intent_retention_days")
            ) or 90
            return {
                "total": total,
                "pending": len(pending),
                "pending_never_attempted": neverAttempted,
                "oldest_pending_days": (
                    math.floor((now - oldest) / 86400000) if oldest else 0
                ),
                "retention_days": retention,
                # 1.6.12：过期的 pending 只**转成终态 absent**（留痕、仍拦重建），不直接删除；
                # 真正的删除仍由既有裁剪规则（保留期 / max_entries）完成。
                "auto_expire": False,
                "expire_mode": "to_absent_only",
                "pending_expirable": self._countExpirablePending(ledger),
            }
        except Exception as err:
            return {"error": _err_text(err)}

    # POST STRM 反向删除「立即处理」：跳过等待，处理全部 pending + failed 墓碑。
    async def strmReverseRetry(self):
        try:
            config = self.store.getConfig()
            if _jget(config, "strm_reverse_delete") is not True:
                return error("联动删网盘未开启，请先打开开关")
            result = self._strmDeleteWatcher.retryPending()
            summary = await result if inspect.isawaitable(result) else result
            # D1：手动入口与定时轮互斥，忙时不排队、直接告诉用户稍后再试。
            if _truthy(summary) and _truthy(_jget(summary, "busy")):
                return error(
                    _s(_jget(summary, "message")) or "联动删网盘任务运行中，请稍后重试"
                )
            # B4：状态接口 2s 缓存，写后必须失效，否则「立即处理」后界面还显示旧的待处理数
            self._strmDeleteStatusCache = None
            self._confirmCloudCache.clear()
            return ok(
                summary,
                f"处理完成：删除 {_jsstr(_jget(summary, 'deleted'))}，"
                f"跳过 {_jsstr(_jget(summary, 'skipped'))}，"
                f"失败 {_jsstr(_jget(summary, 'failed'))}",
            )
        except Exception as err:
            return error(f"联动删网盘处理失败：{_err_text(err)}")

    # POST STRM 反向删除「待确认」处理：D13 扫描级（E2）缺失的唯一出口。
    # payload: { action: "confirm" | "dismiss", paths: [...] }
    #   confirm = 确认删除网盘（用户显式授权，才允许 deleteFile）
    #   dismiss = 放弃删除，撤销意图，下次同步重建 .strm（网盘不动）
    async def strmDeleteResolve(self, payload=None):
        try:
            data = payload or {}
            action = _s(_jget(data, "action")).strip()
            if action != "confirm" and action != "dismiss":
                return error("未知的处理方式")
            raw_paths = _jget(data, "paths")
            paths = []
            for value in (raw_paths if isinstance(raw_paths, list) else []):
                item = _s(value).strip()
                if item:
                    paths.append(item)
            if not paths:
                return error("没有选择要处理的条目")
            # 1.7.6：裸意图（台账 pending、无墓碑）也要能处理。
            #  - 放弃并重建：墓碑队列命中不到这类条目，直接撤销台账意图即可解除重建拦截；
            #  - 删除网盘：先按台账坐标补一条待确认墓碑，再交给既有 retryPending 执行器。
            if action == "dismiss":
                summary = self._strmDeleteWatcher.dismissPending(paths)
                revoked = 0
                for p in paths:
                    try:
                        if self._intents().blocking(p) and self._reviveDeleteIntent(p):
                            revoked += 1
                    except Exception:
                        pass
                dismissed_now = _int_or0(_jget(summary, "dismissed")) + revoked
                _jset(summary, "dismissed", dismissed_now)
                _jset(summary, "revoked", revoked)
                # 1.7.7：放弃并重建 → 打「待重建」标记：允许重建，但自动删网盘必须停手，
                # 直到 .strm 真的写回来（或 24h 兜底过期）。
                _jset(
                    summary, "rebuild_pending",
                    self._markRebuildPending(paths, "dismiss"),
                )
                # 1.7.9：抑制清单是同路径重建的第三道闸：不清掉它，用户点了「放弃并重建」仍然建不出来
                #        （真机现象：strm_once 报「跳过 1」，必须手工去查重页移除才能生成）。
                suppressionRemoved = 0
                for p in paths:
                    try:
                        entry = self._dupSuppressedEntry(p)
                        if not _truthy(entry):
                            continue
                        if not self._dupSuppressRemove(p):
                            continue
                        suppressionRemoved += 1
                        try:
                            self._dupAuditAppend({
                                "at": iso_now(),
                                "action": "suppress_remove_dismiss",
                                "path": p,
                                "groupKey": _s(_jget(entry, "groupKey")),
                                "cloudDelete": _s(_jget(entry, "cloudDelete")),
                            })
                        except Exception:
                            pass
                    except Exception as err:
                        print(
                            f"[STRM] 放弃并重建时清理排除项失败 {p}：{_err_text(err)}",
                            flush=True,
                        )
                _jset(summary, "suppression_removed", suppressionRemoved)
                # B4：放弃并重建改动了队列/意图，读缓存失效
                self._strmDeleteStatusCache = None
                self._confirmCloudCache.clear()
                suppressNote = (
                    f"，并已一并清除 {suppressionRemoved} 条对应的重复记录"
                    if suppressionRemoved > 0 else ""
                )
                return ok(
                    summary,
                    f"已放弃 {dismissed_now} 条，下次生成会重建{suppressNote}",
                )
            config = self.store.getConfig()
            if _jget(config, "strm_reverse_delete") is not True:
                return error("联动删网盘未开启，请先打开开关")
            promoted = self._promoteLedgerIntentsToTombstones(paths)
            beforeTb = {}
            for p in paths:
                try:
                    tb = self._strmDeleteWatcher.tombstoneFor(p)
                    if _truthy(tb):
                        beforeTb[p] = tb
                except Exception:
                    pass
            result = self._strmDeleteWatcher.retryPending(paths)
            summary = await result if inspect.isawaitable(result) else result
            _jset(summary, "promoted", promoted)
            if _num_or0(_jget(summary, "deleted")) > 0:
                for p, tb in beforeTb.items():
                    still = None
                    try:
                        still = self._strmDeleteWatcher.tombstoneFor(p)
                    except Exception:
                        pass
                    if not _truthy(still):
                        try:
                            self._noteReverseDeletedForIndex(tb)
                        except Exception:
                            pass
            # B4：待确认处理改动了队列与网盘实况，两处缓存都要失效
            self._strmDeleteStatusCache = None
            self._confirmCloudCache.clear()
            return ok(
                summary,
                f"处理完成：删除 {_jsstr(_jget(summary, 'deleted'))}，"
                f"跳过 {_jsstr(_jget(summary, 'skipped'))}，"
                f"失败 {_jsstr(_jget(summary, 'failed'))}",
            )
        except Exception as err:
            return error(f"处理待处理删除失败：{_err_text(err)}")

    def _promoteLedgerIntentsToTombstones(self, paths):
        """1.7.6：把「台账里有 pending 意图、但没有墓碑」的路径补成待确认墓碑。
        只补坐标可用的条目；补完由 retryPending 走既有执行器（不新写任何删除逻辑）。"""
        promoted = 0
        watcher = self._strmDeleteWatcher
        for p in paths:
            try:
                if _truthy(watcher.tombstoneFor(p)):
                    continue
                entry = self._intents().get(p)
                if not _truthy(entry) or _jget(entry, "state") != "pending":
                    continue
                if (
                    not _s(_jget(entry, "pickcode"))
                    and not _s(_jget(entry, "cloud_dir"))
                ):
                    continue
                self._clearRebuildPending(p)   # 用户显式要删网盘 → 解除待重建标记
                watcher._addTombstone(p, entry, {
                    "origin": "snapshot",
                    "state": "pending_confirm",
                    "explicit": True,
                })
                promoted += 1
            except Exception as err:
                print(
                    f"[STRM] 删除记录转待删除项失败 {p}：{_err_text(err)}",
                    flush=True,
                )
        return promoted

    # ── STRM 基础地址：独立 302 播放中转端口（2026-09-18）──
    # 绕开 fnOS 网关对 /app/* 的强制认证；播放器直连本端口匿名取链。
    # 基础地址（strm_base_url）可由用户手动填写，仅取 host；端口自动补充 relay_port。
    def _resolveStrmBaseUrl(self):
        host = self._relayHost()
        port = self._relayPort()
        return f"http://{host}:{port}"

    def _relayPort(self):
        # 应用设置（wizard 运行设置 / 前端 save_config）优先，其次环境变量，最后默认 3667
        cfg = self.store.getConfig()
        cfg_port = js_int(_jget(cfg, "relay_port"), None)
        if cfg_port is not None and 0 < cfg_port < 65536:
            return cfg_port
        raw_env = os.environ.get("P115_RELAY_PORT")
        p = js_int(raw_env if _truthy(raw_env) else "3667", None)
        if p is not None and p > 0:
            return p
        return 3667

    # 302 监听端口唯一权威（FP-1）：main.js 启动与 save_config 动态重绑都经它取当前值。
    def relayPort(self):
        return self._relayPort()

    def _relayHost(self):
        # 优先用已配置的 strm_base_url 里的 IP（用户手动填写，支持 http(s):// 前缀或裸 host）；
        # 否则取本机默认路由网卡 IP
        configured = re.sub(
            r"/+$", "",
            _s(_jget(self.store.getConfig(), "strm_base_url")).strip(),
        )
        if configured:
            try:
                url = (
                    configured
                    if re.match(r"^https?://", configured, re.I)
                    else f"http://{configured}"
                )
                parts = urlsplit(url)
                _ = parts.port
                hostname = parts.hostname
                if hostname:
                    if ":" in hostname and not hostname.startswith("["):
                        hostname = f"[{hostname}]"
                    return hostname
            except Exception:
                _maybe_call(self, "_probe", "relay_host_parse")
        ifaces = _network_interfaces()
        # 优先真实网卡：跳过虚拟/容器/隧道网卡（docker0/bridge/tailscale 等），
        # 避免自动检测选中 docker0 等导致 STRM 地址不可达（2026-09-19 优化）
        skip = re.compile(
            r"^(?:docker|veth|br-|virbr|kube|tailscale|tun|utun|tap|vnic|lo)",
            re.I,
        )
        for name in ifaces.keys():
            for info in (ifaces.get(name) or []):
                if (
                    _jget(info, "family") == "IPv4"
                    and not _truthy(_jget(info, "internal"))
                    and not skip.match(name)
                ):
                    return _jget(info, "address")
        # 兜底：全是虚拟网卡时退回到任意非内网 IPv4
        for name in ifaces.keys():
            for info in (ifaces.get(name) or []):
                if (
                    _jget(info, "family") == "IPv4"
                    and not _truthy(_jget(info, "internal"))
                ):
                    return _jget(info, "address")
        return "127.0.0.1"
