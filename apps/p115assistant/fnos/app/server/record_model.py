"""统一记录模型（record-model.js 移植）：schema 校验、文案、旧字段映射、NDJSON sink。"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import time

SCHEMA_VERSION = 1
DEFAULT_MAX_RECORDS = 2000
MIGRATE_HISTORY_LIMIT = 50
MIGRATE_LOG_LIMIT = 500

FIELDS = [
    "id", "seq", "ver", "ts", "tz", "level", "source", "event", "status",
    "taskId", "mappingId", "counts", "durationMs", "error", "paths", "message",
    "originId", "legacy",
]
REQUIRED_FIELDS = [f for f in FIELDS if f not in ("seq", "legacy")]

LEVELS = ["DEBUG", "INFO", "WARN", "ERROR"]
SOURCES = ["UPLOAD", "SYNC", "WATCH", "RISK", "CHECKIN", "CONFIG", "LINK", "SYSTEM"]
STATUSES = ["ok", "failed", "aborted", "cancelled", "running", "unknown"]

COUNT_KEYS = [
    "added", "updated", "removed", "skipped", "errors",
    "subtitles", "subtitles_skipped", "subtitles_errors",
    "scrapes", "scrapes_skipped", "scrapes_errors",
]

EVENTS = [
    "UPLOAD_SCAN_STARTED", "UPLOAD_SCAN_DONE", "UPLOAD_SCAN_ABORTED", "UPLOAD_SCAN_CANCELLED",
    "UPLOAD_FILE_DONE", "UPLOAD_FILE_FAILED",
    "SYNC_STARTED", "SYNC_DONE", "SYNC_ABORTED", "SYNC_CANCELLED", "SYNC_STRM_WRITTEN",
    "SYNC_WRITE_FAILED", "SYNC_SIDECAR_FAILED", "SYNC_CLEANUP_TRIPPED", "SYNC_CLEANUP_DONE",
    "RISK_TRIGGERED", "RISK_COOLDOWN_ENDED", "RISK_RETRY_SCHEDULED", "RISK_RETRY_EXHAUSTED",
    "DELETE_INTENT_RECORDED", "DELETE_REVERSE_DONE",
    "WATCH_STARTED", "WATCH_STOPPED",
    "CONFIG_SAVED", "LINK_FETCH_FAILED", "CHECKIN_DONE",
    "SHADOW_REPORT", "SYSTEM_ERROR", "SYSTEM_CONSOLE",
]

TEMPLATES = {
    "UPLOAD_SCAN_STARTED": "开始上传扫描：{mappingName}",
    "UPLOAD_SCAN_DONE": "上传扫描完成",
    "UPLOAD_SCAN_ABORTED": "上传扫描中止（本轮未完成）",
    "UPLOAD_SCAN_CANCELLED": "上传扫描已按请求停止",
    "SYNC_DONE": "STRM 同步完成",
    "SYNC_ABORTED": "STRM 同步中止（未完成）",
    "SYNC_WRITE_FAILED": "写入失败",
    "RISK_TRIGGERED": "上游限流，暂停后续任务",
}

EVENT_TITLES = {
    "UPLOAD_SCAN_STARTED": "开始上传扫描",
    "UPLOAD_SCAN_DONE": "上传扫描完成",
    "UPLOAD_SCAN_ABORTED": "上传扫描中止",
    "UPLOAD_SCAN_CANCELLED": "上传扫描已停止",
    "UPLOAD_FILE_DONE": "文件上传完成",
    "UPLOAD_FILE_FAILED": "文件上传失败",
    "SYNC_STARTED": "同步开始",
    "SYNC_DONE": "同步完成",
    "SYNC_ABORTED": "同步中止",
    "SYNC_CANCELLED": "同步已停止",
    "SYNC_STRM_WRITTEN": "写出 STRM",
    "SYNC_WRITE_FAILED": "写入失败",
    "SYNC_SIDECAR_FAILED": "附件同步失败",
    "SYNC_CLEANUP_TRIPPED": "清理被安全阀拦下",
    "SYNC_CLEANUP_DONE": "清理完成",
    "RISK_TRIGGERED": "上游限流",
    "RISK_COOLDOWN_ENDED": "冷却结束",
    "RISK_RETRY_SCHEDULED": "已安排延后补跑",
    "RISK_RETRY_EXHAUSTED": "补跑额度用尽",
    "DELETE_INTENT_RECORDED": "记录删除意图",
    "DELETE_REVERSE_DONE": "网盘反向删除完成",
    "WATCH_STARTED": "文件监听启动",
    "WATCH_STOPPED": "文件监听停止",
    "CONFIG_SAVED": "配置已保存",
    "LINK_FETCH_FAILED": "取链失败",
    "CHECKIN_DONE": "签到完成",
    "SHADOW_REPORT": "同步记录报告",
    "SYSTEM_ERROR": "系统错误",
    "SYSTEM_CONSOLE": "系统输出",
}

LEGACY_TYPE_TO_SOURCE = {
    "UPLOAD": "UPLOAD",
    "STRM": "SYNC",
    "WATCH": "WATCH",
    "CHECKIN": "CHECKIN",
    "RISK": "RISK",
    "CONFIG": "CONFIG",
    "LINK": "LINK",
    "SYSTEM": "SYSTEM",
}
SOURCE_TO_LEGACY_TYPE = {
    "UPLOAD": "UPLOAD",
    "SYNC": "STRM",
    "WATCH": "WATCH",
    "CHECKIN": "CHECKIN",
    "RISK": "RISK",
    "CONFIG": "CONFIG",
    "LINK": "LINK",
    "SYSTEM": "SYSTEM",
}

ISO_MS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
TZ_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
SUMMARY_KEYS = ["added", "updated", "removed", "skipped", "errors"]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value) and value.is_integer()
    return False


def _parse_ms(ts) -> int | None:
    """近似 JS Date.parse：接受 ISO 字符串（含 Z / 偏移）。"""
    if not isinstance(ts, str):
        return None
    text = ts.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text2 = text[:-1] + "+00:00"
        else:
            text2 = text
        dt = _dt.datetime.fromisoformat(text2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _to_iso(ms: int) -> str:
    dt = _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(ms % 1000):03d}Z"


def _local_tz_offset_minutes() -> int:
    # JS getTimezoneOffset 返回 UTC-本地（分钟）；这里直接返回本地相对 UTC 的分钟（东八区=+480）
    now = _dt.datetime.now().astimezone()
    off = now.utcoffset()
    return int(off.total_seconds() // 60) if off else 0


def zero_counts() -> dict:
    return {key: 0 for key in COUNT_KEYS}


zeroCounts = zero_counts


def legacy_source_from_type(type_value):
    key = str("" if type_value is None else type_value).strip().upper()
    return LEGACY_TYPE_TO_SOURCE.get(key)


legacySourceFromType = legacy_source_from_type


def legacy_type_for_event(event) -> str:
    name = str(event or "")
    if name.startswith("UPLOAD_"):
        return "upload"
    if name.startswith("SYNC_"):
        return "strm"
    if name == "CHECKIN_DONE":
        return "checkin"
    if name == "LINK_FETCH_FAILED":
        return "link"
    return "other"


legacyTypeForEvent = legacy_type_for_event


def local_tz_offset(date: _dt.datetime | None = None) -> str:
    if date is None:
        date = _dt.datetime.now().astimezone()
    if date.tzinfo is None:
        date = date.astimezone()
    off = date.utcoffset() or _dt.timedelta(0)
    total = int(off.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    abs_min = abs(total)
    return f"{sign}{abs_min // 60:02d}:{abs_min % 60:02d}"


localTzOffset = local_tz_offset


def format_local_hms(ts, tz) -> str:
    ms = _parse_ms(ts)
    if ms is None:
        return ""
    m = TZ_RE.match(str(tz or "+00:00"))
    offset_minutes = 0
    if m:
        sign = -1 if m.group(1) == "-" else 1
        offset_minutes = sign * (int(m.group(2)) * 60 + int(m.group(3)))
    dt = _dt.datetime.fromtimestamp((ms + offset_minutes * 60000) / 1000, tz=_dt.timezone.utc)
    return f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"


formatLocalHms = format_local_hms


def validate_record(rec) -> dict:
    errors = []

    def push(code, field, value=None, has_value=False):
        item = {"code": code, "field": field}
        if has_value:
            item["value"] = value
        errors.append(item)

    if not isinstance(rec, dict):
        return {"valid": False, "errors": [{"code": "INVALID_RECORD", "field": "", "value": rec}]}

    for field in REQUIRED_FIELDS:
        if field not in rec:
            push("MISSING_FIELD", field)

    if "id" in rec and (not isinstance(rec["id"], str) or not rec["id"]):
        push("INVALID_FIELD", "id", rec["id"], True)
    if "seq" in rec and (not _is_int(rec["seq"]) or rec["seq"] < 0):
        push("INVALID_FIELD", "seq", rec["seq"], True)
    if "ver" in rec and rec["ver"] != SCHEMA_VERSION:
        push("INVALID_FIELD", "ver", rec["ver"], True)
    if "ts" in rec and (not ISO_MS_RE.match(str(rec["ts"])) or _parse_ms(str(rec["ts"])) is None):
        push("INVALID_FIELD", "ts", rec["ts"], True)
    if "tz" in rec and not TZ_RE.match(str(rec["tz"])):
        push("INVALID_FIELD", "tz", rec["tz"], True)
    if "level" in rec and rec["level"] not in LEVELS:
        push("INVALID_LEVEL", "level", rec["level"], True)
    if "source" in rec and rec["source"] not in SOURCES:
        push("INVALID_SOURCE", "source", rec["source"], True)
    if "event" in rec and rec["event"] not in EVENTS:
        push("INVALID_EVENT", "event", rec["event"], True)
    if "status" in rec and rec["status"] not in STATUSES:
        push("INVALID_FIELD", "status", rec["status"], True)

    for field in ["taskId", "mappingId", "originId"]:
        if field in rec and rec[field] is not None and not isinstance(rec[field], str):
            push("INVALID_FIELD", field, rec[field], True)

    if "counts" in rec:
        counts = rec["counts"]
        if not isinstance(counts, dict):
            push("INVALID_FIELD", "counts", counts, True)
        else:
            for key in COUNT_KEYS:
                if not _is_number(counts.get(key)):
                    push("INVALID_FIELD", "counts." + key, counts.get(key), True)

    if "durationMs" in rec and rec["durationMs"] is not None:
        if not _is_int(rec["durationMs"]) or rec["durationMs"] < 0:
            push("INVALID_FIELD", "durationMs", rec["durationMs"], True)

    if "error" in rec and rec["error"] is not None:
        err = rec["error"]
        if (not isinstance(err, dict)
                or not isinstance(err.get("name"), str)
                or not isinstance(err.get("message"), str)):
            push("INVALID_FIELD", "error", err, True)
        elif "stack" in err and not isinstance(err["stack"], str):
            push("INVALID_FIELD", "error.stack", err["stack"], True)

    if "paths" in rec:
        paths = rec["paths"]
        if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
            push("INVALID_FIELD", "paths", paths, True)
    if "message" in rec and not isinstance(rec["message"], str):
        push("INVALID_FIELD", "message", rec["message"], True)
    if "legacy" in rec and not isinstance(rec["legacy"], bool):
        push("INVALID_FIELD", "legacy", rec["legacy"], True)

    return {"valid": len(errors) == 0, "errors": errors}


validateRecord = validate_record


def render_message_info(rec) -> dict:
    if not isinstance(rec, dict):
        raise TypeError("renderMessage 需要记录对象")
    event = rec.get("event")
    tpl = TEMPLATES.get(event)
    render_fallback = False
    if tpl is None:
        text = EVENT_TITLES.get(event) or (rec.get("message") if isinstance(rec.get("message"), str) else "") or "未分类事件"
        render_fallback = True
    else:
        text = tpl
        if "{mappingName}" in text:
            paths = rec.get("paths")
            name = paths[0] if isinstance(paths, list) and paths and isinstance(paths[0], str) else ""
            if name:
                text = text.replace("{mappingName}", name)
            else:
                text = text.replace("：{mappingName}", "")

    counts = rec.get("counts") if isinstance(rec.get("counts"), dict) else None
    has_counts = bool(counts) and any(_is_number(counts.get(key)) and counts.get(key) != 0 for key in SUMMARY_KEYS)
    duration_ms = rec.get("durationMs")
    has_duration = _is_int(duration_ms) and duration_ms > 0
    if has_counts or has_duration:
        def value(key):
            return counts.get(key) if counts and _is_number(counts.get(key)) else 0
        duration = duration_ms if has_duration else 0
        text += (
            "（新增 " + str(value("added")) + "，更新 " + str(value("updated")) +
            "，删除 " + str(value("removed")) + "，跳过 " + str(value("skipped")) +
            "，错误 " + str(value("errors")) + "；耗时 " + str(duration) + " ms）"
        )
    return {"text": text, "renderFallback": render_fallback}


renderMessageInfo = render_message_info


def render_message(rec) -> str:
    return render_message_info(rec)["text"]


renderMessage = render_message


def to_legacy(rec) -> dict:
    ms = _parse_ms(rec.get("ts"))
    return {
        "ok": rec.get("status") == "ok",
        "detail": rec.get("message"),
        "title": EVENT_TITLES.get(rec.get("event")) or rec.get("event"),
        "ts": 0 if ms is None else ms,
        "type": legacy_type_for_event(rec.get("event")),
        "t": format_local_hms(rec.get("ts"), rec.get("tz")),
        "l": rec.get("level"),
        "y": SOURCE_TO_LEGACY_TYPE.get(rec.get("source")) or rec.get("source"),
        "x": rec.get("message"),
    }


toLegacy = to_legacy


def is_sink_enabled(env) -> bool:
    value = str((env or {}).get("P115_RECORDS_SINK") or "").strip().lower()
    return value in ("1", "true", "on")


isSinkEnabled = is_sink_enabled

TASK_EVENTS = [
    "UPLOAD_SCAN_STARTED", "UPLOAD_SCAN_DONE", "UPLOAD_SCAN_ABORTED", "UPLOAD_SCAN_CANCELLED",
    "UPLOAD_FILE_DONE", "UPLOAD_FILE_FAILED",
    "SYNC_STARTED", "SYNC_DONE", "SYNC_ABORTED", "SYNC_CANCELLED",
    "SYNC_CLEANUP_TRIPPED", "SYNC_CLEANUP_DONE",
    "DELETE_INTENT_RECORDED", "DELETE_REVERSE_DONE",
    "RISK_TRIGGERED", "RISK_COOLDOWN_ENDED", "RISK_RETRY_SCHEDULED", "RISK_RETRY_EXHAUSTED",
    "CHECKIN_DONE", "CONFIG_SAVED", "WATCH_STARTED", "WATCH_STOPPED",
]
TASK_EVENT_SET = set(TASK_EVENTS)


def is_task_event(event) -> bool:
    return str(event or "") in TASK_EVENT_SET


isTaskEvent = is_task_event


def legacy_hash(text) -> str:
    h = 0x811C9DC5
    s = str(text or "")
    raw = s.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(raw), 2):
        code = raw[i] | (raw[i + 1] << 8)
        h ^= code
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


legacyHash = legacy_hash


def legacy_event_for_history(item) -> str:
    it = item if isinstance(item, dict) else {}
    typ = str(it.get("type") or "")
    title = str(it.get("title") or "")
    ok = it.get("ok")
    if typ == "upload":
        return "UPLOAD_SCAN_ABORTED" if ok is False else "UPLOAD_SCAN_DONE"
    if typ in ("strm", "sync"):
        if ok is False:
            return "SYNC_CLEANUP_TRIPPED" if "安全阀" in title else "SYNC_ABORTED"
        return "SYNC_CLEANUP_DONE" if "清理" in title else "SYNC_DONE"
    if typ == "checkin":
        return "CHECKIN_DONE"
    if typ == "link":
        return "LINK_FETCH_FAILED"
    return "SYSTEM_CONSOLE"


legacyEventForHistory = legacy_event_for_history


def from_legacy_history(item, options=None) -> dict:
    o = options or {}
    it = item if isinstance(item, dict) else {}
    ts_ms = it.get("ts")
    try:
        ts_ms = int(ts_ms) if ts_ms else 0
    except Exception:
        ts_ms = 0
    if ts_ms <= 0:
        ts_ms = int(time.time() * 1000)
    dt = _dt.datetime.fromtimestamp(ts_ms / 1000, tz=_dt.timezone.utc).astimezone()
    title = str(it.get("title") or "")
    detail = str(it.get("detail") or "")
    ok = it.get("ok")
    event = legacy_event_for_history(it)
    status = "ok" if ok is True else ("failed" if ok is False else "unknown")
    return {
        "id": str(o.get("id") or ""),
        "ver": SCHEMA_VERSION,
        "ts": _to_iso(ts_ms),
        "tz": local_tz_offset(dt),
        "level": "WARN" if status == "failed" else "INFO",
        "source": legacy_source_from_type(it.get("type")) or "SYSTEM",
        "event": event,
        "status": status,
        "taskId": None,
        "mappingId": None,
        "counts": zero_counts(),
        "durationMs": None,
        "error": None,
        "paths": [],
        "message": detail or title,
        "originId": f"history:{ts_ms}:{str(it.get('type') or '')}:{legacy_hash(detail + '|' + title)}",
        "legacy": True,
    }


fromLegacyHistory = from_legacy_history


def from_legacy_log(line, options=None) -> dict:
    o = options or {}
    it = line if isinstance(line, dict) else {}
    base = o.get("date")
    if isinstance(base, _dt.datetime):
        base = base.replace(microsecond=0)
    else:
        base = _dt.datetime.now().replace(microsecond=0)
    parts = str(it.get("t") or "").split(":")
    if len(parts) == 3:
        try:
            h = int(parts[0]) if parts[0].isdigit() else 0
            m = int(parts[1]) if parts[1].isdigit() else 0
            s = int(parts[2]) if parts[2].isdigit() else 0
        except Exception:
            h = m = s = 0
        base = base.replace(hour=h, minute=m, second=s, microsecond=0)
    if base.tzinfo is None:
        base_local = base
        ms = int(time.mktime(base_local.timetuple()) * 1000)
        base_utc = _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc)
    else:
        ms = int(base.timestamp() * 1000)
    ts_ms = ms
    level = str(it.get("l") or "")
    if level not in LEVELS:
        level = "INFO"
    y = str(it.get("y") or "SYSTEM")
    x = str(it.get("x") or "")
    if it.get("ts") is not None:
        source_time = str(it.get("ts"))
    elif it.get("date") is not None:
        source_time = str(it.get("date"))
    else:
        source_time = str(it.get("t") or "")
    return {
        "id": str(o.get("id") or ""),
        "ver": SCHEMA_VERSION,
        "ts": _to_iso(ts_ms),
        "tz": local_tz_offset(base.astimezone() if base.tzinfo else base),
        "level": level,
        "source": legacy_source_from_type(y) or "SYSTEM",
        "event": "SYSTEM_CONSOLE",
        "status": "unknown",
        "taskId": None,
        "mappingId": None,
        "counts": zero_counts(),
        "durationMs": None,
        "error": None,
        "paths": [],
        "message": x,
        "originId": f"log:{source_time}:{legacy_hash(level + '|' + y + '|' + x)}",
        "legacy": True,
    }


fromLegacyLog = from_legacy_log


def read_records(options=None) -> list:
    o = options or {}
    out = []
    directory = o.get("dir")
    if not directory:
        return out
    file_path = o.get("file") or os.path.join(directory, "records.ndjson")
    try:
        if not os.path.exists(file_path):
            return out
        with open(file_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        for line in raw.split("\n"):
            text = line.strip()
            if not text:
                continue
            try:
                item = json.loads(text)
                if isinstance(item, dict):
                    out.append(item)
            except Exception:
                pass
    except Exception:
        pass
    return out


readRecords = read_records


def records_marker_path(directory) -> str:
    return os.path.join(directory, "records.migrated.json")


recordsMarkerPath = records_marker_path


def migrate_legacy(options=None) -> dict:
    o = options or {}
    directory = o.get("dir")
    result = {"ok": True, "skipped": False, "fromHistory": 0, "fromLog": 0, "written": 0, "total": 0}
    if not directory:
        result.update({"ok": False, "reason": "no_dir"})
        return result
    file_path = o.get("file") or os.path.join(directory, "records.ndjson")
    marker = o.get("marker") or records_marker_path(directory)
    max_n = o.get("max") if isinstance(o.get("max"), int) and not isinstance(o.get("max"), bool) and o.get("max") > 0 else DEFAULT_MAX_RECORDS
    history_max = o.get("historyMax") if isinstance(o.get("historyMax"), int) and not isinstance(o.get("historyMax"), bool) and o.get("historyMax") > 0 else MIGRATE_HISTORY_LIMIT
    log_max = o.get("logMax") if isinstance(o.get("logMax"), int) and not isinstance(o.get("logMax"), bool) and o.get("logMax") > 0 else MIGRATE_LOG_LIMIT
    now = o.get("now") if isinstance(o.get("now"), _dt.datetime) else _dt.datetime.now().astimezone()
    try:
        if os.path.exists(marker):
            result["skipped"] = True
            return result
    except Exception:
        pass
    existing = read_records({"dir": directory, "file": file_path})
    seen = {r.get("originId") for r in existing if isinstance(r, dict) and r.get("originId")}
    merged = list(existing)
    history = []
    if o.get("historyPath"):
        try:
            with open(o["historyPath"], "r", encoding="utf-8") as fh:
                arr = json.load(fh)
            if isinstance(arr, list):
                history = arr
        except Exception:
            pass
    logs = []
    if o.get("runLogPath"):
        try:
            with open(o["runLogPath"], "r", encoding="utf-8") as fh:
                raw = fh.read()
            for line in raw.split("\n"):
                text = line.strip()
                if not text:
                    continue
                try:
                    item = json.loads(text)
                    if isinstance(item, dict):
                        logs.append(item)
                except Exception:
                    pass
        except Exception:
            pass
    history = history[:history_max]
    logs = logs[-log_max:]
    seq = 0

    def push(rec):
        nonlocal seq
        origin = rec.get("originId")
        if not origin or origin in seen:
            return False
        seen.add(origin)
        seq += 1
        rec["id"] = f"{int(now.timestamp() * 1000)}-m{seq}"
        merged.append(rec)
        return True

    for item in history:
        if push(from_legacy_history(item)):
            result["fromHistory"] += 1
    for item in logs:
        if push(from_legacy_log(item, {"date": now})):
            result["fromLog"] += 1
    merged.sort(key=lambda r: (_parse_ms(r.get("ts")) if isinstance(r, dict) else None) or 0)
    kept = merged[-max_n:]
    result["written"] = result["fromHistory"] + result["fromLog"]
    result["total"] = len(kept)
    try:
        body = "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in kept)
        tmp = file_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(body + "\n" if body else "")
        os.replace(tmp, file_path)
        stamp = _to_iso(int(now.timestamp() * 1000)) if now.tzinfo else _to_iso(int(now.timestamp() * 1000))
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ver": SCHEMA_VERSION,
                "migrated_at": stamp,
                "from_history": result["fromHistory"],
                "from_log": result["fromLog"],
                "total": result["total"],
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as err:
        result.update({"ok": False, "reason": "io_error", "error": str(err)})
        return result
    return result


migrateLegacy = migrate_legacy


class RecordsSink:
    def __init__(self, options=None):
        opts = options or {}
        if not opts.get("dir"):
            raise RuntimeError("RecordsSink 需要 dir")
        self.dir = opts["dir"]
        self.file = os.path.join(opts["dir"], "records.ndjson")
        self.max = opts.get("max") if isinstance(opts.get("max"), int) and not isinstance(opts.get("max"), bool) and opts.get("max") > 0 else DEFAULT_MAX_RECORDS
        self.ring = []
        self.appendCount = 0
        self.loaded = False
        self.persistErr = False
        self.invalidCount = 0
        self.lastInvalid = None
        self.writtenCount = 0

    def _ensure_loaded(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            if not os.path.exists(self.file):
                return
            with open(self.file, "r", encoding="utf-8") as fh:
                raw = fh.read()
            for line in raw.split("\n"):
                text = line.strip()
                if not text:
                    continue
                try:
                    item = json.loads(text)
                    if isinstance(item, dict):
                        self.ring.append(item)
                except Exception:
                    pass
            if len(self.ring) > self.max:
                self.ring = self.ring[-self.max:]
            self.appendCount = len(self.ring)
        except Exception:
            pass

    _ensureLoaded = _ensure_loaded

    def _compact(self):
        try:
            body = "\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in self.ring)
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body + "\n" if body else "")
            os.replace(tmp, self.file)
            self.appendCount = 0
        except Exception:
            self.persistErr = True

    _compact_alias = _compact

    def _compact_now(self):
        return self._compact()

    def record(self, rec) -> dict:
        check = validate_record(rec)
        if not check["valid"]:
            self.invalidCount += 1
            self.lastInvalid = check["errors"]
            return {"written": False, "reason": "invalid", "errors": check["errors"]}
        try:
            self._ensure_loaded()
            self.ring.append(rec)
            if len(self.ring) > self.max:
                self.ring = self.ring[-self.max:]
            with open(self.file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.writtenCount += 1
            self.appendCount += 1
            if self.appendCount >= self.max:
                self._compact()
            return {"written": True}
        except Exception:
            self.persistErr = True
            return {"written": False, "reason": "io_error"}

    def replace_all(self, records) -> dict:
        try:
            self._ensure_loaded()
        except Exception:
            self.loaded = True
        if isinstance(records, list):
            nxt = [r for r in records if isinstance(r, dict)][-self.max:]
        else:
            nxt = []
        try:
            body = "\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in nxt)
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body + "\n" if body else "")
            os.replace(tmp, self.file)
            self.ring = nxt
            self.appendCount = 0
            return {"written": True, "count": len(nxt)}
        except Exception:
            self.persistErr = True
            return {"written": False, "reason": "io_error"}

    replaceAll = replace_all
