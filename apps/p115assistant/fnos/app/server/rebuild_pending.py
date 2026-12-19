"""「待重建」标记（移植自 rebuild-pending.js，strm_rebuild_pending.json）。

边界：本模块只读写自有 JSON，不碰网盘、不删任何文件。
"""

from __future__ import annotations

import json
import math
import os
import time

SCHEMA = 1
DEFAULT_TTL_MS = 24 * 3600 * 1000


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


def _parse_int(value) -> int | None:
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


def int_or(value, fallback):
    parsed = _parse_int(value)
    return parsed if parsed is not None else fallback


intOr = int_or


def key_of(file_path=None, **kwargs) -> str:
    if file_path is None and "filePath" in kwargs:
        file_path = kwargs["filePath"]
    text = "" if file_path is None else _js_str(file_path).strip()
    if not text:
        return ""
    try:
        return os.path.abspath(text)
    except Exception:
        return text


keyOf = key_of


def _err_code(err):
    import errno as _errno

    if isinstance(err, OSError) and err.errno is not None:
        return _errno.errorcode.get(err.errno)
    return None


def _err_msg(err) -> str:
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if _js_truthy(msg):
        return _js_str(msg)
    return _js_str(err)


def _json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class RebuildPending:
    def __init__(self, options=None, **kwargs):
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

        def opt(*names, default=None):
            for n in names:
                if n in opts:
                    return opts[n]
            return default

        data_dir = opt("dataDir", "data_dir")
        self._dir = data_dir if _js_truthy(data_dir) else None
        self._file = os.path.join(self._dir, "strm_rebuild_pending.json") if self._dir else None
        now_fn = opt("now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        self._ttlMs = max(60 * 1000, int_or(opt("ttlMs", "ttl_ms"), DEFAULT_TTL_MS))
        self._data = None
        self._loadError = ""

    def _load(self):
        if self._data is not None:
            return self._data
        self._data = {"schema": SCHEMA, "updated_at": 0, "entries": {}}
        if not self._file:
            return self._data
        try:
            with open(self._file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except Exception as err:
            if _err_code(err) != "ENOENT":
                self._loadError = _err_msg(err)
            return self._data
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                entries = parsed.get("entries")
                if not isinstance(entries, dict):
                    entries = {}
                self._data = {
                    "schema": SCHEMA,
                    "updated_at": int_or(parsed.get("updated_at"), 0),
                    "entries": entries,
                }
        except Exception as err:
            self._loadError = _err_msg(err)
            try:
                os.replace(self._file, self._file + ".corrupt-" + _js_str(self._now()))
            except Exception:
                pass
        return self._data

    def _save(self) -> bool:
        if not self._file:
            return True
        data = self._load()
        data["schema"] = SCHEMA
        data["updated_at"] = self._now()
        tmp = f"{self._file}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(_json_dumps(data))
            os.replace(tmp, self._file)
            return True
        except Exception as err:
            self._loadError = _err_msg(err)
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise RuntimeError("待重建标记写入失败：" + self._loadError)

    def add(self, paths, reason=None) -> int:
        lst = paths if isinstance(paths, list) else [paths]
        data = self._load()
        now = self._now()
        added = 0
        reason_text = _js_str(reason) if _js_truthy(reason) else "dismiss"
        for item in lst:
            key = key_of(item)
            if not key:
                continue
            data["entries"][key] = {
                "at": now,
                "expires_at": now + self._ttlMs,
                "reason": reason_text,
            }
            added += 1
        if added > 0:
            self._save()
        return added

    def has(self, file_path=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = key_of(file_path)
        if not key:
            return False
        data = self._load()
        entry = data["entries"].get(key)
        if not isinstance(entry, dict):
            return False
        expires = int_or(entry.get("expires_at"), 0)
        if expires > 0 and expires <= self._now():
            del data["entries"][key]
            try:
                self._save()
            except Exception:
                pass
            return False
        return True

    def clear(self, file_path=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = key_of(file_path)
        if not key:
            return False
        data = self._load()
        if key not in data["entries"]:
            return False
        del data["entries"][key]
        try:
            self._save()
        except Exception:
            return False
        return True

    def list(self):
        data = self._load()
        now = self._now()
        out = []
        for key, entry in data["entries"].items():
            if not isinstance(entry, dict):
                continue
            expires = int_or(entry.get("expires_at"), 0)
            if expires > 0 and expires <= now:
                continue
            out.append({
                "path": key,
                "at": int_or(entry.get("at"), 0),
                "expires_at": expires,
                "reason": _or_empty(entry.get("reason")),
            })
        out.sort(key=lambda r: r["at"], reverse=True)
        return out

    def prune(self) -> int:
        data = self._load()
        now = self._now()
        removed = 0
        for key, entry in list(data["entries"].items()):
            if not isinstance(entry, dict):
                del data["entries"][key]
                removed += 1
                continue
            expires = int_or(entry.get("expires_at"), 0)
            if expires > 0 and expires <= now:
                del data["entries"][key]
                removed += 1
        if removed > 0:
            try:
                self._save()
            except Exception:
                pass
        return removed


rebuild_pending = RebuildPending

__all__ = [
    "RebuildPending",
    "rebuild_pending",
    "SCHEMA",
    "DEFAULT_TTL_MS",
    "int_or",
    "intOr",
    "key_of",
    "keyOf",
]
