"""hotfix.py — 应用内"功能热更新"（不更新 fpk）（由 hotfix.js 1:1 移植）

原理：应用运行时文件（server/*、www/index.html）属主为应用用户，
进程可自行改写安装目录文件；配合 trim-cli 登录（fnOS 凭据）触发系统级重启，
即可在不动应用中心（不走 10236 安装/升级通道）的前提下完成业务功能更新。

清单：runtime-manifest.json（GitHub 仓库根），字段：
  { "version": "1.0.4", "files": { "server/server.py": {sha256, size}, ... } }
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import posixpath
import re
import shutil
import socket
import subprocess
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from typing import Any

try:
    from . import update as _update
except ImportError:  # 同目录脚本方式运行
    import update as _update

REPO_OWNER = "LittlePigeno217"
REPO_NAME = "fnos-apps"
MANIFEST_URL = (
    f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}"
    "/main/apps/p115assistant/runtime-manifest.json"
)
RAW_BASE = (
    f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}"
    "/main/apps/p115assistant/fnos"
)
APP_NAME = "p115assistant"

GH_PROXIES = ["https://ghproxy.net/", "https://ghproxy.com/"]

# P0-2：清单结构护栏（Python 版布局）
MANIFEST_SCHEMA = 1
MANIFEST_LAYOUT = "python"
_ALLOWED_WWW_SUFFIXES = {
    ".html", ".htm", ".js", ".mjs", ".css", ".json", ".txt", ".xml",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
}
APPCENTER_CLI_CANDIDATES = (
    "/usr/local/bin/appcenter-cli",
    "/usr/bin/appcenter-cli",
)

# ── 更新说明（清单附加元数据，不可信输入；与教材管理一致）────────────────
NOTES_SCHEMA = 1
NOTES_MAX_VERSIONS = 20
NOTES_MAX_BYTES = 16 * 1024
NOTES_MAX_ITEMS = 8
NOTES_MAX_TITLE = 60
NOTES_MAX_SUMMARY = 160
NOTES_MAX_ITEM_TEXT = 200
NOTES_KINDS = ("new", "improve", "fix", "other")
NOTES_URL = (
    f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
    f"/blob/main/apps/{APP_NAME}/release-notes.json"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SECRET_RULES = (
    (re.compile(r"gh[pous]_[A-Za-z0-9]{16,}"), "[REDACTED]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{16,}"), "[REDACTED]"),
    (re.compile(r"(\bBearer\s+)(?!\[REDACTED\])\S+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1[REDACTED]@"),
    (
        re.compile(
            r"(\b(?:token|password|passwd|secret|api[_-]?key|access[_-]?token)\s*[=:]\s*)(?!\[REDACTED\])\S+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
)

hotfixLastOk: dict | None = None  # 最近一次成功检查结果（含 URL/版本/schema 指纹，仅拉取失败时兜底）


def _js_number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except Exception:
            return math.nan
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return 0.0
        try:
            return float(s)
        except ValueError:
            return math.nan
    return math.nan


def _to_number_or_zero(value: Any) -> Any:
    n = _js_number(value)
    if math.isnan(n) or math.isinf(n) or n == 0:
        return 0
    return int(n) if n.is_integer() else n


def _is_nonneg_integer(value: Any) -> bool:
    n = _js_number(value)
    if math.isnan(n) or math.isinf(n):
        return False
    if n != int(n):
        return False
    return n >= 0


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def rawRel(installRel: str) -> str:
    """安装路径 → 仓库路径（清单里的 rel 是安装路径：server/、www/）。"""
    if installRel.startswith("server/"):
        return "app/server/" + installRel[len("server/"):]
    if installRel.startswith("www/"):
        return "app/ui/" + installRel[len("www/"):]
    return installRel


raw_rel = rawRel


def safeRel(rel: Any) -> str:
    """白名单校验：仅允许 server/ 与 www/ 下的相对路径，杜绝路径穿越。"""
    r = str(rel or "")
    if not r.startswith("server/") and not r.startswith("www/"):
        raise ValueError(f"非法热更路径（不在白名单内）：{r}")
    for seg in r.split("/"):
        if seg in ("..", ".") or "\x00" in seg:
            raise ValueError(f"非法热更路径（含危险片段）：{r}")
    if posixpath.isabs(r):
        raise ValueError(f"非法热更路径（绝对路径）：{r}")
    return r


safe_rel = safeRel


def _sha256_file_sync(filePath: str) -> str:
    h = hashlib.sha256()
    with open(filePath, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


async def sha256File(filePath: str) -> str:
    """sha256（流式）。"""
    return await asyncio.to_thread(_sha256_file_sync, filePath)


sha256_file = sha256File


def sha256Hex(buf: bytes) -> str:
    return hashlib.sha256(bytes(buf)).hexdigest()


sha256_hex = sha256Hex


def _https_get_sync(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "p115assistant-hotfix/1.0",
            "Cache-Control": "no-cache",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            if status is not None and status >= 400:
                raise RuntimeError(f"HTTP {status}")
            return resp.read()
    except urllib.error.HTTPError as err:
        try:
            err.read()
        except Exception:
            pass
        raise RuntimeError(f"HTTP {err.code}") from err
    except urllib.error.URLError as err:
        if isinstance(err.reason, (socket.timeout, TimeoutError)):
            raise TimeoutError("请求超时") from err
        raise
    except (socket.timeout, TimeoutError) as err:
        raise TimeoutError("请求超时") from err


async def httpsGet(url: str) -> bytes:
    return await asyncio.to_thread(_https_get_sync, url)


async def httpsGetRetry(url: str, tries: int | None = None) -> bytes:
    """带重试的 GET：瞬时网络抖动自动重试（最多 2 次，间隔 1.2s）。"""
    attempts = tries or 2
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await httpsGet(url)
        except Exception as err:
            last = err
            if i < attempts - 1:
                await asyncio.sleep(1.2)
    assert last is not None
    raise last


async def fetchWithMirror(primaryUrl: str) -> bytes:
    """串行拉取：主源成功即返回；失败才依次尝试镜像。"""
    last_err: Exception | None = None
    try:
        return await httpsGet(primaryUrl)
    except Exception as err:
        last_err = err
    for prefix in GH_PROXIES:
        try:
            return await httpsGet(prefix + primaryUrl)
        except Exception as err:
            last_err = err
    assert last_err is not None
    raise last_err


def isSha256Hex(s: Any) -> bool:
    """十六进制 sha256（64 位）严格校验。"""
    return isinstance(s, str) and re.fullmatch(r"[0-9a-fA-F]{64}", s) is not None


def isVersionLine(v: Any) -> bool:
    """版本线校验：x.y.z 且每段 0-9（patch 达 9 进位 minor，永不出现 .10+）。"""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    if not m:
        return False
    return int(m.group(1)) <= 9 and int(m.group(2)) <= 9 and int(m.group(3)) <= 9


is_sha256_hex = isSha256Hex
is_version_line = isVersionLine


def bust(url: str) -> str:
    """缓存破坏：raw.githubusercontent.com CDN 可能强缓存，加时间戳参数绕过。"""
    return url + ("&" if "?" in url else "?") + "t=" + str(int(time.time() * 1000))


def validateManifestLayout(m: dict) -> dict:
    """P0-2：校验清单符合 Python 版布局（拒绝 Node 版 server/*.js 清单）。

    规则：
      - server/ 下全部文件必须以 .py 结尾，且必须包含 server/main.py；
      - www/ 下只允许静态资源白名单后缀（拒绝未知/旧布局文件）；
      - 至少包含一个文件。
    """
    files = m.get("files") if isinstance(m, dict) else None
    if not isinstance(files, dict) or not files:
        raise ValueError("清单格式错误（files 为空）")
    has_main = False
    for rel0 in files.keys():
        rel = safeRel(rel0)
        if rel.startswith("server/"):
            if not rel.endswith(".py"):
                raise ValueError(f"清单格式不兼容：server/ 下仅允许 .py 文件（拒绝 {rel}）")
            if rel == "server/main.py":
                has_main = True
        elif rel.startswith("www/"):
            suffix = posixpath.splitext(rel)[1].lower()
            if suffix not in _ALLOWED_WWW_SUFFIXES:
                raise ValueError(f"清单格式不兼容：www/ 下不支持的文件类型（{rel}）")
        else:
            raise ValueError(f"清单格式不兼容：未知前缀（{rel}）")
    if not has_main:
        raise ValueError("清单格式不兼容：缺少 server/main.py")
    return m


def _version_tuple(v: Any):
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def compareVersions(a: Any, b: Any) -> int | None:
    """比较两个 x.y.z 版本：a>b 返回 1，相等 0，a<b 返回 -1；格式非法返回 None。"""
    ta = _version_tuple(a)
    tb = _version_tuple(b)
    if ta is None or tb is None:
        return None
    if ta > tb:
        return 1
    if ta < tb:
        return -1
    return 0


compare_versions = compareVersions


def _localVersion(appDir: str | None = None) -> str:
    """读取当前本地功能版本：优先 appDir 下 VERSION / server/version.py，再回退模块常量。"""
    candidates = []
    if appDir:
        candidates.append(os.path.join(appDir, "VERSION"))
        candidates.append(os.path.join(appDir, "server", "version.py"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except Exception:
            continue
        mm = re.search(r"(\d+\.\d+\.\d+)", text)
        if mm and isVersionLine(mm.group(1)):
            return mm.group(1)
    for importer in (lambda: __import__("version"),):
        try:
            mod = importer()
            v = getattr(mod, "VERSION", None)
            if isinstance(v, str) and isVersionLine(v):
                return v.strip()
        except Exception:
            pass
    try:
        from . import version as _v  # type: ignore
        v = getattr(_v, "VERSION", None)
        if isinstance(v, str) and isVersionLine(v):
            return v.strip()
    except Exception:
        pass
    return ""


local_version = _localVersion


def _cacheFingerprint(manifest: dict | None = None) -> dict:
    return {
        "url": MANIFEST_URL,
        "schema": MANIFEST_SCHEMA,
        "layout": MANIFEST_LAYOUT,
        "version": str((manifest or {}).get("version") or ""),
    }


def _rememberHotfixOk(payload: dict, manifest: dict) -> None:
    global hotfixLastOk
    fp = _cacheFingerprint(manifest)
    hotfixLastOk = {
        "url": fp["url"],
        "schema": fp["schema"],
        "layout": fp["layout"],
        "version": payload.get("version") or fp["version"],
        "payload": payload,
    }


def _cachedHotfixOk() -> dict | None:
    global hotfixLastOk
    cached = hotfixLastOk
    if not isinstance(cached, dict):
        hotfixLastOk = None
        return None
    if (
        cached.get("url") != MANIFEST_URL
        or cached.get("schema") != MANIFEST_SCHEMA
        or cached.get("layout") != MANIFEST_LAYOUT
        or not isVersionLine(cached.get("version"))
        or not isinstance(cached.get("payload"), dict)
    ):
        hotfixLastOk = None
        return None
    return cached["payload"]


async def fetchManifest() -> dict:
    """清单是热更的信任根：只信任 GitHub raw 主源，绝不走镜像。"""
    buf = await httpsGet(bust(MANIFEST_URL))
    try:
        m = json.loads(buf.decode("utf-8", errors="replace"))
    except Exception as err:
        raise ValueError("清单解析失败") from err
    if not isinstance(m, dict) or not isinstance(m.get("version"), str) or not isVersionLine(m.get("version")):
        raise ValueError("清单格式错误（version 需为 x.y.z 且每段 ≤9）")
    files = m.get("files")
    if not isinstance(files, dict):
        raise ValueError("清单格式错误（files）")
    for rel0, info in files.items():
        safeRel(rel0)
        if not isinstance(info, dict) or not isSha256Hex(info.get("sha256")):
            raise ValueError(f"清单字段非法（sha256）：{rel0}")
        if "size" not in info or not _is_nonneg_integer(info.get("size")):
            raise ValueError(f"清单字段非法（size）：{rel0}")
    validateManifestLayout(m)
    return m


fetch_manifest = fetchManifest



def _cleanNoteText(value: Any, limit: int) -> str:
    """清洗说明文本：去除控制/双向字符、合并空白、替换疑似凭据、超长截断。"""
    if not isinstance(value, str):
        return ""
    chars = []
    for ch in value:
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            chars.append(" ")
        else:
            chars.append(ch)
    text = re.sub(r"\s+", " ", "".join(chars)).strip()
    for rule, repl in _SECRET_RULES:
        text = rule.sub(repl, text)
    if len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _notesSize(notes: list[dict]) -> int:
    return len(json.dumps(notes, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def sanitizeNotes(raw: Any) -> list[dict]:
    """非致命清洗清单里的 notes：只投影白名单字段，坏条目丢弃，绝不抛错。"""
    if not isinstance(raw, list):
        return []
    by_version: dict[str, dict] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        raw_version = entry.get("version")
        if not isinstance(raw_version, str):
            continue
        ver = raw_version.strip()
        if not isVersionLine(ver) or ver in by_version:
            continue
        cleaned: dict = {"version": ver}
        d = entry.get("date")
        if isinstance(d, str) and _DATE_RE.fullmatch(d.strip()):
            d = d.strip()
            try:
                date.fromisoformat(d)
            except ValueError:
                d = ""
            if d:
                cleaned["date"] = d
        title = _cleanNoteText(entry.get("title"), NOTES_MAX_TITLE)
        if title:
            cleaned["title"] = title
        summary = _cleanNoteText(entry.get("summary"), NOTES_MAX_SUMMARY)
        if summary:
            cleaned["summary"] = summary
        items: list[dict] = []
        raw_items = entry.get("items")
        if isinstance(raw_items, list):
            for item in raw_items[:NOTES_MAX_ITEMS]:
                if not isinstance(item, dict):
                    continue
                text = _cleanNoteText(item.get("text"), NOTES_MAX_ITEM_TEXT)
                if not text:
                    continue
                kind = item.get("kind")
                if kind not in NOTES_KINDS:
                    kind = "other"
                items.append({"kind": kind, "text": text})
        if items:
            cleaned["items"] = items
        if not cleaned.get("summary") and not items:
            continue
        by_version[ver] = cleaned

    ordered = sorted(by_version.values(), key=lambda e: _versionTuple(e["version"]), reverse=True)
    ordered = ordered[:NOTES_MAX_VERSIONS]
    while ordered and _notesSize(ordered) > NOTES_MAX_BYTES:
        ordered.pop()
    return ordered


def _notesBetween(notes: list[dict], current: str, remote: str) -> tuple[list[dict], list[str]]:
    """筛选 current < version <= remote 的说明（倒序）及中间版本号（升序）。"""
    if not isVersionLine(current) or not isVersionLine(remote):
        return [], []
    if _versionTuple(remote) <= _versionTuple(current):
        return [], []
    cur = _versionTuple(current)
    rem = _versionTuple(remote)
    selected = [
        dict(note) for note in notes
        if cur < _versionTuple(note["version"]) <= rem
    ]
    selected.sort(key=lambda n: _versionTuple(n["version"]), reverse=True)
    between = sorted(
        (n["version"] for n in selected if _versionTuple(n["version"]) < rem),
        key=_versionTuple,
    )
    return selected, between


def _noteForVersion(notes: list[dict], version: str) -> list[dict]:
    """取指定版本的更新说明（用于已是最新时查看当前版本内容）。"""
    for note in notes:
        if note.get("version") == version:
            return [dict(note)]
    return []


def _versionTuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in str(value).split("."))


def _relation(current: str, remote: str) -> str:
    cur_t, rem_t = _versionTuple(current), _versionTuple(remote)
    if rem_t > cur_t:
        return "newer"
    if rem_t < cur_t:
        return "older"
    return "same"



async def checkHotfix(appDir: str) -> dict:
    """检查差异：返回 { version, has_update, changed: [{rel, size}] }。"""
    try:
        manifest = await fetchManifest()
        local_v = _localVersion(appDir)
        remote_v = manifest["version"]
        cmp = compareVersions(remote_v, local_v)
        notes_all = sanitizeNotes(manifest.get("notes"))
        relation = "same" if cmp is not None else _relation(local_v, remote_v)
        if cmp is not None and cmp <= 0:
            if cmp < 0:
                relation = "older"
                message = f"清单版本 {remote_v} 低于当前版本 {local_v}，已忽略"
            else:
                relation = "same"
                message = "已是最新功能版本"
            payload = {
                "version": remote_v,
                "remote_version": remote_v,
                "generated_at": manifest.get("generated_at") or "",
                "has_update": False,
                "up_to_date": True,
                "changed": [],
                "current_version": local_v,
                "relation": relation,
                "notes": _noteForVersion(notes_all, local_v),
                "versions_between": [],
                "notes_url": NOTES_URL,
                "message": message,
            }
            _rememberHotfixOk(payload, manifest)
            return payload
        changed = []
        for rel0, info in manifest["files"].items():
            rel = safeRel(rel0)
            p = os.path.join(appDir, rel)
            current = ""
            try:
                current = await sha256File(p)
            except Exception:
                # 文件缺失视为待更新
                current = ""
            if current != str(info.get("sha256") or ""):
                changed.append({"rel": rel, "size": _to_number_or_zero(info.get("size"))})
        notes, versions_between = _notesBetween(notes_all, local_v, remote_v)
        payload = {
            "version": remote_v,
            "remote_version": remote_v,
            "generated_at": manifest.get("generated_at") or "",
            "has_update": len(changed) > 0,
            "up_to_date": len(changed) == 0,
            "changed": changed,
            "current_version": local_v,
            "relation": "newer",
            "notes": notes,
            "versions_between": versions_between,
            "notes_url": NOTES_URL,
        }
        _rememberHotfixOk(payload, manifest)
        return payload
    except Exception:
        # raw 拉取失败时兜底返回最近一次成功检查结果（仅指纹一致时）
        cached = _cachedHotfixOk()
        if cached is not None:
            return cached
        raise


check_hotfix = checkHotfix


def _cred_get(creds: Any, key: str) -> Any:
    if creds is None:
        return None
    if isinstance(creds, dict):
        return creds.get(key)
    return getattr(creds, key, None)


async def applyHotfix(appDir: str, dataDir: str, creds: Any = None) -> dict:
    manifest = await fetchManifest()
    local_v = _localVersion(appDir)
    cmp = compareVersions(manifest["version"], local_v)
    remote_v = manifest["version"]
    notes_all = sanitizeNotes(manifest.get("notes"))
    if cmp is not None and cmp <= 0:
        return {
            "success": True,
            "applied": [],
            "message": "已是最新功能版本" if cmp == 0 else "清单版本低于当前版本，已忽略",
            "version": remote_v,
            "remote_version": remote_v,
            "current_version": local_v,
            "relation": "same" if cmp == 0 else "older",
            "notes": _noteForVersion(notes_all, local_v),
            "versions_between": [],
            "notes_url": NOTES_URL,
        }
    changed_all = []
    for rel0, info in manifest["files"].items():
        rel = safeRel(rel0)
        p = os.path.join(appDir, rel)
        current = ""
        try:
            current = await sha256File(p)
        except Exception:
            current = ""
        if current != str(info.get("sha256") or ""):
            changed_all.append((rel, info))
    if not changed_all:
        return {
            "success": True,
            "applied": [],
            "message": "已是最新功能版本",
            "version": remote_v,
            "remote_version": remote_v,
            "current_version": local_v,
            "up_to_date": True,
            "notes": _noteForVersion(notes_all, local_v),
            "versions_between": [],
            "notes_url": NOTES_URL,
        }

    now_stamp = _iso_now().replace(":", "-").replace(".", "-")
    backup_dir = os.path.join(dataDir, "patches", "backup", now_stamp)
    applied: list[str] = []
    # K1：多文件替换不是原子的。任何一步失败 → 把已替换的文件从备份回滚。
    try:
        for rel, info in changed_all:
            p = os.path.join(appDir, rel)
            bak = os.path.join(backup_dir, rel)
            os.makedirs(os.path.dirname(bak), exist_ok=True)
            try:
                shutil.copyfile(p, bak)
            except Exception:
                # 原文件不存在则不备份
                pass
            raw_url = bust(f"{RAW_BASE}/{rawRel(rel)}")
            buf = await fetchWithMirror(raw_url)
            expected = str(info.get("sha256") or "")
            if sha256Hex(buf) != expected:
                # CDN 传播窗口：换源重试一次
                buf = await fetchWithMirror(bust(f"{RAW_BASE}/{rawRel(rel)}"))
            if sha256Hex(buf) != expected:
                try:
                    os.unlink(bak)
                except Exception:
                    pass
                raise RuntimeError(f"SHA-256 校验失败：{rel}（CDN 缓存未同步，请稍后重试）")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".hotfix.tmp"
            with open(tmp, "wb") as fh:
                fh.write(buf)
            os.chmod(tmp, 0o744)
            os.replace(tmp, p)
            applied.append(rel)
    except Exception as err:
        rolled: list[str] = []
        for rel in applied:
            bak = os.path.join(backup_dir, rel)
            p = os.path.join(appDir, rel)
            try:
                if os.path.exists(bak):
                    shutil.copyfile(bak, p)
                    os.chmod(p, 0o744)
                else:
                    os.unlink(p)
                rolled.append(rel)
            except Exception:
                # 单个回滚失败不影响其余文件
                pass
        try:
            os.unlink(os.path.join(appDir, "runtime-manifest.json.hotfix.tmp"))
        except Exception:
            pass
        try:
            os.makedirs(os.path.join(dataDir, "patches"), exist_ok=True)
            with open(os.path.join(dataDir, "patches", "rollback.json"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "at": _iso_now(),
                    "version": manifest["version"],
                    "error": str(err),
                    "rolled_back": rolled,
                }, ensure_ascii=False, indent=2))
        except Exception:
            # 记录失败也继续抛错
            pass
        wrapped = RuntimeError(
            f"热更失败，已回滚 {len(rolled)} 个已替换文件：{err}"
        )
        wrapped.rollback = {"rolled": rolled}  # type: ignore[attr-defined]
        raise wrapped from err

    # 记录
    os.makedirs(os.path.join(dataDir, "patches"), exist_ok=True)
    applied_notes, versions_between = _notesBetween(notes_all, local_v, remote_v)
    with open(os.path.join(dataDir, "patches", "current.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "version": remote_v,
            "applied_at": _iso_now(),
            "files": applied,
            "from_version": local_v,
            "notes": applied_notes,
            "notes_url": NOTES_URL,
        }, ensure_ascii=False, indent=2))

    # 重启：优先 trim-cli（登录 session）请求系统级重启。
    restart: dict = {"ok": False, "err": "trim-cli 不可用"}
    try:
        restart = await restartApp(dataDir, creds)
    except Exception as e:
        restart = {"ok": False, "err": str(e)}
    if restart.get("ok"):
        return {
            "success": True,
            "applied": applied,
            "message": f"功能已更新并自动重启（v{remote_v}，{len(applied)} 文件）",
            "restarting": True,
            "version": remote_v,
            "remote_version": remote_v,
            "current_version": local_v,
            "notes": applied_notes,
            "versions_between": versions_between,
            "notes_url": NOTES_URL,
        }
    return {
        "success": True,
        "applied": applied,
        "message": "功能已更新，自动重启未生效（未配置 fnOS 凭据；请在应用中心重启应用）",
        "need_manual_restart": True,
        "version": remote_v,
        "remote_version": remote_v,
        "current_version": local_v,
        "notes": applied_notes,
        "versions_between": versions_between,
        "notes_url": NOTES_URL,
    }


apply_hotfix = applyHotfix


def _trim_cli_path_hotfix() -> str:
    for p in ["/usr/local/bin/trim-cli", "/usr/bin/trim-cli"]:
        try:
            if os.path.exists(p):
                return p
        except Exception:
            pass
    return ""


def _run_cli_sync(cli: str, args: list, env: dict | None) -> dict:
    out = ""
    err_out = ""
    try:
        proc = subprocess.run(
            [cli, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            errors="replace",
        )
    except Exception as err:
        return {"ok": False, "err": str(err)}
    out = proc.stdout or ""
    err_out = proc.stderr or ""
    if proc.returncode == 0:
        return {"ok": True, "out": out}
    return {"ok": False, "err": err_out.strip()[:300]}


async def runCli(cli: str, args: list, env: dict | None) -> dict:
    return await asyncio.to_thread(_run_cli_sync, cli, list(args), env)


def _appcenter_cli_path(candidates=None) -> str:
    for cand in (candidates if candidates is not None else APPCENTER_CLI_CANDIDATES):
        try:
            if os.path.exists(cand):
                return cand
        except Exception:
            pass
    return ""


async def restartApp(dataDir: str, creds: Any = None) -> dict:
    """请求系统重启（root 时优先 appcenter-cli 免凭据；否则 trim-cli 登录重启）。"""
    app_cli = _appcenter_cli_path()
    try:
        if app_cli:
            script = (
                f'"{app_cli}" stop {APP_NAME} >/dev/null 2>&1; '
                f'sleep 2; "{app_cli}" start {APP_NAME} >/dev/null 2>&1'
            )
            subprocess.Popen(
                ["sh", "-c", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "out": "appcenter-cli"}
    except Exception:
        # 回退 trim-cli
        pass

    cli = _trim_cli_path_hotfix()
    if not cli:
        return {"ok": False, "err": "未找到 trim-cli"}
    env = dict(os.environ)
    env["HOME"] = os.environ.get("HOME") or "/vol1/@apphome/p115assistant"
    env["TRIM_CLI_CONFIG_DIR"] = os.path.join(str(dataDir), "trimclip")
    env["TRIM_CLI_SESSION_STORAGE"] = "file"

    session_ok = await _update.trimHasSession(dataDir)
    if not session_ok:
        username = _cred_get(creds, "username")
        password = _cred_get(creds, "password")
        if creds and username and password:
            lg = await _update.trimCliLogin(dataDir, username, password)
            session_ok = bool(lg and lg.get("code") == 0)
    if not session_ok:
        return {"ok": False, "err": "trim-cli 会话不可用（请先配置 fnOS 凭据或手动重启应用）"}
    return await runCli(cli, [
        "--host", "127.0.0.1", "--port", "53892", "--scheme", "ws",
        "--allow-insecure-ws", "--profile", "app",
        "app", "restart", APP_NAME, "--yes",
    ], env)


restart_app = restartApp

__all__ = [
    "REPO_OWNER",
    "REPO_NAME",
    "MANIFEST_URL",
    "RAW_BASE",
    "APP_NAME",
    "GH_PROXIES",
    "rawRel",
    "raw_rel",
    "safeRel",
    "safe_rel",
    "sha256File",
    "sha256_file",
    "sha256Hex",
    "sha256_hex",
    "httpsGet",
    "https_get",
    "httpsGetRetry",
    "https_get_retry",
    "fetchWithMirror",
    "fetch_with_mirror",
    "isSha256Hex",
    "is_sha256_hex",
    "isVersionLine",
    "is_version_line",
    "localVersion",
    "local_version",
    "bust",
    "MANIFEST_SCHEMA",
    "MANIFEST_LAYOUT",
    "APPCENTER_CLI_CANDIDATES",
    "validateManifestLayout",
    "validate_manifest_layout",
    "compareVersions",
    "compare_versions",
    "fetchManifest",
    "fetch_manifest",
    "checkHotfix",
    "check_hotfix",
    "applyHotfix",
    "apply_hotfix",
    "restartApp",
    "restart_app",
    "runCli",
    "run_cli",
]
