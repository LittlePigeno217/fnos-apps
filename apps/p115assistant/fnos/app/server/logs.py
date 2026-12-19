"""统一日志文件 logs/app.log（logs.js 移植）。"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import time

MAX_ENTRIES = 1500
MAX_BYTES = 5 * 1024 * 1024
LEVELS = ["DEBUG", "INFO", "WARN", "ERROR"]


def pad(n, w=2):
    return str(n).zfill(w)


def local_iso(ms) -> str:
    dt = _dt.datetime.fromtimestamp(ms / 1000).astimezone()
    off = dt.utcoffset()
    total = int(off.total_seconds() // 60) if off else 0
    sign = "+" if total >= 0 else "-"
    abs_min = abs(total)
    return (
        f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}."
        f"{dt.microsecond // 1000:03d}{sign}{abs_min // 60:02d}:{abs_min % 60:02d}"
    )


localIso = local_iso


def escape_message(msg) -> str:
    return str("" if msg is None else msg).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


escapeMessage = escape_message


def unescape_message(msg) -> str:
    return str("" if msg is None else msg).replace("\\n", "\n")


unescapeMessage = unescape_message


def normalize_level(level) -> str:
    v = str(level or "").strip().upper()
    if v == "WARNING":
        return "WARN"
    return v if v in LEVELS else "INFO"


def format_line(entry: dict) -> str:
    return (
        f"{local_iso(entry['time'])} [{normalize_level(entry.get('level'))}] "
        f"[{str(entry.get('source') or 'SYSTEM').upper()}] {escape_message(entry.get('message'))}\n"
    )


formatLine = format_line

_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}) \[(\w+)\] \[(\w+)\] (.*)$")


def _parse_iso_ms(text: str) -> int | None:
    try:
        t = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = _dt.datetime.fromisoformat(t)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def parse_line(line):
    m = _LINE_RE.match(str(line or ""))
    if not m:
        return None
    t = _parse_iso_ms(m.group(1))
    if t is None:
        return None
    return {
        "time": t,
        "level": normalize_level(m.group(2)),
        "source": m.group(3).upper(),
        "message": unescape_message(m.group(4)),
    }


parseLine = parse_line


def _read_bytes_tail(file_path: str, max_bytes: int) -> bytes:
    try:
        st = os.stat(file_path)
        start = max(0, st.st_size - max_bytes)
        with open(file_path, "rb") as fh:
            fh.seek(start)
            return fh.read()
    except OSError:
        return None  # type: ignore


def read_tail(file_path: str, limit: int) -> list:
    raw_bytes = _read_bytes_tail(file_path, 4 * 1024 * 1024)
    if raw_bytes is None:
        return []
    raw = raw_bytes.decode("utf-8", errors="replace")
    lines = [line for line in raw.split("\n") if line][-limit:]
    return [x for x in (parse_line(line) for line in lines) if x]


readTail = read_tail


def read_json_lines(file_path: str, limit_bytes: int | None = None) -> list:
    max_bytes = limit_bytes if limit_bytes else 1024 ** 4
    raw_bytes = _read_bytes_tail(file_path, max_bytes)
    if raw_bytes is None:
        return []
    raw = raw_bytes.decode("utf-8", errors="replace")
    out = []
    for line in raw.split("\n"):
        t = line.strip()
        if not t:
            continue
        try:
            o = json.loads(t)
            if isinstance(o, dict):
                out.append(o)
        except Exception:
            pass
    return out


def legacy_run_log(data_dir: str) -> list:
    file_path = os.path.join(data_dir, "run-log.ndjson")
    rows = read_json_lines(file_path)
    if not rows:
        return []
    try:
        anchor = os.stat(file_path).st_mtime * 1000
    except OSError:
        anchor = int(time.time() * 1000)
    out = []
    day_offset = 0
    prev_sec = None
    for r in reversed(rows):
        r = r or {}
        m = re.match(r"^(\d{2}):(\d{2}):(\d{2})$", str(r.get("t") or ""))
        if not m:
            continue
        sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if prev_sec is not None and sec > prev_sec:
            day_offset += 1
        prev_sec = sec
        dt = _dt.datetime.fromtimestamp(anchor / 1000).astimezone()
        dt = dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3)), microsecond=0)
        dt = dt - _dt.timedelta(days=day_offset)
        out.append({
            "time": int(dt.timestamp() * 1000),
            "level": normalize_level(r.get("l")),
            "source": str(r.get("y") or "SYSTEM").upper(),
            "message": str("" if r.get("x") is None else r.get("x")),
            "legacy": True,
        })
    out.reverse()
    return out


legacyRunLog = legacy_run_log


def legacy_records(data_dir: str) -> list:
    out = []
    for r in read_json_lines(os.path.join(data_dir, "records.ndjson")):
        if not r or not r.get("ts"):
            continue
        t = _parse_iso_ms(str(r.get("ts")))
        if t is None:
            continue
        event = str(r.get("event") or "").strip()
        msg = str("" if r.get("message") is None else r.get("message"))
        if r.get("reason_code") and "reason_code" not in msg:
            msg += f"（reason_code={r.get('reason_code')}）"
        out.append({
            "time": t,
            "level": normalize_level(r.get("level")),
            "source": str(r.get("source") or "SYSTEM").upper(),
            "message": f"[{event}] {msg}" if event else msg,
            "legacy": True,
        })
    return out


legacyRecords = legacy_records


def legacy_app_log(data_dir: str) -> list:
    file_path = os.path.join(data_dir, "app.log")
    raw_bytes = _read_bytes_tail(file_path, 5 * 1024 * 1024)
    if raw_bytes is None:
        return []
    raw = raw_bytes.decode("utf-8", errors="replace")
    out = []
    for line in raw.split("\n"):
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+(.*)$", line)
        if not m:
            continue
        t = _parse_iso_ms(m.group(1))
        if t is None:
            continue
        lv_match = re.match(r"^\[(\w+)\]", m.group(2))
        lv = lv_match.group(1) if lv_match else None
        body = re.sub(r"^\[(?:INFO|WARN|WARNING|ERROR|DEBUG)\]\s*", "", m.group(2), flags=re.IGNORECASE)
        if not body.strip():
            continue
        src_match = re.match(r"^\s*\[([A-Za-z0-9_]+)\]", body)
        out.append({
            "time": t,
            "level": normalize_level(lv),
            "source": (src_match.group(1) if src_match else "SYSTEM").upper(),
            "message": body,
            "legacy": True,
        })
    return out


legacyAppLog = legacy_app_log


def legacy_v2(data_dir: str) -> list:
    out = []
    for r in read_json_lines(os.path.join(data_dir, "logs-v2.ndjson")):
        t = r.get("time")
        try:
            t = int(t) if t else 0
        except Exception:
            t = 0
        if t > 0:
            out.append({
                "time": t,
                "level": normalize_level(r.get("level")),
                "source": str(r.get("source") or "SYSTEM").upper(),
                "message": str("" if r.get("message") is None else r.get("message")),
                "legacy": True,
            })
    return out


legacyV2 = legacy_v2


def merge_and_dedupe(rows: list) -> list:
    def finite_time(x):
        return isinstance(x, dict) and isinstance(x.get("time"), (int, float)) and x.get("message") != ""

    rows_sorted = sorted([x for x in rows if finite_time(x)], key=lambda x: x["time"])

    def norm(s):
        return re.sub(r"^\[[A-Za-z0-9_]+\]\s*", "", str(s or "")).strip()

    out = []
    for r in rows_sorted:
        msg = norm(r.get("message"))
        dup = False
        i = len(out) - 1
        while i >= 0 and len(out) - i <= 30:
            p = out[i]
            if r["time"] - p["time"] > 2000:
                break
            if norm(p.get("message")) == msg:
                dup = True
                break
            i -= 1
        if not dup:
            out.append(r)
    return out


mergeAndDedupe = merge_and_dedupe


class LogStore:
    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.logDir = os.path.join(data_dir, "logs")
        self.file = os.path.join(self.logDir, "app.log")
        self.entries = []
        self.nextId = 1
        self.migrated = False
        self.migrationError = ""
        try:
            os.makedirs(self.logDir, exist_ok=True)
        except OSError:
            pass

    def init(self):
        res = self.migrate()
        tail = read_tail(self.file, MAX_ENTRIES)
        self.entries = [{"id": i + 1, **e} for i, e in enumerate(tail)]
        self.nextId = len(self.entries) + 1
        return res

    def migrate(self):
        marker = os.path.join(self.logDir, "migrated.json")
        if os.path.exists(marker):
            self.migrated = True
            return {"ok": True, "skipped": True}
        try:
            sources = {
                "v2": legacy_v2(self.dir),
                "runLog": legacy_run_log(self.dir),
                "records": legacy_records(self.dir),
                "appLog": legacy_app_log(self.dir),
            }
            merged = merge_and_dedupe(
                sources["v2"] + sources["runLog"] + sources["records"] + sources["appLog"]
            )
            counts = {
                "v2": len(sources["v2"]), "runLog": len(sources["runLog"]),
                "records": len(sources["records"]), "appLog": len(sources["appLog"]),
                "merged": len(merged),
            }
            if sources["v2"] and len(merged) < len(sources["v2"]):
                raise RuntimeError(f"条数校验失败：合并 {len(merged)} < 主源 {len(sources['v2'])}")
            tmp = f"{self.file}.tmp"
            os.makedirs(self.logDir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("".join(format_line(r) for r in merged))
            os.replace(tmp, self.file)
            now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(time.time()*1000)%1000:03d}Z"
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"ok": True, "at": now_iso, "counts": counts}, ensure_ascii=False, separators=(",", ":")))
            self.migrated = True
            return {"ok": True, "counts": counts}
        except Exception as err:
            self.migrationError = str(err)
            return {"ok": False, "error": self.migrationError}

    def rotate_if_needed(self):
        try:
            if not os.path.exists(self.file) or os.stat(self.file).st_size < MAX_BYTES:
                return
            try:
                os.remove(f"{self.file}.2")
            except FileNotFoundError:
                pass
            for src, dst in ((f"{self.file}.1", f"{self.file}.2"), (self.file, f"{self.file}.1")):
                if os.path.exists(src):
                    os.replace(src, dst)
        except Exception as err:
            try:
                with open(self.file, "a", encoding="utf-8") as fh:
                    fh.write(format_line({"time": int(time.time() * 1000), "level": "WARN", "source": "SYSTEM", "message": "日志轮转失败：" + str(err)}))
            except Exception:
                pass

    rotateIfNeeded = rotate_if_needed

    def push(self, level, source, message, time_ms=None):
        entry = {
            "id": self.nextId,
            "time": int(time_ms) if time_ms else int(time.time() * 1000),
            "level": normalize_level(level),
            "source": str(source or "SYSTEM").upper(),
            "message": str("" if message is None else message),
        }
        self.nextId += 1
        self.entries.append(entry)
        if len(self.entries) > MAX_ENTRIES:
            del self.entries[: len(self.entries) - MAX_ENTRIES]
        try:
            self.rotate_if_needed()
            with open(self.file, "a", encoding="utf-8") as fh:
                fh.write(format_line(entry))
        except Exception:
            pass
        return entry

    def list(self, since=0, limit=300, level="", source="", q=""):
        try:
            since_id = int(since) if since else 0
        except Exception:
            since_id = 0
        try:
            lim = int(limit) if limit else 300
        except Exception:
            lim = 300
        lim = min(max(lim, 1), 1000)
        needle = str(q or "").strip().lower()
        lv = normalize_level(level) if level and level != "all" else ""
        src = str(source).upper() if source and source != "all" else ""
        items = []
        for e in self.entries:
            if e["id"] <= since_id:
                continue
            if lv and e["level"] != lv:
                continue
            if src and e["source"] != src:
                continue
            if needle and needle not in e["message"].lower():
                continue
            items.append(e)
            if len(items) >= lim:
                break
        return items

    def latest_id(self) -> int:
        return self.nextId - 1

    latestId = latest_id

    def clear(self):
        self.entries = []
        try:
            with open(self.file, "w", encoding="utf-8") as fh:
                fh.write("")
        except Exception:
            pass
