"""checkin 配置存储：与旧 Node 版 checkin_config.json 完全兼容。

- 读取时解密凭据（失败保留密文，不清空）；写入时只加密凭据字段；
- 未知顶层字段与其余站点配置原样保留，便于后续分批迁移；
- 对外只暴露布尔标志，绝不回传明文密码/Cookie。
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from pathlib import Path

from crypto import SecretBox, is_credential_key

CONFIG_NAME = "checkin_config.json"
SITE_SLUGS = ("right_forum", "ypojie")
SITE_FIELDS = {
    "right_forum": (
        {"key": "username", "type": "text"},
        {"key": "password", "type": "password"},
        {"key": "cookie", "type": "password"},
    ),
    "ypojie": (
        {"key": "username", "type": "text"},
        {"key": "password", "type": "password"},
    ),
}
PROXY_URL_RE = re.compile(r"^(https?|socks5h?)://", re.I)

DEFAULT_CONFIG: dict = {
    "enabled": False,
    "version": "2.1.8",
    "cron": "08:10",
    "notify_enabled": True,
    "retry_count": 3,
    "feishu_webhook": "",
    "proxy_enabled": False,
    "proxy_url": "",
    "sites": {
        "right_forum": {"enabled": False, "use_proxy": False, "accounts": []},
        "ypojie": {"enabled": False, "use_proxy": False, "accounts": []},
    },
    "sched_last_full": "",
    "sched_catchup_count": 0,
    "sched_today_fail": {},
    "sched_fail_date": "",
}


class ConfigValidationError(Exception):
    """用户配置校验失败。"""


def config_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / CONFIG_NAME


def _credential_keys(slug: str, account: dict) -> list[str]:
    keys = [
        f["key"]
        for f in SITE_FIELDS.get(slug, ())
        if f["type"] == "password" or is_credential_key(f["key"])
    ]
    if "session" not in keys:
        keys.append("session")
    for key in account:
        if is_credential_key(key) and key not in keys:
            keys.append(key)
    return keys


def _walk_accounts(cfg: dict):
    sites = cfg.get("sites")
    if not isinstance(sites, dict):
        return
    for slug, site in sites.items():
        if not isinstance(site, dict) or not isinstance(site.get("accounts"), list):
            continue
        for acc in site["accounts"]:
            if isinstance(acc, dict):
                yield slug, acc


def decrypt_in_place(cfg: dict, box: SecretBox) -> list[dict]:
    errors = []
    for slug, acc in _walk_accounts(cfg):
        for key in _credential_keys(slug, acc):
            value = acc.get(key)
            if key == "session":
                if isinstance(value, str) and box.is_encrypted(value):
                    try:
                        plain = box.decrypt(value)
                        if isinstance(plain, str):
                            acc[key] = json.loads(plain)
                    except Exception as exc:
                        errors.append({"site": slug, "field": key, "reason": str(exc)})
                continue
            if isinstance(value, str) and box.is_encrypted(value):
                try:
                    acc[key] = box.decrypt(value)
                except Exception as exc:
                    errors.append({"site": slug, "field": key, "reason": str(exc)})
    return errors


def encrypt_for_disk(cfg: dict, box: SecretBox) -> dict:
    copy_cfg = copy.deepcopy(cfg)
    for slug, acc in _walk_accounts(copy_cfg):
        for key in _credential_keys(slug, acc):
            value = acc.get(key)
            if key == "session":
                if isinstance(value, dict):
                    acc[key] = box.encrypt(json.dumps(value, ensure_ascii=False))
                elif isinstance(value, str) and value and not box.is_encrypted(value):
                    acc[key] = box.encrypt(value)
                continue
            if isinstance(value, str) and value != "" and not box.is_encrypted(value):
                acc[key] = box.encrypt(value)
    return copy_cfg


def _backup_corrupt(path: Path) -> None:
    try:
        if not path.exists():
            return
        ts = time.strftime("%Y%m%d-%H%M%S")
        dst = path.with_name(f"{path.name}.corrupt-{ts}")
        dst.write_bytes(path.read_bytes())
    except OSError:
        pass


def load_config(data_dir: str | Path, box: SecretBox | None = None) -> tuple[dict, list[dict]]:
    path = config_path(data_dir)
    box = box or SecretBox(data_dir=data_dir)
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG), []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("配置根节点不是对象")
    except (OSError, ValueError, json.JSONDecodeError):
        _backup_corrupt(path)
        return copy.deepcopy(DEFAULT_CONFIG), []

    errors = decrypt_in_place(raw, box)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    for key, value in raw.items():
        if key == "version":
            continue  # 版本永远反映当前代码常量
        cfg[key] = value
    cfg["version"] = DEFAULT_CONFIG["version"]
    raw_sites = cfg.get("sites")
    sites = dict(copy.deepcopy(DEFAULT_CONFIG["sites"]))
    if isinstance(raw_sites, dict):
        sites.update(raw_sites)
    cfg["sites"] = sites
    for slug in SITE_SLUGS:
        raw_site = sites.get(slug)
        site = dict(copy.deepcopy(DEFAULT_CONFIG["sites"][slug]))
        if isinstance(raw_site, dict):
            site.update(raw_site)
        sites[slug] = site
        site.setdefault("enabled", False)
        site.setdefault("use_proxy", False)
        if not isinstance(site.get("accounts"), list):
            site["accounts"] = []
    return cfg, errors


def save_config(data_dir: str | Path, cfg: dict, box: SecretBox | None = None) -> None:
    path = config_path(data_dir)
    box = box or SecretBox(data_dir=data_dir)
    disk = encrypt_for_disk(cfg, box)
    disk["version"] = DEFAULT_CONFIG["version"]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(disk, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _mask_account(slug: str, acc: dict) -> dict:
    allowed = {f["key"] for f in SITE_FIELDS.get(slug, ())}
    result = {"id": str(acc.get("id") or "")}
    for key in sorted(allowed):
        if key == "username":
            result["username"] = str(acc.get("username") or "")
        else:
            result["has_" + key] = bool(acc.get(key))
    result["last_login_date"] = str(acc.get("last_login_date") or "")
    return result


def public_config(cfg: dict) -> dict:
    """对外只回布尔标志，绝不回传明文凭据。"""
    sites = {}
    for slug, site in (cfg.get("sites") or {}).items():
        if not isinstance(site, dict):
            continue
        accounts = [_mask_account(slug, acc) for acc in site.get("accounts", []) if isinstance(acc, dict)]
        sites[slug] = {
            "enabled": bool(site.get("enabled")),
            "use_proxy": bool(site.get("use_proxy")),
            "accounts": accounts,
        }
    try:
        retry_count = int(cfg.get("retry_count") or DEFAULT_CONFIG["retry_count"])
    except (TypeError, ValueError):
        retry_count = DEFAULT_CONFIG["retry_count"]
    return {
        "version": cfg.get("version", DEFAULT_CONFIG["version"]),
        "enabled": bool(cfg.get("enabled")),
        "cron": str(cfg.get("cron") or DEFAULT_CONFIG["cron"]),
        "notify_enabled": bool(cfg.get("notify_enabled")),
        "retry_count": retry_count,
        "feishu_webhook": str(cfg.get("feishu_webhook") or ""),
        "proxy_enabled": bool(cfg.get("proxy_enabled")),
        "proxy_url": str(cfg.get("proxy_url") or ""),
        "sites": sites,
    }


def mark_logged_in(data_dir: str | Path, slug: str, account_id: str,
                   date: str, box: SecretBox | None = None) -> None:
    """登录成功后记录当日日期（本地已领标记，替代不可靠的站点侧信号）。"""
    if slug not in SITE_SLUGS:
        return
    cfg, _ = load_config(data_dir, box)
    for acc in (cfg["sites"].get(slug, {}).get("accounts") or []):
        if isinstance(acc, dict) and str(acc.get("id") or "") == account_id:
            acc["last_login_date"] = date
            break
    save_config(data_dir, cfg, box)


def update_site_config(data_dir: str | Path, slug: str, payload: dict,
                       box: SecretBox | None = None) -> dict:
    """只更新单个站点配置，其余站点与顶层配置原样保留。"""
    if slug not in SITE_SLUGS:
        raise ConfigValidationError(f"未知站点：{slug}")
    if not isinstance(payload, dict):
        raise ConfigValidationError("配置格式不正确")
    cfg, _ = load_config(data_dir, box)
    site = cfg["sites"].setdefault(slug, {"enabled": False, "use_proxy": False, "accounts": []})
    if "enabled" in payload:
        site["enabled"] = bool(payload["enabled"])
    if "use_proxy" in payload:
        site["use_proxy"] = bool(payload["use_proxy"])
    if "accounts" in payload:
        incoming = payload["accounts"]
        if not isinstance(incoming, list):
            raise ConfigValidationError("账号列表格式不正确")
        allowed = {f["key"] for f in SITE_FIELDS.get(slug, ())}
        old_by_id = {
            str(a.get("id") or ""): a
            for a in site.get("accounts", [])
            if isinstance(a, dict) and a.get("id")
        }
        accounts = []
        for idx, item in enumerate(incoming):
            if not isinstance(item, dict):
                raise ConfigValidationError("账号格式不正确")
            acc_id = str(item.get("id") or f"a{idx + 1}")
            old = old_by_id.get(acc_id, {})
            acc = {"id": acc_id}
            # 保留本地运行时字段（如 last_login_date），仅凭据字段随表单更新
            if old.get("last_login_date"):
                acc["last_login_date"] = old["last_login_date"]
            for key in allowed:
                provided = item.get(key)
                if provided is None:
                    value = old.get(key, "")
                elif isinstance(provided, str):
                    value = provided.strip()
                else:
                    raise ConfigValidationError(f"字段 {key} 必须是文本")
                # 空密码/空 Cookie 表示不修改已保存凭据，方便仅改用户名
                if key != "username" and value == "" and old.get(key):
                    value = old.get(key)
                acc[key] = value
            if not any(str(acc.get(key) or "").strip() for key in allowed):
                raise ConfigValidationError("账号信息不能为空，请填写凭据")
            accounts.append(acc)
        site["accounts"] = accounts
    save_config(data_dir, cfg, box)
    return public_config(cfg)
