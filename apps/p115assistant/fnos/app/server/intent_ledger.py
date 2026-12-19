"""删除意图台账（移植自 intent-ledger.js，strm_delete_intents.json）。

这里没有任何 115 调用，也没有 fs.unlink。只记录「用户删了哪个 .strm」。
每次 record/mark 都先落盘成功再返回；保留期与最大条数先到者生效，只淘汰终态。
"""

from __future__ import annotations

import errno as _errno
import json
import math
import os
import time

SCHEMA = 1
STATE_PENDING = "pending"
STATE_DELETED = "deleted"
STATE_ABSENT = "absent"
STATE_UNRESOLVED = "unresolved"
STATE_FAILED = "failed"
TERMINAL_STATES = {STATE_DELETED, STATE_ABSENT, STATE_UNRESOLVED, STATE_FAILED}
DEFAULT_RETENTION_DAYS = 90
DEFAULT_MAX_ENTRIES = 500
MAX_ENTRIES_CAP = 20000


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


def _str(v) -> str:
    """JS: value == null ? "" : String(value)。"""
    if v is None:
        return ""
    return _js_str(v)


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


class DeleteIntentLedger:
    def __init__(self, options=None, **kwargs):
        opts = _options(options, kwargs)
        data_dir = opts.get("dataDir", opts.get("data_dir"))
        self._dir = data_dir if _js_truthy(data_dir) else None
        self._file = os.path.join(self._dir, "strm_delete_intents.json") if self._dir else None
        now_fn = opts.get("now")
        self._now = now_fn if callable(now_fn) else (lambda: int(time.time() * 1000))
        ret = opts.get("retentionDays", opts.get("retention_days"))
        self._retentionDays = int_or(ret, DEFAULT_RETENTION_DAYS)
        max_e = opts.get("maxEntries", opts.get("max_entries"))
        self._maxEntries = min(MAX_ENTRIES_CAP, int_or(max_e, DEFAULT_MAX_ENTRIES))
        self._data = None
        self._loadError = ""
        self._writeError = ""

    # ── 持久化 ──

    def _blank(self):
        return {"schema": SCHEMA, "updated_at": 0, "baseline_at": 0, "entries": {}}

    def _load(self):
        if self._data is not None:
            return self._data
        self._data = self._blank()
        self._loadError = ""
        if not self._file:
            return self._data
        try:
            with open(self._file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except Exception as err:
            if _err_code(err) != "ENOENT":
                self._loadError = _str(_err_msg(err))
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
                    "baseline_at": int_or(parsed.get("baseline_at"), 0),
                    "entries": entries,
                }
        except Exception as err:
            # 文件损坏：不静默清空（用户证据不能丢），改名留档后从空台账继续。
            self._loadError = _str(_err_msg(err))
            try:
                os.replace(self._file, f"{self._file}.corrupt-{_str(self._now())}")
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
            self._writeError = ""
            return True
        except Exception as err:
            self._writeError = _str(_err_msg(err))
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise RuntimeError(f"删除记录写入失败：{self._writeError}")

    # ── 读 ──

    @staticmethod
    def key(file_path=None, **kwargs) -> str:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        text = _str(file_path).strip()
        if not text:
            return ""
        try:
            return os.path.abspath(text)
        except Exception:
            return text

    def get(self, file_path=None, **kwargs):
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = DeleteIntentLedger.key(file_path)
        if not key:
            return None
        entry = self._load()["entries"].get(key)
        if entry is not None and isinstance(entry, (dict, list)):
            return entry
        return None

    def blocking(self, file_path=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        entry = self.get(file_path)
        if entry is None:
            return False
        if isinstance(entry, dict):
            return entry.get("state") != STATE_DELETED
        return True

    def list(self, filter=None, **kwargs):
        if filter is None and "filterOpts" in kwargs:
            filter = kwargs["filterOpts"]
        opts = _options(filter, {})
        entries = []
        for entry in self._load()["entries"].values():
            if entry is None or not isinstance(entry, (dict, list)):
                continue
            state = entry.get("state") if isinstance(entry, dict) else None
            source = entry.get("source") if isinstance(entry, dict) else None
            opt_state = opts.get("state")
            if _js_truthy(opt_state) and state != opt_state:
                continue
            opt_source = opts.get("source")
            if _js_truthy(opt_source) and source != opt_source:
                continue
            entries.append(entry)
        entries.sort(
            key=lambda e: int_or(e.get("recorded_at") if isinstance(e, dict) else None, 0),
            reverse=True,
        )
        limit = opts.get("limit")
        if _js_truthy(limit):
            n = _js_number(limit)
            if isinstance(n, float) and n != n:
                return []
            if n == float("inf"):
                end = len(entries)
            elif n == float("-inf"):
                end = 0
            else:
                end = max(0, int(n))
            return entries[:min(end, len(entries))]
        return entries

    def baseline_at(self):
        return int_or(self._load().get("baseline_at"), 0)

    baselineAt = baseline_at

    def stats(self):
        entries = list(self._load()["entries"].values())
        by_state = {
            "pending": 0,
            "deleted": 0,
            "absent": 0,
            "unresolved": 0,
            "failed": 0,
        }
        last_at = 0
        unresolved = 0
        for entry in entries:
            if entry is None or not isinstance(entry, dict):
                continue
            raw_state = entry.get("state")
            if (isinstance(raw_state, str) and raw_state in TERMINAL_STATES) or raw_state == STATE_PENDING:
                state = raw_state
            else:
                state = STATE_PENDING
            by_state[state] = (by_state.get(state) or 0) + 1
            last_at = max(last_at, int_or(entry.get("recorded_at"), 0))
            if state == STATE_UNRESOLVED:
                unresolved += 1
        return {
            "total": len(entries),
            "by_state": by_state,
            "unresolved": unresolved,
            "last_recorded_at": last_at,
            "baseline_at": self.baseline_at(),
            "retention_days": self._retentionDays,
            "max_entries": self._maxEntries,
            "load_error": self._loadError,
            "write_error": self._writeError,
        }

    # ── 写 ──

    def record(self, file_path=None, payload=None, options=None, **kwargs):
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = DeleteIntentLedger.key(file_path)
        if not key:
            raise RuntimeError("删除意图缺少路径")
        opts = _options(options, {})
        data = self._load()
        now = self._now()
        entries = data["entries"]
        previous = entries.get(key)
        p = payload if isinstance(payload, dict) else {}
        base = {
            "path": key,
            "mapping_id": _str(p.get("mapping_id")),
            "mapping_name": _str(p.get("mapping_name")),
            "name": _str(p.get("name")),
            "pickcode": _str(p.get("pickcode")),
            "cloud_dir": _str(p.get("cloud_dir")),
            "cloud_path": _str(p.get("cloud_path")),
            "source_cid": _str(p.get("source_cid")),
            "target_dir": _str(p.get("target_dir")),
        }
        created = False
        if previous is not None and isinstance(previous, dict):
            entry = previous
            raw_state = entry.get("state")
            terminal = isinstance(raw_state, str) and raw_state in TERMINAL_STATES
            for field, value in base.items():
                if _js_truthy(value):
                    entry[field] = value
                elif not _js_truthy(entry.get(field)):
                    entry[field] = value
            if terminal:
                entry["state"] = STATE_PENDING
                entry["attempts"] = 0
                entry["last_error"] = ""
                entry["outcome_at"] = 0
                entry["recorded_at"] = now
                created = True
            else:
                entry["state"] = entry.get("state") if _js_truthy(entry.get("state")) else STATE_PENDING
                entry["recorded_at"] = int_or(entry.get("recorded_at"), now)
            entry["updated_at"] = now
        else:
            entry = dict(base)
            entry.update({
                "recorded_at": now,
                "updated_at": now,
                "first_seen_missing_at": now,
                "source": _str(opts.get("source")) or "sync",
                "state": STATE_PENDING,
                "armed": False,
                "attempts": 0,
                "last_error": "",
                "outcome_at": 0,
                "reset_epoch": int_or(data.get("baseline_at"), 0),
            })
            entries[key] = entry
            created = True
        if _js_truthy(opts.get("source")):
            entry["source"] = _str(opts.get("source"))
        entry["armed"] = False  # P0 阶段恒 false：只记录，绝不执行
        self._save()
        self._prune_in_memory()
        return {"entry": entry, "created": created}

    def mark(self, file_path=None, state=None, extra=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = DeleteIntentLedger.key(file_path)
        if not key:
            return False
        data = self._load()
        entry = data["entries"].get(key)
        if entry is None or not isinstance(entry, dict):
            return False
        next_state = _str(state)
        if next_state:
            entry["state"] = next_state
        patch = extra if isinstance(extra, dict) else {}
        if patch.get("last_error") is not None:
            entry["last_error"] = _str(patch.get("last_error"))[:300]
        if patch.get("attempts") is not None:
            fallback = entry.get("attempts") if _js_truthy(entry.get("attempts")) else 0
            entry["attempts"] = int_or(patch.get("attempts"), fallback)
        if _js_truthy(patch.get("source")):
            entry["source"] = _str(patch.get("source"))
        # 1.6.12：过期降级时保留原始信息（审计时要能看出"这条是被降级的，不是网盘真的不存在"）
        if patch.get("expired_from_state") is not None:
            entry["expired_from_state"] = _str(patch.get("expired_from_state"))
        if patch.get("expired_from_attempts") is not None:
            entry["expired_from_attempts"] = int_or(patch.get("expired_from_attempts"), 0)
        cur_state = entry.get("state")
        if isinstance(cur_state, str) and cur_state in TERMINAL_STATES:
            entry["outcome_at"] = int_or(patch.get("outcome_at"), self._now())
            entry["armed"] = False
        entry["updated_at"] = self._now()
        try:
            self._save()
        except Exception:
            return False
        self._prune_in_memory()
        return True

    def revive(self, file_path=None, **kwargs) -> bool:
        if file_path is None and "filePath" in kwargs:
            file_path = kwargs["filePath"]
        key = DeleteIntentLedger.key(file_path)
        if not key:
            return True
        data = self._load()
        entries = data["entries"]
        if key not in entries:
            return True
        del entries[key]
        try:
            self._save()
            return True
        except Exception:
            return False

    def reset_baseline(self, reason=None):
        data = self._load()
        now = self._now()
        disarmed = 0
        for entry in list(data["entries"].values()):
            if not isinstance(entry, dict):
                continue
            if entry.get("armed") is not False:
                entry["armed"] = False
                disarmed += 1
            entry["reset_epoch"] = now
        data["baseline_at"] = now
        data["baseline_reason"] = _str(reason) or "reset"
        self._save()
        self._prune_in_memory()
        return {"baseline_at": now, "disarmed": disarmed}

    resetBaseline = reset_baseline

    def prune(self) -> int:
        removed = self._prune_in_memory()
        if removed > 0:
            try:
                self._save()
            except Exception:
                pass
        return removed

    def _prune_in_memory(self) -> int:
        data = self._load()
        now = self._now()
        cutoff = now - max(1, self._retentionDays) * 24 * 3600 * 1000
        entries = data["entries"]
        removed = 0
        for key, entry in list(entries.items()):
            if not isinstance(entry, dict):
                del entries[key]
                removed += 1
                continue
            raw_state = entry.get("state")
            if (
                isinstance(raw_state, str)
                and raw_state in TERMINAL_STATES
                and int_or(entry.get("outcome_at"), 0) > 0
                and int_or(entry.get("outcome_at"), 0) < cutoff
            ):
                del entries[key]
                removed += 1
                continue
            # P115-2：试过但一直没结果的 pending 也不该无界增长——超过保留期、没 armed 的软过期删掉
            if (
                raw_state == STATE_PENDING
                and entry.get("armed") is not True
                and int_or(entry.get("attempts"), 0) > 0
                and int_or(entry.get("recorded_at"), 0) > 0
                and int_or(entry.get("recorded_at"), 0) < cutoff
            ):
                del entries[key]
                removed += 1
        keys = list(entries.keys())
        if len(keys) > self._maxEntries:
            overflow = len(keys) - self._maxEntries
            removable = [
                k for k in keys
                if isinstance(entries.get(k), dict)
                and isinstance(entries[k].get("state"), str)
                and entries[k].get("state") in TERMINAL_STATES
            ]
            removable.sort(key=lambda k: int_or(entries[k].get("outcome_at"), 0))
            i = 0
            while i < overflow and i < len(removable):
                del entries[removable[i]]
                removed += 1
                i += 1
        return removed

    _pruneInMemory = _prune_in_memory


delete_intent_ledger = DeleteIntentLedger

__all__ = [
    "DeleteIntentLedger",
    "delete_intent_ledger",
    "SCHEMA",
    "STATE_PENDING",
    "STATE_DELETED",
    "STATE_ABSENT",
    "STATE_UNRESOLVED",
    "STATE_FAILED",
    "TERMINAL_STATES",
    "DEFAULT_RETENTION_DAYS",
    "DEFAULT_MAX_ENTRIES",
    "MAX_ENTRIES_CAP",
    "int_or",
    "intOr",
]
