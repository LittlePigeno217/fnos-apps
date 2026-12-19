"""重传事务记录（移植自 retransfer-journal.js）。

只负责把「正在做的重传」落盘，供重启后对账。
原子写（tmp + fsync + rename）；终态保留 7 天；上限 500 条，进行中的事务永不淘汰。
"""

from __future__ import annotations

import errno as _errno
import json
import os
import time
from datetime import datetime, timezone

FILE_NAME = "retransfer_journal.json"
TERMINAL_STATES = {"done", "failed", "aborted"}
OPEN_STATES = {"begin", "deleting", "uploading", "uploaded", "committed", "committed_pending"}
DEFAULT_RETENTION_MS = 7 * 24 * 60 * 60 * 1000
MAX_ENTRIES = 500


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


def _err_code(err):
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


def _js_iso(ts_ms) -> str:
    ms = int(_js_number(ts_ms))
    sec, rem_ms = divmod(ms, 1000)
    dt = datetime.fromtimestamp(sec, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{rem_ms:03d}Z"


def _first_truthy_time(e: dict):
    for key in ("finished_at", "updated_at", "created_at"):
        v = e.get(key)
        if _js_truthy(v):
            return v
    return 0


def _write_all(fd, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if n <= 0:
            break
        view = view[n:]


def _deep_copy(obj):
    return json.loads(json.dumps(obj, ensure_ascii=False))


class RetransferJournal:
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

        d = opt("dir")
        self._dir = _js_str(d) if _js_truthy(d) else "."
        self._file = os.path.normpath(os.path.join(self._dir, FILE_NAME))
        ret = _js_number(opt("retentionMs", "retention_ms"))
        self._retentionMs = ret if ret > 0 else DEFAULT_RETENTION_MS
        now_fn = opt("now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        self._entries = None
        self._loadError = ""

    def file_path(self) -> str:
        return self._file

    filePath = file_path

    def _ensure(self):
        if self._entries is not None:
            return self._entries
        self._entries = {}
        try:
            with open(self._file, "r", encoding="utf-8") as fh:
                raw = fh.read()
            data = json.loads(raw)
            nested = None
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                nested = data["entries"]
            if nested is not None:
                self._entries = nested
            elif isinstance(data, (dict, list)):
                self._entries = data if isinstance(data, dict) else {}
            else:
                self._entries = {}
        except Exception as err:
            if _err_code(err) != "ENOENT":
                self._loadError = _err_msg(err)
        self._prune()
        return self._entries

    def _prune(self) -> bool:
        now = self._now()
        changed = False
        for key in list(self._entries.keys()):
            e = self._entries.get(key)
            if not isinstance(e, dict):
                state = ""
            else:
                state = _or_empty(e.get("state"))
            if state in OPEN_STATES:
                continue
            at = _num_or0(_first_truthy_time(e) if isinstance(e, dict) else 0)
            if not at or now - at > self._retentionMs:
                del self._entries[key]
                changed = True
        keys = list(self._entries.keys())
        if len(keys) > MAX_ENTRIES:
            removable = []
            for k in keys:
                e = self._entries.get(k)
                st = _js_str(e.get("state")) if isinstance(e, dict) else "null"
                if st not in OPEN_STATES:
                    removable.append(k)
            removable.sort(
                key=lambda k: _num_or0(
                    _first_truthy_time(self._entries[k])
                    if isinstance(self._entries.get(k), dict)
                    else 0
                )
            )
            overflow = len(keys) - MAX_ENTRIES
            for key in removable[:overflow]:
                del self._entries[key]
            changed = True
        return changed

    def _save(self) -> bool:
        data = {
            "schema": 1,
            "saved_at": _js_iso(self._now()),
            "entries": self._entries,
        }
        body = json.dumps(data, ensure_ascii=False, indent=2)
        tmp = self._file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            _write_all(fd, body.encode("utf-8"))
            try:
                os.fsync(fd)
            except OSError:
                pass
        finally:
            os.close(fd)
        os.replace(tmp, self._file)
        return True

    def _load_if_present(self):
        try:
            with open(self._file, "r", encoding="utf-8") as fh:
                raw = fh.read()
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return data["entries"]
            return {}
        except Exception:
            return None

    _loadIfPresent = _load_if_present

    def begin(self, id=None, payload=None, **kwargs):
        if id is None and "transactionId" in kwargs:
            id = kwargs["transactionId"]
        entries = self._ensure()
        key = _or_empty(id)
        if not key:
            raise RuntimeError("事务 ID 不能为空")
        if key in entries and _js_truthy(entries.get(key)):
            return {"ok": True, "id": key, "created": False, "entry": entries.get(key)}
        now = self._now()
        entry = dict(payload) if isinstance(payload, dict) else {}
        entry.update({
            "id": key,
            "state": "begin",
            "created_at": now,
            "updated_at": now,
            "attempts": 0,
        })
        entries[key] = entry
        self._save()
        return {"ok": True, "id": key, "created": True, "entry": entries[key]}

    def update(self, id=None, state=None, patch=None, **kwargs):
        entries = self._ensure()
        key = _or_empty(id)
        entry = entries.get(key)
        if not _js_truthy(entry):
            return {"ok": False, "reason": "not_found"}
        if isinstance(entry, dict):
            cur_state = entry.get("state")
            if _js_str(cur_state) in TERMINAL_STATES and cur_state != state:
                return {"ok": False, "reason": "already_terminal", "entry": entry}
            entry["state"] = _js_str(state) if _js_truthy(state) else entry.get("state")
            if isinstance(patch, dict):
                entry.update(patch)
            entry["updated_at"] = self._now()
            if entry.get("state") in TERMINAL_STATES:
                entry["finished_at"] = entry["updated_at"]
            self._save()
            return {"ok": True, "entry": entry}
        return {"ok": False, "reason": "not_found"}

    def stage(self, id=None, patch=None, **kwargs):
        entries = self._ensure()
        entry = entries.get(_or_empty(id))
        if not _js_truthy(entry):
            return {"ok": False, "reason": "not_found"}
        if not isinstance(entry, dict):
            return {"ok": False, "reason": "not_found"}
        if _js_str(entry.get("state")) in TERMINAL_STATES:
            return {"ok": False, "reason": "already_terminal"}
        if isinstance(patch, dict):
            entry.update(patch)
        entry["updated_at"] = self._now()
        if isinstance(patch, dict) and _js_truthy(patch.get("state")):
            entry["state"] = _js_str(patch.get("state"))
        self._save()
        return {"ok": True, "entry": entry}

    def commit(self, id=None, patch=None, **kwargs):
        if patch is None and "patchData" in kwargs:
            patch = kwargs["patchData"]
        return self.update(id, "committed", patch)

    def finish(self, id=None, patch=None, **kwargs):
        if patch is None and "patchData" in kwargs:
            patch = kwargs["patchData"]
        return self.update(id, "done", patch)

    def abort(self, id=None, reason=None, **kwargs):
        return self.update(id, "aborted", {"reason": _or_empty(reason)})

    def fail(self, id=None, reason=None, **kwargs):
        return self.update(id, "failed", {"reason": _or_empty(reason)})

    def get(self, id=None, **kwargs):
        entries = self._ensure()
        entry = entries.get(_or_empty(id))
        if not _js_truthy(entry):
            return None
        return _deep_copy(entry)

    def list(self, filter=None, **kwargs):
        if filter is None and "filterOpts" in kwargs:
            filter = kwargs["filterOpts"]
        entries = self._ensure()
        f = filter if isinstance(filter, dict) else {}
        only_open = f.get("open") is True
        lim_n = _js_number(f.get("limit"))
        limit = lim_n if lim_n > 0 else 0
        out = [_deep_copy(entries[k]) for k in entries]
        if only_open:
            out = [
                e for e in out
                if _js_str(e.get("state") if isinstance(e, dict) else None) in OPEN_STATES
            ]
        out.sort(
            key=lambda e: _num_or0(e.get("updated_at") if isinstance(e, dict) else 0),
            reverse=True,
        )
        return out[:int(limit)] if limit > 0 else out

    def transient(self, id=None, **kwargs):
        entries = self._ensure()
        if id is not None and _js_str(id) != "":
            entry = entries.get(_js_str(id))
            if not isinstance(entry, dict):
                return False
            return _js_str(entry.get("state")) in OPEN_STATES
        for k in entries:
            e = entries[k]
            st = _js_str(e.get("state")) if isinstance(e, dict) else "null"
            if st in OPEN_STATES:
                return True
        return False

    def stats(self):
        entries = self._ensure()
        keys = list(entries.keys())
        by_state = {}
        open_count = 0
        for k in keys:
            e = entries[k]
            s = _or_empty(e.get("state")) if isinstance(e, dict) else ""
            by_state[s] = (by_state.get(s) or 0) + 1
            if s in OPEN_STATES:
                open_count += 1
        return {
            "total": len(keys),
            "open": open_count,
            "byState": by_state,
            "load_error": self._loadError,
        }


retransfer_journal = RetransferJournal

__all__ = [
    "RetransferJournal",
    "retransfer_journal",
    "FILE_NAME",
    "TERMINAL_STATES",
    "OPEN_STATES",
    "DEFAULT_RETENTION_MS",
    "MAX_ENTRIES",
]
