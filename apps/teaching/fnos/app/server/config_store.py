"""教材管理 配置读写（config.json，schema version 1）。

设计要点：
- 默认值安全：文件缺失、损坏、字段类型不对，一律回落默认值并自愈（坏文件改名
  留证后重写默认配置），绝不因配置问题起不来。
- 白名单 + 类型校验：PUT 只接受 schema 内字段，未知字段丢弃；非法值报错且不落盘
  （整次更新要么全生效、要么不动）。
- 原子写：临时文件 + fsync + os.replace；写前把上一版备份为 config.json.bak。
- 凭据加密：sites[].apiKey / sites[].cookie / downloader.password 用 crypto 模块
  AES-256-GCM 加密落盘；对外只回 hasApiKey / hasCookie / hasPassword 布尔标志。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading

import crypto
# P2-4：功能版本单一事实源在 version.py；config_store 只读它，不再与 schema 版本混用。
from version import VERSION as RELEASE_VERSION

CONFIG_VERSION = 1
# P2-4：拆开两种"版本"语义——schema_version 是 config.json 结构版本（决定如何迁移），
# release_version 是应用功能版本（1.0.0）。旧的 `version` 字段保留 =schema_version 以兼容
# 既有测试与调用方；新字段供 UI/后续迁移逻辑使用，禁止再拿 config.version 当功能版本。
SCHEMA_VERSION = CONFIG_VERSION
SITE_TYPES = ("mteam", "rousi")
# P2-8：刮削源白名单与 backend/scrapers/__init__.py 的 SOURCE_MODULES 对齐。
# 这里不 import scrapers，避免 config_store -> scrape -> config_store 循环依赖；
# 新增源时两处同步更新。jav321 走 detail fallback，历史配置兼容，一并保留。
SCRAPE_SOURCES = ("javbus", "javdb", "jav321", "avsox", "avmoo", "fc2", "dmm")
SCRAPE_SOURCE_MAX = 20
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ConfigValidationError(Exception):
    """配置校验错误；HTTP 层映射为 400 invalid_config。"""

    code = "invalid_config"


def default_config() -> dict:
    return {
        "version": SCHEMA_VERSION,
        # P2-4：明确的双版本字段，旧 `version` 保留兼容（=schema）。
        "schema_version": SCHEMA_VERSION,
        "release_version": RELEASE_VERSION,
        "sites": [],
        # DEPRECATED(P2-7)：BT 源真正生效在 DB kv（bt_sources），改这里不影响运行时。
        "btSources": [],
        "downloader": {"host": "", "port": 8080, "username": "", "password": "", "enabled": False},
        "mediaRoot": "",
        "downloadDir": "",
        "archiveDir": "",
        "scrape": {"enabled": False, "sources": [], "proxyEnc": ""},
        # DEPRECATED(P2-7)：评分规则真正生效在 db.get_rule()，改这里不影响运行时。
        "rules": {"minSeeders": 0, "preferChinese": True},
        "github": {"tokenEnc": ""},
    }


def _is_obj(value) -> bool:
    return isinstance(value, dict)


def _is_int(value) -> bool:
    """真正的整数（排除 bool）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _as_str(value, field: str, max_len: int = 0) -> str:
    if not isinstance(value, str):
        raise ConfigValidationError(f"{field} 必须是字符串")
    text = value.strip()
    if max_len and len(text) > max_len:
        raise ConfigValidationError(f"{field} 长度不能超过 {max_len} 个字符")
    return text


def _as_bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigValidationError(f"{field} 必须是布尔值")
    return value


def _as_int(value, field: str, lo: int, hi: int) -> int:
    # bool 是 int 子类，需显式排除
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigValidationError(f"{field} 必须是整数")
    if value < lo or value > hi:
        raise ConfigValidationError(f"{field} 必须在 {lo}~{hi} 之间")
    return value


def _as_str_array(value, field: str, max_items: int) -> list[str]:
    if not isinstance(value, list):
        raise ConfigValidationError(f"{field} 必须是字符串数组")
    if len(value) > max_items:
        raise ConfigValidationError(f"{field} 最多 {max_items} 项")
    return [s for s in (_as_str(item, f"{field}[{i}]", 200) for i, item in enumerate(value)) if s]


def _keep_or_encrypt(raw: dict, field: str, prev: dict, where: str) -> str:
    """凭据字段：键缺失→沿用旧密文；空串→清除；已是密文→原样；其它→加密。"""
    if field not in raw:
        prev_val = prev.get(field) if _is_obj(prev) else ""
        return prev_val if isinstance(prev_val, str) else ""
    value = _as_str(raw[field], f"{where}.{field}", 4096)
    if not value:
        return ""
    if crypto.is_encrypted(value):
        return value
    return crypto.encrypt_value(value)


def _site_id(raw_id, type_: str, index: int, used: set[str]) -> tuple[str, bool]:
    """返回 (id, 是否自动生成)。

    自动生成的 id（空/非法/重复时兜底产生的 type_-n）不得从旧配置继承凭据，
    否则两个站点共用同一个兜底 id 时会互相串用 apiKey/cookie（P2-5）。
    """
    rid = raw_id.strip() if isinstance(raw_id, str) else ""
    auto = False
    if not rid or not ID_RE.match(rid) or rid in used:
        auto = True
        n = index + 1
        while f"{type_}-{n}" in used:
            n += 1
        rid = f"{type_}-{n}"
    used.add(rid)
    return rid, auto


def _bt_id(raw_id, index: int, used: set[str]) -> str:
    rid = raw_id.strip() if isinstance(raw_id, str) else ""
    if not rid or not ID_RE.match(rid) or rid in used:
        n = index + 1
        while f"bt-{n}" in used:
            n += 1
        rid = f"bt-{n}"
    used.add(rid)
    return rid


def normalize_sites(value, previous_sites) -> list[dict]:
    if not isinstance(value, list):
        raise ConfigValidationError("sites 必须是数组")
    if len(value) > 50:
        raise ConfigValidationError("sites 最多 50 个站点")
    prev_by_id = {}
    for item in previous_sites or []:
        if _is_obj(item) and isinstance(item.get("id"), str):
            prev_by_id[item["id"]] = item
    used: set[str] = set()
    out = []
    for i, raw in enumerate(value):
        if not _is_obj(raw):
            raise ConfigValidationError(f"sites[{i}] 必须是对象")
        type_ = _as_str(raw.get("type"), f"sites[{i}].type", 16)
        if type_ not in SITE_TYPES:
            raise ConfigValidationError(f"sites[{i}].type 只支持 {' / '.join(SITE_TYPES)}")
        sid, sid_auto = _site_id(raw.get("id"), type_, i, used)
        # 自动生成的 id 无稳定归属，不继承旧凭据，避免串号（P2-5）。
        prev = {} if sid_auto else prev_by_id.get(sid, {})
        name = _as_str(raw.get("name", ""), f"sites[{i}].name", 100)
        enabled = True if raw.get("enabled") is None else _as_bool(raw["enabled"], f"sites[{i}].enabled")
        base_url = _as_str(raw.get("baseUrl", ""), f"sites[{i}].baseUrl", 300)
        out.append(
            {
                "id": sid,
                "name": name,
                "type": type_,
                "enabled": enabled,
                "baseUrl": base_url,
                "apiKey": _keep_or_encrypt(raw, "apiKey", prev, f"sites[{i}]"),
                "cookie": _keep_or_encrypt(raw, "cookie", prev, f"sites[{i}]"),
            }
        )
    return out


def normalize_bt_sources(value) -> list[dict]:
    if not isinstance(value, list):
        raise ConfigValidationError("btSources 必须是数组")
    if len(value) > 50:
        raise ConfigValidationError("btSources 最多 50 个来源")
    used: set[str] = set()
    out = []
    for i, raw in enumerate(value):
        if not _is_obj(raw):
            raise ConfigValidationError(f"btSources[{i}] 必须是对象")
        name = _as_str(raw.get("name", ""), f"btSources[{i}].name", 100)
        url = _as_str(raw.get("url", ""), f"btSources[{i}].url", 500)
        enabled = True if raw.get("enabled") is None else _as_bool(raw["enabled"], f"btSources[{i}].enabled")
        out.append({"id": _bt_id(raw.get("id"), i, used), "name": name, "url": url, "enabled": enabled})
    return out


def _normalize_downloader(raw, previous) -> dict:
    prev = previous if _is_obj(previous) else {}
    if raw is None:
        return {
            "host": prev.get("host") if isinstance(prev.get("host"), str) else "",
            "port": prev.get("port") if _is_int(prev.get("port")) else 8080,
            "username": prev.get("username") if isinstance(prev.get("username"), str) else "",
            "password": prev.get("password") if isinstance(prev.get("password"), str) else "",
            "enabled": prev.get("enabled") if isinstance(prev.get("enabled"), bool) else False,
        }
    if not _is_obj(raw):
        raise ConfigValidationError("downloader 必须是对象")
    return {
        "host": _as_str(raw.get("host", ""), "downloader.host", 300),
        "port": 8080 if raw.get("port") is None else _as_int(raw["port"], "downloader.port", 1, 65535),
        "username": _as_str(raw.get("username", ""), "downloader.username", 100),
        "password": _keep_or_encrypt(raw, "password", prev, "downloader"),
        "enabled": False if raw.get("enabled") is None else _as_bool(raw["enabled"], "downloader.enabled"),
    }


def normalize_scrape_sources(value) -> list[str]:
    """刮削来源规范化：只保留 javbus/jav321/javdb，大小写不敏感、去重、保持顺序。"""
    if not isinstance(value, list):
        raise ConfigValidationError("scrape.sources 必须是字符串数组")
    if len(value) > SCRAPE_SOURCE_MAX:
        raise ConfigValidationError(f"scrape.sources 最多 {SCRAPE_SOURCE_MAX} 项")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if name not in SCRAPE_SOURCES or name in out:
            continue
        out.append(name)
    return out


def _normalize_scrape_proxy(raw: dict, prev: dict) -> str:
    """代理凭据：键缺失→沿用旧密文；空串→清除；其它→加密。不落明文。"""
    if "proxy" not in raw:
        old = prev.get("proxyEnc")
        return old if isinstance(old, str) else ""
    value = raw.get("proxy")
    if value is None:
        old = prev.get("proxyEnc")
        return old if isinstance(old, str) else ""
    text = _as_str(value, "scrape.proxy", 4096)
    if not text:
        return ""
    if crypto.is_encrypted(text):
        return text
    return crypto.encrypt_value(text)


def _normalize_scrape(raw, previous) -> dict:
    prev = previous if _is_obj(previous) else {}
    if raw is None:
        sources = prev.get("sources")
        try:
            norm_sources = normalize_scrape_sources(sources) if isinstance(sources, list) else []
        except ConfigValidationError:
            norm_sources = []
        proxy_enc = prev.get("proxyEnc")
        return {
            "enabled": prev.get("enabled") if isinstance(prev.get("enabled"), bool) else False,
            "sources": norm_sources,
            "proxyEnc": proxy_enc if isinstance(proxy_enc, str) else "",
        }
    if not _is_obj(raw):
        raise ConfigValidationError("scrape 必须是对象")
    enabled = False if raw.get("enabled") is None else _as_bool(raw["enabled"], "scrape.enabled")
    sources = [] if raw.get("sources") is None else normalize_scrape_sources(raw["sources"])
    return {"enabled": enabled, "sources": sources, "proxyEnc": _normalize_scrape_proxy(raw, prev)}


def _normalize_github(raw, previous) -> dict:
    """GitHub 令牌：明文 token→加密；tokenEnc 原样；都缺→沿用旧密文。不落明文。"""
    prev = previous if _is_obj(previous) else {}
    old_enc = prev.get("tokenEnc")
    old_enc = old_enc if isinstance(old_enc, str) else ""
    if raw is None:
        return {"tokenEnc": old_enc}
    if not _is_obj(raw):
        raise ConfigValidationError("github 必须是对象")
    if "token" in raw:
        text = _as_str(raw["token"], "github.token", 4096)
        if not text:
            return {"tokenEnc": ""}
        if crypto.is_encrypted(text):
            return {"tokenEnc": text}
        return {"tokenEnc": crypto.encrypt_value(text)}
    if "tokenEnc" in raw:
        enc = _as_str(raw["tokenEnc"], "github.tokenEnc", 4096)
        return {"tokenEnc": enc}
    return {"tokenEnc": old_enc}


def _normalize_rules(raw, previous) -> dict:
    prev = previous if _is_obj(previous) else {}
    if raw is None:
        return {
            "minSeeders": prev.get("minSeeders") if _is_int(prev.get("minSeeders")) else 0,
            "preferChinese": prev.get("preferChinese") if isinstance(prev.get("preferChinese"), bool) else True,
        }
    if not _is_obj(raw):
        raise ConfigValidationError("rules 必须是对象")
    min_seeders = 0 if raw.get("minSeeders") is None else _as_int(raw["minSeeders"], "rules.minSeeders", 0, 1_000_000)
    prefer = True if raw.get("preferChinese") is None else _as_bool(raw["preferChinese"], "rules.preferChinese")
    return {"minSeeders": min_seeders, "preferChinese": prefer}


def normalize_config(payload, previous=None, mode: str = "update") -> dict:
    """把输入规范成完整配置。mode=update 只接受出现过的顶层字段（部分更新）。"""
    prev = previous if _is_obj(previous) else default_config()
    raw = payload if _is_obj(payload) else {}
    out = {"version": SCHEMA_VERSION, "schema_version": SCHEMA_VERSION, "release_version": RELEASE_VERSION}

    if mode == "update" and "sites" not in raw:
        out["sites"] = prev.get("sites") or []
    else:
        out["sites"] = normalize_sites(raw.get("sites", prev.get("sites") or []), prev.get("sites"))

    if mode == "update" and "btSources" not in raw:
        out["btSources"] = prev.get("btSources") or []
    else:
        out["btSources"] = normalize_bt_sources(raw.get("btSources", prev.get("btSources") or []))

    out["downloader"] = _normalize_downloader(raw.get("downloader"), prev.get("downloader"))

    for key in ("mediaRoot", "downloadDir", "archiveDir"):
        if mode == "update" and key not in raw:
            out[key] = prev.get(key) if isinstance(prev.get(key), str) else ""
        else:
            out[key] = _as_str(raw.get(key, ""), key, 1000)

    out["scrape"] = _normalize_scrape(raw.get("scrape"), prev.get("scrape"))
    out["rules"] = _normalize_rules(raw.get("rules"), prev.get("rules"))
    out["github"] = _normalize_github(raw.get("github"), prev.get("github"))
    return out


def normalize_config_lenient(payload, previous=None) -> dict:
    """读文件时宽松模式：字段坏了只丢该字段，不整体失败。"""
    prev = previous if _is_obj(previous) else default_config()
    raw = payload if _is_obj(payload) else {}
    out = default_config()

    def safe(fn, fallback):
        try:
            return fn()
        except Exception:  # noqa: BLE001 - 宽松读取，坏字段丢弃
            return fallback

    # 键缺失 ≠ 用户清空：文件里没有 sites/btSources 时沿用旧值，
    # 避免配置里少写一个字段就把已配置的站点悄悄清掉。
    # 键存在但内容非法时仍然按坏字段丢弃（existing 测试依赖此行为）。
    if "sites" in raw:
        out["sites"] = safe(lambda: normalize_sites(raw.get("sites"), prev.get("sites")), [])
    else:
        out["sites"] = prev.get("sites") or []
    if "btSources" in raw:
        out["btSources"] = safe(lambda: normalize_bt_sources(raw.get("btSources")), [])
    else:
        out["btSources"] = prev.get("btSources") or []
    out["downloader"] = safe(lambda: _normalize_downloader(raw.get("downloader"), prev.get("downloader")), default_config()["downloader"])
    for key in ("mediaRoot", "downloadDir", "archiveDir"):
        out[key] = raw[key].strip() if isinstance(raw.get(key), str) else ""
    out["scrape"] = safe(lambda: _normalize_scrape(raw.get("scrape"), prev.get("scrape")), default_config()["scrape"])
    out["rules"] = safe(lambda: _normalize_rules(raw.get("rules"), prev.get("rules")), default_config()["rules"])
    out["github"] = safe(lambda: _normalize_github(raw.get("github"), prev.get("github")), default_config()["github"])
    return out


def public_config(config: dict) -> dict:
    """对外公开视图：凭据只回布尔标志，绝不回明文或密文。"""
    c = config if _is_obj(config) else default_config()
    dl = c.get("downloader") if _is_obj(c.get("downloader")) else {}
    scrape = c.get("scrape") if _is_obj(c.get("scrape")) else {}
    rules = c.get("rules") if _is_obj(c.get("rules")) else {}
    github = c.get("github") if _is_obj(c.get("github")) else {}
    return {
        "version": SCHEMA_VERSION,
        # P2-4：对外同时给出明确的双版本；旧 `version` 保持 =schema 兼容。
        "schema_version": SCHEMA_VERSION,
        "release_version": RELEASE_VERSION,
        "sites": [
            {
                "id": s.get("id", ""),
                "name": s.get("name", ""),
                "type": s.get("type", ""),
                "enabled": bool(s.get("enabled")),
                "baseUrl": s.get("baseUrl", ""),
                "hasApiKey": bool(crypto.decrypt_value(s.get("apiKey", ""))),
                "hasCookie": bool(crypto.decrypt_value(s.get("cookie", ""))),
            }
            for s in (c.get("sites") or [])
            if _is_obj(s)
        ],
        "btSources": [
            {"id": b.get("id", ""), "name": b.get("name", ""), "url": b.get("url", ""), "enabled": bool(b.get("enabled"))}
            for b in (c.get("btSources") or [])
            if _is_obj(b)
        ],
        "downloader": {
            "host": dl.get("host", ""),
            "port": dl.get("port", 8080),
            "username": dl.get("username", ""),
            "hasPassword": bool(crypto.decrypt_value(dl.get("password", ""))),
            "enabled": bool(dl.get("enabled")),
        },
        "mediaRoot": c.get("mediaRoot", ""),
        "downloadDir": c.get("downloadDir", ""),
        "archiveDir": c.get("archiveDir", ""),
        "scrape": {
            "enabled": bool(scrape.get("enabled")),
            "sources": [s for s in (scrape.get("sources") or []) if isinstance(s, str)],
            "hasProxy": bool(crypto.decrypt_value(scrape.get("proxyEnc", ""))),
        },
        "rules": {
            "minSeeders": rules.get("minSeeders", 0) if _is_int(rules.get("minSeeders")) else 0,
            "preferChinese": bool(rules.get("preferChinese")),
        },
        "github": {"hasToken": bool(crypto.decrypt_value(github.get("tokenEnc", "")))},
    }


def downloader_password(config: dict) -> str:
    """取下载器明文密码（仅供 test-downloader 内部使用，禁止回传）。"""
    dl = config.get("downloader") if _is_obj(config) and _is_obj(config.get("downloader")) else {}
    return crypto.decrypt_value(dl.get("password", ""))


def scrape_proxy(config: dict) -> str:
    """取刮削代理明文（仅供 scraper 内部使用，禁止回传或写日志）。"""
    scrape = config.get("scrape") if _is_obj(config) and _is_obj(config.get("scrape")) else {}
    return crypto.decrypt_value(scrape.get("proxyEnc", ""))


def github_token(config: dict) -> str:
    """取 GitHub 令牌明文（仅供热更内部使用，禁止回传、写日志或拼进 URL）。"""
    gh = config.get("github") if _is_obj(config) and _is_obj(config.get("github")) else {}
    return crypto.decrypt_value(gh.get("tokenEnc", ""))


def _site_secret(config, site_id: str, field: str, data_dir=None) -> str:
    """按站点 id 取指定凭据字段的明文；任何异常/缺失一律空串。"""
    cfg = config
    if not _is_obj(cfg) and data_dir:
        try:
            cfg = ConfigStore(str(data_dir)).load()
        except Exception:  # noqa: BLE001 - 读取失败按未配置处理
            return ""
    if not _is_obj(cfg):
        return ""
    for site in cfg.get("sites") or []:
        if _is_obj(site) and site.get("id") == site_id:
            return crypto.decrypt_value(site.get(field, ""))
    return ""


def site_api_key(config, site_id: str, data_dir=None) -> str:
    """取站点 API Key 明文（仅供内部搜索/换票使用，禁止回传或写日志）。"""
    return _site_secret(config, site_id, "apiKey", data_dir)


def site_cookie(config, site_id: str, data_dir=None) -> str:
    """取站点 Cookie 明文（仅供内部请求使用，禁止回传或写日志）。"""
    return _site_secret(config, site_id, "cookie", data_dir)


def atomic_write_json(file_path: str, data) -> None:
    """原子写：临时文件 + fsync + os.replace；写前把上一版备份为 .bak。"""
    directory = os.path.dirname(file_path) or "."
    os.makedirs(directory, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        if os.path.exists(file_path):
            try:
                with open(file_path, "rb") as src, open(file_path + ".bak", "wb") as dst:
                    dst.write(src.read())
                os.chmod(file_path + ".bak", 0o600)
            except OSError:
                pass
        os.replace(tmp_path, file_path)
        os.chmod(file_path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class ConfigStore:
    """配置存储：绑定数据目录，提供 load / save / update。"""

    def __init__(self, data_dir: str):
        if not data_dir:
            raise ValueError("ConfigStore 需要数据目录")
        self.data_dir = data_dir
        self.file_path = os.path.join(data_dir, "config.json")
        self._cache: dict | None = None
        self._lock = threading.Lock()

    def load(self) -> dict:
        """读取：缺失→写默认；损坏→坏文件改名留证 + 重写默认。返回含密文的完整配置。"""
        try:
            with open(self.file_path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            self._cache = default_config()
            self.save(self._cache)
            return self._cache
        except OSError:
            self._cache = default_config()
            self.save(self._cache)
            return self._cache
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            self._quarantine("配置不是合法 JSON")
            self._cache = default_config()
            self.save(self._cache)
            return self._cache
        if not _is_obj(parsed):
            self._quarantine("配置根节点不是对象")
            self._cache = default_config()
            self.save(self._cache)
            return self._cache
        self._cache = normalize_config_lenient(parsed, self._cache or default_config())
        return self._cache

    def _quarantine(self, reason: str) -> None:
        try:
            os.replace(self.file_path, self.file_path + ".corrupt")
        except OSError:
            pass

    def save(self, config: dict) -> None:
        atomic_write_json(self.file_path, config)
        self._cache = config

    def update(self, patch) -> dict:
        if not _is_obj(patch):
            raise ConfigValidationError("请求体必须是 JSON 对象")
        with self._lock:
            current = self._cache or self.load()
            nxt = normalize_config(patch, current, mode="update")
            self.save(nxt)
            return nxt
