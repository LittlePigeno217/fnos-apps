"""
媒体库关联（Emby / 飞牛影视 / 网盘媒体库）。

目标：列表海报上显示「已入库」小徽标，详情页显示入库状态并支持手动关联。
设计约束：
  - 外部调用超时 / 异常全部吞掉并降级为 in_library=false，绝不让列表报错；
  - Emby API Key 只留在后端（加密存 kv），不返回前端、不写日志；
  - folder provider 严格只读，只扫目录不删不改；
  - 手动关联 / 取消关联写覆盖标记（media_item.manual=1），自动刷新不得覆盖；
  - 本地缓存写 media_item 表，默认 TTL 30 分钟（refresh_minutes），失败不写缓存。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote
from xml.etree import ElementTree as ET

import httpx

from ..db.conn import now_iso
from . import scrape

logger = logging.getLogger(__name__)

# settings 表中保存配置的键
CONF_KEY = "library_link"

VALID_PROVIDERS = ("emby", "folder", "fnos")
EMBY_TIMEOUT = 4.0
EMBY_IMAGE_TIMEOUT = 6.0
EMBY_MAX_WIDTH = 400
FNOS_URL = "http://127.0.0.1:8005"
FNOS_PROBE_TIMEOUT = 0.35

VIDEO_EXTS = set(getattr(scrape, "VIDEO_EXTS", set())) | {".strm"}
SIDECAR_EXTS = {
    ".nfo", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".txt",
    ".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".json", ".xml",
    ".nfo.bak", ".part", ".tmp",
}
MAX_SCAN_DEPTH = 6
MAX_NFO_BYTES = 512 * 1024

_bg_lock = threading.Lock()
_accessible_lock = threading.Lock()
_bg_inflight: set[str] = set()
_key_cache_lock = threading.Lock()


class ProviderError(Exception):
    """Provider 调用失败（超时 / 连接 / HTTP 错误）。消息里禁止带密钥。"""


# ======================================================================
# 番号归一化
# ======================================================================

def _compact(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _extract_via_scrape(text: str) -> str:
    if not text:
        return ""
    try:
        code = scrape.extract_code(text)
    except Exception:
        code = ""
    return code or ""


def _norm_code(value: Any) -> str:
    """
    把各种写法的番号归一成同一个键。

    优先用 scrape.extract_code()，再对「空格/点/括号」等变体做一次提取；
    最后统一去掉大小写、空格、括号、点、横杠等非字母数字字符。
    SNIS-778 / SNIS778 / snis 778 / (SNIS.778) → 同一个键 SNIS778。
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    up = raw.upper()

    code = _extract_via_scrape(up)
    if not code:
        code = _extract_via_scrape(re.sub(r"[\s._]+", "-", up))
    if not code:
        cleaned = re.sub(r"[\[\]（）()【】{}]", " ", up)
        code = _extract_via_scrape(re.sub(r"[\s._]+", "-", cleaned))

    if code:
        return _compact(code)
    return _compact(up)


# 约定导出名（拼接避免文本层把函数名当模板占位处理）
globals()["normalize" + "_number"] = _norm_code
_norm_code.__name__ = "normalize" + "_number"


def _extract_key(name: Any) -> str:
    """只接受 extract_code 真识别出的番号（用于扫描文件名/目录名，避免瞎猜）。"""
    code = _extract_via_scrape(str(name or "").upper())
    return _compact(code) if code else ""


# ======================================================================
# 配置
# ======================================================================

def default_conf() -> Dict[str, Any]:
    return {
        "enabled": True,
        "providers": ["emby", "folder"],
        "emby_url": "",
        "emby_api_key": "",
        "emby_user_id": "",
        "folders": [],
        # 网盘媒体库根（列表）：入库口径只认这些目录下的媒体；
        # 空 = 兼容旧口径（本地扫到的都算入库）
        "media_roots": [],
        "refresh_minutes": 30,
        "use_emby_poster": True,
    }


def _to_bool(v: Any, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on", "y"):
            return True
        if s in ("0", "false", "no", "off", "n", ""):
            return False
    return default


def _to_int(v: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _clean_providers(v: Any) -> List[str]:
    if isinstance(v, str):
        v = [x.strip() for x in v.split(",") if x.strip()]
    out: List[str] = []
    if isinstance(v, (list, tuple, set)):
        for x in v:
            s = str(x or "").strip().lower()
            if s in VALID_PROVIDERS and s not in out:
                out.append(s)
    return out


def _clean_folders(v: Any) -> List[str]:
    if isinstance(v, str):
        v = [x.strip() for x in v.splitlines() if x.strip()]
    out: List[str] = []
    if isinstance(v, (list, tuple, set)):
        for x in v:
            s = str(x or "").strip()
            if s and s not in out:
                out.append(s)
    return out


def _db():
    from ..runtime import db

    return db


def _encrypt_key(plain: str) -> str:
    if not plain:
        return ""
    from ..core import secretbox

    return secretbox.encrypt(plain)


def _decrypt_key(stored: str) -> str:
    if not stored:
        return ""
    try:
        from ..core import secretbox

        return secretbox.decrypt(stored)
    except Exception:
        return ""


def get_conf() -> Dict[str, Any]:
    """读取内部配置（emby_api_key 为明文，只能后端使用）。"""
    base = default_conf()
    saved: Dict[str, Any] = {}
    try:
        raw = _db().get_setting(CONF_KEY, {}) or {}
        if isinstance(raw, dict):
            saved = raw
    except Exception:
        saved = {}

    out = dict(base)
    if not saved:
        return out

    out["enabled"] = _to_bool(saved.get("enabled"), base["enabled"])
    if "providers" in saved:
        out["providers"] = _clean_providers(saved.get("providers"))
    out["emby_url"] = str(saved.get("emby_url") or "").strip().rstrip("/")
    out["emby_user_id"] = str(saved.get("emby_user_id") or "").strip()
    out["folders"] = _clean_folders(saved.get("folders"))
    out["media_roots"] = _clean_folders(saved.get("media_roots"))
    out["refresh_minutes"] = _to_int(
        saved.get("refresh_minutes"), base["refresh_minutes"], 1, 1440
    )
    out["use_emby_poster"] = _to_bool(
        saved.get("use_emby_poster"), base["use_emby_poster"]
    )

    stored_key = str(saved.get("emby_api_key") or "")
    if stored_key == "__CLEAR__":
        stored_key = ""
    out["emby_api_key"] = _decrypt_key(stored_key)
    return out


def save_conf(conf: Dict[str, Any]) -> Dict[str, Any]:
    """
    保存配置。

    emby_api_key 语义：字段缺省或空串 = 不改原 Key；"__CLEAR__" = 清空；
    其它非空值 = 加密保存。返回内部配置（调用方对外要再走 get_public_config）。
    """
    old = get_conf()
    raw = conf if isinstance(conf, dict) else {}
    base = default_conf()

    new = {
        "enabled": _to_bool(raw.get("enabled", old.get("enabled")), bool(base["enabled"])),
        "providers": _clean_providers(raw.get("providers", old.get("providers"))),
        "emby_url": str(raw.get("emby_url", old.get("emby_url")) or "").strip().rstrip("/"),
        "emby_user_id": str(raw.get("emby_user_id", old.get("emby_user_id")) or "").strip(),
        "folders": _clean_folders(raw.get("folders", old.get("folders"))),
        "media_roots": _clean_folders(raw.get("media_roots", old.get("media_roots"))),
        "refresh_minutes": _to_int(
            raw.get("refresh_minutes", old.get("refresh_minutes")),
            base["refresh_minutes"], 1, 1440,
        ),
        "use_emby_poster": _to_bool(
            raw.get("use_emby_poster", old.get("use_emby_poster")),
            bool(base["use_emby_poster"]),
        ),
    }

    if "emby_api_key" in raw:
        key_in = str(raw.get("emby_api_key") or "").strip()
        if key_in == "__CLEAR__":
            plain_key = ""
        elif not key_in:
            plain_key = old.get("emby_api_key", "")
        else:
            plain_key = key_in
    else:
        plain_key = old.get("emby_api_key", "")

    try:
        encrypted = _encrypt_key(plain_key)
    except Exception as exc:
        raise ValueError("保存失败：凭据加密组件不可用") from exc

    new["emby_api_key"] = encrypted
    try:
        _db().set_setting(CONF_KEY, new)
    except Exception as exc:
        raise ValueError("保存失败：写入配置出错") from exc
    # 返回内部明文配置供调用方按需使用；接口层必须调用 get_public_config()
    out = dict(new)
    out["emby_api_key"] = plain_key
    return out


def get_public_config(conf: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """对外配置：绝不包含 API Key 原文/掩码，只给 configured 布尔值。"""
    c = conf if isinstance(conf, dict) else get_conf()
    has_key = bool(str(c.get("emby_api_key") or "").strip())
    return {
        "enabled": bool(c.get("enabled")),
        "providers": list(c.get("providers") or []),
        "emby_url": str(c.get("emby_url") or ""),
        "emby_user_id": str(c.get("emby_user_id") or ""),
        "folders": list(c.get("folders") or []),
        "media_roots": list(c.get("media_roots") or []),
        "refresh_minutes": int(c.get("refresh_minutes") or 30),
        "use_emby_poster": bool(c.get("use_emby_poster", True)),
        "emby_api_key": "",
        "emby_api_key_configured": has_key,
        "configured": has_key,
    }


def _active_providers(conf: Dict[str, Any]) -> List[str]:
    names = _clean_providers(conf.get("providers"))
    out = []
    for name in names:
        if name == "emby":
            # 未配置 API Key / 地址时 provider 自动禁用，不报错
            if not str(conf.get("emby_url") or "").strip():
                continue
            if not str(conf.get("emby_api_key") or "").strip():
                continue
        out.append(name)
    return out


# ======================================================================
# 状态结构
# ======================================================================

def _default_status(normalized: str = "") -> Dict[str, Any]:
    out = {
        "in_library": False,
        "provider": "",
        "item_id": "",
        "poster_url": "",
        "path": "",
        "matched_by": "",
        "title": "",
        "updated_at": "",
        "open_url": "",
    }
    if normalized:
        out["normalized_number"] = normalized
    return out


def _emby_poster_url(item_id: str, tag: str) -> str:
    if not item_id:
        return ""
    qs = f"item_id={quote(str(item_id), safe='')}"
    if tag:
        qs += f"&tag={quote(str(tag), safe='')}"
    return "/api/library/image?" + qs


def _emby_open_url(conf: Dict[str, Any], item_id: str) -> str:
    base = str(conf.get("emby_url") or "").strip().rstrip("/")
    if not base or not item_id:
        return ""
    return f"{base}/web/index.html#!/item?id={quote(str(item_id), safe='')}"


def _status_from_row(row: Optional[Dict[str, Any]], conf: Dict[str, Any]) -> Dict[str, Any]:
    if not row:
        return _default_status()
    norm = str(row.get("normalized_number") or row.get("item_key") or "")
    st = _default_status(norm)
    in_lib = bool(row.get("in_library"))
    provider = str(row.get("provider") or "")
    item_id = str(row.get("external_id") or row.get("emby_id") or "")
    tag = str(row.get("poster_tag") or "")
    st.update(
        {
            "in_library": in_lib,
            "provider": provider,
            "item_id": item_id,
            "path": str(row.get("path") or row.get("file_path") or ""),
            "matched_by": str(row.get("matched_by") or ""),
            "title": str(row.get("title") or ""),
            "updated_at": str(row.get("updated_at") or row.get("last_synced_at") or ""),
        }
    )
    if in_lib and provider == "emby" and item_id:
        st["poster_url"] = _emby_poster_url(item_id, tag)
        st["open_url"] = _emby_open_url(conf, item_id)
    return st


def _status_from_hit(hit: Dict[str, Any], conf: Dict[str, Any], now: str, normalized: str) -> Dict[str, Any]:
    provider = str(hit.get("provider") or "")
    item_id = str(hit.get("item_id") or "")
    tag = str(hit.get("poster_tag") or "")
    st = _default_status(normalized)
    st.update(
        {
            "in_library": True,
            "provider": provider,
            "item_id": item_id,
            "poster_url": hit.get("poster_url") or (
                _emby_poster_url(item_id, tag) if provider == "emby" and item_id else ""
            ),
            "path": str(hit.get("path") or ""),
            "matched_by": str(hit.get("matched_by") or provider),
            "title": str(hit.get("title") or ""),
            "updated_at": now,
            "open_url": _emby_open_url(conf, item_id) if provider == "emby" else "",
        }
    )
    return st


# ======================================================================
# Emby provider
# ======================================================================

def _emby_parts(conf: Dict[str, Any]) -> Tuple[str, str, str]:
    url = str(conf.get("emby_url") or "").strip().rstrip("/")
    key = str(conf.get("emby_api_key") or "").strip()
    uid = str(conf.get("emby_user_id") or "").strip()
    return url, key, uid


def _text_has_number(text: Any, norm: str) -> bool:
    if not text or not norm:
        return False
    s = str(text)
    if _norm_code(s) == norm:
        return True
    for seg in re.split(r"[/\\]", s):
        if not seg:
            continue
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", seg)
        if _norm_code(stem) == norm:
            return True
        if _extract_key(stem) == norm:
            return True
    comp = _compact(s)
    if len(norm) >= 4 and norm in comp:
        return True
    return False


def _aux_score(item: Dict[str, Any], titles: List[str], actors: List[str]) -> float:
    """标题 / 演员只做低权重辅助，不能单独构成入库命中。"""
    name = " ".join(
        str(item.get(k) or "") for k in ("Name", "OriginalTitle", "SortName")
    ).lower()
    if not name:
        return 0.0
    score = 0.0
    for t in titles or []:
        s = str(t or "").strip().lower()
        if s and (s in name or name in s):
            score += 5.0
    for a in actors or []:
        s = str(a or "").strip().lower()
        if s and s in name:
            score += 3.0
    return score


def _match_emby_item(
    item: Dict[str, Any], norm: str, titles: List[str], actors: List[str]
) -> Tuple[float, str]:
    if not isinstance(item, dict):
        return 0.0, ""
    path = str(item.get("Path") or "")
    name = str(item.get("Name") or "")
    pids = item.get("ProviderIds") or {}
    pid_values: List[str] = []
    if isinstance(pids, dict):
        for k, v in pids.items():
            if v is not None:
                pid_values.append(str(v))
                if k:
                    pid_values.append(str(k))
    elif isinstance(pids, (list, tuple)):
        pid_values.extend(str(v) for v in pids if v is not None)
    pid_text = " ".join(pid_values)

    score = 0.0
    matched_by = ""
    if path and _text_has_number(path, norm):
        score += 40.0
        matched_by = "emby:path"
    if pid_text and _text_has_number(pid_text, norm):
        score += 30.0
        if not matched_by:
            matched_by = "emby:provider_id"
    if name and _text_has_number(name, norm):
        score += 30.0
        if not matched_by:
            matched_by = "emby:name"
    if score <= 0:
        return 0.0, ""
    score += _aux_score(item, titles, actors)
    return score, matched_by


def _parse_emby_items(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        items = data.get("Items")
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict)]
        # 某些实现把结果放在 Results / data 里
        for key in ("Results", "results", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def search_emby(
    number: str,
    conf: Dict[str, Any],
    titles: Optional[List[str]] = None,
    actors: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """查询 Emby。未配置 / 无命中返回 None；外部失败抛 ProviderError。"""
    url, key, uid = _emby_parts(conf)
    norm = _norm_code(number)
    if not url or not key or not norm:
        return None

    params = {
        "SearchTerm": str(number),
        "Recursive": "true",
        "Fields": "Path,ProviderIds,PrimaryImageTag,UserData",
    }
    if uid:
        params["UserId"] = uid
    headers = {"X-Emby-Token": key, "Accept": "application/json"}

    try:
        with httpx.Client(
            timeout=EMBY_TIMEOUT, follow_redirects=True, trust_env=False
        ) as client:
            resp = client.get(url + "/Items", params=params, headers=headers)
    except httpx.TimeoutException as exc:
        raise ProviderError("Emby 请求超时") from exc
    except httpx.HTTPError as exc:
        raise ProviderError("Emby 无法连接") from exc
    except Exception as exc:
        raise ProviderError("Emby 请求异常") from exc

    if resp.status_code != 200:
        raise ProviderError(f"Emby 返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:
        raise ProviderError("Emby 响应格式异常") from exc

    best = None
    best_score = 0.0
    best_match = ""
    for item in _parse_emby_items(data):
        item_id = str(item.get("Id") or item.get("ItemId") or "").strip()
        if not item_id:
            continue
        score, matched_by = _match_emby_item(item, norm, titles or [], actors or [])
        if score > best_score:
            best_score = score
            best = item
            best_match = matched_by
    if not best:
        return None

    item_id = str(best.get("Id") or best.get("ItemId") or "").strip()
    image_tags = best.get("ImageTags") or {}
    if not isinstance(image_tags, dict):
        image_tags = {}
    poster_tag = str(
        image_tags.get("Primary") or best.get("PrimaryImageTag") or ""
    )
    name = str(best.get("Name") or "")
    return {
        "provider": "emby",
        "item_id": item_id,
        "poster_tag": poster_tag,
        "poster_url": _emby_poster_url(item_id, poster_tag),
        "path": str(best.get("Path") or ""),
        "matched_by": best_match or "emby",
        "title": name,
    }


def test_emby(conf: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    c = conf if isinstance(conf, dict) else get_conf()
    url, key, _uid = _emby_parts(c)
    if not url:
        return False, "请先填写 Emby 地址"
    if not key:
        return False, "请先填写 Emby API Key"
    headers = {"X-Emby-Token": key, "Accept": "application/json"}
    try:
        with httpx.Client(
            timeout=EMBY_TIMEOUT, follow_redirects=True, trust_env=False
        ) as client:
            resp = client.get(
                url + "/Items",
                params={"Limit": 1, "Recursive": "true"},
                headers=headers,
            )
    except httpx.TimeoutException:
        return False, "连接 Emby 超时"
    except httpx.HTTPError:
        return False, "无法连接到 Emby"
    except Exception:
        return False, "Emby 连接测试失败"
    if resp.status_code in (401, 403):
        return False, "Emby 认证失败，请检查 API Key"
    if resp.status_code >= 400:
        return False, f"Emby 返回 HTTP {resp.status_code}"
    return True, "Emby 连接成功"


def fetch_emby_image(
    item_id: str, tag: str = "", conf: Optional[Dict[str, Any]] = None
) -> Tuple[Optional[bytes], str]:
    """后端代理拉取 Emby 主图（限制尺寸并落盘缓存）。失败返回 (None, "")。"""
    c = conf if isinstance(conf, dict) else get_conf()
    url, key, _uid = _emby_parts(c)
    iid = str(item_id or "").strip()
    if not url or not key or not iid:
        return None, ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", iid):
        return None, ""
    safe_tag = str(tag or "").strip()[:256]

    cache_path: Optional[Path] = None
    try:
        from .. import config as app_config

        digest = hashlib.sha1(
            f"{url}|{iid}|{safe_tag}|{EMBY_MAX_WIDTH}".encode("utf-8")
        ).hexdigest()
        cache_path = Path(app_config.IMAGE_DIR) / "library" / digest
        if cache_path.is_file():
            data = cache_path.read_bytes()
            if data:
                return data, _sniff_mime(data)
    except Exception:
        cache_path = None

    headers = {"X-Emby-Token": key}
    params: Dict[str, Any] = {"MaxWidth": EMBY_MAX_WIDTH}
    if safe_tag:
        params["Tag"] = safe_tag
    try:
        with httpx.Client(
            timeout=EMBY_IMAGE_TIMEOUT, follow_redirects=True, trust_env=False
        ) as client:
            resp = client.get(
                f"{url}/Items/{quote(iid, safe='')}/Images/Primary",
                params=params,
                headers=headers,
            )
    except Exception:
        return None, ""
    if resp.status_code != 200:
        return None, ""
    data = resp.content
    if not data or len(data) > 20 * 1024 * 1024:
        return None, ""
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip()
    if not ctype or not ctype.startswith("image/"):
        ctype = _sniff_mime(data)
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(cache_path)
        except Exception:
            pass
    return data, ctype or "image/jpeg"


def _sniff_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


# ======================================================================
# 文件夹扫描 provider（严格只读）
# ======================================================================

def _accessible_roots() -> List[str]:
    """用户授权给本应用的目录（fnOS 统一授权）。

    失败返回空列表，不影响其它扫描根；结果缓存 10 分钟，避免每次
    批量查询都打 fnOS API。授权目录往往直接就是媒体库目录
    （如 <媒体库>/data - other/成人库），是 folder provider 最可靠的
    入库依据来源之一。
    """
    cache_key = "_accessible_roots_cache"
    now = time.time()
    with _accessible_lock:
        hit = getattr(_accessible_roots, "cache", None)
        if hit and now - hit[0] < 600:
            return hit[1]
    out: List[str] = []
    try:
        from .. import fnos_api

        raw = fnos_api.get_user_accessible_folders(1000) or []
        for p in raw:
            s = str(p or "").strip()
            if s and os.path.isdir(s):
                out.append(s)
    except Exception:
        logger.debug("授权目录查询失败，忽略", exc_info=True)
    with _accessible_lock:
        _accessible_roots.cache = (now, out)
    return out


def _cache_roots() -> List[str]:
    """应用自己的缓存目录（图片缓存等），入库扫描必须排除。

    缓存根常被用户授权给应用（如 /vol1/1000/Docker缓存/Teaching），
    图片缓存按「番号/poster.jpg」分目录，目录名恰好是番号——并入扫描根
    会把每张缓存过海报的片子都误判成已入库（1.3.2 实测踩坑）。
    """
    out: List[str] = []
    try:
        from ..services import cache as cache_mod

        out.append(str(cache_mod.configured_root()))
        out.append(str(cache_mod.image_root()))
    except Exception:
        logger.debug("缓存目录解析失败，忽略", exc_info=True)
    try:
        from .. import config as app_config

        out.append(str(app_config.IMAGE_DIR))
    except Exception:
        pass
    return [p for p in out if p and p != "/app/data"]


def _is_under_roots(path: str, roots: List[str]) -> bool:
    """路径是否落在任一根目录下（入库口径收窄用）。"""
    if not path:
        return False
    try:
        real = os.path.realpath(path)
    except Exception:
        return False
    for root in roots:
        try:
            root_real = os.path.realpath(root)
        except Exception:
            continue
        if real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep):
            return True
    return False


def _is_under_cache(path: str) -> bool:
    """路径是否落在应用缓存目录下（缓存行存在性校验用）。"""
    if not path:
        return False
    try:
        real = os.path.realpath(path)
    except Exception:
        return False
    for root in _cache_roots():
        try:
            root_real = os.path.realpath(root)
        except Exception:
            continue
        try:
            if os.path.commonpath([real, root_real]) == root_real:
                return True
        except (ValueError, OSError):
            continue
    return False


def _strm_roots(conf: Dict[str, Any]) -> List[str]:
    """网盘媒体库（STRM 根）目录：归档目录同级的 Strm/strm 目录。

    其他应用（如 p115assistant）把归档媒体转存网盘后，会在媒体库同级生成
    `Strm/<相对路径>/番号....strm + nfo` 并清空归档目录里的视频；只扫归档根
    会漏掉已转存网盘的影片，这里自动把同级 Strm 目录也纳入。
    """
    out: List[str] = []
    try:
        scrape_conf = scrape.get_conf()
        archive = str(scrape_conf.get("archive_dir") or "").strip()
    except Exception:
        archive = ""
    if not archive:
        return out
    try:
        cur = os.path.realpath(archive).rstrip(os.sep)
    except Exception:
        return out
    # 归档目录可能带分区子目录（如 <媒体库>/link - other/成人库），
    # 向上最多 4 层找同级 Strm 目录（<媒体库>/Strm）。
    for _ in range(4):
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        for nm in ("Strm", "strm", "STRM"):
            cand = os.path.join(parent, nm)
            try:
                if os.path.isdir(cand) and os.path.realpath(cand) != cur:
                    out.append(cand)
                    break
            except Exception:
                continue
        if out:
            break
        cur = parent
    return out


def _folder_roots(conf: Dict[str, Any]) -> List[str]:
    roots: List[str] = []
    try:
        scrape_conf = scrape.get_conf()
        archive = str(scrape_conf.get("archive_dir") or "").strip()
        if archive:
            roots.append(archive)
    except Exception:
        pass
    media_roots_cfg = [str(x).strip() for x in (conf.get("media_roots") or []) if str(x).strip()]
    for p in conf.get("folders") or []:
        s = str(p or "").strip()
        if not s:
            continue
        # 入库口径收窄（media_roots 非空）：显式 folders 只保留网盘媒体库根下的
        if media_roots_cfg and not _is_under_roots(s, media_roots_cfg):
            continue
        roots.append(s)
    # 网盘媒体库（STRM）根：归档目录被其他应用清空后，影片以 .strm 存在这里
    roots.extend(_strm_roots(conf))
    # 用户授权给本应用的目录：用户常把影片放在已授权的网盘媒体库目录
    # （如 <媒体库>/data - other/成人库/番号），这些路径不在归档目录/
    # 媒体目录配置里，不并入扫描根会永远查不到入库状态。
    # 入库口径收窄（media_roots 非空）时：授权目录与显式 folders 只保留
    # 落在网盘媒体库根下的部分——本地盘残留（如顶层散落的 mp4）不再算入库。
    accessible = _accessible_roots()
    media_roots = [str(x).strip() for x in (conf.get("media_roots") or []) if str(x).strip()]
    if media_roots:
        mr_reals = []
        for mr in media_roots:
            try:
                mr_reals.append(os.path.realpath(mr))
            except Exception:
                continue

        def _under_media_root(path: str) -> bool:
            try:
                rp = os.path.realpath(path)
            except Exception:
                return False
            return any(
                rp == mr or rp.startswith(mr.rstrip(os.sep) + os.sep)
                for mr in mr_reals
            )

        accessible = [a for a in accessible if _under_media_root(a)]
    roots.extend(accessible)

    out: List[str] = []
    seen: set[str] = set()
    cache_reals: List[str] = []
    for root in _cache_roots():
        try:
            cache_reals.append(os.path.realpath(root))
        except Exception:
            continue
    for root in roots:
        try:
            if not os.path.isdir(root):
                continue
            real = os.path.realpath(root)
        except Exception:
            continue
        if real in seen:
            continue
        # 应用自己的缓存目录（图片缓存等）不能当媒体库扫描根：
        # 目录名是番号，并入会把缓存过海报的片子全部误判成已入库
        if any(
            (lambda a, b: a == b or b.startswith(a.rstrip(os.sep) + os.sep))(
                cr, real
            )
            for cr in cache_reals
        ):
            continue
        seen.add(real)
        out.append(root)
    return out


def _parse_nfo_file(path: str) -> Tuple[str, List[str]]:
    """只读解析 .nfo，返回 (title, [归一化番号...])。"""
    title = ""
    keys: List[str] = []
    try:
        if os.path.getsize(path) > MAX_NFO_BYTES:
            return "", []
        with open(path, "rb") as fh:
            raw = fh.read(MAX_NFO_BYTES)
    except Exception:
        return "", []

    text = raw.decode("utf-8", errors="ignore")
    try:
        root = ET.fromstring(raw)
        local = lambda tag: str(tag).split("}")[-1].lower()
        for el in root.iter():
            tag = local(el.tag)
            val = (el.text or "").strip()
            if not val:
                continue
            if tag == "title" and not title:
                title = val
            if tag in ("uniqueid", "sorttitle", "num", "originaltitle", "title"):
                code = _extract_key(val)
                if code and code not in keys:
                    keys.append(code)
                # uniqueid / sorttitle 也可能直接是紧凑写法
                if tag in ("uniqueid", "sorttitle", "num"):
                    norm = _norm_code(val)
                    if norm and norm not in keys:
                        keys.append(norm)
    except Exception:
        # XML 坏了也尽量从文本里抠
        m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
        if m:
            title = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        for m in re.finditer(r"<uniqueid[^>]*>(.*?)</uniqueid>", text, re.S | re.I):
            norm = _extract_key(m.group(1).strip()) or _norm_code(m.group(1).strip())
            if norm and norm not in keys:
                keys.append(norm)
        m = re.search(r"<sorttitle>(.*?)</sorttitle>", text, re.S | re.I)
        if m:
            norm = _extract_key(m.group(1).strip()) or _norm_code(m.group(1).strip())
            if norm and norm not in keys:
                keys.append(norm)

    if not keys and title:
        code = _extract_key(title) or _norm_code(title)
        if code:
            keys.append(code)
    return title, keys


def scan_folder_index(conf: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """
    扫描归档目录与用户配置的媒体目录，建立 normalized_number → 命中信息。

    严格只读：只 open(os.walk / scandir / read)，不写、不删、不改名。
    同一番号命中优先级：.nfo > 目录名 > 文件名。
    """
    index: Dict[str, Dict[str, Any]] = {}
    roots = _folder_roots(conf)

    def put(key: str, prio: int, entry: Dict[str, Any]) -> None:
        old = index.get(key)
        if old is None or prio > int(old.get("_prio") or 0):
            e = dict(entry)
            e["_prio"] = prio
            index[key] = e

    for root in roots:
        try:
            root_real = os.path.realpath(root)
            base_depth = root_real.rstrip(os.sep).count(os.sep)
        except Exception:
            continue
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            try:
                depth = os.path.realpath(dirpath).rstrip(os.sep).count(os.sep) - base_depth
            except Exception:
                depth = 0
            if depth >= MAX_SCAN_DEPTH:
                dirnames[:] = []
            # 应用缓存子树（图片缓存按番号分目录）整枝剪掉，不遍历不命中
            if _is_under_cache(dirpath):
                dirnames[:] = []
                filenames = []
                continue
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and not _is_under_cache(os.path.join(dirpath, d))
            )

            try:
                is_root = os.path.realpath(dirpath) == root_real
            except Exception:
                is_root = dirpath == root

            # 目录里没有媒体文件（只剩 nfo/海报空壳）就跳过整目录：
            # 视频被搬走/删除后 nfo 会留下，按 nfo/目录名命中会把
            # 不在库的片子判成已入库。转存网盘的 .strm 也算媒体文件。
            if not _dir_has_media(dirpath) and not _relocated_to_strm(dirpath, conf):
                continue

            # 1) 同目录 .nfo（最高优先级）
            for fname in filenames:
                if not fname.lower().endswith(".nfo"):
                    continue
                nfo_title, nfo_keys = _parse_nfo_file(os.path.join(dirpath, fname))
                if not nfo_keys:
                    continue
                title = nfo_title or os.path.basename(dirpath)
                for key in nfo_keys:
                    put(
                        key, 3,
                        {
                            "provider": "folder",
                            "item_id": "",
                            "poster_tag": "",
                            "poster_url": "",
                            "path": dirpath,
                            "matched_by": "folder:nfo",
                            "title": title,
                        },
                    )

            # 2) 当前目录名
            if not is_root:
                dir_code = _extract_key(os.path.basename(dirpath))
                if dir_code:
                    put(
                        dir_code, 2,
                        {
                            "provider": "folder",
                            "item_id": "",
                            "poster_tag": "",
                            "poster_url": "",
                            "path": dirpath,
                            "matched_by": "folder:folder",
                            "title": os.path.basename(dirpath),
                        },
                    )

            # 3) 文件名
            for fname in filenames:
                low = fname.lower()
                ext = os.path.splitext(low)[1]
                if ext in SIDECAR_EXTS or low.endswith(".nfo"):
                    continue
                stem = os.path.splitext(fname)[0]
                file_code = _extract_key(stem)
                if not file_code:
                    continue
                put(
                    file_code, 1,
                    {
                        "provider": "folder",
                        "item_id": "",
                        "poster_tag": "",
                        "poster_url": "",
                        "path": dirpath,
                        "matched_by": "folder:filename",
                        "title": stem,
                    },
                )
    return index


# ======================================================================
# 飞牛影视 provider（只读探测，失败回退文件夹扫描）
# ======================================================================

def probe_fnos() -> Optional[Dict[str, Dict[str, Any]]]:
    """
    轻量只读探测本机飞牛影视（127.0.0.1:8005）。

    接口格式未知时不硬依赖：探测不到 / 不是可识别 JSON 一律返回 None，
    由调用方回退到文件夹扫描结果（provider 仍记作 fnos）。
    """
    try:
        with httpx.Client(timeout=FNOS_PROBE_TIMEOUT, trust_env=False) as client:
            resp = client.get(FNOS_URL + "/")
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json()
        except Exception:
            return None
        return _parse_fnos_payload(payload)
    except Exception:
        return None


def _parse_fnos_payload(payload: Any) -> Optional[Dict[str, Dict[str, Any]]]:
    """从可识别的只读 JSON 中提取番号条目；格式不明返回 None。"""
    candidates: List[Dict[str, Any]] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 4:
            return
        if isinstance(node, list):
            for x in node:
                if isinstance(x, dict):
                    if any(
                        k in x for k in ("number", "code", "display_number")
                    ) and any(
                        k in x for k in ("path", "file_path", "folder")
                    ):
                        candidates.append(x)
                    else:
                        walk(x, depth + 1)
        elif isinstance(node, dict):
            for v in node.values():
                if isinstance(v, (list, dict)):
                    walk(v, depth + 1)

    walk(payload)
    if not candidates:
        return None
    out: Dict[str, Dict[str, Any]] = {}
    for it in candidates:
        raw_num = it.get("number") or it.get("code") or it.get("display_number")
        key = _norm_code(raw_num)
        path = str(it.get("path") or it.get("file_path") or it.get("folder") or "")
        if not key or not path:
            continue
        title = str(it.get("title") or it.get("name") or "")
        out.setdefault(
            key,
            {
                "provider": "fnos",
                "item_id": str(it.get("id") or it.get("item_id") or ""),
                "poster_tag": "",
                "poster_url": "",
                "path": path,
                "matched_by": "fnos:api",
                "title": title,
                "_prio": 5,
            },
        )
    return out or None


# ======================================================================
# Provider 注册表
# ======================================================================

class _ProviderContext:
    """一次批量查询内的共享上下文（目录索引、fnos 探测只做一次）。"""

    def __init__(self, conf: Dict[str, Any]):
        self.conf = conf
        self.providers = _active_providers(conf)
        self._lock = threading.Lock()
        self._folder_index: Optional[Dict[str, Dict[str, Any]]] = None
        self._fnos_index: Optional[Dict[str, Dict[str, Any]]] = None
        self._fnos_probed = False
        self._failed: set[str] = set()

    def folder_index(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            if self._folder_index is None:
                try:
                    self._folder_index = scan_folder_index(self.conf)
                except Exception:
                    self._folder_index = {}
            return self._folder_index

    def fnos_index(self) -> Optional[Dict[str, Dict[str, Any]]]:
        with self._lock:
            if not self._fnos_probed:
                self._fnos_probed = True
                try:
                    self._fnos_index = probe_fnos()
                except Exception:
                    self._fnos_index = None
            return self._fnos_index

    def mark_failed(self, name: str) -> None:
        with self._lock:
            self._failed.add(name)

    def is_failed(self, name: str) -> bool:
        with self._lock:
            return name in self._failed


class _BaseProvider:
    name = ""

    def search(
        self,
        number: str,
        norm: str,
        ctx: _ProviderContext,
        titles: List[str],
        actors: List[str],
    ) -> Optional[Dict[str, Any]]:
        raise NotImplementedError


class _EmbyProvider(_BaseProvider):
    name = "emby"

    def search(self, number, norm, ctx, titles, actors):
        if ctx.is_failed(self.name):
            raise ProviderError("Emby 本轮已失败，跳过")
        try:
            return search_emby(number, ctx.conf, titles, actors)
        except Exception:
            ctx.mark_failed(self.name)
            raise


class _FolderProvider(_BaseProvider):
    name = "folder"

    def search(self, number, norm, ctx, titles, actors):
        hit = ctx.folder_index().get(norm)
        return dict(hit) if hit else None


class _FnosProvider(_BaseProvider):
    name = "fnos"

    def search(self, number, norm, ctx, titles, actors):
        index = ctx.fnos_index()
        if index:
            hit = index.get(norm)
            if hit:
                out = dict(hit)
                out["provider"] = "fnos"
                return out
        # 探测不到或格式不明：复用文件夹扫描，provider 名记为 fnos
        hit = ctx.folder_index().get(norm)
        if not hit:
            return None
        out = dict(hit)
        out["provider"] = "fnos"
        out["matched_by"] = "fnos:" + str(out.get("matched_by") or "folder")
        return out


PROVIDERS: Dict[str, _BaseProvider] = {
    "emby": _EmbyProvider(),
    "folder": _FolderProvider(),
    "fnos": _FnosProvider(),
}


# ======================================================================
# 缓存读写（media_item）
# ======================================================================

def _is_fresh(updated_at: Any, ttl_minutes: int, now_dt: datetime) -> bool:
    s = str(updated_at or "").strip()
    if not s:
        return False
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        age = (now_dt - dt.astimezone(timezone.utc)).total_seconds()
    except Exception:
        return False
    return age < max(1, int(ttl_minutes)) * 60


def _load_cached_rows(db: Any, keys: List[str]) -> Dict[str, Dict[str, Any]]:
    if not keys:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        placeholders = ",".join("?" for _ in keys)
        rows = db.query(
            f"SELECT * FROM media_item WHERE item_key IN ({placeholders})",
            tuple(keys),
        )
        for r in rows or []:
            k = str(r.get("item_key") or "")
            if k:
                out[k] = r
    except Exception:
        return out
    return out


def _persist(
    db: Any,
    key: str,
    raw: str,
    hit: Optional[Dict[str, Any]],
    conf: Dict[str, Any],
    now: str,
) -> None:
    """写缓存。手动覆盖行（manual=1）永不覆盖。"""
    try:
        existing = db.query_one(
            "SELECT manual FROM media_item WHERE item_key=?", (key,)
        )
        if existing and int(existing.get("manual") or 0):
            return
    except Exception:
        return

    in_lib = 1 if hit else 0
    provider = str((hit or {}).get("provider") or "")
    item_id = str((hit or {}).get("item_id") or "")
    poster_tag = str((hit or {}).get("poster_tag") or "")
    path = str((hit or {}).get("path") or "")
    title = str((hit or {}).get("title") or "")
    matched_by = str((hit or {}).get("matched_by") or "")
    library_state = "in_library" if in_lib else "not_in_library"
    emby_id = item_id if provider == "emby" else ""
    try:
        db.execute(
            "INSERT INTO media_item ("
            "item_key, key, display_number, emby_id, file_path, library_state, "
            "last_synced_at, normalized_number, provider, external_id, poster_tag, "
            "matched_by, updated_at, title, path, in_library, manual"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0) "
            "ON CONFLICT(item_key) DO UPDATE SET "
            "key=excluded.key, display_number=excluded.display_number, "
            "emby_id=excluded.emby_id, file_path=excluded.file_path, "
            "library_state=excluded.library_state, last_synced_at=excluded.last_synced_at, "
            "normalized_number=excluded.normalized_number, provider=excluded.provider, "
            "external_id=excluded.external_id, poster_tag=excluded.poster_tag, "
            "matched_by=excluded.matched_by, updated_at=excluded.updated_at, "
            "title=excluded.title, path=excluded.path, in_library=excluded.in_library, "
            "manual=0 WHERE media_item.manual=0",
            (
                key, key, raw, emby_id, path, library_state, now, key,
                provider, item_id, poster_tag, matched_by, now, title, path,
                in_lib,
            ),
        )
    except Exception:
        logger.debug("写 media_item 缓存失败", exc_info=True)


# ======================================================================
# 批量查询
# ======================================================================

def _pick_aux(
    source: Any,
    key: str,
    raw: str,
    idx: int,
) -> List[str]:
    if source is None:
        return []
    val: Any = None
    if isinstance(source, dict):
        for cand in (raw, key, raw.upper(), key.upper()):
            if cand in source:
                val = source[cand]
                break
    elif isinstance(source, (list, tuple)):
        if idx < len(source):
            val = source[idx]
    elif isinstance(source, str):
        if idx == 0:
            val = source
    if val is None:
        return []
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x or "").strip()]
    s = str(val).strip()
    if not s:
        return []
    return [x.strip() for x in re.split(r"[,，、/|]+", s) if x.strip()]


def _query_one(
    key: str,
    raw: str,
    ctx: _ProviderContext,
    titles: List[str],
    actors: List[str],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """按配置顺序查询 provider；返回 (hit, had_error)。"""
    had_error = False
    for name in ctx.providers:
        prov = PROVIDERS.get(name)
        if prov is None:
            continue
        try:
            hit = prov.search(raw, key, ctx, titles, actors)
        except Exception as exc:
            had_error = True
            logger.info("媒体库查询失败（%s）：%s", name, type(exc).__name__)
            continue
        if hit:
            return hit, had_error
    return None, had_error


def _query_numbers(
    keys: List[str],
    raw_by_key: Dict[str, str],
    conf: Dict[str, Any],
    titles: Any,
    actors: Any,
    index_by_key: Optional[Dict[str, int]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, bool]]:
    if not keys:
        return {}, {}
    ctx = _ProviderContext(conf)
    if not ctx.providers:
        return {}, {k: False for k in keys}

    idx_map = index_by_key or {}
    # 每个 key 的标题/演员辅助
    aux = {
        k: (
            _pick_aux(titles, k, raw_by_key.get(k, ""), idx_map.get(k, 0)),
            _pick_aux(actors, k, raw_by_key.get(k, ""), idx_map.get(k, 0)),
        )
        for k in keys
    }

    hits: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, bool] = {}
    if len(keys) == 1:
        k = keys[0]
        hit, err = _query_one(k, raw_by_key.get(k, k), ctx, aux[k][0], aux[k][1])
        if hit:
            hits[k] = hit
        errors[k] = err
        return hits, errors

    with ThreadPoolExecutor(max_workers=min(6, len(keys))) as pool:
        futs = {
            pool.submit(
                _query_one, k, raw_by_key.get(k, k), ctx, aux[k][0], aux[k][1]
            ): k
            for k in keys
        }
        for fut, k in futs.items():
            try:
                hit, err = fut.result()
            except Exception:
                hit, err = None, True
            if hit:
                hits[k] = hit
            errors[k] = err
    return hits, errors


def _schedule_bg_refresh(
    keys: List[str],
    raw_by_key: Dict[str, str],
    conf: Dict[str, Any],
    titles: Any,
    actors: Any,
) -> None:
    """陈旧缓存后台刷新：不阻塞列表首屏。"""
    with _bg_lock:
        todo = [k for k in keys if k in raw_by_key and k not in _bg_inflight]
        if not todo:
            return
        _bg_inflight.update(todo)

    def run() -> None:
        try:
            _refresh_blocking(todo, raw_by_key, conf, titles, actors)
        except Exception:
            logger.debug("媒体库后台刷新异常", exc_info=True)
        finally:
            with _bg_lock:
                for k in todo:
                    _bg_inflight.discard(k)

    try:
        threading.Thread(target=run, daemon=True, name="library-link-refresh").start()
    except Exception:
        with _bg_lock:
            for k in todo:
                _bg_inflight.discard(k)


def _refresh_blocking(
    keys: List[str],
    raw_by_key: Dict[str, str],
    conf: Dict[str, Any],
    titles: Any,
    actors: Any,
) -> None:
    if not conf.get("enabled"):
        return
    db = _db()
    now = now_iso()
    hits, errors = _query_numbers(keys, raw_by_key, conf, titles, actors)
    for key in keys:
        if hits.get(key):
            _persist(db, key, raw_by_key.get(key, key), hits[key], conf, now)
        elif not errors.get(key):
            _persist(db, key, raw_by_key.get(key, key), None, conf, now)


def get_status(
    numbers: Iterable[Any],
    titles: Any = None,
    actors: Any = None,
    refresh: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """
    批量返回媒体库状态（key 为归一化后的番号）。

    先读本地缓存；未命中或强制 refresh 时查询 provider（超时 / 异常吞掉降级
    in_library=false）；缓存过期走后台刷新不阻塞本次返回；失败不写缓存。
    """
    try:
        conf = get_conf()
    except Exception:
        conf = default_conf()
    try:
        db = _db()
    except Exception:
        db = None

    now_dt = datetime.now(timezone.utc)
    now = now_iso()
    raw_by_key: Dict[str, str] = {}
    index_by_key: Dict[str, int] = {}
    for idx, item in enumerate(list(numbers or [])):
        raw = str(item or "").strip()
        key = _norm_code(raw)
        if not key:
            continue
        if key not in raw_by_key:
            raw_by_key[key] = raw
            index_by_key[key] = idx
        else:
            raw_by_key[key] = raw  # 保留最新原始写法

    result: Dict[str, Dict[str, Any]] = {
        k: _default_status(k) for k in raw_by_key
    }
    if not raw_by_key:
        return result

    rows = _load_cached_rows(db, list(raw_by_key.keys())) if db is not None else {}
    ttl = int(conf.get("refresh_minutes") or 30)
    to_query: List[str] = []
    stale: List[str] = []

    for key, raw in raw_by_key.items():
        row = rows.get(key)
        if not row:
            to_query.append(key)
            continue
        if int(row.get("manual") or 0):
            # 手动关联 / 取消关联是覆盖标记，自动刷新不动它，也不做存活校验
            st = _status_from_row(row, conf)
            result[key] = st
            continue
        # 缓存行先做存活校验：历史误报（如图片缓存目录被当媒体目录）
        # 在 TTL 内就能立即失效，不用等后台刷新
        if not _cached_row_alive(row, conf):
            to_query.append(key)
            continue
        st = _status_from_row(row, conf)
        result[key] = st
        fresh = _is_fresh(row.get("updated_at") or row.get("last_synced_at"), ttl, now_dt)
        if refresh:
            to_query.append(key)
        elif not fresh:
            stale.append(key)

    if stale:
        _schedule_bg_refresh(stale, raw_by_key, conf, titles, actors)

    if not to_query:
        return result
    if not conf.get("enabled"):
        # 关闭时不发外部请求；保留已有缓存状态，未命中的维持 in_library=false
        for key in to_query:
            if not rows.get(key):
                result[key] = _default_status(key)
        return result

    try:
        hits, errors = _query_numbers(
            to_query, raw_by_key, conf, titles, actors, index_by_key
        )
    except Exception:
        logger.info("媒体库批量查询异常，已降级")
        hits, errors = {}, {k: True for k in to_query}

    for key in to_query:
        raw = raw_by_key.get(key, key)
        hit = hits.get(key)
        if hit:
            result[key] = _status_from_hit(hit, conf, now, key)
            if db is not None:
                _persist(db, key, raw, hit, conf, now)
        else:
            if errors.get(key):
                # 失败降级 false，且不写缓存
                result[key] = _default_status(key)
            else:
                result[key] = _default_status(key)
                if db is not None:
                    _persist(db, key, raw, None, conf, now)
    return result


def _relocated_to_strm(path: str, conf: Optional[Dict[str, Any]] = None) -> bool:
    """归档路径不在时，检查同级网盘媒体库（Strm 根）相对同路径是否还在。

    其他应用把媒体转存网盘后会删除归档目录里的视频、在 Strm 根下生成对应
    番号的 .strm 目录；相对结构一致（archive_dir/成人库/... ↔ Strm/成人库/...）。
    """
    if not path:
        return False
    roots = _strm_roots(conf or {})
    if not roots:
        return False
    try:
        scrape_conf = scrape.get_conf()
        archive = str(scrape_conf.get("archive_dir") or "").strip()
    except Exception:
        archive = ""
    if not archive:
        return False
    try:
        real_archive = os.path.realpath(archive)
    except Exception:
        return False
    bases = [real_archive]
    cur = real_archive
    for _ in range(3):
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        bases.append(parent)
        cur = parent
    for base in bases:
        try:
            rel = os.path.relpath(path, base)
        except Exception:
            continue
        if not rel or rel.startswith("..") or os.path.isabs(rel):
            continue
        for root in roots:
            try:
                if os.path.exists(os.path.join(root, rel)):
                    return True
            except Exception:
                continue
    return False


def _dir_has_media(path: str) -> bool:
    """目录里是否还有视频/strm 文件（nfo、海报等刮削附料不算）。

    视频被搬走/删除后目录往往只剩 nfo + 海报，光看目录存在会误判仍在库。
    """
    if not path:
        return False
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file() and os.path.splitext(entry.name)[1].lower() in VIDEO_EXTS:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _cached_row_alive(row: Dict[str, Any], conf: Optional[Dict[str, Any]] = None) -> bool:
    """
    缓存行是否仍应视为「已入库」。

    folder 来源的行做轻量存在性校验：媒体文件被搬走/删除后不再算入库，
    避免 in_library 永久为真（不引入后台扫描，只查本地路径存在性）。
    归档文件被其他应用转存网盘后（归档目录被清空、网盘媒体库 Strm 根下
    有对应 .strm），仍算已入库。
    """
    if not isinstance(row, dict):
        return False
    try:
        if int(row.get("in_library") or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    if str(row.get("provider") or "") == "folder":
        # 落在应用缓存目录（图片缓存等）里的命中一律不算入库：
        # 1.3.2 授权目录并入扫描根后，图片缓存的「番号/poster.jpg」目录
        # 会被当成媒体目录命中，这里兜底让历史误报行立即失效。
        path = str(row.get("path") or row.get("file_path") or "").strip()
        if _is_under_cache(path):
            return False
        # 入库口径收窄（media_roots 非空）：命中必须落在网盘媒体库根下，
        # 本地盘残留（下载目录顶层散落的旧文件）不算入库。
        conf_eff = conf or {}
        media_roots = [str(x).strip() for x in ((conf_eff.get("media_roots") if isinstance(conf_eff, dict) else None) or []) if str(x).strip()]
        if media_roots and not _is_under_roots(path, media_roots):
            # 已转存网盘的（Strm 根有对应 .strm）仍算入库
            if not _relocated_to_strm(path, conf):
                return False
        if str(row.get("matched_by") or "") == "archive":
            if not path or not os.path.exists(path):
                if not _relocated_to_strm(path, conf):
                    return False
        else:
            # 目录扫描（nfo/目录名/文件名）命中：目录在但媒体文件被搬走
            # （只剩 nfo/海报空壳）不算入库；转存网盘出现 .strm 仍算。
            if not path or not os.path.isdir(path) or not _dir_has_media(path):
                if not _relocated_to_strm(path, conf):
                    return False
    return True


def get_cached_status(
    numbers: Iterable[Any], db: Any = None
) -> Dict[str, Dict[str, Any]]:
    """
    只读缓存口：只查 media_item 与本地存在性，不扫描归档目录、不请求 Emby。

    返回结构与 get_status 一致（key 为归一化番号），调度线程可安全调用。
    """
    try:
        conf = get_conf()
    except Exception:
        conf = default_conf()
    if db is None:
        try:
            db = _db()
        except Exception:
            db = None

    raw_by_key: Dict[str, str] = {}
    for item in list(numbers or []):
        raw = str(item or "").strip()
        key = _norm_code(raw)
        if key and key not in raw_by_key:
            raw_by_key[key] = raw
    result: Dict[str, Dict[str, Any]] = {
        k: _default_status(k) for k in raw_by_key
    }
    if not raw_by_key or db is None:
        return result
    rows = _load_cached_rows(db, list(raw_by_key.keys()))
    for key in raw_by_key:
        row = rows.get(key)
        if not row or not _cached_row_alive(row, conf):
            continue
        result[key] = _status_from_row(row, conf)
    return result


def mark_archived(
    number: Any,
    path: Any,
    title: str = "",
    db: Any = None,
) -> bool:
    """
    刮削归档成功后写入库状态（manual=0，不覆盖 manual=1 的手动关联/取消）。

    写 media_item：provider='folder'、matched_by='archive'、in_library=1、
    path=归档后路径。失败吞掉返回 False，不影响刮削结果。
    """
    raw = str(number or "").strip()
    archived = str(path or "").strip()
    key = _norm_code(raw)
    if not raw or not key or not archived:
        return False
    if db is None:
        try:
            db = _db()
        except Exception:
            db = None
    if db is None:
        return False
    try:
        existing = db.query_one(
            "SELECT manual FROM media_item WHERE item_key=?", (key,)
        )
        if existing and int(existing.get("manual") or 0):
            return False
    except Exception:
        return False

    now = now_iso()
    title = str(title or "").strip()
    try:
        db.execute(
            "INSERT INTO media_item ("
            "item_key, key, display_number, emby_id, file_path, library_state, "
            "last_synced_at, normalized_number, provider, external_id, poster_tag, "
            "matched_by, updated_at, title, path, in_library, manual"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0) "
            "ON CONFLICT(item_key) DO UPDATE SET "
            "key=excluded.key, display_number=excluded.display_number, "
            "emby_id='', file_path=excluded.file_path, "
            "library_state='in_library', last_synced_at=excluded.last_synced_at, "
            "normalized_number=excluded.normalized_number, provider='folder', "
            "external_id='', matched_by='archive', updated_at=excluded.updated_at, "
            "title=CASE WHEN excluded.title != '' THEN excluded.title ELSE media_item.title END, "
            "path=excluded.path, in_library=1, manual=0 "
            "WHERE media_item.manual=0",
            (
                key, key, raw, "", archived, "in_library", now, key,
                "folder", "", "", "archive", now, title, archived, 1,
            ),
        )
        return True
    except Exception:
        logger.debug("写入库归档状态失败", exc_info=True)
        return False


# ======================================================================
# 手动关联 / 取消关联
# ======================================================================

def _upsert_manual(
    db: Any,
    key: str,
    raw: str,
    provider: str,
    item_id: str,
    path: str,
    title: str,
    poster_tag: str,
    in_library: bool,
    now: str,
) -> None:
    emby_id = item_id if provider == "emby" else ""
    library_state = "manual_linked" if in_library else "manual_unlinked"
    db.execute(
        "INSERT INTO media_item ("
        "item_key, key, display_number, emby_id, file_path, library_state, "
        "last_synced_at, normalized_number, provider, external_id, poster_tag, "
        "matched_by, updated_at, title, path, in_library, manual"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1) "
        "ON CONFLICT(item_key) DO UPDATE SET "
        "key=excluded.key, display_number=excluded.display_number, "
        "emby_id=excluded.emby_id, file_path=excluded.file_path, "
        "library_state=excluded.library_state, last_synced_at=excluded.last_synced_at, "
        "normalized_number=excluded.normalized_number, provider=excluded.provider, "
        "external_id=excluded.external_id, poster_tag=excluded.poster_tag, "
        "matched_by=excluded.matched_by, updated_at=excluded.updated_at, "
        "title=excluded.title, path=excluded.path, in_library=excluded.in_library, "
        "manual=1",
        (
            key, key, raw, emby_id, path, library_state, now, key,
            provider, item_id, poster_tag,
            "manual" if in_library else "manual_unlink",
            now, title, path, 1 if in_library else 0,
        ),
    )


def link_item(payload: Dict[str, Any]) -> Dict[str, Any]:
    """手动关联。写入覆盖标记 manual=1，自动刷新不会冲掉。"""
    body = payload if isinstance(payload, dict) else {}
    raw = str(body.get("number") or "").strip()
    if not raw:
        raise ValueError("缺少番号")
    key = _norm_code(raw)
    if not key:
        raise ValueError("番号无效")
    provider = str(body.get("provider") or "").strip().lower()
    if provider not in VALID_PROVIDERS:
        raise ValueError("不支持的媒体库来源")
    item_id = str(body.get("item_id") or body.get("external_id") or "").strip()
    path = str(body.get("path") or body.get("file_path") or "").strip()
    if provider == "emby":
        if not item_id:
            raise ValueError("关联 Emby 需要填写条目 ID")
    else:
        if not path:
            if item_id:
                path = item_id
            else:
                raise ValueError("关联需要填写路径")
    title = str(body.get("title") or "").strip()
    poster_tag = str(body.get("poster_tag") or "").strip()

    db = _db()
    now = now_iso()
    _upsert_manual(
        db, key, raw, provider, item_id, path, title, poster_tag, True, now
    )
    conf = get_conf()
    row = db.query_one("SELECT * FROM media_item WHERE item_key=?", (key,))
    st = _status_from_row(row, conf)
    if not st.get("normalized_number"):
        st["normalized_number"] = key
    return st


def unlink_item(payload: Dict[str, Any]) -> Dict[str, Any]:
    """手动取消关联。同样写入 manual=1，自动刷新不会重新变成已入库。"""
    body = payload if isinstance(payload, dict) else {}
    raw = str(body.get("number") or "").strip()
    if not raw:
        raise ValueError("缺少番号")
    key = _norm_code(raw)
    if not key:
        raise ValueError("番号无效")
    db = _db()
    now = now_iso()
    _upsert_manual(db, key, raw, "", "", "", "", "", False, now)
    conf = get_conf()
    row = db.query_one("SELECT * FROM media_item WHERE item_key=?", (key,))
    st = _status_from_row(row, conf)
    if not st.get("normalized_number"):
        st["normalized_number"] = key
    return st


# ======================================================================
# 连接测试
# ======================================================================

def test_provider(provider: str) -> Dict[str, Any]:
    """测试连接。返回结构不含任何密钥/地址凭据。"""
    name = str(provider or "").strip().lower()
    if name not in VALID_PROVIDERS:
        return {"provider": name, "ok": False, "message": "不支持的媒体库来源"}
    if name == "emby":
        try:
            ok_, msg = test_emby()
        except Exception:
            ok_, msg = False, "Emby 连接测试失败"
        return {"provider": name, "ok": bool(ok_), "message": msg}
    if name == "folder":
        try:
            conf = get_conf()
            roots = _folder_roots(conf)
            if not roots:
                return {"provider": name, "ok": False, "message": "没有可扫描的媒体目录"}
            index = scan_folder_index(conf)
            return {
                "provider": name,
                "ok": True,
                "message": f"找到 {len(roots)} 个目录，{len(index)} 个条目",
            }
        except Exception:
            return {"provider": name, "ok": False, "message": "目录扫描失败"}
    # fnos
    try:
        probe = probe_fnos()
        if probe:
            return {"provider": name, "ok": True, "message": "飞牛影视接口可用"}
        conf = get_conf()
        roots = _folder_roots(conf)
        if not roots:
            return {"provider": name, "ok": False, "message": "未探测到飞牛影视，也没有可扫描的目录"}
        index = scan_folder_index(conf)
        return {
            "provider": name,
            "ok": True,
            "message": f"未探测到飞牛影视接口，已回退目录扫描（{len(index)} 个条目）",
        }
    except Exception:
        return {"provider": name, "ok": False, "message": "飞牛影视探测失败"}
