"""反向删除后的本地空目录清理（移植自 empty-dir-prune.js）。

只清本地，不碰云端。7 条硬保护 / 最多上追 3 层 / 延迟 2 秒 / 非递归 rmdir / 失败只记 WARN。
JS 的 async 函数在此同样为 async def，延迟用 asyncio.sleep 实现。
"""

from __future__ import annotations

import asyncio
import errno as _errno
import math
import os
import stat as _stat
import time

MAX_DEPTH = 3
MAX_DEPTH_HARD = 5
DEFAULT_DELAY_MS = 2000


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


def _is_finite_number(v) -> bool:
    return (
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
    )


def _err_code(err):
    if isinstance(err, OSError) and err.errno is not None:
        return _errno.errorcode.get(err.errno)
    return None


def _err_detail(err) -> str:
    code = _err_code(err)
    if code:
        return code
    return _js_str(err)


def _node_basename(p) -> str:
    s = _js_str(p) if _js_truthy(p) else ""
    if not s:
        return ""
    if s == "/":
        return ""
    return os.path.basename(s.rstrip("/"))


def is_under(child, root) -> bool:
    try:
        rel = os.path.relpath(child, root)
    except Exception:
        return False
    if rel == ".":
        rel = ""  # Node path.relative 同路径返回 ""
    return rel != "" and not rel.startswith("..") and not os.path.isabs(rel)


isUnder = is_under


def _options(opts, kwargs) -> dict:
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
    return o


async def prune_empty_dirs(strm_path=None, opts=None, **kwargs):
    if strm_path is None and "strmPath" in kwargs:
        strm_path = kwargs.pop("strmPath")
    o = _options(opts, kwargs)

    delay_opt = o.get("delayMs", o.get("delay_ms"))
    delay_ms = delay_opt if _is_finite_number(delay_opt) else DEFAULT_DELAY_MS
    depth_opt = o.get("depth")
    depth = min(
        MAX_DEPTH_HARD,
        max(0, depth_opt if _is_finite_number(depth_opt) else MAX_DEPTH),
    )
    logger_opt = o.get("logger")
    logger = logger_opt if callable(logger_opt) else (lambda *_args, **_kw: None)
    ledger_opt = o.get("ledger")
    ledger = ledger_opt if callable(ledger_opt) else (lambda *_args, **_kw: None)
    root_opt = o.get("root")
    root = _js_str(root_opt) if _js_truthy(root_opt) else ""

    forbidden = set()
    for x in ["/", "/vol1"]:
        forbidden.add(os.path.abspath(_js_str(x)))
    raw_forbidden = o.get("forbidden")
    if _js_truthy(raw_forbidden):
        try:
            for x in raw_forbidden:
                forbidden.add(os.path.abspath(_js_str(x)))
        except TypeError:
            pass
    if not root or depth <= 0:
        return []
    try:
        real_root = os.path.realpath(root, strict=True)
    except Exception:
        return []
    forbidden.add(os.path.abspath(root))
    forbidden.add(real_root)

    sp = _js_str(strm_path) if _js_truthy(strm_path) else ""
    cur = os.path.dirname(sp)
    prev_base = _node_basename(sp)
    plan = []
    pruned = []
    max_levels = int(math.floor(depth))
    for _level in range(1, max_levels + 1):
        if not cur or cur == "/" or cur == ".":
            break
        if not is_under(cur, root) and not is_under(cur, real_root):
            break
        if os.path.abspath(cur) in forbidden:
            break
        try:
            lp = os.lstat(cur)
        except Exception as err:
            if _err_code(err) != "ENOENT":
                logger("WARN", f"清理空目录失败：{cur} {_err_detail(err)}")
            break
        if _stat.S_ISLNK(lp.st_mode):
            break
        if not _stat.S_ISDIR(lp.st_mode):
            break
        try:
            real = os.path.realpath(cur, strict=True)
        except Exception:
            break
        if not is_under(real, real_root):
            break
        if real == real_root or real in forbidden:
            break
        try:
            entries = os.listdir(cur)
        except Exception as err:
            logger("WARN", f"清理空目录失败：{cur} {_err_detail(err)}")
            break
        only_child = len(entries) == 1 and entries[0] == prev_base
        if len(entries) > 0 and not only_child:
            break
        plan.append({"dir": cur, "dev": lp.st_dev, "ino": lp.st_ino})
        prev_base = _node_basename(cur)
        cur = os.path.dirname(cur)

    if not plan:
        return []
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)
    for item in plan:
        try:
            lp2 = os.lstat(item["dir"])
            if _stat.S_ISLNK(lp2.st_mode) or not _stat.S_ISDIR(lp2.st_mode):
                continue
            if lp2.st_dev != item["dev"] or lp2.st_ino != item["ino"]:
                continue
            real2 = os.path.realpath(item["dir"], strict=True)
            if not is_under(real2, real_root):
                continue
            if len(os.listdir(item["dir"])) != 0:
                continue
            os.rmdir(item["dir"])
            pruned.append(item["dir"])
            logger(
                "INFO",
                f"已清理空目录：{item['dir']}（由删除 {_node_basename(sp)} 触发）",
            )
            ledger(item["dir"])
        except Exception as err:
            if _err_code(err) == "ENOENT":
                continue
            logger("WARN", f"清理空目录失败：{item['dir']} {_err_detail(err)}")
    return pruned


pruneEmptyDirs = prune_empty_dirs

__all__ = [
    "prune_empty_dirs",
    "pruneEmptyDirs",
    "is_under",
    "isUnder",
    "MAX_DEPTH",
    "MAX_DEPTH_HARD",
    "DEFAULT_DELAY_MS",
]
