"""AVHelper 功能热更新（不更新 FPK）。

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

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request

import version

REPO_OWNER = "LittlePigeno217"
REPO_NAME = "fnos-apps"
APP_NAME = "avhelper"

_DEFAULT_MANIFEST_URL = (
    f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/main/apps/{APP_NAME}/runtime-manifest.json"
)
RAW_BASE = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/main/apps/{APP_NAME}/fnos"

MIRRORS = ("https://ghproxy.net/", "https://ghproxy.com/")
FETCH_TIMEOUT = 10
MANIFEST_MAX_BYTES = 2 * 1024 * 1024
FILE_MAX_BYTES = 8 * 1024 * 1024
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_UA = f"{APP_NAME}-hotfix/1.0"

_apply_lock = threading.Lock()


class HotfixError(Exception):
    pass


def manifest_url() -> str:
    return os.environ.get("AVHELPER_MANIFEST_URL") or _DEFAULT_MANIFEST_URL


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


def _fetch(url: str, max_bytes: int) -> bytes:
    """有界下载：超时 + 字节上限。"""
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
        if getattr(resp, "status", 200) >= 400:
            raise HotfixError(f"HTTP {resp.status}")
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HotfixError("响应体超出上限")
    return data


def _bust(url: str) -> str:
    return url + ("&" if "?" in url else "?") + f"t={int(time.time() * 1000)}"


def _fetch_with_mirror(url: str, max_bytes: int) -> bytes:
    """主源优先；失败才依次尝试镜像（串行，镜像不能抢先）。"""
    last: Exception | None = None
    for base in (None, *MIRRORS):
        try:
            return _fetch((base + url) if base else url, max_bytes)
        except Exception as exc:  # noqa: BLE001 - 记录最后一次错误后继续
            last = exc
    raise HotfixError(f"下载失败：{last}")


def fetch_manifest() -> dict:
    """拉取并严格校验远程清单（仅主源，不走镜像）。"""
    try:
        buf = _fetch(_bust(manifest_url()), MANIFEST_MAX_BYTES)
    except HotfixError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HotfixError(f"拉取热更清单失败：{exc}") from exc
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


def check_hotfix(app_dir: str, data_dir: str) -> dict:
    """比对本地文件与远程清单。"""
    manifest = fetch_manifest()
    changed = _diff(manifest, app_dir)
    current = _local_version(data_dir)
    return {
        "current_version": current,
        "remote_version": manifest["version"],
        "changed": changed,
        "up_to_date": len(changed) == 0,
    }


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
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(data_dir, "patches", "backup", stamp)
    for rel in rels:
        src = os.path.join(app_dir, rel)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(backup_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    return backup_dir


def _rollback(app_dir: str, backup_dir: str, rels: list[str]) -> list[str]:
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


def _download_verified(rel: str, expected_sha: str) -> bytes:
    url = _bust(f"{RAW_BASE}/{raw_rel(rel)}")
    data = _fetch_with_mirror(url, FILE_MAX_BYTES)
    if _sha256_bytes(data) != expected_sha:
        # CDN 传播窗口：清单与文件异步传播时可能短暂不一致 → 换镜像再试一次
        data = _fetch_with_mirror(_bust(f"{RAW_BASE}/{raw_rel(rel)}"), FILE_MAX_BYTES)
    if _sha256_bytes(data) != expected_sha:
        raise HotfixError(f"SHA-256 校验失败：{rel}（CDN 缓存未同步，请稍后重试）")
    return data


def apply_hotfix(app_dir: str, data_dir: str, creds: dict | None = None) -> dict:
    """下载变更文件并原子替换，然后触发自动重启。"""
    if not _apply_lock.acquire(timeout=5):
        return {"success": False, "applied": [], "message": "已有热更任务在执行", "restarting": False, "version": ""}
    try:
        manifest = fetch_manifest()
        changed = _diff(manifest, app_dir)
        if not changed:
            return {
                "success": True,
                "applied": [],
                "message": "已是最新功能版本",
                "restarting": False,
                "version": manifest["version"],
            }
        backup_dir = _backup(app_dir, data_dir, [item["rel"] for item in changed])
        applied: list[str] = []
        try:
            for item in changed:
                data = _download_verified(item["rel"], item["sha256"])
                _atomic_replace(os.path.join(app_dir, item["rel"]), data)
                applied.append(item["rel"])
        except Exception as exc:  # noqa: BLE001 - 失败回滚后统一报错
            rolled = _rollback(app_dir, backup_dir, applied)
            raise HotfixError(f"热更失败，已回滚 {len(rolled)} 个文件：{exc}") from exc

        _atomic_replace(
            os.path.join(data_dir, "runtime-manifest.json"),
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )

        restart_ok, restart_reason = _restart(data_dir, creds)
        if restart_ok:
            return {
                "success": True,
                "applied": applied,
                "message": f"功能已更新并自动重启（v{manifest['version']}，{len(applied)} 文件）",
                "restarting": True,
                "version": manifest["version"],
            }
        return {
            "success": True,
            "applied": applied,
            "message": f"功能已更新，自动重启未生效（{restart_reason}；请在应用中心重启应用）",
            "restarting": False,
            "version": manifest["version"],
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


def _restart(data_dir: str, creds: dict | None) -> tuple[bool, str]:
    """优先 appcenter-cli（root 免凭据），回退 trim-cli 会话。"""
    cli = _appcenter_cli()
    if cli:
        # detached：stop 会杀掉本进程，start 由 appcenter 后台服务拉起；脚本不受影响
        script = f'"{cli}" stop {APP_NAME} >/dev/null 2>&1; sleep 2; "{cli}" start {APP_NAME} >/dev/null 2>&1'
        try:
            subprocess.Popen(
                ["/bin/sh", "-c", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            return True, "appcenter-cli"
        except OSError as exc:
            return False, f"appcenter-cli 启动失败：{exc}"

    trim = _trim_cli()
    if not trim:
        return False, "未找到 appcenter-cli / trim-cli"

    env = dict(os.environ)
    session_dir = os.path.join(data_dir, "trimclip")
    os.makedirs(session_dir, mode=0o700, exist_ok=True)
    env.update({"HOME": env.get("HOME", f"/vol1/@apphome/{APP_NAME}"), "TRIM_CLI_CONFIG_DIR": session_dir, "TRIM_CLI_SESSION_STORAGE": "file"})
    base_args = [trim, "--host", "127.0.0.1", "--port", "53892", "--scheme", "ws", "--allow-insecure-ws", "--profile", "app"]

    def run(args: list[str], timeout: int = 25) -> subprocess.CompletedProcess:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, check=False)

    session_ok = False
    try:
        probe = run(base_args + ["app", "list"])
        session_ok = probe.returncode == 0 and "saved session is required" not in (probe.stderr or "")
    except (subprocess.SubprocessError, OSError):
        session_ok = False

    if not session_ok:
        if not creds or not creds.get("username") or not creds.get("password"):
            return False, "trim-cli 会话不可用且未提供 fnOS 凭据"
        try:
            login = run(base_args + ["login", "-u", str(creds["username"]), "-p", str(creds["password"])])
            session_ok = login.returncode == 0
        except (subprocess.SubprocessError, OSError):
            session_ok = False
        finally:
            creds = None  # 仅本次内存使用，不保留
    if not session_ok:
        return False, "trim-cli 登录失败"

    try:
        result = run(base_args + ["app", "restart", APP_NAME, "--yes"])
    except (subprocess.SubprocessError, OSError) as exc:
        return False, f"trim-cli 重启失败：{exc}"
    return (result.returncode == 0), ("trim-cli" if result.returncode == 0 else "trim-cli 重启返回非零")
