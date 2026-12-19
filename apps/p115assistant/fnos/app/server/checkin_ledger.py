"""签到账本（移植自 checkin-ledger.js，checkin_ledger.ndjson）。

只追加，不改写历史行；压实只按「最多 max 条」截尾，默认 5000。
任何读失败都不抛给调用方：返回空列表 / 0。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

FILE_NAME = "checkin_ledger.ndjson"
DEFAULT_MAX = 5000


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


def _js_str(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v == float("inf"):
            return "Infinity"
        if v == float("-inf"):
            return "-Infinity"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return ",".join("" if x is None else _js_str(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return str(v)


def _or_empty(v) -> str:
    return _js_str(v) if _js_truthy(v) else ""


def _js_number(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v != v:
            return float("nan")
        return v
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return 0
        low = s.lower()
        if low in ("infinity", "+infinity"):
            return float("inf")
        if low == "-infinity":
            return float("-inf")
        try:
            if low.startswith(("0x", "+0x", "-0x")):
                return int(s, 16)
            return float(s)
        except ValueError:
            return float("nan")
    return float("nan")


def _num_or0(v):
    n = _js_number(v)
    if isinstance(n, float):
        if n != n or n == 0:
            return 0
        if n.is_integer() and abs(n) < 1e21:
            return int(n)
    return n


def _err_msg(err) -> str:
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if _js_truthy(msg):
        return _js_str(msg)
    return _js_str(err)


def _js_trim(s: str) -> str:
    return s.strip().strip("\ufeff").strip()


def _json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _js_date_parse(value) -> float:
    """近似 JS Date.parse：支持 ISO 字符串，失败返回 0（调用方再 || 0）。"""
    if not isinstance(value, str):
        return 0
    s = value.strip()
    if not s:
        return 0
    t = s
    if t.endswith("Z") or t.endswith("z"):
        t = t[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return 0
    try:
        if dt.tzinfo is None:
            if len(s) <= 10:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                # JS：带时间的无时区 ISO 串按本地时间解析
                dt = dt.astimezone()
        return dt.timestamp() * 1000
    except (OverflowError, OSError, ValueError):
        return 0


def key_of(rec) -> str:
    if not _js_truthy(rec):
        return ""
    if isinstance(rec, dict):
        origin = rec.get("originId")
        rid = rec.get("id")
    else:
        origin = getattr(rec, "originId", None)
        rid = getattr(rec, "id", None)
    if _js_truthy(origin):
        return "o:" + _js_str(origin)
    return "i:" + _or_empty(rid)


keyOf = key_of


def is_checkin(rec) -> bool:
    if not _js_truthy(rec) or not isinstance(rec, dict):
        return False
    source = _or_empty(rec.get("source"))
    if source.upper() != "CHECKIN":
        return False
    return _or_empty(rec.get("event")).upper() == "CHECKIN_DONE"


isCheckin = is_checkin


class CheckinLedger:
    def __init__(self, opts=None, **kwargs):
        o = {}
        if opts is not None:
            if isinstance(opts, dict):
                o.update(opts)
            else:
                try:
                    o.update(vars(opts))
                except TypeError:
                    pass
        if kwargs:
            o.update(kwargs)

        def opt(*names, default=None):
            for n in names:
                if n in o:
                    return o[n]
            return default

        d = opt("dir")
        self.dir = _js_str(d) if _js_truthy(d) else ""
        f = opt("file")
        self.file = _js_str(f) if _js_truthy(f) else os.path.join(self.dir, FILE_NAME)
        m = _js_number(opt("max"))
        self.max = m if m > 0 else DEFAULT_MAX
        self._ids = None
        self.lastError = None

    def read_all(self):
        text = ""
        try:
            if not os.path.exists(self.file):
                return []
            with open(self.file, "r", encoding="utf-8") as fh:
                text = fh.read()
        except Exception as err:
            self.lastError = _err_msg(err)
            return []
        out = []
        for line in text.split("\n"):
            s = _js_trim(line)
            if not s:
                continue
            try:
                rec = json.loads(s)
                if rec is not None and isinstance(rec, (dict, list)):
                    out.append(rec)
            except Exception:
                pass
        return out

    readAll = read_all

    def ids(self):
        if self._ids is None:
            ids = set()
            for rec in self.read_all():
                k = key_of(rec)
                if k:
                    ids.add(k)
            self._ids = ids
        return self._ids

    def append(self, rec) -> bool:
        key = key_of(rec)
        if not is_checkin(rec) or not key:
            return False
        if key in self.ids():
            return False
        try:
            line = _json_dumps(rec)
        except Exception as err:
            self.lastError = _err_msg(err)
            return False
        try:
            if self.dir:
                os.makedirs(self.dir, exist_ok=True)
            else:
                os.makedirs(self.dir, exist_ok=True)
            with open(self.file, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self._ids.add(key)
            self._compact_if_needed()
            return True
        except Exception as err:
            self.lastError = _err_msg(err)
            return False

    def _compact_if_needed(self) -> bool:
        all_recs = self.read_all()
        if len(all_recs) <= self.max:
            return False
        arg = len(all_recs) - _js_number(self.max)
        trunc = int(arg)
        start = trunc if trunc >= 0 else max(len(all_recs) + trunc, 0)
        keep = all_recs[start:]
        tmp = self.file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(_json_dumps(r) for r in keep) + "\n")
            os.replace(tmp, self.file)
            self._ids = set(key_of(r) for r in keep)
            return True
        except Exception as err:
            self.lastError = _err_msg(err)
            try:
                os.unlink(tmp)
            except Exception:
                pass
            return False

    _compactIfNeeded = _compact_if_needed

    def migrate_from_records(self, records_path=None, **kwargs):
        if records_path is None and "recordsPath" in kwargs:
            records_path = kwargs["recordsPath"]
        src = records_path if _js_truthy(records_path) else os.path.join(self.dir, "records.ndjson")
        try:
            if not os.path.exists(src):
                return {"migrated": 0, "seen": 0, "skipped": True, "reason": "no_records"}
            with open(src, "r", encoding="utf-8") as fh:
                text = fh.read()
        except Exception as err:
            return {"migrated": 0, "seen": 0, "skipped": True, "reason": _err_msg(err)}
        seen = 0
        migrated = 0
        for line in text.split("\n"):
            s = _js_trim(line)
            if not s:
                continue
            try:
                rec = json.loads(s)
            except Exception:
                continue
            if not is_checkin(rec):
                continue
            seen += 1
            if self.append(rec):
                migrated += 1
        self.prune()
        return {"migrated": migrated, "seen": seen, "skipped": False}

    migrateFromRecords = migrate_from_records

    def prune(self) -> int:
        all_recs = self.read_all()
        keep = [r for r in all_recs if is_checkin(r)]
        if len(keep) == len(all_recs):
            return 0
        tmp = self.file + ".tmp"
        try:
            body = "\n".join(_json_dumps(r) for r in keep) + ("\n" if keep else "")
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp, self.file)
            self._ids = set(key_of(r) for r in keep)
            return len(all_recs) - len(keep)
        except Exception as err:
            self.lastError = _err_msg(err)
            return 0

    def items(self):
        recs = self.read_all()

        def ts_ms(rec):
            if isinstance(rec, dict):
                v = rec.get("ts")
                return _js_date_parse(v) or 0
            return 0

        return sorted(recs, key=ts_ms, reverse=True)

    def size(self) -> int:
        try:
            return len(self.read_all())
        except Exception:
            return 0


checkin_ledger = CheckinLedger

__all__ = [
    "CheckinLedger",
    "checkin_ledger",
    "FILE_NAME",
    "DEFAULT_MAX",
    "is_checkin",
    "isCheckin",
    "key_of",
    "keyOf",
]
