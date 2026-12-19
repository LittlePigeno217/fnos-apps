"""自动删除轮次台账（移植自 auto-delete-runs.js，auto_delete_runs.ndjson）。

落盘：<data>/auto_delete_runs.ndjson，追加式 NDJSON，每轮一条（只在有动作时写）。
保留最近 500 轮；写盘失败绝不影响删除主流程；坏行跳过。
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone

SCHEMA_VERSION = 1
FILE_NAME = "auto_delete_runs.ndjson"
MAX_RUNS = 500
MAX_ITEMS = 10

_py_list = list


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
    if isinstance(v, _py_list):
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
    if isinstance(v, _py_list):
        if len(v) == 0:
            return 0
        if len(v) == 1:
            return _js_number(v[0])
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


def _parse_int(value, radix=10):
    """近似 JS parseInt(value, 10)；失败返回 None（对应 NaN）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or math.isinf(value)):
            return None
        s = _js_str(value)
    elif isinstance(value, str):
        s = value
    else:
        s = _js_str(value)
    s = s.lstrip()
    if not s:
        return None
    sign = 1
    idx = 0
    if s[0] == "-":
        sign = -1
        idx = 1
    elif s[0] == "+":
        idx = 1
    digits = []
    for ch in s[idx:]:
        if ch.isdigit() and ch.isascii():
            digits.append(ch)
        else:
            break
    if not digits:
        return None
    return sign * int("".join(digits), 10)


def _js_iso(ts_ms) -> str:
    ms = int(_js_number(ts_ms))
    sec, rem_ms = divmod(ms, 1000)
    dt = datetime.fromtimestamp(sec, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{rem_ms:03d}Z"


def _local_offset_minutes(ts_ms) -> int:
    try:
        lt = time.localtime(_js_number(ts_ms) / 1000.0)
        off = getattr(lt, "tm_gmtoff", None)
        if off is not None:
            return int(round(off / 60.0))
    except Exception:
        pass
    return 0


def _json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _options(options, kwargs) -> dict:
    opts = {}
    if options is not None:
        if isinstance(options, dict):
            opts.update(options)
        else:
            try:
                opts.update(vars(options))
            except TypeError:
                pass
    if kwargs:
        opts.update(kwargs)
    return opts


def runs_path(dir=None, **kwargs) -> str:
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    text = _js_str(dir) if _js_truthy(dir) else ""
    return os.path.join(text, FILE_NAME)


runsPath = runs_path


def read_all(dir=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    raw = ""
    try:
        with open(runs_path(dir), "r", encoding="utf-8") as fh:
            raw = fh.read()
    except Exception:
        return []
    out = []
    for line in raw.split("\n"):
        t = line.strip()
        if not t:
            continue
        try:
            obj = json.loads(t)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            pass
    return out


readAll = read_all


def compact(dir=None, keep=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    if keep is None and "keepRuns" in kwargs:
        keep = kwargs["keepRuns"]
    kn = _js_number(keep)
    n = kn if kn > 0 else MAX_RUNS
    all_runs = read_all(dir)
    if len(all_runs) <= n:
        return {"before": len(all_runs), "after": len(all_runs), "dropped": 0}
    start = int(len(all_runs) - n)
    if start >= 0:
        pass
    else:
        start = max(len(all_runs) + start, 0)
    kept = all_runs[start:]
    try:
        file = runs_path(dir)
        tmp = file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("\n".join(_json_dumps(e) for e in kept) + "\n")
        os.replace(tmp, file)
    except Exception as err:
        msg = _err_msg(err)
        return {
            "before": len(all_runs),
            "after": len(all_runs),
            "dropped": 0,
            "error": msg if _js_truthy(msg) else None,
        }
    return {"before": len(all_runs), "after": len(kept), "dropped": len(all_runs) - len(kept)}


def append(dir=None, run=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    try:
        with open(runs_path(dir), "a", encoding="utf-8") as fh:
            fh.write(_json_dumps(run) + "\n")
    except Exception as err:
        msg = _err_msg(err)
        if _js_truthy(msg):
            reason = msg
        else:
            reason = "io_error"
        return {"written": False, "reason": reason}
    try:
        lines = len(read_all(dir))
        if lines > MAX_RUNS * 1.2:
            compact(dir, MAX_RUNS)
    except Exception:
        pass
    return {"written": True}


def _tail(seq, n):
    """JS arr.slice(seq.length - n) 近似。"""
    arg = len(seq) - n
    trunc = int(arg)  # JS ToInteger（向零截断）
    if trunc >= 0:
        start = trunc
    else:
        start = max(len(seq) + trunc, 0)
    return seq[start:]


def _tail_neg(seq, n):
    """JS arr.slice(-n) 近似。"""
    trunc = int(-n)
    if trunc < 0:
        start = max(len(seq) + trunc, 0)
    else:
        start = min(trunc, len(seq))
    return seq[start:]


def list(dir=None, limit=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    n = _parse_int(limit)
    if n is None or n <= 0:
        n = 20
    all_runs = read_all(dir)
    all_runs.reverse()
    return all_runs[:n]


def summary(dir=None, limit=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    n = _parse_int(limit)
    if n is None or n <= 0:
        n = 100
    all_runs = read_all(dir)
    runs = _tail_neg(all_runs, n)
    acc = {
        "runs": len(runs),
        "deleted": 0,
        "pending": 0,
        "absent": 0,
        "unresolved": 0,
        "failed": 0,
        "reasons": {},
    }
    for r in runs:
        for key in ("deleted", "pending", "absent", "unresolved", "failed"):
            acc[key] += _num_or0(r.get(key))
        reasons = r.get("reasons")
        if not (reasons is not None and isinstance(reasons, (_py_list, dict))):
            reasons = {}
        if isinstance(reasons, dict):
            items = reasons.items()
        else:
            items = ((str(i), v) for i, v in enumerate(reasons))
        for k, v in items:
            acc["reasons"][k] = (acc["reasons"].get(k) or 0) + _num_or0(v)
    return acc


def report(dir=None, options=None, **kwargs):
    if dir is None and "dirPath" in kwargs:
        dir = kwargs["dirPath"]
    o = _options(options, {})
    total = len(read_all(dir))
    summary_runs = o.get("summaryRuns", o.get("summary_runs"))
    limit = o.get("limit")
    return {
        "file": FILE_NAME,
        "total": total,
        "max_runs": MAX_RUNS,
        "summary": summary(dir, summary_runs),
        "runs": list(dir, limit),
    }


def make_run(input=None, **kwargs):
    if input is None and "run" in kwargs:
        input = kwargs["run"]
    it = input if isinstance(input, dict) else {}
    ts_ms = _num_or0(it.get("tsMs"))
    if not _js_truthy(ts_ms):
        ts_ms = int(time.time() * 1000)
    offset = _local_offset_minutes(ts_ms)
    sign = "+" if offset >= 0 else "-"
    abs_off = abs(offset)

    def pad(v):
        return str(v).zfill(2)

    raw_items = it.get("items")
    items = raw_items[:MAX_ITEMS] if isinstance(raw_items, _py_list) else []
    reasons = it.get("reasons")
    if not (reasons is not None and isinstance(reasons, (_py_list, dict))):
        reasons = {}
    return {
        "ver": SCHEMA_VERSION,
        "ts": _js_iso(ts_ms),
        "tsMs": ts_ms,
        "tz": f"{sign}{pad(abs_off // 60)}:{pad(abs_off % 60)}",
        "trigger": "manual" if it.get("trigger") == "manual" else "tick",
        "deleted": _num_or0(it.get("deleted")),
        "pending": _num_or0(it.get("pending")),
        "absent": _num_or0(it.get("absent")),
        "unresolved": _num_or0(it.get("unresolved")),
        "failed": _num_or0(it.get("failed")),
        "auto_delete": it.get("auto_delete") is True,
        "reasons": reasons,
        "items": items,
    }


makeRun = make_run

__all__ = [
    "SCHEMA_VERSION",
    "FILE_NAME",
    "MAX_RUNS",
    "MAX_ITEMS",
    "runs_path",
    "runsPath",
    "read_all",
    "readAll",
    "append",
    "compact",
    "list",
    "summary",
    "report",
    "make_run",
    "makeRun",
]
