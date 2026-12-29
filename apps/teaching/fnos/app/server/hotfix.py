"""教材管理 功能热更新（不更新 FPK）。

原理：运行时文件（server/、www/）属主为应用用户，进程可自行改写安装目录；
配合 appcenter-cli（root 免凭据）或 trim-cli 会话触发系统级 stop/start，即可
在不动应用中心安装通道的前提下完成功能更新。

清单来源（信任根，无签名）：GitHub raw 的 runtime-manifest.json，固定主源，
不接受镜像提供的清单；文件内容可走镜像，但一律用清单里的 sha256 校验。

安全约束：
- 清单路径白名单：仅 server/ 与 www/ 下的相对路径，禁止 .. / 绝对路径 / NUL。
- 每个下载文件 sha256 必须匹配；不匹配换镜像重试一次，仍失败则整体回滚。
- 重启命令全部为固定字符串 + 常量，不拼接任何用户输入。
- creds 仅本次调用内存传递，绝不落盘、不写日志。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

import version

REPO_OWNER = "LittlePigeno217"
REPO_NAME = "fnos-apps"
APP_NAME = "teaching"

_DEFAULT_MANIFEST_URL = (
    f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/main/apps/{APP_NAME}/runtime-manifest.json"
)
RAW_BASE = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/main/apps/{APP_NAME}/fnos"

MIRRORS = ("https://ghproxy.net/", "https://ghproxy.com/")
ALLOWED_TOKEN_HOSTS = ("raw.githubusercontent.com",)
RESTART_STATE_FILE = "hotfix-restart.json"
FETCH_TIMEOUT = 45
MANIFEST_MAX_BYTES = 2 * 1024 * 1024
FILE_MAX_BYTES = 32 * 1024 * 1024
# 1.3.9 起热更器支持大文件（32MB / 45s）；1.4.0 起清单含随包 CLI 二进制。
# 未升过 1.3.9 的旧客户端禁止直接升到 1.4.0 及以上，否则旧热更器的 8MB 上限会必现失败。
STAGE_VERSION = "1.3.9"
LARGE_FILE_FROM = "1.4.0"
STAGE_MANIFEST_FILE = "runtime-manifest-1.3.9.json"
LATEST_MANIFEST_FILE = "runtime-manifest-latest.json"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_UA = f"{APP_NAME}-hotfix/1.0"

# ── 更新说明（清单附加元数据，不可信输入）────────────────────────────────
NOTES_SCHEMA = 1
NOTES_MAX_VERSIONS = 20
NOTES_MAX_BYTES = 16 * 1024
NOTES_MAX_ITEMS = 8
NOTES_MAX_TITLE = 60
NOTES_MAX_SUMMARY = 160
NOTES_MAX_ITEM_TEXT = 200
NOTES_KINDS = ("new", "improve", "fix", "other")
NOTES_URL = (
    f"https://github.com/{REPO_OWNER}/{REPO_NAME}/blob/main/apps/{APP_NAME}/release-notes.json"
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

_apply_lock = threading.Lock()
_check_lock = threading.Lock()
_check_cache: dict[tuple[str, str, str, str], tuple[float, dict]] = {}
CHECK_CACHE_TTL = 30

# 应用全局代理（由 main.py 在 check/apply 前从「网络代理」设置注入）。
# 热更拉清单/文件都走 _build_opener()，在这里统一挂 ProxyHandler，让热更
# 优先复用用户已配置的代理，避免 NAS 直连 GitHub raw 慢/命中旧 CDN 缓存。
# 代理只作传输通道：Bearer Token 仍按 ALLOWED_TOKEN_HOSTS 校验后才附加，
# HTTPS 下代理看不到明文 Authorization，安全边界不变。
_proxy_url: str = ""


def set_proxy(url) -> None:
    """注入应用全局代理地址；空/非字符串视为清除。不打印、不落日志（URL 可能含凭据）。"""
    global _proxy_url
    _proxy_url = str(url or "").strip() if isinstance(url, str) else ""


def _resolve_proxy_url() -> str:
    """环境变量优先（运维/测试可覆盖），其次为注入值。"""
    env = os.environ.get("TEACHING_HOTFIX_PROXY", "").strip()
    return env or _proxy_url


class HotfixError(Exception):
    pass


class HotfixFilesPendingError(HotfixError):
    """所有下载源都未就绪（404 / SHA256 不匹配），通常是 CDN 还在传播。"""


def _effective_local_version(data_dir: str, app_dir: str = "") -> str:
    """运行中的有效版本：仅处理「过渡清单 + 新代码」这一特定状态。

    旧 1.3.9 客户端热更主清单时会拿到 1.4.x 的 server/version.py，但主清单的
    version 字段固定为 STAGE_VERSION=1.3.9 以兼容过渡；此时以运行代码版本为准，
    才能立刻切到 latest 清单。其余情况一律以数据目录清单为准。
    """
    saved = _local_version(data_dir)
    if (saved == STAGE_VERSION and app_dir
            and is_version(version.VERSION)
            and _version_tuple(version.VERSION) > _version_tuple(saved)):
        try:
            with open(os.path.join(app_dir, "server", "version.py"), encoding="utf-8") as fh:
                if f'VERSION = "{version.VERSION}"' in fh.read():
                    return version.VERSION
        except OSError:
            pass
    return saved


def manifest_url(local_version: str = "") -> str:
    """按本地版本选择清单入口：

    - 未升过 1.3.9 的旧客户端固定读主清单 runtime-manifest.json（1.3.9 过渡版，
      只含小文件，旧热更器 8MB 上限不会拦住），升级入口天然存在；
    - 已到 1.3.9 的客户端读 runtime-manifest-latest.json（1.4.1+，含 18MB 随包 CLI）。
    """
    base = os.environ.get("TEACHING_MANIFEST_URL") or _DEFAULT_MANIFEST_URL
    if "runtime-manifest.json" not in base:
        return base
    if (is_version(local_version)
            and _version_tuple(local_version) >= _version_tuple(STAGE_VERSION)):
        return base.replace("runtime-manifest.json", LATEST_MANIFEST_FILE)
    return base


def safe_rel(rel) -> str:
    """白名单校验：仅 server/ 或 www/ 下的相对路径。"""
    r = str(rel or "")
    if not r.startswith("server/") and not r.startswith("www/"):
        raise HotfixError(f"非法热更路径（不在白名单内）：{r}")
    if os.path.isabs(r) or "\\" in r:
        raise HotfixError(f"非法热更路径（绝对路径）：{r}")
    for seg in r.split("/"):
        if seg in ("..", ".", "") or "\x00" in seg:
            raise HotfixError(f"非法热更路径（含危险片段）：{r}")
    return r


def raw_rel(install_rel: str) -> str:
    """安装路径 → 仓库路径（server/ → app/server/，www/ → app/ui/）。"""
    if install_rel.startswith("server/"):
        return "app/server/" + install_rel[len("server/"):]
    if install_rel.startswith("www/"):
        return "app/ui/" + install_rel[len("www/"):]
    return install_rel


def is_sha256_hex(value) -> bool:
    return isinstance(value, str) and bool(SHA_RE.match(value))


def is_version(value) -> bool:
    return isinstance(value, str) and bool(VERSION_RE.match(value))


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in str(value).split("."))


def stage_upgrade_block_reason(current: str, remote: str) -> str:
    """未升过 1.3.9 的旧客户端不得直接跨到 1.4.0+（含 18MB 随包 CLI）。"""
    if not (is_version(current) and is_version(remote)):
        return ""
    if (_version_tuple(remote) >= _version_tuple(LARGE_FILE_FROM)
            and _version_tuple(current) < _version_tuple(STAGE_VERSION)):
        return f"请先更新到 {STAGE_VERSION}，再升级到 {LARGE_FILE_FROM} 及以上版本"
    return ""


def _clean_note_text(value, limit: int) -> str:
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


def _notes_size(notes: list[dict]) -> int:
    return len(json.dumps(notes, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def sanitize_notes(raw) -> list[dict]:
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
        if not is_version(ver) or ver in by_version:
            continue
        cleaned: dict = {"version": ver}
        date = entry.get("date")
        if isinstance(date, str) and _DATE_RE.fullmatch(date.strip()):
            date = date.strip()
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                date = ""
            if date:
                cleaned["date"] = date
        title = _clean_note_text(entry.get("title"), NOTES_MAX_TITLE)
        if title:
            cleaned["title"] = title
        summary = _clean_note_text(entry.get("summary"), NOTES_MAX_SUMMARY)
        if summary:
            cleaned["summary"] = summary
        items: list[dict] = []
        raw_items = entry.get("items")
        if isinstance(raw_items, list):
            for item in raw_items[:NOTES_MAX_ITEMS]:
                if not isinstance(item, dict):
                    continue
                text = _clean_note_text(item.get("text"), NOTES_MAX_ITEM_TEXT)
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

    ordered = sorted(by_version.values(), key=lambda e: _version_tuple(e["version"]), reverse=True)
    ordered = ordered[:NOTES_MAX_VERSIONS]
    while ordered and _notes_size(ordered) > NOTES_MAX_BYTES:
        ordered.pop()
    return ordered


def _notes_between(notes: list[dict], current: str, remote: str) -> tuple[list[dict], list[str]]:
    """筛选 current < version <= remote 的说明（倒序）及中间版本号（升序）。"""
    if _version_tuple(remote) <= _version_tuple(current):
        return [], []
    cur = _version_tuple(current)
    rem = _version_tuple(remote)
    selected = [
        dict(note) for note in notes
        if cur < _version_tuple(note["version"]) <= rem
    ]
    selected.sort(key=lambda n: _version_tuple(n["version"]), reverse=True)
    between = sorted(
        (n["version"] for n in selected if _version_tuple(n["version"]) < rem),
        key=_version_tuple,
    )
    return selected, between


#: 单次请求允许的最大跳转次数（同主机 + 跨主机合计）。
MAX_REDIRECTS = 5
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """受限重定向：同主机跟随；跨主机剥离凭据后跟随；协议/次数受限。

    为什么需要：urllib 默认的 HTTPRedirectHandler 会把原请求头（含
    Authorization）原样带到跳转目标。GitHub raw 一旦被劫持/误配跳转到
    别的主机，Bearer Token 就会明文送给第三方。这里在跳转时按主机判断，
    跨主机一律丢掉 Authorization / Accept。
    """

    def __init__(self, max_redirects: int = MAX_REDIRECTS):
        super().__init__()
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 只接受 http(s)；file:/ftp:/data: 等直接拒绝
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise HotfixError("拒绝跳转到非 http(s) 地址")

        # urllib 用 req.redirect_dict 记录跳转；累计超过上限直接拒绝
        seen = getattr(req, "redirect_dict", {}) or {}
        if sum(seen.values()) >= self.max_redirects:
            raise HotfixError("跳转次数超限")

        old_host = urllib.parse.urlsplit(req.full_url).hostname
        new_host = urllib.parse.urlsplit(newurl).hostname
        same_host = bool(old_host) and old_host == new_host

        # 复制原头，跨主机时剔除敏感头
        new_headers = dict(req.headers or {})
        has_auth = any(str(k).lower() == "authorization" for k in new_headers)
        if has_auth and scheme != "https":
            raise HotfixError("带令牌请求禁止跳转到非 https 地址")
        if not same_host:
            new_headers.pop("Authorization", None)
            new_headers.pop("Accept", None)

        return urllib.request.Request(
            newurl,
            headers=new_headers,
            origin_req_host=req.origin_req_host,
            unverifiable=True,
        )


def _build_opener() -> urllib.request.OpenerDirector:
    """build_opener + 受限重定向处理器；配置了全局代理时优先走代理。

    代理来自应用「网络代理」设置（main.py 注入）或环境变量覆盖。无代理时行为
    与原来完全一致（不挂 ProxyHandler，urllib 默认会读系统 http_proxy 环境，
    这与原来相同）。挂代理时对所有 http/https 生效，热更请求目标固定为
    GitHub raw / 可信镜像，Bearer Token 只发给 ALLOWED_TOKEN_HOSTS。
    """
    handlers: list = [_SafeRedirectHandler()]
    proxy_url = _resolve_proxy_url()
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    return urllib.request.build_opener(*handlers)


def _open(req: urllib.request.Request, timeout: int = FETCH_TIMEOUT):
    """发起请求；独立函数便于测试替换，不影响其它调用方的 urlopen。"""
    return _build_opener().open(req, timeout=timeout)


def _fetch(url: str, max_bytes: int, token: str = "") -> bytes:
    """有界下载：超时 + 字节上限。token 非空时走 GitHub 私人仓库鉴权头。

    跳转走 _SafeRedirectHandler：跨主机不携带令牌，非法协议/超次数直接失败。
    """
    if token and urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise HotfixError("带令牌请求仅允许 https 地址")
    headers = {"User-Agent": _UA, "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/vnd.github.raw+json"
    req = urllib.request.Request(url, headers=headers)
    with _open(req, FETCH_TIMEOUT) as resp:
        if getattr(resp, "status", 200) >= 400:
            raise HotfixError(f"HTTP {resp.status}")
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HotfixError("响应体超出上限")
    return data


def _bust(url: str) -> str:
    return url + ("&" if "?" in url else "?") + f"t={int(time.time() * 1000)}"


def _fetch_with_mirror(url: str, max_bytes: int, token: str = "") -> bytes:
    """主源优先；失败才依次尝试镜像（串行，镜像不能抢先）。

    token 非空时只请求主源：令牌绝不发给任何镜像（镜像会看到明文凭据）。
    """
    if token:
        try:
            return _fetch(url, max_bytes, token)
        except Exception as exc:  # noqa: BLE001
            raise HotfixError(f"下载失败：{exc}") from exc
    last: Exception | None = None
    for base in (None, *MIRRORS):
        try:
            return _fetch((base + url) if base else url, max_bytes)
        except Exception as exc:  # noqa: BLE001 - 记录最后一次错误后继续
            last = exc
    raise HotfixError(f"下载失败：{last}")


def _fetch_from_mirrors(url: str, max_bytes: int) -> bytes:
    """仅走镜像：主源 sha 不匹配时用，避免反复命中 CDN 旧缓存。"""
    last: Exception | None = None
    for base in MIRRORS:
        try:
            return _fetch(base + url, max_bytes)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise HotfixError(f"镜像下载失败：{last}")


def fetch_manifest(token: str = "", local_version: str = "") -> dict:
    """拉取并严格校验远程清单（仅主源，不走镜像）。"""
    url = _bust(manifest_url(local_version))
    if token and (urllib.parse.urlsplit(url).hostname or "") not in ALLOWED_TOKEN_HOSTS:
        raise HotfixError("令牌仅允许发送至 GitHub raw 主源")
    try:
        buf = _fetch(url, MANIFEST_MAX_BYTES, token)
    except Exception as first_exc:  # noqa: BLE001 - 清单仍只走主源，超时重试一次
        try:
            buf = _fetch(url, MANIFEST_MAX_BYTES, token)
        except Exception as second_exc:  # noqa: BLE001
            raise HotfixError(f"拉取热更清单失败：{first_exc}") from second_exc
    try:
        manifest = json.loads(buf.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HotfixError("清单解析失败") from exc
    if not isinstance(manifest, dict):
        raise HotfixError("清单格式错误（根节点）")
    if not is_version(manifest.get("version")):
        raise HotfixError("清单格式错误（version 需为 x.y.z）")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise HotfixError("清单格式错误（files）")
    for rel, info in files.items():
        safe_rel(rel)
        if not isinstance(info, dict) or not is_sha256_hex(info.get("sha256")):
            raise HotfixError(f"清单字段非法（sha256）：{rel}")
        size = info.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise HotfixError(f"清单字段非法（size）：{rel}")
    # 更新说明是附加元数据：只做非致命清洗，损坏/超限只丢说明，不阻断更新。
    if "notes" in manifest:
        manifest["notes"] = sanitize_notes(manifest.get("notes"))
        manifest["notes_schema"] = NOTES_SCHEMA
    if "notes_url" in manifest:
        manifest["notes_url"] = NOTES_URL
    return manifest


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _local_version(data_dir: str) -> str:
    """本地已应用的功能版本：优先数据目录 runtime-manifest.json，回退运行中常量。"""
    try:
        with open(os.path.join(data_dir, "runtime-manifest.json"), "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict) and is_version(saved.get("version")):
            return saved["version"]
    except (OSError, ValueError):
        pass
    return version.VERSION


def _diff(manifest: dict, app_dir: str) -> list[dict]:
    changed = []
    for rel, info in manifest["files"].items():
        rel = safe_rel(rel)
        path = os.path.join(app_dir, rel)
        try:
            current = sha256_file(path)
        except OSError:
            current = ""
        if current != info["sha256"]:
            changed.append({"rel": rel, "size": info["size"], "sha256": info["sha256"]})
    return changed


def _relation(current: str, remote: str) -> str:
    cur_t, rem_t = _version_tuple(current), _version_tuple(remote)
    if rem_t > cur_t:
        return "newer"
    if rem_t < cur_t:
        return "older"
    return "same"


def _check_hotfix_uncached(app_dir: str, data_dir: str, token: str = "") -> dict:
    """真正执行远程清单比对；不做缓存。"""
    current = _effective_local_version(data_dir, app_dir)
    manifest = fetch_manifest(token, current)
    changed = _diff(manifest, app_dir)
    remote = manifest["version"]
    relation = _relation(current, remote)
    block_reason = stage_upgrade_block_reason(current, remote)
    if block_reason:
        return {
            "current_version": current,
            "remote_version": remote,
            "changed": [],
            "up_to_date": False,
            "pending_restart": pending_restart(data_dir),
            "relation": relation,
            "notes": [],
            "versions_between": [],
            "notes_url": NOTES_URL,
            "blocked": True,
            "block_reason": block_reason,
        }
    # 文件无差异但远端版本更高（例如上一次更新落了文件却没写版本清单）：
    # 必须继续显示可更新，让用户点「立即更新」把版本清单追平；
    # 若已在等待重启，则维持原语义（不重复触发下载）。
    pending = pending_restart(data_dir)
    up_to_date = ((len(changed) == 0 and (relation != "newer" or pending is not None))
                  or relation == "older")
    notes: list[dict] = []
    versions_between: list[str] = []
    if relation == "newer" and not up_to_date:
        notes, versions_between = _notes_between(
            sanitize_notes(manifest.get("notes")), current, remote
        )
    return {
        "current_version": current,
        "remote_version": remote,
        "changed": changed,
        "up_to_date": up_to_date,
        "pending_restart": pending_restart(data_dir),
        "relation": relation,
        "notes": notes,
        "versions_between": versions_between,
        "notes_url": NOTES_URL,
    }


def applied_notes(data_dir: str) -> dict:
    """只读本地 runtime-manifest.json 里的已应用更新说明；不访问网络，绝不抛错。"""
    current = version.VERSION
    result = {
        "version": current,
        "available": False,
        "notes": [],
        "notes_url": NOTES_URL,
    }
    try:
        with open(os.path.join(data_dir, "runtime-manifest.json"), "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        return result
    if not isinstance(saved, dict):
        return result
    saved_version = saved.get("version")
    if not is_version(saved_version) or saved_version != current:
        return result
    result["version"] = saved_version
    result["available"] = True
    result["notes"] = sanitize_notes(saved.get("notes"))
    return result


def check_hotfix(app_dir: str, data_dir: str, token: str = "", use_cache: bool = False) -> dict:
    """比对本地文件与远程清单。

    use_cache=True 供 API 使用：30 秒内复用结果，且并发请求串行化，
    避免 GitHub raw 变慢时多个请求同时阻塞线程池。
    """
    if not use_cache:
        return _check_hotfix_uncached(app_dir, data_dir, token)
    try:
        proxy = _resolve_proxy_url()
    except Exception:  # pragma: no cover - 代理配置损坏时按无代理处理
        proxy = ""
    key = (str(app_dir), str(data_dir), hashlib.sha256(token.encode()).hexdigest(), proxy)
    now = time.monotonic()
    with _check_lock:
        cached = _check_cache.get(key)
        if cached and now - cached[0] < CHECK_CACHE_TTL:
            return cached[1]
        try:
            result = _check_hotfix_uncached(app_dir, data_dir, token)
        except Exception:
            # 网络偶发抖动（GitHub raw 超时）时回退到最近一次成功结果，但打上
            # stale 标记，让界面能提示"检查失败，显示的是上次结果"，不再把
            # 兜底结果伪装成"已是最新"掩盖失败（P2-10）。缓存仅内存，进程重启即失效。
            if cached:
                stale = dict(cached[1])  # 复制，避免污染缓存中的正常结果
                stale["stale"] = True
                return stale
            raise
        _check_cache[key] = (time.monotonic(), result)
        return result


def _atomic_replace(path: str, data: bytes) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".hotfix-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup(app_dir: str, data_dir: str, rels: list[str]) -> str:
    root = os.path.join(data_dir, "patches", "backup")
    # 只保留最近 3 次备份，防止长期运行后积累大量历史目录
    try:
        old = sorted(
            (os.path.join(root, name) for name in os.listdir(root)
             if os.path.isdir(os.path.join(root, name))),
            key=os.path.getmtime,
        )
        for stale in old[:-3]:
            shutil.rmtree(stale, ignore_errors=True)
    except OSError:
        pass
    if not rels:
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
    backup_dir = os.path.join(root, stamp)
    for rel in rels:
        src = os.path.join(app_dir, rel)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(backup_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    return backup_dir


def _rollback(app_dir: str, backup_dir: str, rels: list[str]) -> list[str]:
    if not backup_dir:
        return []
    rolled = []
    for rel in rels:
        dst = os.path.join(app_dir, rel)
        bak = os.path.join(backup_dir, rel)
        try:
            if os.path.isfile(bak):
                shutil.copy2(bak, dst)
            elif os.path.exists(dst):
                os.unlink(dst)
            rolled.append(rel)
        except OSError:
            pass
    return rolled


def _is_missing_error(exc: Exception) -> bool:
    """兼容 urllib 的 HTTPError('HTTP Error 404: Not Found') 与自定义 'HTTP 404'。"""
    if getattr(exc, "code", None) == 404:
        return True
    return bool(re.search(r"HTTP(?:\s+Error)?\s+404\b", str(exc)))


def _download_verified(rel: str, expected_sha: str, token: str = "") -> bytes:
    if token and (urllib.parse.urlsplit(RAW_BASE).hostname or "") not in ALLOWED_TOKEN_HOSTS:
        raise HotfixError("令牌仅允许发送至 GitHub raw 主源")
    url = _bust(f"{RAW_BASE}/{raw_rel(rel)}")
    try:
        data = _fetch_with_mirror(url, FILE_MAX_BYTES, token)
    except HotfixError as exc:
        if _is_missing_error(exc):
            raise HotfixFilesPendingError(f"新版本文件未同步：{exc}") from exc
        raise
    if _sha256_bytes(data) != expected_sha:
        # CDN 传播窗口：清单与文件异步传播时可能短暂不一致 → 不重试旧主源。
        # 带令牌时绝不发给无鉴权镜像，改为对主源强制 no-cache 重试一次。
        try:
            if token:
                data = _fetch(_bust(url), FILE_MAX_BYTES, token)
            else:
                data = _fetch_from_mirrors(url, FILE_MAX_BYTES)
        except HotfixError as exc:
            if _is_missing_error(exc):
                raise HotfixFilesPendingError(f"新版本文件未同步：{exc}") from exc
            raise
    if _sha256_bytes(data) != expected_sha:
        raise HotfixFilesPendingError(
            f"SHA-256 校验失败：{rel}（CDN 缓存未同步，请稍后重试）"
        )
    return data


def apply_hotfix(app_dir: str, data_dir: str, creds: dict | None = None, token: str = "") -> dict:
    """下载变更文件并原子替换，然后触发自动重启。"""
    if not _apply_lock.acquire(timeout=5):
        return {
            "success": False,
            "applied": [],
            "message": "已有热更任务在执行",
            "restarting": False,
            "version": "",
            "from_version": "",
            "noop": False,
            "notes": [],
        }
    try:
        # 更新与重启会改变版本/文件状态，立即清掉 check 缓存，避免界面拿旧结论
        with _check_lock:
            _check_cache.clear()
        local_version = _effective_local_version(data_dir, app_dir)
        manifest = fetch_manifest(token, local_version)
        remote_version = manifest["version"]
        # 版本单调性：远端版本低于本地 = 降级，拒绝（防止清单被回滚/误发）
        if _version_tuple(remote_version) < _version_tuple(local_version):
            raise HotfixError(
                f"远端版本低于本地，拒绝降级（本地 v{local_version}，远端 v{remote_version}）"
            )
        block_reason = stage_upgrade_block_reason(local_version, remote_version)
        if block_reason:
            raise HotfixError(block_reason)
        changed = _diff(manifest, app_dir)
        if not changed and _version_tuple(remote_version) <= _version_tuple(local_version):
            return {
                "success": True,
                "applied": [],
                "message": "已是最新功能版本",
                "restarting": False,
                "version": remote_version,
                "from_version": local_version,
                "noop": True,
                "notes": [],
            }
        # 文件已一致但本地版本清单落后：追平版本清单并重启，避免界面永远显示
        # "已是最新功能版本"却与远端版本号不一致。
        cleaned_notes = sanitize_notes(manifest.get("notes"))
        notes, _ = _notes_between(cleaned_notes, local_version, remote_version)
        backup_dir = _backup(app_dir, data_dir, [item["rel"] for item in changed])
        applied: list[str] = []
        try:
            for item in changed:
                data = _download_verified(item["rel"], item["sha256"], token)
                _atomic_replace(os.path.join(app_dir, item["rel"]), data)
                applied.append(item["rel"])
        except Exception as exc:  # noqa: BLE001 - 失败回滚后统一报错
            rolled = _rollback(app_dir, backup_dir, applied)
            if isinstance(exc, HotfixFilesPendingError):
                raise HotfixFilesPendingError(
                    f"新版本文件还在同步，已回滚 {len(rolled)} 个文件：{exc}"
                ) from exc
            raise HotfixError(f"热更失败，已回滚 {len(rolled)} 个文件：{exc}") from exc

        manifest_to_save = dict(manifest)
        if "notes" in manifest_to_save:
            manifest_to_save["notes"] = cleaned_notes
            manifest_to_save["notes_schema"] = NOTES_SCHEMA
            manifest_to_save["notes_url"] = NOTES_URL
        try:
            _atomic_replace(
                os.path.join(data_dir, "runtime-manifest.json"),
                json.dumps(manifest_to_save, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001 - 清单写失败也要回滚已替换文件
            rolled = _rollback(app_dir, backup_dir, applied)
            raise HotfixError(f"写入版本清单失败，已回滚 {len(rolled)} 个文件：{exc}") from exc

        restart_ok, restart_reason = _restart(
            data_dir, creds, version=manifest["version"], app_dir=app_dir
        )
        if restart_ok:
            return {
                "success": True,
                "applied": applied,
                "message": f"功能已更新并自动重启（v{manifest['version']}，{len(applied)} 文件）",
                "restarting": True,
                "version": manifest["version"],
                "from_version": local_version,
                "noop": False,
                "notes": notes,
            }
        return {
            "success": True,
            "applied": applied,
            "message": f"功能已更新，但自动重启未生效（{restart_reason}）；可稍后在关于页点「重试重启」",
            "restarting": False,
            "version": manifest["version"],
            "from_version": local_version,
            "noop": False,
            "notes": notes,
        }
    finally:
        _apply_lock.release()


def _appcenter_cli() -> str:
    for path in ("/usr/local/bin/appcenter-cli", "/usr/trim/bin/appcenter-cli"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _trim_cli() -> str:
    for path in ("/usr/local/bin/trim-cli", "/usr/bin/trim-cli"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _secure_unlink(path: str) -> None:
    """覆盖后删除临时文件（凭据文件用）。"""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b", buffering=0) as fh:
            fh.write(b"\x00" * size)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        pass


def _trim_cli_login(trim: str, base_args: list[str], run, data_dir: str, creds: dict) -> bool:
    """用 fnOS 凭据建立 trim-cli 会话。

    密码绝不出现在 argv / env 值 / 日志 / 异常文案里：
      1. 写 0600 临时凭据文件，经环境变量 TRIM_CLI_CREDENTIALS_FILE 传给子进程；
         优先尝试 `--credentials-file <path>` 参数。
      2. 该参数不被支持时，退回 stdin 交互（input="用户名\\n密码\\n"）。
      3. 无论成败，凭据文件立即覆盖并删除。
    """
    username = str(creds.get("username") or "")
    password = str(creds.get("password") or "")
    if not username or not password:
        return False

    cred_dir = os.path.join(data_dir, "trimclip")
    os.makedirs(cred_dir, mode=0o700, exist_ok=True)
    fd, cred_path = tempfile.mkstemp(prefix=".cred-", suffix=".json", dir=cred_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"username": username, "password": password}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(cred_path, 0o600)

        # 方案一：--credentials-file（凭据只在文件里，argv 不含密码）
        with_file = run(
            base_args + ["login", "--credentials-file", cred_path],
            env_extra={"TRIM_CLI_CREDENTIALS_FILE": cred_path},
        )
        if with_file.returncode == 0:
            return True

        # 方案二：stdin 交互输入（密码只在管道里）
        stdin_input = f"{username}\n{password}\n"
        with_stdin = run(
            base_args + ["login"],
            env_extra={"TRIM_CLI_CREDENTIALS_FILE": cred_path},
            stdin_input=stdin_input,
        )
        return with_stdin.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False
    finally:
        _secure_unlink(cred_path)


def _restart_state_path(data_dir: str) -> str:
    return os.path.join(data_dir, RESTART_STATE_FILE)


def _write_restart_state(data_dir: str, state: str, version: str = "", reason: str = "") -> None:
    payload = {
        "state": state,
        "version": version,
        "reason": reason,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _atomic_replace(
        _restart_state_path(data_dir),
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def pending_restart(data_dir: str) -> dict | None:
    """读取上次自动重启未完成的状态，供 check 接口回显。"""
    try:
        with open(_restart_state_path(data_dir), encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError):
        return None
    if isinstance(obj, dict) and obj.get("state") in ("pending", "failed") and is_version(str(obj.get("version", ""))):
        return obj
    return None


def _restart(data_dir: str, creds: dict | None, version: str = "", app_dir: str = "") -> tuple[bool, str]:
    """优先 appcenter-cli，回退 trim-cli；结果写入状态文件供下次检查读取。"""
    _write_restart_state(data_dir, "pending", version)
    cli = _appcenter_cli()
    if cli:
        state_path = _restart_state_path(data_dir)
        base_app = (app_dir or os.environ.get("TRIM_APPDEST")
                    or f"/vol1/@appcenter/{APP_NAME}")
        sock = os.path.join(base_app, "app.sock")
        script = (
            'cli="$1"; app="$2"; sock="$3"; state="$4"; ver="$5"; '
            '"$cli" stop "$app" >/dev/null 2>&1; sleep 2; '
            '"$cli" start "$app" >/dev/null 2>&1; '
            'ok=0; for i in 1 2 3 4 5 6; do '
            'if curl -sf --unix-socket "$sock" -H "X-Teaching-UI: 1" '
            'http://localhost/api/health >/dev/null 2>&1; then ok=1; break; fi; '
            'sleep 2; done; '
            'if [ "$ok" -eq 0 ]; then s=$("$cli" status "$app" 2>/dev/null | tr -d "\r"); '
            '[ "$s" = "running" ] && ok=1; fi; '
            'if [ "$ok" -eq 1 ]; then '
            'printf \'{"state":"ok","version":"%s"}\\n\' "$ver" > "$state"; '
            'else printf \'{"state":"failed","version":"%s","reason":"health-check-failed"}\\n\' '
            '"$ver" > "$state"; fi'
        )
        try:
            # detached：stop 会杀掉本进程，脚本由 appcenter 后台服务保留；子进程独立于进程组
            subprocess.Popen(
                ["/bin/sh", "-c", script, "sh", cli, APP_NAME, sock, state_path, version],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            _write_restart_state(data_dir, "failed", version, "appcenter-cli 启动失败")
            return False, f"appcenter-cli 启动失败：{exc}"
        # 在 asyncio.to_thread 里等待，不阻塞事件循环
        deadline = time.time() + 22
        while time.time() < deadline:
            try:
                with open(state_path, encoding="utf-8") as fh:
                    obj = json.load(fh)
                if obj.get("state") == "ok":
                    return True, "appcenter-cli"
                if obj.get("state") == "failed":
                    return False, "appcenter-cli 重启后健康检查未通过"
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        return False, "appcenter-cli 重启结果未确认"

    trim = _trim_cli()
    if not trim:
        _write_restart_state(data_dir, "failed", version, "未找到 appcenter-cli / trim-cli")
        return False, "未找到 appcenter-cli / trim-cli"

    env = dict(os.environ)
    session_dir = os.path.join(data_dir, "trimclip")
    os.makedirs(session_dir, mode=0o700, exist_ok=True)
    env.update({"HOME": env.get("HOME", f"/vol1/@apphome/{APP_NAME}"), "TRIM_CLI_CONFIG_DIR": session_dir, "TRIM_CLI_SESSION_STORAGE": "file"})
    base_args = [trim, "--host", "127.0.0.1", "--port", "53892", "--scheme", "ws", "--allow-insecure-ws", "--profile", "app"]

    def run(
        args: list[str],
        timeout: int = 25,
        env_extra: dict | None = None,
        stdin_input: str | None = None,
    ) -> subprocess.CompletedProcess:
        run_env = dict(env)
        if env_extra:
            run_env.update(env_extra)
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=run_env,
            input=stdin_input,
            check=False,
        )

    session_ok = False
    try:
        probe = run(base_args + ["app", "list"])
        session_ok = probe.returncode == 0 and "saved session is required" not in (probe.stderr or "")
    except (subprocess.SubprocessError, OSError):
        session_ok = False

    if not session_ok:
        if not creds or not creds.get("username") or not creds.get("password"):
            _write_restart_state(data_dir, "failed", version, "trim-cli 会话不可用且未提供 fnOS 凭据")
            return False, "trim-cli 会话不可用且未提供 fnOS 凭据"
        session_ok = _trim_cli_login(trim, base_args, run, data_dir, creds)
        creds = None  # 仅本次内存使用，不保留
    if not session_ok:
        _write_restart_state(data_dir, "failed", version, "trim-cli 登录失败")
        return False, "trim-cli 登录失败：会话不可用或 fnOS 凭据校验失败，请检查后重试"

    try:
        result = run(base_args + ["app", "restart", APP_NAME, "--yes"])
    except (subprocess.SubprocessError, OSError) as exc:
        _write_restart_state(data_dir, "failed", version, "trim-cli 重启失败")
        return False, f"trim-cli 重启失败：{exc}"
    ok = result.returncode == 0
    _write_restart_state(data_dir, "ok" if ok else "failed", version, "" if ok else "trim-cli 返回非零")
    return ok, ("trim-cli" if ok else f"trim-cli 重启返回 {result.returncode}")


def restart_apply(data_dir: str, creds: dict | None = None, app_dir: str = "") -> dict:
    """仅重试自动重启（上次更新已完成但重启失败时使用）。"""
    if not _apply_lock.acquire(timeout=5):
        return {"success": False, "restarting": False, "message": "已有热更任务在执行"}
    try:
        with _check_lock:
            _check_cache.clear()
        state = pending_restart(data_dir)
        if not state:
            return {"success": False, "restarting": False, "message": "没有待重启的更新"}
        version = str(state.get("version", ""))
        ok, reason = _restart(data_dir, creds, version=version, app_dir=app_dir)
        return {
            "success": ok,
            "restarting": ok,
            "version": version,
            "message": "已重新触发重启" if ok else f"重启重试失败：{reason}",
        }
    finally:
        _apply_lock.release()
