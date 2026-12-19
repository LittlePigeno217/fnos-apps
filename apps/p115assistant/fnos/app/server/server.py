"""server.js 主类聚合（Python/FastAPI 版）。

按域拆分：CoreMixin / IntentsMixin / ManageMixin / StrmRunMixin / DupMixin / MiscMixin。
导出符号与 server.js 的 module.exports 对齐，方法名保持 Node 版原名。
"""

from __future__ import annotations

from server_common import (  # noqa: F401
    PUBLIC_CONFIG_FIELDS,
    EDITABLE_CONFIG_FIELDS,
    STRM_COUNT_KEYS,
    ok,
    error,
    gatewayError,
    okResponse,
    mask,
    hashString,
    inCheckinWindow,
    sanitizeStrmRel,
    strmOutName,
    parseStrmCoordinates,
    resolveFunctionVersion,
    posixDirname,
    sanitizeStrmSegment,
    isScrapeSidecar,
    mappingIdsInConfig,
    deleteSourceLabel,
    configLabel,
    cookieUserIdText,
    itemPickcode,
    relativeCloudSegments,
    isDirectoryLevelScrape,
    isStrmSidecar,
    pathWithinDirectory,
    extensionSet,
    normalizeUploadOnceTargetPath,
    remapRelativePath,
)
from server_watchers import FileWatcher, UploadWorker
from server_strmdelete import StrmDeleteWatcher
from server_core import CoreMixin
from server_intents import IntentsMixin
from server_manage import ManageMixin
from server_strm_run import StrmRunMixin
from server_dup import DupMixin
from server_misc import MiscMixin


class Server(
    CoreMixin,
    IntentsMixin,
    ManageMixin,
    StrmRunMixin,
    DupMixin,
    MiscMixin,
):
    # ── STRM 反向删除：按配置启停/调整轮询定时器（启动恢复与 save_config 共用）──
    def _syncStrmDeleteWatcher(self):
        try:
            config = self.store.getConfig()
            shouldRun = config.get("strm_reverse_delete") is True
            status = self._strmDeleteWatcher.status()
            desiredSeconds = self._strmDeleteWatcher._intervalSeconds(config)
            previousFlag = self._strmReverseDeleteLast
            self._strmReverseDeleteLast = shouldRun
            running = bool(status.get("running"))
            if shouldRun and not running:
                reason = "enable" if previousFlag is False else "start"
                try:
                    self._intents().resetBaseline(reason)
                except Exception as err:  # noqa: BLE001
                    print(f"[STRM] 删除意图基准重置失败，本次不开启联动删网盘：{err}", flush=True)
                    self.recordLog("删除记录写入失败，联动删网盘未开启（保护网盘）", "ERROR", "STRM")
                    return
                self._strmDeleteWatcher.resetBaseline(reason)
                self._strmDeleteWatcher.start()
                self.recordLog("联动删网盘监听已开启", "DEBUG", "STRM")
            elif shouldRun and status.get("interval_s") != desiredSeconds:
                self._strmDeleteWatcher.stop()
                self._strmDeleteWatcher.start()
                self.recordLog(f"STRM 联动删网盘检查间隔已调整为 {desiredSeconds}s", "INFO", "STRM")
            elif not shouldRun and running:
                self._strmDeleteWatcher.stop()
                self.recordLog("STRM 联动删网盘监听已关闭", "INFO", "STRM")
            elif shouldRun and running:
                self._strmDeleteWatcher.syncWatchTargets()
        except Exception as err:  # noqa: BLE001
            print(f"同步 STRM 联动删网盘状态失败：{err}", flush=True)
        finally:
            try:
                self._syncIntentSweeper()
            except Exception:
                pass


__all__ = [
    "Server",
    "StrmDeleteWatcher",
    "UploadWorker",
    "FileWatcher",
    "PUBLIC_CONFIG_FIELDS",
    "EDITABLE_CONFIG_FIELDS",
    "ok",
    "error",
    "gatewayError",
    "mask",
    "hashString",
    "inCheckinWindow",
    "sanitizeStrmRel",
    "strmOutName",
    "parseStrmCoordinates",
    "resolveFunctionVersion",
]


# ── JS 兼容垫片：零参数方法接受并忽略多余实参（与 JS 函数忽略多余参数一致）──
def _install_js_zero_arg_compat():
    import inspect as _inspect
    import functools as _functools

    for name in dir(Server):
        if name.startswith("__"):
            continue
        try:
            raw = _inspect.getattr_static(Server, name)
        except AttributeError:
            continue
        if not callable(raw) or isinstance(raw, (staticmethod, classmethod, property)):
            continue
        try:
            sig = _inspect.signature(raw)
        except (TypeError, ValueError):
            continue
        params = [p for p in sig.parameters.values() if p.name != "self"]
        if not params:
            if _inspect.iscoroutinefunction(raw):
                @_functools.wraps(raw)
                async def _wrap_async(self, *args, _raw=raw, **kwargs):
                    return await _raw(self)
                setattr(Server, name, _wrap_async)
            else:
                @_functools.wraps(raw)
                def _wrap_sync(self, *args, _raw=raw, **kwargs):
                    return _raw(self)
                setattr(Server, name, _wrap_sync)


_install_js_zero_arg_compat()
