"""server.js 模块级常量与辅助函数（Python 移植公共层）。"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict

import crypto as _crypto_mod

# ── 方案/存储常量 ────────────────────────────────────────────────────────────
STRM_COUNT_KEYS = [
    "added", "updated", "removed", "skipped", "errors",
    "subtitles", "subtitles_skipped", "subtitles_errors",
    "scrapes", "scrapes_skipped", "scrapes_errors",
]


def ok(data=None, message=""):
    return {"success": True, "message": message or "", "data": {} if data is None else data}


def error(message, extra=None):
    out = {"success": False, "message": message, "data": {}}
    if extra:
        out.update(extra)
    return out


def gatewayError(message):
    return error(message)


def okResponse():
    return ok


PUBLIC_CONFIG_FIELDS = {
    "enabled",
    "records_sink_enabled",
    "dup_enabled",
    "version",
    "rate_limit_profile",
    "login_client_type",
    "upload_mappings",
    "upload_include_sidecars",
    "upload_generate_strm",
    "upload_delete_source",
    "strm_reverse_delete",
    "strm_shadow_ledger",
    "strm_auto_delete",
    "strm_deep_scan_minutes",
    "strm_shadow_interval_seconds",
    "strm_shadow_max_items",
    "upload_conflict_policy",
    "upload_media_extensions",
    "upload_sidecar_extensions",
    "upload_risk_profile",
    "watch_enabled",
    "strm_mappings",
    "strm_incremental",
    "strm_copy_sidecar",
    "strm_timing",
    "strm_cleanup_sidecars",
    "cleanup_after_hotfix",
    "strm_play_mode",
    "strm_base_url",
    "relay_port",
    "checkin_enabled",
    "checkin_time_range",
    "checkin_notify",
    "feishu_enabled",
    "feishu_webhook",
}

CONFIG_LABELS = {
    "enabled": "总开关", "records_sink_enabled": "操作记录", "dup_enabled": "查重功能",
    "rate_limit_profile": "限流策略", "upload_mappings": "上传配对",
    "upload_include_sidecars": "附属文件", "upload_generate_strm": "上传后生成 STRM",
    "upload_delete_source": "上传后删除源文件", "strm_reverse_delete": "联动删网盘",
    "strm_delete_poll_seconds": "联动删网盘检查间隔", "strm_intent_retention_days": "操作记录保留天数",
    "strm_shadow_ledger": "同步情况检查", "strm_auto_delete": "自动删除",
    "strm_shadow_interval_seconds": "同步检查间隔", "strm_shadow_max_items": "同步检查条目上限",
    "upload_conflict_policy": "身份冲突处理方式", "upload_media_extensions": "媒体扩展名",
    "upload_sidecar_extensions": "附属文件扩展名", "upload_risk_profile": "上传风控",
    "watch_enabled": "文件监听", "strm_mappings": "STRM 配对", "strm_incremental": "只生成新增",
    "strm_copy_sidecar": "附带字幕与海报", "strm_timing": "性能计时",
    "cleanup_after_hotfix": "热更后自动清理备份", "strm_cleanup_sidecars": "清理附属文件",
    "strm_play_mode": "播放方式", "strm_base_url": "播放地址",
    "relay_port": "中转端口", "checkin_enabled": "自动签到", "checkin_time_range": "签到时段",
    "checkin_notify": "签到通知", "feishu_enabled": "飞书通知", "feishu_webhook": "飞书机器人地址",
}
DELETE_SOURCE_LABELS = {
    "sync": "同步清理", "scan": "扫描清理", "scan-unresolved": "扫描清理（无法确认）",
    "watch": "文件监听", "watch-unresolved": "文件监听（无法确认）",
    "tombstone": "待删除记录", "sweep": "例行巡检",
}


def deleteSourceLabel(s):
    return DELETE_SOURCE_LABELS.get(str(s or "sync"), "同步清理")


def configLabel(k):
    return CONFIG_LABELS.get(str(k), str(k))


EDITABLE_CONFIG_FIELDS = {
    "enabled",
    "records_sink_enabled",
    "dup_enabled",
    "rate_limit_profile",
    "upload_mappings",
    "upload_include_sidecars",
    "upload_generate_strm",
    "upload_delete_source",
    "strm_reverse_delete",
    "strm_shadow_ledger",
    "strm_auto_delete",
    "strm_deep_scan_minutes",
    "strm_shadow_interval_seconds",
    "strm_shadow_max_items",
    "upload_conflict_policy",
    "upload_media_extensions",
    "upload_sidecar_extensions",
    "checkin_enabled",
    "checkin_time_range",
    "checkin_notify",
    "feishu_enabled",
    "feishu_webhook",
    "upload_risk_profile",
    "strm_mappings",
    "strm_incremental",
    "strm_copy_sidecar",
    "strm_timing",
    "strm_cleanup_sidecars",
    "cleanup_after_hotfix",
    "strm_play_mode",
    "strm_base_url",
    "relay_port",
}

UI_LOG_SOURCES = {
    "UPLOAD", "SYNC", "WATCH", "RISK", "CHECKIN", "CONFIG", "LINK", "SYSTEM", "STRM", "DUP",
}

STRM_DELETE_MAX_PER_TICK = 200
STRM_DELETE_DEFAULT_SECONDS = 60
STRM_DELETE_MIN_SECONDS = 5
STRM_DELETE_MAX_SECONDS = 300
STRM_DELETE_TOMBSTONE_MAX_ATTEMPTS = 5
STRM_WATCH_DEBOUNCE_MS = 300
STRM_FRESHNESS_MIN_SECONDS = 3 * 86400
SHADOW_INDEX_CATCHUP_DELAY_MS = 5000
SHADOW_INDEX_CATCHUP_MAX_ROUNDS = 20

DUP_SCHEMA_VERSION = 2
DUP_ID_STOPWORDS = ["HDR", "HEVC", "AVC", "AAC", "DDP", "EAC", "AC3", "DTS", "ATMOS", "SEASON", "EP", "CD", "DISC", "PART", "VOL"]
DUP_ID_STOPWORD_RE = re.compile(r"\b(?:" + "|".join(DUP_ID_STOPWORDS) + r")\d*\b")

CLOUD = {"ms": 0, "n": 0, "max": 0}


def cloudAdd(ms):
    CLOUD["ms"] += ms
    CLOUD["n"] += 1
    if ms > CLOUD["max"]:
        CLOUD["max"] = ms


CLOUD_BASE = "c"
PERF = {
    "on": False,
    "recordsReadMs": 0, "recordsReadN": 0,
    "recordsWriteMs": 0, "recordsWriteN": 0,
    "snapReadMs": 0, "snapReadN": 0,
    "snapWriteMs": 0, "snapWriteN": 0,
    "logMs": 0, "logN": 0,
    "parseMs": 0, "parseN": 0,
    "matchMs": 0, "matchN": 0,
}


def perfAdd(msKey, nKey, t0):
    if not PERF["on"]:
        return
    PERF[msKey] += int(time.time() * 1000) - t0
    PERF[nKey] += 1


def perfSnapshot():
    return {
        "recordsReadMs": PERF["recordsReadMs"], "recordsReadN": PERF["recordsReadN"],
        "recordsWriteMs": PERF["recordsWriteMs"], "recordsWriteN": PERF["recordsWriteN"],
        "snapReadMs": PERF["snapReadMs"], "snapReadN": PERF["snapReadN"],
        "snapWriteMs": PERF["snapWriteMs"], "snapWriteN": PERF["snapWriteN"],
        "logMs": PERF["logMs"], "logN": PERF["logN"],
        "parseMs": PERF["parseMs"], "parseN": PERF["parseN"],
        "matchMs": PERF["matchMs"], "matchN": PERF["matchN"],
        "cloudMs": CLOUD["ms"], "cloudN": CLOUD["n"], "cloudMax": CLOUD["max"],
    }


STRM_WATCH_MAX_DIRS = 2000
STRM_SYNC_CLEANUP_GRACE_MS = 5000
STRM_ROOT_GUARD_LOG_MS = 5000
STRM_BREAKER_WINDOW_MS = 30000
STRM_BREAKER_MAX_EVENTS = 50
STRM_WATCH_DRAIN_SETTLE_MS = 800
BROWSE_CACHE_TTL_MS = 90 * 1000
CONFIRM_CLOUD_TTL_MS = 60 * 1000
CONFIRM_CLOUD_MAX_PER_STATUS = 6
CONFIRM_CLOUD_STAT_TIMEOUT_S = 4
STRM_CLEANUP_ABS_FLOOR = 10
STRM_CLEANUP_RATIO_MAX = 0.02
STRM_CLEANUP_CV_MAX = 1.0
STRM_CLEANUP_CV_MIN_MEAN = 3
STRM_CLEANUP_WINDOW = 3
STRM_CLEANUP_GUARD_FILE = "strm_cleanup_guard"

SUBTITLE_EXT = {".srt", ".ass", ".ssa", ".sup", ".vtt"}

FIXED_SCRAPE_PATTERNS = [
    r"^movie\.nfo$", r"^tvshow\.nfo$", r"^poster\.(jpg|png)$", r"^fanart\.(jpg|png)$",
    r"^backdrop\.(jpg|png)$", r"^folder\.(jpg|png)$", r"^season\d*\.(jpg|png)$",
    r"^season\d*-(poster|fanart)\.(jpg|png)$",
]
FIXED_SCRAPE_NAMES = [re.compile(p, re.IGNORECASE) for p in FIXED_SCRAPE_PATTERNS]

SCRAPE_SUFFIXES = ["poster", "fanart", "thumb", "backdrop", "landscape", "cover", "banner", "boxart"]

DEFAULT_MEDIA_EXT_SUPERSET = {
    ".mp4", ".mkv", ".ts", ".iso", ".rmvb", ".avi", ".mov", ".mpeg", ".mpg",
    ".wmv", ".3gp", ".asf", ".m4v", ".m4a", ".flv", ".m2ts", ".tp", ".f4v",
    ".mts", ".vob", ".webm", ".ogm", ".mxf", ".rm", ".divx", ".mp2", ".mpe",
}
FIXED_SCRAPE_SCAN_MAX_DEPTH = 6
FIXED_SCRAPE_SCAN_MAX_ENTRIES = 20000
FIXED_SCRAPE_MAX_DIRS = 20
FIXED_SCRAPE_MAX_FILES = 50

# ── 时间 / 路径 / 字符串小工具 ──────────────────────────────────────────────


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_from_ms(ms: int) -> str:
    d = dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(ms % 1000):03d}Z"


def iso_now() -> str:
    return iso_from_ms(now_ms())


def local_date_key(ms: int | None = None) -> str:
    d = dt.datetime.fromtimestamp((ms if ms is not None else now_ms()) / 1000).astimezone()
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}"


def local_day_range(ms: int | None = None) -> tuple[int, int]:
    base = dt.datetime.fromtimestamp((ms if ms is not None else now_ms()) / 1000).astimezone()
    start = base.replace(hour=0, minute=0, second=0, microsecond=0)
    start_ms = int(start.timestamp() * 1000)
    return start_ms, start_ms + 24 * 60 * 60 * 1000


def posixDirname(value):
    text = str(value or "").replace("\\", "/").rstrip("/")
    idx = text.rfind("/")
    if idx < 0:
        return ""
    return text[:idx]


def parseStrmCoordinates(text):
    raw = str(text or "").strip()
    if not raw:
        return None
    query = ""
    try:
        from urllib.parse import urlsplit, parse_qs
        parts = urlsplit(raw)
        query = parts.query
    except Exception:
        idx = raw.find("?")
        query = raw[idx:] if idx >= 0 else ""
    if not query:
        return None
    if query.startswith("?"):
        query = query[1:]
    try:
        from urllib.parse import parse_qs
        params = parse_qs(query, keep_blank_values=True)
    except Exception:
        return None

    def get(name):
        vals = params.get(name)
        return str(vals[0]).strip() if vals else ""

    pickcode = get("pickcode") or get("pc")
    name = get("file_name") or get("name")
    if not pickcode and not name:
        return None
    return {"pickcode": pickcode, "name": name}


def sanitizeStrmSegment(seg):
    s = str("" if seg is None else seg).replace("\u0000", "")
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s)
    s = re.sub(r"^\.+", "", s)
    s = re.sub(r"[ .]+$", "", s)
    if s == "" or s == "." or s == "..":
        s = "_"
    return s


def sanitizeStrmRel(rel):
    text = str("" if rel is None else rel).replace("\\", "/")
    return "/".join(x for x in (sanitizeStrmSegment(seg) for seg in text.split("/")) if x)


def strmOutName(sanRel, keepExt=False):
    if sanRel.lower().endswith(".iso"):
        return f"{sanRel}.strm"
    if keepExt:
        return f"{sanRel}.strm"
    return re.sub(r"\.[^.]+$", "", sanRel) + ".strm"


def isScrapeSidecar(cloudName, mediaBaseLower):
    name = str(cloudName or "").strip()
    if not name:
        return False
    if any(regex.search(name) for regex in FIXED_SCRAPE_NAMES):
        return True
    suffix = os.path.splitext(name)[1].lower()
    if suffix not in (".nfo", ".jpg", ".png", ".webp"):
        return False
    base = os.path.splitext(os.path.basename(name))[0].lower()
    if base == mediaBaseLower:
        return True
    if not mediaBaseLower:
        return False
    prefix = f"{mediaBaseLower}-"
    if not base.startswith(prefix):
        return False
    return base[len(prefix):] in SCRAPE_SUFFIXES


def mappingIdsInConfig(config):
    ids = set()
    mappings = config.get("strm_mappings") if isinstance(config, dict) and isinstance(config.get("strm_mappings"), list) else []
    for mapping in mappings:
        if not isinstance(mapping, dict):
            continue
        mid = str(mapping.get("id") or "")
        if mid:
            ids.add(mid)
    return ids


def mask(value):
    if isinstance(value, str) and len(value) > 8:
        return value[:4] + "****" + value[-4:]
    return value


def cookieUserIdText(client):
    if not getattr(client, "cookie", ""):
        return ""
    for part in str(client.cookie).split(";"):
        idx = part.find("=")
        key = (part[:idx] if idx >= 0 else part).strip().upper()
        value = part[idx + 1:] if idx >= 0 else ""
        if key == "UID":
            return value.split("_")[0]
    return ""


def itemPickcode(item):
    if not isinstance(item, dict):
        return ""
    return str(item.get("pc") or item.get("pickcode") or item.get("pick_code") or "").strip()


def relativeCloudSegments(sourcePath, cloudDir):
    source = re.sub(r"/+$", "", str(sourcePath or "/").replace("\\", "/")) or "/"
    directory = re.sub(r"/+$", "", str(cloudDir or "/").replace("\\", "/")) or "/"
    if source == "/":
        return [] if directory == "/" else [x for x in directory[1:].split("/") if x]
    if directory == source:
        return []
    prefix = f"{source}/"
    if not directory.startswith(prefix):
        return None
    return [x for x in directory[len(prefix):].split("/") if x]


def isDirectoryLevelScrape(name):
    text = str(name or "")
    if not text:
        return False
    if any(regex.search(text) for regex in FIXED_SCRAPE_NAMES):
        return True
    return bool(re.match(r"^season\d*\.nfo$", text, re.IGNORECASE))


def isStrmSidecar(name, mediaName):
    lower = str(name or "").lower()
    media_lower = str(mediaName or "").lower()
    if not lower or not media_lower or lower == media_lower:
        return False
    if any(regex.search(name) for regex in FIXED_SCRAPE_NAMES):
        return False
    if re.match(r"^season\d*\.nfo$", lower):
        return False
    ext = os.path.splitext(lower)[1]
    base = os.path.splitext(os.path.basename(lower))[0]
    media_ext = os.path.splitext(media_lower)[1]
    media_base = os.path.splitext(os.path.basename(media_lower))[0]
    if not base or not media_base:
        return False
    if ext in SUBTITLE_EXT and base == media_base:
        return True
    is_scrape_ext = ext in (".nfo", ".jpg", ".png", ".webp")
    if is_scrape_ext and base == media_base:
        return True
    if base == media_base + media_ext:
        return True
    if is_scrape_ext or ext in SUBTITLE_EXT:
        prefix = media_base + media_ext + "-"
        if base.startswith(prefix) and base[len(prefix):] in SCRAPE_SUFFIXES:
            return True
    prefix = media_base + "-"
    if is_scrape_ext and base.startswith(prefix) and base[len(prefix):] in SCRAPE_SUFFIXES:
        return True
    return False


def pathWithinDirectory(base, target):
    base_text = str(base or "").strip()
    target_text = str(target or "").strip()
    if not base_text or not target_text:
        return False
    base_abs = os.path.abspath(base_text)
    target_abs = os.path.abspath(target_text)
    try:
        relative = os.path.relpath(target_abs, base_abs)
    except ValueError:
        return False
    if not relative or relative == ".":
        return False
    return relative != ".." and not relative.startswith(".." + os.sep) and not os.path.isabs(relative)


def resolveFunctionVersion(reads, configVersion):
    def good(v):
        return bool(re.match(r"^\d+\.\d+\.\d+$", str(v or "").strip()))

    for key in ("manifest", "versionFile", "bootstrapEnv"):
        try:
            v = reads.get(key)() if isinstance(reads, dict) and callable(reads.get(key)) else ""
            if good(v):
                return str(v).strip()
        except Exception:
            pass
    return str(configVersion).strip() if good(configVersion) else (configVersion or "")


def extensionSet(value):
    if isinstance(value, str):
        return {ext.strip().lower() for ext in value.split(",") if ext.strip()}
    return set()


def normalizeUploadOnceTargetPath(value):
    from client import U115Client
    if (not isinstance(value, str) or not value.strip().startswith("/")
            or re.search(r"[\x00-\x1f\x7f\\]", value)
            or any(part == "." or part == ".." for part in value.strip().split("/"))):
        raise RuntimeError("target_path 必须为 115 绝对目录，不得含控制字符、反斜线或 . / .. 段")
    return re.sub(r"/+$", "", U115Client._normalizeCloudPath(value.strip())) or "/"


def remapRelativePath(filePath, source, target):
    relative = os.path.relpath(filePath, source)
    parts = relative.split(os.sep)
    parts.pop()
    rel_parts = [p for p in parts if p and p != "."]
    base = str((target.get("path") if isinstance(target, dict) else None) or "/")
    if not rel_parts:
        return base or "/"
    return re.sub(r"/+$", "", base) + "/" + "/".join(rel_parts)


def hashString(text):
    h = 5381
    s = str(text)
    for i in range(len(s)):
        code = s[i]
        # JS charCodeAt: UTF-16 code units
        if ord(code) > 0xFFFF:
            for unit in code.encode("utf-16-le", "surrogatepass"):
                pass
        # 对 BMP 字符等价于 ord；非 BMP 按 UTF-16 码元处理
        if ord(code) > 0xFFFF:
            raw = code.encode("utf-16-le", "surrogatepass")
            for j in range(0, len(raw), 2):
                unit = raw[j] | (raw[j + 1] << 8)
                h = (((h << 5) + h + unit) & 0xFFFFFFFF)
        else:
            h = (((h << 5) + h + ord(code)) & 0xFFFFFFFF)
    return h


def inCheckinWindow(text):
    try:
        start, end = str(text or "").strip().split("-", 1)
        start_h, start_m = start.strip().split(":", 1)
        end_h, end_m = end.strip().split(":", 1)
        start_h, start_m = int(start_h), int(start_m)
        end_h, end_m = int(end_h), int(end_m)
        now = dt.datetime.now()
        current = now.hour * 60 + now.minute
        begin = start_h * 60 + start_m
        finish = end_h * 60 + end_m
        if finish < begin:
            return current >= begin or current < finish
        return begin <= current <= finish
    except Exception:
        return False


# ── 定时器 / 异步辅助（兼容 Node setTimeout/setInterval/setImmediate 语义） ──

_EVENT_LOOP = None
_TIMER_LOCK = threading.Lock()


def set_event_loop(loop):
    global _EVENT_LOOP
    _EVENT_LOOP = loop


def get_event_loop():
    return _EVENT_LOOP


def _run_callback(cb, *args):
    try:
        res = cb(*args) if args else cb()
        if asyncio.iscoroutine(res):
            loop = _EVENT_LOOP
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(res, loop)
            else:
                asyncio.run(res)
    except Exception as err:  # noqa: BLE001
        try:
            print(f"[timer] callback error: {err}", flush=True)
        except Exception:
            pass


class TimerHandle:
    def __init__(self, timer=None, loop_handle=None, stopped=False):
        self._timer = timer
        self._loop_handle = loop_handle
        self._stopped = stopped

    def cancel(self):
        self._stopped = True
        try:
            if self._timer is not None:
                self._timer.cancel()
        except Exception:
            pass
        try:
            if self._loop_handle is not None:
                self._loop_handle.cancel()
        except Exception:
            pass

    clear = cancel


def setTimeout(cb, ms=0, *args):
    delay = max(0.0, float(ms or 0) / 1000.0)
    loop = _EVENT_LOOP
    if loop is not None and loop.is_running():
        try:
            def _fire():
                if asyncio.iscoroutinefunction(cb):
                    asyncio.create_task(cb(*args))
                else:
                    try:
                        res = cb(*args)
                        if asyncio.iscoroutine(res):
                            asyncio.create_task(res)
                    except Exception as err:  # noqa: BLE001
                        print(f"[timer] callback error: {err}", flush=True)
            handle = loop.call_later(delay, _fire)
            return TimerHandle(loop_handle=handle)
        except Exception:
            pass
    timer = threading.Timer(delay, _run_callback, args=(cb, *args))
    timer.daemon = True
    timer.start()
    return TimerHandle(timer=timer)


def setImmediate(cb, *args):
    return setTimeout(cb, 0, *args)


def setInterval(cb, ms, *args):
    delay = max(0.001, float(ms or 0) / 1000.0)
    stop_event = threading.Event()

    def loop_run():
        while not stop_event.wait(delay):
            _run_callback(cb, *args)

    t = threading.Thread(target=loop_run, daemon=True)
    t.start()

    class _IntervalHandle(TimerHandle):
        def cancel(self):
            stop_event.set()
            super().cancel()

    return _IntervalHandle()


def clearTimeout(handle):
    if handle is not None and hasattr(handle, "cancel"):
        handle.cancel()


def clearInterval(handle):
    clearTimeout(handle)


def _invoke_async(cb, *args):
    res = cb(*args)
    if asyncio.iscoroutine(res):
        return asyncio.run(res)
    return res


# ── 文件 / JSON 小工具 ───────────────────────────────────────────────────────


def read_json_file(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def read_text_file(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except Exception:
        return default


def write_text_file(path, text, mode=None):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def atomic_write_text(path, text):
    tmp = path + ".tmp"
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def json_dumps_compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def js_string(value):
    """近似 JS String(...)：None → ""（调用方多数用 String(x || "")），bool → true/false。"""
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def js_int(value, default=0):
    """近似 parseInt：容忍字符串前缀数字、None 返回默认。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return int(value)
    m = re.match(r"^\s*([+-]?\d+)", str(value))
    if not m:
        return default
    try:
        return int(m.group(1))
    except ValueError:
        return default


def js_number(value, default=0):
    if value is None or value == "":
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if n != n or n in (float("inf"), float("-inf")):
        return default
    return int(n) if n.is_integer() else n


def sha256Hex(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def randomHex(n_bytes):
    return os.urandom(n_bytes).hex()


def randomUUID():
    return str(uuid.uuid4())


def sleep_seconds(sec):
    return asyncio.sleep(max(0, sec))

