"""应用日志增强：统一行时间戳 + 5MB 轮转（保留 app.log 与 app.log.1，与旧版一致）。

cmd/main 通过 `>> app.log 2>&1` 把 stdout/stderr 指向日志文件；本模块在应用内：
  - 给 print 输出逐行加 ISO 本地时间戳（仅 P115_APP_LOG 存在时启用）；
  - 按周期检查日志大小，超过阈值时重命名并 dup2 重新指向新文件。
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import datetime

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_INTERVAL_SECONDS = 60.0
BACKUP_SUFFIX = ".1"


def _timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class TimestampStream:
    """为底层文本流逐行加时间戳的线程安全包装。"""

    def __init__(self, stream):
        self._stream = stream
        self._lock = threading.Lock()
        self._at_line_start = True

    def write(self, data):
        if not isinstance(data, str):
            data = str(data)
        if not data:
            return 0
        with self._lock:
            out = []
            for piece in data.splitlines(keepends=True):
                if self._at_line_start and piece:
                    out.append(_timestamp() + " ")
                    self._at_line_start = False
                out.append(piece)
                if piece.endswith("\n") or piece.endswith("\r"):
                    self._at_line_start = True
            text = "".join(out)
            written = self._stream.write(text)
            try:
                self._stream.flush()
            except Exception:
                pass
            return len(text) if written is None else written

    def flush(self):
        try:
            self._stream.flush()
        except Exception:
            pass

    def fileno(self):
        return self._stream.fileno()

    def isatty(self):
        try:
            return self._stream.isatty()
        except Exception:
            return False

    def __getattr__(self, name):
        return getattr(self._stream, name)


def installTimestampStreams():
    """把 sys.stdout / sys.stderr 包上逐行时间戳（可重复调用，不重复包装）。"""
    if not isinstance(sys.stdout, TimestampStream):
        sys.stdout = TimestampStream(sys.stdout)
    if not isinstance(sys.stderr, TimestampStream):
        sys.stderr = TimestampStream(sys.stderr)


def configureLoggingFormat():
    """统一 uvicorn / 应用日志的时间戳格式。"""
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "p115assistant", ""):
        logger = logging.getLogger(name)
        for handler in logger.handlers:
            try:
                handler.setFormatter(fmt)
            except Exception:
                pass


def rotateLogIfNeeded(log_path, max_bytes=DEFAULT_MAX_BYTES, dup_fds=(1, 2)) -> bool:
    """当日志达到/超过 max_bytes 时轮转：app.log → app.log.1 并让 fd 指向新文件。"""
    if not log_path:
        return False
    path = str(log_path)
    try:
        if os.path.getsize(path) < int(max_bytes):
            return False
    except OSError:
        return False
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    try:
        os.replace(path, path + BACKUP_SUFFIX)
    except OSError:
        return False
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except OSError:
        return False
    try:
        for target in dup_fds or ():
            try:
                os.dup2(fd, int(target))
            except Exception:
                pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return True


def rotationSettings(environ=None):
    """从环境变量读取轮转配置（5MB / 60s 默认，测试可调小）。"""
    env = os.environ if environ is None else environ
    try:
        max_bytes = int(env.get("P115_LOG_MAX_BYTES") or DEFAULT_MAX_BYTES)
    except Exception:
        max_bytes = DEFAULT_MAX_BYTES
    try:
        interval = float(env.get("P115_LOG_ROTATE_INTERVAL") or DEFAULT_INTERVAL_SECONDS)
    except Exception:
        interval = DEFAULT_INTERVAL_SECONDS
    if max_bytes <= 0:
        max_bytes = DEFAULT_MAX_BYTES
    if interval <= 0:
        interval = DEFAULT_INTERVAL_SECONDS
    return max_bytes, interval


__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_INTERVAL_SECONDS",
    "BACKUP_SUFFIX",
    "TimestampStream",
    "installTimestampStreams",
    "configureLoggingFormat",
    "rotateLogIfNeeded",
    "rotationSettings",
]
