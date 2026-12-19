"""热更后自动清理（移植自 cleanup.js）。

只删备份与明确遗留，绝不碰数据文件。
保护策略：白名单目录 + 白名单文件名，逐条判断；任何不在白名单里的一律不动。
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

KEEP_PATCH_BACKUPS = 5
KEEP_MANUAL_BACKUPS = 3
MIN_INTERVAL_MS = 30 * 60 * 1000  # 至少间隔 30 分钟，避免重启风暴里反复扫盘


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


def _is_finite_number(v) -> bool:
    return (
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
    )


def _err_msg(err) -> str:
    if err is None:
        return ""
    msg = getattr(err, "message", None)
    if _js_truthy(msg):
        return _js_str(msg)
    return _js_str(err)


def _iso_now() -> str:
    dt = datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _to_fixed(v, digits: int) -> str:
    try:
        d = Decimal(v)
        q = Decimal(1).scaleb(-digits)
        r = d.quantize(q, rounding=ROUND_HALF_UP)
        return f"{r:.{digits}f}"
    except Exception:
        return _js_str(v)


def _trunc_int(v) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        if v != v:
            return 0
        if v == float("inf"):
            return 2**63 - 1
        if v == float("-inf"):
            return -(2**63)
        return int(v)
    return int(v)


def _slice_from(rows, start):
    idx = _trunc_int(start)
    if idx < 0:
        actual = max(len(rows) + idx, 0)
    else:
        actual = min(idx, len(rows))
    return rows[actual:]


def dir_size(p) -> int:
    total = 0
    stack = [p]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except Exception:
            continue
        for e in entries:
            full = os.path.join(cur, e.name)
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(full)
                else:
                    total += os.stat(full, follow_symlinks=True).st_size
            except Exception:
                pass
    return total


dirSize = dir_size


def list_by_mtime(dir):
    try:
        with os.scandir(dir) as it:
            entries = list(it)
    except Exception:
        return []
    rows = []
    for e in entries:
        full = os.path.join(dir, e.name)
        mtime_ms = 0
        try:
            mtime_ms = os.stat(full, follow_symlinks=True).st_mtime_ns / 1_000_000.0
        except Exception:
            pass
        rows.append({
            "name": e.name,
            "full": full,
            "mtimeMs": mtime_ms,
            "isDir": e.is_dir(follow_symlinks=False),
        })
    rows.sort(key=lambda a: a["mtimeMs"], reverse=True)
    return rows


listByMtime = list_by_mtime


def is_backup_entry(data_dir, full_path) -> bool:
    parent = os.path.dirname(os.path.abspath(full_path))
    allowed = [
        os.path.abspath(os.path.join(data_dir, "patches", "backup")),
        os.path.abspath(os.path.join(data_dir, "manual-backup")),
    ]
    return parent in allowed


isBackupEntry = is_backup_entry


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


def _opt(opts, *names, default=None):
    for n in names:
        if n in opts:
            return opts[n]
    return default


def run_cleanup(options=None, **kwargs):
    opts = _options(options, kwargs)
    dd = _opt(opts, "dataDir", "data_dir")
    data_dir = _js_str(dd) if _js_truthy(dd) else ""
    kp = _opt(opts, "keepPatchBackups", "keep_patch_backups")
    km = _opt(opts, "keepManualBackups", "keep_manual_backups")
    keep_patch = kp if _is_finite_number(kp) else KEEP_PATCH_BACKUPS
    keep_manual = km if _is_finite_number(km) else KEEP_MANUAL_BACKUPS
    log_fn = _opt(opts, "log", "logger")
    logger = log_fn if callable(log_fn) else (lambda *_args, **_kw: None)
    summary = {"removed": [], "failures": [], "freedBytes": 0, "manifest": ""}
    if not data_dir or not os.path.exists(data_dir):
        return summary

    targets = []

    # ① 两个备份目录：保留最新 N 份
    for dir_name, keep in (("patches/backup", keep_patch), ("manual-backup", keep_manual)):
        d = os.path.join(data_dir, dir_name)
        rows = list_by_mtime(d)
        targets.extend(_slice_from(rows, keep))

    # ② 明确遗留文件（只认这几个名字）
    for rel in ("info.log", "p115assistant_version"):
        full = os.path.join(data_dir, rel)
        if os.path.exists(full):
            targets.append({"name": rel, "full": full, "isDir": False, "legacy": True})

    # ③ updates/*.fpk（旧安装包，FPK 自更新已下线）
    updates_dir = os.path.join(data_dir, "updates")
    for row in list_by_mtime(updates_dir):
        if row["isDir"]:
            continue
        if not re.search(r"\.fpk\Z", row["name"], re.IGNORECASE):
            continue
        row["legacy"] = True
        targets.append(row)

    if not targets:
        return summary

    manifest_path = os.path.join(
        data_dir,
        "patches",
        "cleanup-" + _iso_now().replace(":", "-").replace(".", "-") + ".log",
    )
    lines = [
        "# 自动清理（热更后）" + _iso_now(),
        "# 保留：patches/backup 最新 " + _js_str(keep_patch) + " 份；manual-backup 最新 " + _js_str(keep_manual) + " 份",
        "# 只删备份与遗留（info.log / p115assistant_version / updates/*.fpk），不碰任何数据文件",
    ]

    resolved_data_dir = os.path.abspath(data_dir)
    resolved_updates_dir = os.path.abspath(updates_dir)
    for t in targets:
        if t.get("legacy") is True:
            parent = os.path.dirname(os.path.abspath(t["full"]))
            allowed = (
                (parent == resolved_data_dir and t["name"] in ("info.log", "p115assistant_version"))
                or (parent == resolved_updates_dir and re.search(r"\.fpk\Z", t["name"], re.IGNORECASE) is not None)
            )
        else:
            allowed = is_backup_entry(data_dir, t["full"])
        if not allowed:
            summary["failures"].append({"path": t["full"], "reason": "不在白名单，拒绝删除"})
            continue
        size = 0
        try:
            if t.get("isDir") is True:
                size = dir_size(t["full"])
            else:
                size = os.stat(t["full"], follow_symlinks=True).st_size
        except Exception:
            size = 0
        try:
            full = t["full"]
            if t.get("isDir") is True:
                if os.path.lexists(full):
                    if os.path.isdir(full) and not os.path.islink(full):
                        shutil.rmtree(full)
                    else:
                        os.remove(full)
            else:
                try:
                    os.remove(full)
                except FileNotFoundError:
                    pass
            summary["removed"].append({"path": full, "size": size})
            summary["freedBytes"] += size
            lines.append("dir\t" + _js_str(size) + "\t" + full)
        except Exception as err:
            summary["failures"].append({"path": t["full"], "reason": _err_msg(err)})

    lines.insert(
        3,
        "# 共删除 "
        + _js_str(len(summary["removed"]))
        + " 项，合计 "
        + _to_fixed(summary["freedBytes"] / 1048576, 1)
        + " MB",
    )
    try:
        with open(manifest_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        summary["manifest"] = manifest_path
    except Exception:
        pass

    msg = (
        "自动清理：删除备份/遗留 "
        + _js_str(len(summary["removed"]))
        + " 项，"
        + _to_fixed(summary["freedBytes"] / 1048576, 1)
        + " MB"
        + ("，失败 " + _js_str(len(summary["failures"])) + " 项" if summary["failures"] else "")
    )
    logger(msg)
    return summary


runCleanup = run_cleanup


def maybe_run_startup_cleanup(options=None, **kwargs):
    opts = _options(options, kwargs)
    dd = _opt(opts, "dataDir", "data_dir")
    data_dir = _js_str(dd) if _js_truthy(dd) else ""
    enabled = opts.get("enabled", True) is not False
    if not enabled or not data_dir:
        return {"skipped": True, "reason": "disabled"}
    stamp_path = os.path.join(data_dir, "patches", "last-cleanup.json")
    now = int(time.time() * 1000)
    try:
        with open(stamp_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        st = json.loads(raw)
        if isinstance(st, dict):
            at = _js_number(st.get("at"))
            if at > 0 and now - at < MIN_INTERVAL_MS:
                return {"skipped": True, "reason": "throttled"}
    except Exception:
        pass
    summary = run_cleanup(opts)
    try:
        os.makedirs(os.path.dirname(stamp_path), exist_ok=True)
        stamp = {
            "at": now,
            "removed": len(summary["removed"]),
            "freed_bytes": summary["freedBytes"],
        }
        with open(stamp_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(stamp, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        pass
    return {"skipped": False, **summary}


maybeRunStartupCleanup = maybe_run_startup_cleanup

__all__ = [
    "run_cleanup",
    "runCleanup",
    "maybe_run_startup_cleanup",
    "maybeRunStartupCleanup",
    "dir_size",
    "dirSize",
    "list_by_mtime",
    "listByMtime",
    "is_backup_entry",
    "isBackupEntry",
    "KEEP_PATCH_BACKUPS",
    "KEEP_MANUAL_BACKUPS",
    "MIN_INTERVAL_MS",
]
