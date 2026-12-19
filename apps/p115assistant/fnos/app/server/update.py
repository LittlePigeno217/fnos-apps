# update.py — 115网盘助手 trim-cli 会话辅助（由 update.js 1:1 移植）
#
# FPK 自更新（checkUpdate/downloadUpdate/applyUpdate）已于 2026-09-21 下线（FP-4）：
# fpk 升级唯一通道是 App Center UI，应用内自更新已被 hotfix 功能热更取代。
# 本模块只保留 hotfix.py 需要的 trim-cli 会话探测/登录能力，不复存在更新下载逻辑。
"""trim-cli 会话探测/登录辅助。"""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Any, Iterable


def trimCliPath() -> str:
    """trim-cli 路径：优先用应用同卷的预装路径，回退常见位置。"""
    candidates = [
        "/usr/local/bin/trim-cli",
        "/usr/bin/trim-cli",
        "/vol1/1000/trim-cli",
    ]
    for p in candidates:
        try:
            if os.path.exists(p):
                return p
        except Exception:
            # ignore
            pass
    return ""


trim_cli_path = trimCliPath


def trimEnv(dataDir: str) -> dict:
    """trim-cli 执行环境：会话隔离到应用数据目录（升级保留，勿写全局 HOME）。"""
    session_dir = os.path.join(str(dataDir), "trimclip")
    try:
        os.makedirs(session_dir, mode=0o700, exist_ok=True)
        os.chmod(session_dir, 0o700)
    except Exception:
        # ignore
        pass
    env = dict(os.environ)
    env["HOME"] = os.environ.get("HOME") or "/vol1/@apphome/p115assistant"
    env["TRIM_CLI_CONFIG_DIR"] = session_dir
    env["TRIM_CLI_SESSION_STORAGE"] = "file"
    return env


trim_env = trimEnv


def trimArgs(*rest: Any) -> list:
    if len(rest) == 1 and isinstance(rest[0], (list, tuple)):
        rest = tuple(rest[0])
    return [
        "--host", "127.0.0.1",
        "--port", "53892",
        "--scheme", "ws",
        "--allow-insecure-ws",
        "--profile", "app",
        *rest,
    ]


trim_args = trimArgs


def _run_trim_cli_sync(args: Iterable[Any], env: dict | None) -> dict:
    cli = trimCliPath()
    if not cli:
        return {"code": -1, "out": "", "err": "未找到 trim-cli，请在 NAS 安装后重试"}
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
        return {"code": -2, "out": out, "err": str(err)}
    out = proc.stdout or ""
    err_out = proc.stderr or ""
    code = proc.returncode
    if code is None:
        code = -3
    elif code < 0:
        code = -3
    return {"code": code, "out": out, "err": err_out}


async def runTrimCli(args: Iterable[Any], env: dict | None = None) -> dict:
    return await asyncio.to_thread(_run_trim_cli_sync, list(args), env)


run_trim_cli = runTrimCli


async def trimHasSession(dataDir: str) -> bool:
    """探测是否已有可用会话（app list 无 session 时报 saved session is required）。"""
    env = trimEnv(dataDir)
    r = await runTrimCli(trimArgs("app", "list"), env)
    if (
        r.get("code") == 0
        and r.get("out")
        and "saved session is required" not in (r.get("err") or "")
        and "list" in (r.get("out") or "")
    ):
        return True
    return False


trim_has_session = trimHasSession


async def trimCliLogin(dataDir: str, username: Any, password: Any) -> dict:
    """用内置凭据登录 trim-cli（会话写应用数据目录）。"""
    if not username or not password:
        return {"code": -1, "err": "缺少凭据"}
    env = trimEnv(dataDir)
    return await runTrimCli(trimArgs("login", "-u", username, "-p", password), env)


trim_cli_login = trimCliLogin

__all__ = [
    "trimCliPath",
    "trim_cli_path",
    "trimEnv",
    "trim_env",
    "trimArgs",
    "trim_args",
    "runTrimCli",
    "run_trim_cli",
    "trimHasSession",
    "trim_has_session",
    "trimCliLogin",
    "trim_cli_login",
]
