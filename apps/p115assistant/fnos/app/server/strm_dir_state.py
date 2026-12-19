"""STRM 网盘目录状态（移植自 strm-dir-state.js）。

每个「网盘目录」记 uet、直接子项数、子项清单指纹。
只读写自有 JSON，不碰网盘、不删任何文件。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time

SCHEMA = 1
DEFAULT_WHEEL_MS = 24 * 3600 * 1000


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
    if isinstance(v, list):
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


def _strict_num_ne(a, b) -> bool:
    an = _js_number(a)
    bn = _js_number(b)
    a_nan = isinstance(an, float) and an != an
    b_nan = isinstance(bn, float) and bn != bn
    if a_nan or b_nan:
        return True
    return an != bn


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


def _opt(opts: dict, *names, default=None):
    for name in names:
        if name in opts:
            return opts[name]
    return default


def atomic_write(file: str, text: str) -> None:
    tmp = f"{file}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, file)


def read_json(file, dflt):
    try:
        with open(file, "r", encoding="utf-8") as fh:
            raw = fh.read()
        parsed = json.loads(raw)
        if parsed is not None and isinstance(parsed, (dict, list)):
            return parsed
        return dflt
    except Exception:
        return dflt


def _json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def fingerprint_of(items=None, nameOf=None, sizeOf=None, timeOf=None, **kwargs):
    """子项清单指纹：名字 + 大小 + uet，排序后拼接，不看 cid。"""
    if nameOf is None:
        nameOf = kwargs.get("name_of")
    if sizeOf is None:
        sizeOf = kwargs.get("size_of")
    if timeOf is None:
        timeOf = kwargs.get("time_of")
    rows = []
    for it in (items or []):
        rows.append(f"{_js_str(nameOf(it))}\u0000{_js_str(sizeOf(it))}\u0000{_js_str(timeOf(it))}")
    rows.sort(key=lambda x: x.encode("utf-16-be", "surrogatepass"))
    digest = hashlib.sha1("\u0001".join(rows).encode("utf-8")).hexdigest()
    return "sha1:" + digest


fingerprintOf = fingerprint_of


class StrmDirState:
    def __init__(self, options=None, **kwargs):
        opts = _options(options, kwargs)
        data_dir = _opt(opts, "dataDir", "data_dir")
        self._dir = data_dir if _js_truthy(data_dir) else None
        self._file = os.path.join(self._dir, "strm_dir_state.json") if self._dir else None
        now_fn = _opt(opts, "now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        wheel_opt = _opt(opts, "wheelMs", "wheel_ms")
        self._wheelOpt = wheel_opt
        self._wheelMs = max(60 * 1000, _num_or0(wheel_opt) or DEFAULT_WHEEL_MS)
        self._data = None
        self._saveTimer = None

    def _load(self):
        if self._data is not None:
            return self._data
        raw = read_json(self._file, {})
        if not isinstance(raw, dict):
            raw = {}
        self._data = {
            "schema": SCHEMA,
            "updated_at": _num_or0(raw.get("updated_at")),
            "last_full_at": _num_or0(raw.get("last_full_at")),
            "mappings": {},
        }
        mappings = raw.get("mappings")
        if not isinstance(mappings, dict):
            mappings = {}
        for mid, s in mappings.items():
            if not isinstance(s, dict):
                continue
            self._data["mappings"][mid] = dict(s)
        return self._data

    def _save(self) -> bool:
        if not self._file:
            return False
        try:
            d = self._load()
            d["updated_at"] = self._now()
            atomic_write(self._file, _json_dumps(d))
            return True
        except Exception:
            return False

    def _save_soon(self) -> None:
        if self._saveTimer is not None:
            return

        def fire():
            self._saveTimer = None
            self._save()

        timer = threading.Timer(0.3, fire)
        timer.daemon = True
        self._saveTimer = timer
        timer.start()

    _saveSoon = _save_soon

    def _wheel(self):
        if callable(self._wheelOpt):
            try:
                v = _js_number(self._wheelOpt())
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 60 * 1000:
                    return v
            except Exception:
                pass
            return DEFAULT_WHEEL_MS
        return self._wheelMs

    def should_enter(self, mapping_id=None, dir_key=None, uet=None, child_count=None, force=False, **kwargs) -> bool:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir_key is None and "dirKey" in kwargs:
            dir_key = kwargs["dirKey"]
        if child_count is None and "childCount" in kwargs:
            child_count = kwargs["childCount"]
        if force:
            return True
        d = self._load()
        mp = d["mappings"].get(_js_str(mapping_id))
        if not isinstance(mp, dict):
            mp = {}
        prev = mp.get(_js_str(dir_key))
        if not prev or not isinstance(prev, dict):
            return True
        if _strict_num_ne(prev.get("uet"), uet):
            return True
        if child_count is not None and _strict_num_ne(prev.get("childCount"), child_count):
            return True
        if self._now() - (_num_or0(prev.get("scannedAt")) or 0) > self._wheel():
            return True
        return False

    shouldEnter = should_enter

    def remember(self, mapping_id=None, dir_key=None, info=None, **kwargs) -> None:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir_key is None and "dirKey" in kwargs:
            dir_key = kwargs["dirKey"]
        d = self._load()
        mid = _js_str(mapping_id)
        if mid not in d["mappings"]:
            d["mappings"][mid] = {}
        info_d = info if isinstance(info, dict) else {}
        d["mappings"][mid][_js_str(dir_key)] = {
            "uet": _num_or0(info_d.get("uet")),
            "childCount": _num_or0(info_d.get("childCount")),
            "fingerprint": _or_empty(info_d.get("fingerprint")),
            "scannedAt": self._now(),
        }
        self._save_soon()

    def fingerprint_of_prev(self, mapping_id=None, dir_key=None, **kwargs) -> str:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir_key is None and "dirKey" in kwargs:
            dir_key = kwargs["dirKey"]
        d = self._load()
        mp = d["mappings"].get(_js_str(mapping_id))
        if not isinstance(mp, dict):
            mp = {}
        prev = mp.get(_js_str(dir_key))
        if not prev or not isinstance(prev, dict):
            return ""
        return _or_empty(prev.get("fingerprint"))

    fingerprintOfPrev = fingerprint_of_prev

    def mark_full(self, ts=None) -> None:
        d = self._load()
        v = _num_or0(ts)
        d["last_full_at"] = v if _js_truthy(v) else self._now()
        self._save_soon()

    markFull = mark_full

    def last_full_at(self):
        return _num_or0(self._load().get("last_full_at"))

    lastFullAt = last_full_at

    def stats(self, mapping_id=None, **kwargs):
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        d = self._load()
        mp = d["mappings"].get(_js_str(mapping_id))
        if not isinstance(mp, dict):
            mp = {}
        return {"dirs": len(mp), "lastFullAt": _num_or0(d.get("last_full_at"))}

    def flush(self) -> bool:
        if self._saveTimer is not None:
            self._saveTimer.cancel()
            self._saveTimer = None
        return self._save()


strm_dir_state = StrmDirState
atomicWrite = atomic_write
readJson = read_json

__all__ = [
    "StrmDirState",
    "strm_dir_state",
    "SCHEMA",
    "DEFAULT_WHEEL_MS",
    "fingerprint_of",
    "fingerprintOf",
    "atomic_write",
    "atomicWrite",
    "read_json",
    "readJson",
]
