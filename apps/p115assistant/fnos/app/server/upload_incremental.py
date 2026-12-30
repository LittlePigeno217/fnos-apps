"""上传侧增量状态（移植自 upload-incremental.js）。

两个职责，都只碰自有 JSON，不碰网盘、不删任何文件：

 1) 脏集合（upload_dirty.json）——「哪些文件还没传成功」。
 2) 目录状态（upload_dir_state.json）——「哪些目录自上次扫描后没变」。

与 JS 保持相同文件名、字段名、默认值、原子写（tmp+rename）与错误容忍行为。
"""

from __future__ import annotations

import json
import math
import os
import threading
import time

SCHEMA = 1
DEFAULT_WHEEL_MS = 6 * 3600 * 1000  # 目录级「深扫」周期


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
        return 0  # JS Number(null)=0；Number(undefined)=NaN，但在 ||0 语义下结果相同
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


def _err_msg(err) -> str:
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if _js_truthy(msg):
        return _js_str(msg)
    return _js_str(err)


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


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return default


class UploadDirty:
    def __init__(self, options=None, **kwargs):
        opts = _options(options, kwargs)
        data_dir = _opt(opts, "dataDir", "data_dir")
        self._dir = data_dir if _js_truthy(data_dir) else None
        self._file = os.path.join(self._dir, "upload_dirty.json") if self._dir else None
        now_fn = _opt(opts, "now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        self._data = None
        self._saveTimer = None
        self._saveError = ""

    def _load(self):
        if self._data is not None:
            return self._data
        raw = read_json(self._file, {})
        if not isinstance(raw, dict):
            raw = {}
        self._data = {
            "schema": SCHEMA,
            "updated_at": _num_or0(_field(raw, "updated_at")),
            "files": {},
        }
        files = _field(raw, "files")
        if not isinstance(files, dict):
            files = {}
        for p, info in files.items():
            if not isinstance(info, dict):
                continue
            self._data["files"][p] = {
                "size": _num_or0(_field(info, "size")),
                "mtimeMs": _num_or0(_field(info, "mtimeMs")),
                "mappingId": _or_empty(_field(info, "mappingId")),
                "targetCid": _or_empty(_field(info, "targetCid")),
                "reason": _or_empty(_field(info, "reason")),
                "attempts": _num_or0(_field(info, "attempts")),
                "lastError": _or_empty(_field(info, "lastError")),
                "at": _num_or0(_field(info, "at")),
            }
        return self._data

    def _save(self) -> bool:
        if not self._file:
            return False
        try:
            d = self._load()
            d["updated_at"] = self._now()
            atomic_write(self._file, _json_dumps(d))
            self._saveError = ""
            return True
        except Exception as err:
            self._saveError = _err_msg(err)
            return False

    def _save_soon(self) -> None:
        if self._saveTimer is not None:
            return

        def fire():
            self._saveTimer = None
            self._save()

        timer = threading.Timer(0.2, fire)
        timer.daemon = True
        self._saveTimer = timer
        timer.start()

    # 兼容 JS 方法名
    _saveSoon = _save_soon

    def add(self, file_path=None, info=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = _or_empty(file_path)
        if not key:
            return False
        d = self._load()
        prev = d["files"].get(key)
        if not isinstance(prev, dict):
            prev = {}
        info_d = info if isinstance(info, dict) else {}

        size_v = info_d.get("size")
        if size_v is None:
            size_v = prev.get("size")
        mtime_v = info_d.get("mtimeMs")
        if mtime_v is None:
            mtime_v = prev.get("mtimeMs")

        def pick(*vals):
            for v in vals:
                if _js_truthy(v):
                    return _js_str(v)
            return ""

        mapping_id = pick(info_d.get("mappingId"), prev.get("mappingId"))
        target_cid = pick(info_d.get("targetCid"), prev.get("targetCid"))
        reason = pick(info_d.get("reason"), prev.get("reason"))

        d["files"][key] = {
            "size": _num_or0(size_v),
            "mtimeMs": _num_or0(mtime_v),
            "mappingId": mapping_id,
            "targetCid": target_cid,
            "reason": reason,
            "attempts": _num_or0(prev.get("attempts")),
            "lastError": _or_empty(prev.get("lastError")),
            "at": self._now(),
        }
        self._save_soon()
        return True

    def remove(self, file_path=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        d = self._load()
        key = _or_empty(file_path)
        if key not in d["files"]:
            return False
        if not _js_truthy(d["files"].get(key)):
            return False
        del d["files"][key]
        self._save_soon()
        return True

    def mark_attempt(self, file_path=None, err=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        d = self._load()
        entry = d["files"].get(_or_empty(file_path))
        if not entry:
            return False
        entry["attempts"] = _num_or0(entry.get("attempts")) + 1
        if err is not None and _js_truthy(err):
            msg = getattr(err, "message", None)
            if not _js_truthy(msg) and isinstance(err, dict):
                msg = err.get("message")
            if not _js_truthy(msg):
                msg = err
            text = _js_str(msg)
        else:
            text = ""
        entry["lastError"] = text[:300]
        entry["at"] = self._now()
        self._save_soon()
        return True

    markAttempt = mark_attempt

    def list(self, mapping_id=None, **kwargs):
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        d = self._load()
        out = []
        for p, info in d["files"].items():
            if _js_truthy(mapping_id) and _or_empty(_field(info, "mappingId")) != _js_str(mapping_id):
                continue
            row = {"path": p}
            if isinstance(info, dict):
                row.update(info)
            out.append(row)
        return out

    def mapping_ids(self):
        d = self._load()
        seen = set()
        out = []
        for info in d["files"].values():
            if isinstance(info, dict) and _js_truthy(info.get("mappingId")):
                mid = _js_str(info.get("mappingId"))
                if mid not in seen:
                    seen.add(mid)
                    out.append(mid)
        return out

    mappingIds = mapping_ids

    def prune_missing(self):
        """移除本地文件已不存在的脏记录，返回被移除的路径列表。"""
        d = self._load()
        removed = []
        for key in list(d["files"].keys()):
            try:
                exists = os.path.exists(key)
            except Exception:
                exists = False
            if not exists:
                del d["files"][key]
                removed.append(key)
        if removed:
            self.flush()
        return removed

    pruneMissing = prune_missing

    def stats(self):
        d = self._load()
        entries = list(d["files"].values())
        return {
            "total": len(entries),
            "withError": len([x for x in entries if isinstance(x, dict) and _js_number(x.get("attempts")) > 0]),
            "saveError": self._saveError,
        }

    def flush(self) -> bool:
        if self._saveTimer is not None:
            self._saveTimer.cancel()
            self._saveTimer = None
        return self._save()


class UploadDirState:
    def __init__(self, options=None, **kwargs):
        opts = _options(options, kwargs)
        data_dir = _opt(opts, "dataDir", "data_dir")
        self._dir = data_dir if _js_truthy(data_dir) else None
        self._file = os.path.join(self._dir, "upload_dir_state.json") if self._dir else None
        now_fn = _opt(opts, "now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        wheel = _opt(opts, "wheelMs", "wheel_ms")
        self._wheelMs = max(60 * 1000, _num_or0(wheel) or DEFAULT_WHEEL_MS)
        self._data = None

    def _load(self):
        if self._data is not None:
            return self._data
        raw = read_json(self._file, {})
        if not isinstance(raw, dict):
            raw = {}
        self._data = {
            "schema": SCHEMA,
            "updated_at": _num_or0(_field(raw, "updated_at")),
            "mappings": {},
        }
        mappings = _field(raw, "mappings")
        if not isinstance(mappings, dict):
            mappings = {}
        for mid, s in mappings.items():
            if not isinstance(s, dict):
                continue
            dirs = s.get("dirs")
            if not isinstance(dirs, dict):
                dirs = {}
            self._data["mappings"][mid] = {"dirs": dict(dirs)}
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

    def can_skip(self, mapping_id=None, dir=None, stat=None, **kwargs) -> bool:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir is None and "dirKey" in kwargs:
            dir = kwargs["dirKey"]
        d = self._load()
        state = d["mappings"].get(_js_str(mapping_id))
        if not state:
            return False
        entry = state["dirs"].get(_js_str(dir))
        if not entry or not isinstance(entry, dict):
            return False
        stat_mtime = _field(stat, "mtimeMs")
        if _strict_num_ne(entry.get("mtimeMs"), stat_mtime):
            return False
        stat_child = _field(stat, "childCount")
        if _strict_num_ne(entry.get("count"), stat_child):
            return False
        if self._now() - (_num_or0(entry.get("checkedAt")) or 0) > self._wheelMs:
            return False
        return True

    canSkip = can_skip

    def remember(self, mapping_id=None, dir=None, info=None, **kwargs) -> bool:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir is None and "dirKey" in kwargs:
            dir = kwargs["dirKey"]
        d = self._load()
        mid = _js_str(mapping_id)
        if mid not in d["mappings"]:
            d["mappings"][mid] = {"dirs": {}}
        info_d = info if isinstance(info, dict) else {}
        count_v = info_d.get("count")
        if count_v is None:
            count_v = info_d.get("childCount")
        d["mappings"][mid]["dirs"][_js_str(dir)] = {
            "mtimeMs": _num_or0(info_d.get("mtimeMs")),
            "count": _num_or0(count_v),
            "checkedAt": self._now(),
        }
        return True

    def forget(self, mapping_id=None, dir=None, **kwargs) -> bool:
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        if dir is None and "dirKey" in kwargs:
            dir = kwargs["dirKey"]
        d = self._load()
        state = d["mappings"].get(_js_str(mapping_id))
        if not state:
            return False
        key = _js_str(dir)
        if key not in state["dirs"]:
            return False
        if not _js_truthy(state["dirs"].get(key)):
            return False
        del state["dirs"][key]
        return True

    def flush(self) -> bool:
        return self._save()

    def stats(self, mapping_id=None, **kwargs):
        if mapping_id is None and "mappingId" in kwargs:
            mapping_id = kwargs["mappingId"]
        d = self._load()
        state = d["mappings"].get(_js_str(mapping_id))
        return {"dirs": len(state["dirs"]) if state else 0}


# snake_case 类名别名
upload_dirty = UploadDirty
upload_dir_state = UploadDirState
uploadDirState = UploadDirState
atomicWrite = atomic_write
readJson = read_json

__all__ = [
    "UploadDirty",
    "UploadDirState",
    "upload_dirty",
    "upload_dir_state",
    "SCHEMA",
    "DEFAULT_WHEEL_MS",
    "atomic_write",
    "atomicWrite",
    "read_json",
    "readJson",
]
