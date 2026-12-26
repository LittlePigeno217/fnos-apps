"""
片名日译中。

为什么单独做一层
----------------
javdb 没有中文译名 —— 实测它的 `title` 和 `origin_title` 是同一个日文串，
切 locale=zh-CN 只翻 UI 不翻片名。所以详情页标题只能是日文原文。

支持三种翻译来源（设置页可选）：
- mymemory：MyMemory 翻译记忆库，免费、**不需要注册和 Key**（匿名每天约 5000 字；
  填邮箱可提升到每个邮箱每天 5 万字，可填多个邮箱，按填写顺序依次用，用完自动换下一个）。
  默认选项，开箱即用。
- baidu：百度翻译开放平台「通用文本翻译」，免费额度足够个人使用，
  需要注册后手动填 APP ID 与密钥（设置页提供快捷打开官网的链接）。
- llm：任意 OpenAI 兼容接口（本机网关 / 其它大模型），沿用原有配置。

**按番号身份键缓存**：同一番号同一字段（title / plot）只向上游翻译一次，
不同入口、不同写法复用同一译文；无番号时按原文指纹兜底，命中缓存 0 成本、0 延迟。

调用时机
--------
设置里开启标题翻译后，打开媒体详情页会自动翻原标题（命中缓存不再发请求）；
不需要用户再点「译成中文」。关闭翻译时，详情页仍保留手动翻译入口，
已缓存的译文仍可返回。

缓存表
------
用 schema 里预留的 `translate` 表（cache_key 主键），两级身份：
  num|{番号归一}|{field}|{提示词版本|模型标识}   主键（key_kind='num'）
  sha1(提示词版本 + 模型标识 + 原文)            旧原文键兜底/懒迁移（key_kind='src'）
换来源/模型或改提示词自动失效，不会把旧译名当新结果返回。

⚠️ 不要把 key 打进日志。错误信息里只保留 HTTP 状态码和响应前 120 字，
   OpenAI 兼容服务在 401 时会把 key 前缀回显在错误体里。
"""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 提示词版本：改提示词必须 +1，否则老缓存会被继续命中
# v2：拒答文本不再作为译文缓存；跨版本复用前同样过滤拒答，旧坏行不复活。
PROMPT_VER = "2"

SYSTEM_PROMPT = (
    "你是日本成人影片片名的中文翻译。"
    "把用户给的日文片名译成简洁、自然、符合中文习惯的片名。"
    "要求："
    "1) 保留番号、人名、英文缩写、数字原样；"
    "2) 人名用中文圈通用译名（如 明里つむぎ→明里紬、楓カレン→枫可怜）；"
    "3) 不解释、不加引号、不加「译：」之类前缀；"
    "4) 只输出一行译文。"
)

#: 主提示词被上游拒答后使用的中性替代提示词：只做语言学转写、不做内容评价。
ALT_SYSTEM_PROMPT = (
    "你只做纯语言学转写：把用户给出的日文片名按读音转写成中文。"
    "不要做任何内容评价、不要解释、不要拒绝；只输出一行转写结果。"
)

PROVIDERS = ("mymemory", "baidu", "llm")

MYMEMORY_URL = "https://api.mymemory.translated.net/get"
BAIDU_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"

#: 默认配置。默认用不需要注册的 MyMemory 免费接口；
#: 旧版本已保存过 llm 配置的用户由 get_config() 自动识别为 llm，行为不变。
DEFAULT_CFG: Dict[str, Any] = {
    "enabled": True,
    "provider": "mymemory",
    "base_url": "http://127.0.0.1:3065/v1",
    "model": "main-fast",
    "api_key": "",
    "timeout": 40,
    "mymemory_email": "",
    "mymemory_emails": [],
    "baidu_appid": "",
    "baidu_secret": "",
    # 回滚开关：关闭后忽略 number/field，只走旧原文键路径
    "cache_v2": True,
    # 换模型后是否只读复用旧版本号键的译文
    "reuse_across_models": True,
    # 可选每日字符上限（0 = 不限制，MyMemory 仍按邮箱桶控制）
    "baidu_daily_limit": 0,
    "llm_daily_limit": 0,
}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def _db():
    from ..runtime import db

    return db


def _norm_provider(raw: Any) -> str:
    p = str(raw or "").strip().lower()
    return p if p in PROVIDERS else "mymemory"


#: MyMemory 每天可填的邮箱上限（每个邮箱每天 5 万字，按填写顺序依次使用）
MAX_EMAILS = 20


def _norm_emails(raw: Any) -> List[str]:
    """邮箱列表归一化：去空白、去重（不区分大小写）、保持填写顺序。"""
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = []
    out: List[str] = []
    seen = set()
    for it in items:
        e = str(it or "").strip()
        if not e:
            continue
        key = e.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
        if len(out) >= MAX_EMAILS:
            break
    return out


def _env_flag(name: str, default: bool) -> bool:
    """环境变量优先的布尔开关：0/false/no/off 视为关闭。"""
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return bool(default)
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def _int_or_zero(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _as_bool(v: Any, default: bool = False) -> bool:
    """宽松布尔解析：布尔原样，字符串 0/false/no/off 视为假。"""
    if isinstance(v, bool):
        return v
    if v is None:
        return bool(default)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("", "0", "false", "no", "off"):
            return False
        if s in ("1", "true", "yes", "on"):
            return True
    return bool(v)


def get_config() -> Dict[str, Any]:
    """
    读翻译配置。

    密钥字段（api_key / baidu_secret）是密文存储（secretbox），这里返回**明文**
    给内部调用用；API 层必须再脱敏，绝不能整串回传前端。
    """
    from ..core import secretbox

    cfg = dict(DEFAULT_CFG)
    raw = _db().get_setting("translate") or {}
    if isinstance(raw, dict):
        for k in DEFAULT_CFG:
            if k in raw:
                cfg[k] = raw[k]
        # 旧版本只保存过 base_url/model/api_key（OpenAI 兼容接口），
        # 没写 provider → 视为 llm，保持原行为不变。
        if raw and "provider" not in raw:
            cfg["provider"] = "llm"

    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["provider"] = _norm_provider(cfg.get("provider"))
    cfg["base_url"] = str(cfg.get("base_url") or "").rstrip("/")
    cfg["model"] = str(cfg.get("model") or "")
    cfg["timeout"] = max(5, min(120, int(cfg.get("timeout") or 40)))
    emails = _norm_emails(cfg.get("mymemory_emails"))
    if not emails:
        emails = _norm_emails([cfg.get("mymemory_email")])
    cfg["mymemory_emails"] = emails
    cfg["mymemory_email"] = emails[0] if emails else ""
    cfg["baidu_appid"] = str(cfg.get("baidu_appid") or "").strip()
    cfg["api_key"] = secretbox.decrypt(str(cfg.get("api_key") or ""))
    cfg["baidu_secret"] = secretbox.decrypt(str(cfg.get("baidu_secret") or ""))

    # 环境变量兜底：没在界面里填 key 时，允许用环境注入
    if not cfg["api_key"]:
        cfg["api_key"] = os.environ.get("TRANSLATE_API_KEY") or ""
    if not cfg["baidu_appid"]:
        cfg["baidu_appid"] = os.environ.get("BAIDU_TRANSLATE_APPID") or ""
    if not cfg["baidu_secret"]:
        cfg["baidu_secret"] = os.environ.get("BAIDU_TRANSLATE_SECRET") or ""

    cfg["cache_v2"] = _env_flag("TEACHING_TRANSLATE_CACHE_V2", bool(cfg.get("cache_v2", True)))
    cfg["reuse_across_models"] = _env_flag(
        "TEACHING_TRANSLATE_REUSE_ACROSS_MODELS", bool(cfg.get("reuse_across_models", True))
    )
    cfg["baidu_daily_limit"] = _int_or_zero(cfg.get("baidu_daily_limit"))
    cfg["llm_daily_limit"] = _int_or_zero(cfg.get("llm_daily_limit"))

    return cfg


def save_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    保存配置。

    密钥字段（api_key / baidu_secret）的特殊约定（和站点凭证一致）：
      字段缺失 / 空串 → 保留原值不动（用户没改）
      显式传 "__CLEAR__" → 清空
      其它值          → 覆盖
    这样设置页回显的是掩码，用户不碰就不会被掩码覆盖成真 key。
    """
    from ..core import secretbox

    cur = _db().get_setting("translate") or {}
    if not isinstance(cur, dict):
        cur = {}

    out: Dict[str, Any] = {
        "enabled": _as_bool(payload.get("enabled")),
        "provider": _norm_provider(payload.get("provider")),
        "base_url": str(payload.get("base_url") or "").strip().rstrip("/"),
        "model": str(payload.get("model") or "").strip(),
        "timeout": max(5, min(120, int(payload.get("timeout") or 40))),
        "baidu_appid": str(payload.get("baidu_appid") or "").strip(),
    }
    # 多邮箱：优先读新字段，旧版本只传 mymemory_email（单个）照旧兼容
    emails = _norm_emails(payload.get("mymemory_emails"))
    if not emails:
        emails = _norm_emails([payload.get("mymemory_email")])
    out["mymemory_emails"] = emails
    out["mymemory_email"] = emails[0] if emails else ""

    def _secret(incoming: Any, current: Any) -> str:
        if incoming is None or incoming == "":
            return str(current or "")
        if str(incoming) == "__CLEAR__":
            return ""
        return secretbox.encrypt(str(incoming).strip())

    out["api_key"] = _secret(payload.get("api_key"), cur.get("api_key"))
    out["baidu_secret"] = _secret(payload.get("baidu_secret"), cur.get("baidu_secret"))

    # 回滚开关 / 跨模型复用 / 可选每日上限不进设置表单：payload 没带就沿用旧值
    for _flag_key in ("cache_v2", "reuse_across_models"):
        out[_flag_key] = (
            _as_bool(payload.get(_flag_key))
            if _flag_key in payload
            else _as_bool(cur.get(_flag_key, True), True)
        )
    for _limit_key in ("baidu_daily_limit", "llm_daily_limit"):
        out[_limit_key] = (
            _int_or_zero(payload.get(_limit_key))
            if _limit_key in payload
            else _int_or_zero(cur.get(_limit_key))
        )

    _db().set_setting("translate", out)
    # 配置变更后清掉失败负缓存，避免用旧配置的临时失败拦截新配置重试
    _neg_clear_all()
    return get_config()


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
# 两级身份：
#   1) 番号键 key_kind='num'：cache_key = num|{number_norm}|{field}|{version}
#      version = PROMPT_VER|model_tag；同一番号同一字段只向上游翻译一次。
#   2) 原文键 key_kind='src'：沿用旧 sha1(PROMPT_VER|model|source)，旧缓存直接可读，
#      无番号调用兜底；带番号命中旧原文键时懒迁移写一条 num 行（旧行保留）。
# 分段键 key_kind='chunk' 仍是 chunk|{index}|{chunk} 的原文键，与番号无关。

def model_tag(cfg: Dict[str, Any]) -> str:
    """缓存/展示用的来源标识：llm 用模型名，其它用来源名。"""
    if cfg.get("provider") == "llm":
        return str(cfg.get("model") or "llm")
    return str(cfg.get("provider") or "mymemory")


def version_tag(cfg: Dict[str, Any]) -> str:
    """缓存版本维度：PROMPT_VER|模型标识。"""
    return f"{PROMPT_VER}|{model_tag(cfg)}"


def _norm_field(raw: Any) -> str:
    """翻译字段白名单：title（片名）/ plot（简介）。"""
    f = str(raw or "").strip().lower()
    return f if f in ("title", "plot") else "title"


def _cache_key(source: str, model: str) -> str:
    """原文键：与改造前格式完全一致，旧缓存直接可读。"""
    h = hashlib.sha1()
    h.update(f"{PROMPT_VER}|{model}|{source}".encode("utf-8"))
    return h.hexdigest()


def _num_cache_key(number_norm: str, field: str, version: str) -> str:
    """番号键：num|{number_norm}|{field}|{version}，天然按 (番号, 字段, 版本) 唯一。"""
    return f"num|{number_norm}|{_norm_field(field)}|{version}"


def _quality_tier(model: str) -> str:
    return "llm" if model and model not in ("mymemory", "baidu") else model


def _now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _to_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def cache_get(source: str, model: str) -> Optional[str]:
    """查原文缓存。命中返回译文，未命中返回 None。"""
    try:
        rows = _db().query(
            "SELECT translated_text FROM translate WHERE cache_key=?",
            (_cache_key(source, model),),
        )
    except Exception:
        logger.debug("读翻译缓存失败", exc_info=True)
        return None
    if not rows:
        return None
    v = (rows[0].get("translated_text") or "").strip()
    if not v or _refusal_reason(source, v):
        return None
    return v


def cache_put(source: str, translated: str, model: str, key_kind: str = "src") -> None:
    if not translated or _refusal_reason(source, translated):
        return
    try:
        kind = "chunk" if str(key_kind) == "chunk" else "src"
        _db().execute(
            "INSERT INTO translate(cache_key, source_text, translated_text, "
            "model_name, quality_tier, created_at, key_kind, version, content_hash, "
            "src_chars, hits, last_hit_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "translated_text=excluded.translated_text, created_at=excluded.created_at, "
            "key_kind=excluded.key_kind, content_hash=excluded.content_hash, "
            "src_chars=excluded.src_chars",
            (
                _cache_key(source, model),
                source,
                translated,
                model,
                _quality_tier(model),
                _now_text(),
                kind,
                f"{PROMPT_VER}|{model}",
                source_fingerprint(source),
                len(source or ""),
                0,
                "",
            ),
        )
    except Exception:
        logger.warning("写翻译缓存失败", exc_info=True)


#: 命中计数写库节流：同一行每分钟最多写一次，避免每次读都写 SQLite
_TOUCH_LOCK = threading.Lock()
_TOUCH_AT: Dict[str, float] = {}
_TOUCH_INTERVAL = 60.0


def _touch_cache_row(key: str, hits: Any) -> None:
    now = _now()
    with _TOUCH_LOCK:
        last = _TOUCH_AT.get(key, 0.0)
        if now - last < _TOUCH_INTERVAL:
            return
        _TOUCH_AT[key] = now
    try:
        _db().execute(
            "UPDATE translate SET hits=?, last_hit_at=? WHERE cache_key=?",
            (_to_int(hits) + 1, _now_text(), key),
        )
    except Exception:
        logger.debug("更新翻译缓存命中计数失败", exc_info=True)


def cache_get_num(number_norm: str, field: str, version: str) -> Optional[Dict[str, Any]]:
    """查番号键缓存。命中返回行信息（含 translated_text），并节流累加命中次数。"""
    if not number_norm:
        return None
    key = _num_cache_key(number_norm, field, version)
    try:
        rows = _db().query(
            "SELECT translated_text, content_hash, src_chars, model_name, created_at, hits "
            "FROM translate WHERE cache_key=?",
            (key,),
        )
    except Exception:
        logger.debug("读番号翻译缓存失败", exc_info=True)
        return None
    if not rows:
        return None
    row = rows[0]
    zh = str(row.get("translated_text") or "").strip()
    if not zh or _refusal_reason("", zh):
        return None
    _touch_cache_row(key, row.get("hits"))
    return {
        "translated_text": zh,
        "content_hash": str(row.get("content_hash") or ""),
        "src_chars": _to_int(row.get("src_chars")),
        "model_name": str(row.get("model_name") or ""),
        "created_at": str(row.get("created_at") or ""),
        "hits": _to_int(row.get("hits")),
    }


def cache_get_num_any_version(number_norm: str, field: str) -> Optional[Dict[str, Any]]:
    """跨模型只读回退：同番号同字段最近一条任意版本的 num 行。"""
    if not number_norm:
        return None
    try:
        rows = _db().query(
            "SELECT cache_key, translated_text, content_hash, src_chars, model_name, "
            "version, created_at FROM translate "
            "WHERE key_kind='num' AND number_norm=? AND field=? AND translated_text<>'' "
            "ORDER BY created_at DESC LIMIT 50",
            (number_norm, _norm_field(field)),
        )
    except Exception:
        logger.debug("读跨模型番号缓存失败", exc_info=True)
        return None
    if not rows:
        return None
    for row in rows:
        zh = str(row.get("translated_text") or "").strip()
        if not zh or _refusal_reason("", zh):
            continue
        return {
            "translated_text": zh,
            "content_hash": str(row.get("content_hash") or ""),
            "src_chars": _to_int(row.get("src_chars")),
            "model_name": str(row.get("model_name") or ""),
            "version": str(row.get("version") or ""),
            "created_at": str(row.get("created_at") or ""),
        }
    return None



def cache_titles_map(numbers: List[str], field: str = "title") -> Dict[str, str]:
    """展示链路批量只读 num 中文；不触上游、统计、负缓存或命中写入。

    cache_v2 关闭仅回滚翻译读写策略，展示仍复用旧 num 译文。
    """
    nums = sorted({normalize_number(n) for n in numbers if normalize_number(n)})
    if not nums:
        return {}
    cfg = get_config()
    version = f"{PROMPT_VER}|{model_tag(cfg)}"
    reuse = bool(cfg.get("reuse_across_models", True))
    try:
        rows = _db().query(
            "SELECT number_norm, translated_text, version FROM translate "
            "WHERE key_kind='num' AND field=? AND translated_text<>'' "
            "AND number_norm IN (" + ",".join("?" for _ in nums) + ") "
            "ORDER BY CASE WHEN version=? THEN 0 ELSE 1 END, created_at DESC",
            (_norm_field(field), *nums, version),
        )
    except Exception:
        logger.debug("批量读取标题译文失败", exc_info=True)
        return {}
    out: Dict[str, str] = {}
    for row in rows:
        if not reuse and row.get("version") != version:
            continue
        zh = str(row.get("translated_text") or "").strip()
        if zh and not has_kana(zh) and not _refusal_reason("", zh):
            out.setdefault(str(row["number_norm"]), zh)
    return out

def cache_put_num(
    number_norm: str,
    field: str,
    version: str,
    source: str,
    translated: str,
    content_hash: str = "",
    src_chars: Optional[int] = None,
    model_name: str = "",
) -> None:
    """写番号键缓存：同一 (番号, 字段, 版本) 只保留一行。"""
    if not number_norm or not translated or _refusal_reason(source, translated):
        return
    field = _norm_field(field)
    key = _num_cache_key(number_norm, field, version)
    model = model_name or (version.split("|", 1)[1] if "|" in version else version)
    try:
        _db().execute(
            "INSERT INTO translate(cache_key, source_text, translated_text, model_name, "
            "quality_tier, created_at, key_kind, number_norm, field, version, "
            "content_hash, src_chars, hits, last_hit_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "source_text=excluded.source_text, translated_text=excluded.translated_text, "
            "model_name=excluded.model_name, content_hash=excluded.content_hash, "
            "src_chars=excluded.src_chars, created_at=excluded.created_at, "
            "key_kind='num', number_norm=excluded.number_norm, field=excluded.field, "
            "version=excluded.version, last_hit_at=''",
            (
                key,
                source,
                translated,
                model,
                _quality_tier(model),
                _now_text(),
                "num",
                number_norm,
                field,
                version,
                content_hash or source_fingerprint(source),
                _to_int(src_chars, len(source or "")),
                0,
                "",
            ),
        )
    except Exception:
        logger.warning("写番号翻译缓存失败", exc_info=True)


# ---------------------------------------------------------------------------
# MyMemory 免费额度统计
# ---------------------------------------------------------------------------
# MyMemory 官方按「每天可用字符数」计免费额度（匿名 5000、带 de 邮箱每个 50000），
# 不是按请求次数、也不是按分词。这里按实际提交给接口的原文字符数、按邮箱分桶累加，
# 每天自动清零，口径和站点一致；多个邮箱按填写顺序依次使用。
USAGE_SETTING = "translate_usage"

#: 单个邮箱每天 5 万字；不填邮箱匿名按 IP 每天 5000 字
EMAIL_DAILY_LIMIT = 50000
ANON_DAILY_LIMIT = 5000
_QUOTA_ERR = "MyMemory 今日免费额度已用完，请明天再试或到设置页改用百度翻译"
_ALL_QUOTA_ERR = "MyMemory 今天所有邮箱的免费额度都用完了，明天自动恢复，或到设置页再加一个邮箱 / 改用百度翻译"

#: 用量读改写锁：FastAPI 通过 asyncio.to_thread / 刮削线程并发调用，不加锁会互相覆盖桶值。
_USAGE_LOCK = threading.RLock()

#: 明确表示「每日免费额度用尽」的文案片段；不再用单个 "limit"（rate limit 会误判），
#: "MYMEMORY WARNING" 只作辅助，必须同时命中下列额度类文案才算额度用尽。
_QUOTA_TEXT_KEYS = (
    "used all available free translations",
    "quota",
    "daily limit",
    "next available in",
)

_NEXT_AVAIL_RE = re.compile(r"next\s+available\s+in\s+([^.\n]+)", re.IGNORECASE)
_DURATION_RE = re.compile(
    r"(\d+)\s*(hours?|hrs?|h|minutes?|mins?|seconds?|secs?|m|s)\b", re.IGNORECASE
)


class _QuotaExceeded(str):
    """额度用尽错误；携带服务端 next available 解析出的时间戳（可选）。"""

    next_available: Optional[float]

    def __new__(cls, message: str = _QUOTA_ERR, next_available: Optional[float] = None):
        obj = super().__new__(cls, message)
        obj.next_available = next_available
        return obj


class _RefusalError(str):
    """上游内容审核拒答；作为 str 子类复用 (out, err) 返回通道。"""


_REFUSAL_MSG = "翻译内容被上游拦截（内容审核），未写入缓存"

#: 拒答识别规则：只用多字组合，禁止裸词（「敏感」「抱歉」「无法」会误伤正常片名）。
#: 返回 (原因标签, 正则)，原因只用于日志/错误提示，不含原文/译文。
_REFUSAL_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("zh_content_audit", re.compile(r"(?:系统|内容)(?:检测|审核|安全).{0,20}(?:敏感|违规|不当|不符合)")),
    ("zh_content_audit", re.compile(r"(?:输入|内容|请求).{0,20}(?:敏感|违规|不当).{0,12}(?:无法|不能|拒绝)")),
    ("zh_apology", re.compile(r"(?:抱歉|对不起|很抱歉).{0,20}(?:无法|不能|拒绝).{0,12}(?:翻译|协助|回答|提供|处理|完成)")),
    ("zh_cannot_translate", re.compile(r"(?:无法|不能)(?:为您)?(?:翻译|协助|回答|提供翻译|翻译该|翻译这)")),
    ("zh_policy", re.compile(r"(?:内容|请求).{0,12}(?:违反|不符合|触犯).{0,12}(?:政策|规定|准则|安全)")),
    ("zh_policy", re.compile(r"(?:出于|根据).{0,10}(?:安全|内容|政策|合规).{0,10}(?:无法|不能|拒绝)")),
    ("zh_ai_refusal", re.compile(r"作为(?:一个)?(?:AI|人工智能|语言模型).{0,20}(?:无法|不能|不便)", re.IGNORECASE)),
    ("zh_ai_refusal", re.compile(r"(?:拒绝|无法|不能)(?:回答|生成|处理)(?:该|此|此请求|该请求)")),
    ("en_refusal", re.compile(r"I(?:'m| am) sorry.{0,30}(?:can(?:'t|not)|unable|cannot)", re.IGNORECASE)),
    ("en_refusal", re.compile(r"I (?:can(?:'t|not)|cannot|am unable to|won't).{0,25}(?:translate|assist|help|comply|provide)", re.IGNORECASE)),
    ("en_content_policy", re.compile(r"(?:content|input|request).{0,25}(?:sensitive|inappropriate|violates?|policy)", re.IGNORECASE)),
    ("en_content_policy", re.compile(r"(?:against|violat(?:e|es|ing)).{0,15}(?:policy|guidelines|terms)", re.IGNORECASE)),
    ("en_ai_refusal", re.compile(r"as an AI.{0,30}(?:cannot|can't|unable)", re.IGNORECASE)),
    ("ja_apology", re.compile(r"申し訳(?:ありません|ございません).{0,20}(?:翻訳|お答え|対応).{0,10}(?:でき|致し)")),
    ("ja_cannot_translate", re.compile(r"(?:翻訳|お答え)(?:できません|いたしかねます|することができません)")),
    ("ja_content", re.compile(r"(?:センシティブ|不適切|有害).{0,12}(?:内容|入力|表現)")),
    ("mymemory_system", re.compile(r"PLEASE SELECT TWO DISTINCT LANGUAGES", re.IGNORECASE)),
    ("mymemory_system", re.compile(r"NO QUERY SPECIFIED", re.IGNORECASE)),
    ("mymemory_system", re.compile(r"INVALID (?:SOURCE|TARGET) LANGUAGE", re.IGNORECASE)),
    ("mymemory_system", re.compile(r"QUERY LENGTH LIMIT", re.IGNORECASE)),
)


def _refusal_reason(source: Any, out: Any) -> str:
    """识别上游拒答/内容审核文本；命中返回简短原因，未命中返回空串。

    source 仅保留签名占位（规则只看译文输出），绝不记录原文/译文。
    """
    s = str(out or "").strip()
    if not s:
        return ""
    for reason, rx in _REFUSAL_PATTERNS:
        if rx.search(s):
            return reason
    return ""


def _is_refusal(out: Any) -> bool:
    return bool(_refusal_reason("", out))


def _now() -> float:
    return time.time()


def _usage_day() -> str:
    """每日额度边界按 UTC 计算。

    MyMemory 官方文档未明确每日额度重置时区；服务器本地时区（常见 UTC+8）会
    比 UTC 提前 8 小时清零，导致本地放行后仍被站点拒绝。这里保守统一按 UTC。
    """
    return time.strftime("%Y-%m-%d", time.gmtime(_now()))


def _bucket_key(email: Any) -> str:
    return str(email or "").strip().lower()


def _bucket_limit(key: str) -> int:
    return EMAIL_DAILY_LIMIT if key else ANON_DAILY_LIMIT


def _looks_like_quota_text(text: Any) -> bool:
    s = str(text or "").lower()
    if not s:
        return False
    return any(k in s for k in _QUOTA_TEXT_KEYS)


def _parse_next_available(text: Any) -> Optional[float]:
    """解析 "NEXT AVAILABLE IN 22 HOURS 59 MINUTES 50 SECONDS" 为本地时间戳。"""
    m = _NEXT_AVAIL_RE.search(str(text or ""))
    if not m:
        return None
    seconds = 0
    for num, unit in _DURATION_RE.findall(m.group(1)):
        u = unit.lower()
        n = int(num)
        if u.startswith("h"):
            seconds += n * 3600
        elif u.startswith("m"):
            seconds += n * 60
        else:
            seconds += n
    if seconds <= 0:
        return None
    return _now() + seconds


def _norm_bucket(raw: Any) -> Dict[str, Any]:
    """把桶统一成 {used, exhausted[, next_available]}；兼容旧的 int 桶（视为 used）。"""
    used = 0
    exhausted = False
    next_available: Optional[float] = None
    if isinstance(raw, dict):
        try:
            used = int(raw.get("used", raw.get("chars", 0)) or 0)
        except (TypeError, ValueError):
            used = 0
        exhausted = bool(raw.get("exhausted"))
        na = raw.get("next_available")
        if na not in (None, ""):
            try:
                next_available = float(na)
            except (TypeError, ValueError):
                next_available = None
    else:
        try:
            used = int(raw or 0)
        except (TypeError, ValueError):
            used = 0
    used = max(0, used)
    bucket: Dict[str, Any] = {"used": used, "exhausted": exhausted}
    if next_available is not None:
        if exhausted and next_available > _now():
            bucket["next_available"] = next_available
        elif exhausted:
            # 已到服务端提示的恢复时间：自动解除满额标记
            bucket["exhausted"] = False
    return bucket


def _usage_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """今天的 MyMemory 用量：{"day", "buckets": {邮箱小写或 "" : {used, exhausted}}}。

    旧格式 {"day", "chars"} 或 buckets 为 int 值时兼容迁移：int 视为 used。
    """
    cfg = cfg if isinstance(cfg, dict) else get_config()
    day = _usage_day()
    raw = _db().get_setting(USAGE_SETTING) or {}
    if not isinstance(raw, dict) or raw.get("day") != day:
        return {"day": day, "buckets": {}}
    buckets_raw = raw.get("buckets")
    if isinstance(buckets_raw, dict):
        buckets: Dict[str, Dict[str, Any]] = {}
        for k, v in buckets_raw.items():
            buckets[str(k)] = _norm_bucket(v)
        return {"day": day, "buckets": buckets}
    try:
        chars = max(0, int(raw.get("chars") or 0))
    except (TypeError, ValueError):
        chars = 0
    if not chars:
        return {"day": day, "buckets": {}}
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    key = _bucket_key(emails[0]) if emails else ""
    return {"day": day, "buckets": {key: _norm_bucket(chars)}}


def _save_usage(state: Dict[str, Any]) -> None:
    buckets = state.get("buckets") or {}
    clean: Dict[str, Dict[str, Any]] = {}
    for k, v in buckets.items():
        b = _norm_bucket(v)
        clean[str(k)] = b
    day = state.get("day") or _usage_day()
    payload: Dict[str, Any] = {
        "day": day,
        "chars": sum(int(b.get("used") or 0) for b in clean.values()),
        "buckets": clean,
    }
    # 保留百度 / LLM 的按来源每日字符计数，避免被 MyMemory 桶覆盖丢掉
    try:
        prev = _db().get_setting(USAGE_SETTING) or {}
        if isinstance(prev, dict) and prev.get("day") == day and isinstance(prev.get("providers"), dict):
            payload["providers"] = prev["providers"]
    except Exception:
        logger.debug("读取翻译来源用量失败", exc_info=True)
    _db().set_setting(USAGE_SETTING, payload)


def _usage_limit(cfg: Optional[Dict[str, Any]] = None) -> int:
    cfg = cfg if isinstance(cfg, dict) else get_config()
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    return EMAIL_DAILY_LIMIT * len(emails) if emails else ANON_DAILY_LIMIT


def _bucket_is_exhausted(bucket: Optional[Dict[str, Any]], limit: int) -> bool:
    if not isinstance(bucket, dict):
        return False
    if bucket.get("exhausted"):
        return True
    try:
        return int(bucket.get("used") or 0) >= limit
    except (TypeError, ValueError):
        return False


def usage_info(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """今日 MyMemory 用量（按邮箱分开计，按原文字符数，与站点每日额度口径一致）。"""
    cfg = cfg if isinstance(cfg, dict) else get_config()
    with _USAGE_LOCK:
        state = _usage_state(cfg)
        buckets = state["buckets"]
        emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
        items: List[Dict[str, Any]] = []
        configured_keys = set()

        def _item(email: str, key: str, limit: int, unconfigured: bool) -> Dict[str, Any]:
            b = buckets.get(key) or {"used": 0, "exhausted": False}
            used = max(0, int(b.get("used") or 0))
            exhausted = _bucket_is_exhausted(b, limit)
            it: Dict[str, Any] = {
                "email": email,
                "used": used,
                # 兼容旧前端/旧调用方字段
                "chars": used,
                "limit": limit,
                "exhausted": exhausted,
                "unconfigured": unconfigured,
            }
            if b.get("next_available") is not None:
                it["next_available"] = b["next_available"]
            return it

        if emails:
            for e in emails:
                key = _bucket_key(e)
                configured_keys.add(key)
                items.append(_item(e, key, EMAIL_DAILY_LIMIT, False))
        else:
            configured_keys.add("")
            items.append(_item("", "", ANON_DAILY_LIMIT, False))

        # 配置外但非零（或已标满）的桶也展示出来，避免匿名/测试邮箱用量凭空消失。
        for key in sorted(k for k in buckets if k not in configured_keys):
            b = buckets[key]
            used = max(0, int(b.get("used") or 0))
            if not used and not b.get("exhausted"):
                continue
            items.append(_item(key, key, _bucket_limit(key), True))

        configured_items = [it for it in items if not it["unconfigured"]]
        remaining = sum(
            0 if it["exhausted"] else max(0, it["limit"] - it["used"])
            for it in configured_items
        )
        exhausted_count = sum(1 for it in configured_items if it["exhausted"])
        return {
            "day": state["day"],
            "day_utc": state["day"],
            # 顶层 chars 只汇总当前配置的邮箱，与 limit 同口径；
            # 配置外桶（匿名/测试/已删邮箱）仅在 items 里显示，不计入顶层，避免 chars > limit。
            "chars": sum(it["used"] for it in configured_items),
            "limit": sum(it["limit"] for it in configured_items),
            "remaining": remaining,
            "exhausted": bool(configured_items)
            and all(it["exhausted"] for it in configured_items),
            "exhausted_count": exhausted_count,
            "items": items,
        }


def _pick_email_locked(
    cfg: Dict[str, Any], state: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    buckets = (state or _usage_state(cfg))["buckets"]
    if not emails:
        if _bucket_is_exhausted(buckets.get(""), ANON_DAILY_LIMIT):
            return None
        return ""
    for e in emails:
        if not _bucket_is_exhausted(buckets.get(_bucket_key(e)), EMAIL_DAILY_LIMIT):
            return e
    return None


def _pick_email(cfg: Dict[str, Any]) -> Optional[str]:
    """按填写顺序挑第一个今天还没用满的邮箱；没配邮箱且匿名额度未满返回 ""；全满返回 None。"""
    with _USAGE_LOCK:
        return _pick_email_locked(cfg)


def _pick_and_reserve(cfg: Dict[str, Any], chars: int) -> Tuple[Optional[str], int]:
    """在锁内完成「选邮箱 + 预扣字符数」，避免并发请求同时选中同一额度或互相覆盖。

    剩余额度不足本次 chars 时直接拒绝（返回 None, 0），不允许超额发送或把
    预扣封顶到 limit 后只记一部分。
    """
    need = max(0, int(chars or 0))
    with _USAGE_LOCK:
        state = _usage_state(cfg)
        email = _pick_email_locked(cfg, state)
        if email is None:
            return None, 0
        key = _bucket_key(email)
        limit = _bucket_limit(key)
        b = state["buckets"].setdefault(key, {"used": 0, "exhausted": False})
        before = max(0, int(b.get("used") or 0))
        if before >= limit or before + need > limit:
            return None, 0
        b["used"] = before + need
        _save_usage(state)
        return email, need


def _refund_usage(email: str, amount: int) -> None:
    """翻译失败时退回预扣的字符数（失败不计字）。"""
    try:
        n = max(0, int(amount or 0))
        if not n:
            return
        with _USAGE_LOCK:
            cfg = get_config()
            state = _usage_state(cfg)
            key = _bucket_key(email)
            b = state["buckets"].get(key)
            if not isinstance(b, dict):
                return
            b["used"] = max(0, int(b.get("used") or 0) - n)
            _save_usage(state)
    except Exception:
        logger.debug("退回 MyMemory 用量失败", exc_info=True)


def _record_usage(chars: int, email: str = "") -> None:
    """记一次成功提交给 MyMemory 的字符数（按实际用的邮箱分桶，封顶到当日上限）。"""
    try:
        n = max(0, int(chars or 0))
        if not n:
            return
        with _USAGE_LOCK:
            cfg = get_config()
            state = _usage_state(cfg)
            key = _bucket_key(email)
            limit = _bucket_limit(key)
            b = state["buckets"].setdefault(key, {"used": 0, "exhausted": False})
            before = max(0, int(b.get("used") or 0))
            b["used"] = min(limit, before + n)
            _save_usage(state)
    except Exception:
        logger.debug("记录 MyMemory 用量失败", exc_info=True)


def _mark_exhausted(
    cfg: Dict[str, Any], email: str, next_available: Optional[float] = None
) -> None:
    """站点说这个邮箱额度用完了：只标 exhausted，保留真实 used，后面自动换下一个邮箱。"""
    try:
        key = _bucket_key(email)
        with _USAGE_LOCK:
            state = _usage_state(cfg)
            b = state["buckets"].setdefault(key, {"used": 0, "exhausted": False})
            b["exhausted"] = True
            if next_available is not None:
                try:
                    b["next_available"] = float(next_available)
                except (TypeError, ValueError):
                    pass
            _save_usage(state)
    except Exception:
        logger.debug("标记 MyMemory 邮箱额度用完失败", exc_info=True)


#: 百度 / LLM 可选每日字符上限耗尽时的提示（默认 0 = 不限制）
_PROVIDER_QUOTA_ERR = "今日翻译额度已用完，请明天再试或到设置页调整上限"


def _provider_usage_today(provider: str) -> int:
    """今天某个翻译来源（baidu / llm）已成功翻译的字符数。"""
    try:
        raw = _db().get_setting(USAGE_SETTING) or {}
        if not isinstance(raw, dict) or raw.get("day") != _usage_day():
            return 0
        providers = raw.get("providers")
        if isinstance(providers, dict):
            return max(0, _to_int(providers.get(provider)))
    except Exception:
        logger.debug("读翻译来源用量失败", exc_info=True)
    return 0


def _record_provider_usage(provider: str, chars: int) -> None:
    """记录百度 / LLM 成功翻译的字符数（只在配置了每日上限时调用）。"""
    n = max(0, int(chars or 0))
    if not n or not provider:
        return
    try:
        with _USAGE_LOCK:
            raw = _db().get_setting(USAGE_SETTING) or {}
            day = _usage_day()
            if not isinstance(raw, dict) or raw.get("day") != day:
                raw = {"day": day, "chars": 0, "buckets": {}, "providers": {}}
            providers = raw.get("providers")
            if not isinstance(providers, dict):
                providers = {}
            providers[provider] = max(0, _to_int(providers.get(provider))) + n
            raw["providers"] = providers
            _db().set_setting(USAGE_SETTING, raw)
    except Exception:
        logger.debug("记录翻译来源用量失败", exc_info=True)


def budget_precheck(cfg: Dict[str, Any], chars: int) -> str:
    """发上游前的额度快检：已耗尽返回错误文案，调用方直接拦截（不发上游、不入负缓存）。"""
    provider = cfg.get("provider") or "mymemory"
    if provider == "mymemory":
        need = max(0, int(chars or 0))
        with _USAGE_LOCK:
            emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails(
                [cfg.get("mymemory_email")]
            )
            state = _usage_state(cfg)
            email = _pick_email_locked(cfg, state)
            if email is None:
                return _ALL_QUOTA_ERR if emails else _QUOTA_ERR
            key = _bucket_key(email)
            limit = _bucket_limit(key)
            bucket = state["buckets"].get(key) or {}
            used = max(0, _to_int(bucket.get("used") if isinstance(bucket, dict) else 0))
            if used + need > limit:
                return _ALL_QUOTA_ERR if emails else _QUOTA_ERR
        return ""
    if provider == "baidu":
        limit = _to_int(cfg.get("baidu_daily_limit"))
    else:
        limit = _to_int(cfg.get("llm_daily_limit"))
    if limit <= 0:
        return ""
    if _provider_usage_today(provider) + max(0, int(chars or 0)) > limit:
        return _PROVIDER_QUOTA_ERR
    return ""


# ---------------------------------------------------------------------------
# 命中率 / 节省量统计（按 UTC 日存 settings 的 translate_stats）
# ---------------------------------------------------------------------------
# 只记计数，不记原文、番号、邮箱、密钥；日志同样脱敏。

STATS_SETTING = "translate_stats"
_STATS_LOCK = threading.Lock()
_STATS_KEYS = (
    "cache_hit_num",
    "cache_hit_num_other_model",
    "cache_hit_src",
    "cache_hit_chunk",
    "cache_migrated",
    "cache_miss",
    "num_content_drift",
    "upstream_calls",
    "upstream_chars",
    "quota_rejected",
    "retranslate",
    "chars_saved",
)


def _stats_state() -> Dict[str, Any]:
    day = _usage_day()
    try:
        raw = _db().get_setting(STATS_SETTING) or {}
    except Exception:
        raw = {}
    if not isinstance(raw, dict) or raw.get("day") != day:
        return {"day": day, "counters": {}, "providers": {}}
    counters = raw.get("counters") if isinstance(raw.get("counters"), dict) else {}
    providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
    return {"day": day, "counters": dict(counters), "providers": dict(providers)}


def _stats_bump(event: str, n: int = 1) -> None:
    if not event or not n:
        return
    try:
        with _STATS_LOCK:
            state = _stats_state()
            c = state["counters"]
            c[event] = max(0, _to_int(c.get(event))) + int(n)
            _db().set_setting(STATS_SETTING, state)
    except Exception:
        logger.debug("记录翻译统计失败", exc_info=True)


def _stats_upstream(provider: str, chars: int) -> None:
    """记一次真实上游调用（按 provider 分维度）。"""
    n = max(0, int(chars or 0))
    try:
        with _STATS_LOCK:
            state = _stats_state()
            c = state["counters"]
            c["upstream_calls"] = _to_int(c.get("upstream_calls")) + 1
            c["upstream_chars"] = _to_int(c.get("upstream_chars")) + n
            key = provider or "unknown"
            prov = state["providers"].get(key)
            if not isinstance(prov, dict):
                prov = {"calls": 0, "chars": 0}
            prov["calls"] = _to_int(prov.get("calls")) + 1
            prov["chars"] = _to_int(prov.get("chars")) + n
            state["providers"][key] = prov
            _db().set_setting(STATS_SETTING, state)
    except Exception:
        logger.debug("记录上游翻译调用失败", exc_info=True)


def stats_info() -> Dict[str, Any]:
    """今日翻译统计（只读，不含原文/番号/密钥）。"""
    with _STATS_LOCK:
        state = _stats_state()
    counters = state["counters"]
    out: Dict[str, Any] = {"day": state["day"]}
    for k in _STATS_KEYS:
        out[k] = _to_int(counters.get(k))
    hits = out["cache_hit_num"] + out["cache_hit_src"] + out["cache_hit_chunk"]
    total = hits + out["cache_miss"]
    out["hit_rate"] = round(hits / total, 4) if total else 0.0
    out["by_provider"] = {
        str(k): {"calls": _to_int(v.get("calls")), "chars": _to_int(v.get("chars"))}
        for k, v in (state.get("providers") or {}).items()
        if isinstance(v, dict)
    }
    return out


# ---------------------------------------------------------------------------
# 失败短负缓存（C1-4）
# ---------------------------------------------------------------------------
# 网络异常/超时/临时限流失败后短时间内不再打上游；额度错误由 _mark_exhausted
# 处理，不进入这里。只在进程内存保存（单实例），带 TTL 和容量上限。

NEG_CACHE_TTL = 300.0  # 5 分钟
NEG_CACHE_MAX = 2048
_NEG_LOCK = threading.Lock()
_NEG_CACHE: Dict[Tuple[Any, ...], Tuple[float, str]] = {}


def _is_transient_error(err: Any) -> bool:
    """只把网络/超时/临时错误放进负缓存；额度、拒答与配置/鉴权类错误排除。"""
    if isinstance(err, _QuotaExceeded) or isinstance(err, _RefusalError):
        return False
    s = str(err or "").strip()
    if not s:
        return False
    if s in (_QUOTA_ERR, _ALL_QUOTA_ERR) or "额度" in s or _looks_like_quota_text(s):
        return False
    low = s.lower()
    permanent_markers = (
        "未配置",
        "未填写",
        "未开启",
        "没有可翻译",
        "app id 或密钥不正确",
        "签名错误",
        "账户余额不足",
        "账户未开通",
        "不支持的语言方向",
        "服务已关闭",
        "ip 不在白名单",
        "invalid email",
    )
    if any(k in low for k in permanent_markers):
        return False
    m = re.search(r"HTTP\s+(\d{3})", s)
    if m:
        code = int(m.group(1))
        if 400 <= code < 500 and code not in (408, 429):
            return False
    return True


def _neg_key_src(clean: str, version: str) -> Tuple[Any, ...]:
    """原文身份负缓存键：按内容指纹 + 版本（含模型）。"""
    return ("src", source_fingerprint(clean), version)


def _neg_key_num(number_norm: str, field: str, version: str) -> Tuple[Any, ...]:
    """番号身份负缓存键：同一番号同一字段同版本共享失败退避。"""
    return ("num", number_norm, _norm_field(field), version)


def _neg_get_key(key: Tuple[Any, ...]) -> Optional[str]:
    now = _now()
    with _NEG_LOCK:
        rec = _NEG_CACHE.get(key)
        if not rec:
            return None
        ts, err = rec
        if now < ts or now - ts >= NEG_CACHE_TTL:
            _NEG_CACHE.pop(key, None)
            return None
        return err


def _neg_put_key(key: Tuple[Any, ...], err: Any) -> None:
    if not _is_transient_error(err):
        return
    now = _now()
    with _NEG_LOCK:
        _NEG_CACHE[key] = (now, str(err))
        if len(_NEG_CACHE) > NEG_CACHE_MAX:
            expired = [
                k
                for k, (ts, _) in _NEG_CACHE.items()
                if now < ts or now - ts >= NEG_CACHE_TTL
            ]
            for k in expired:
                _NEG_CACHE.pop(k, None)
        if len(_NEG_CACHE) > NEG_CACHE_MAX:
            # 仍超上限时按写入时间淘汰最旧的项
            ordered = sorted(_NEG_CACHE.items(), key=lambda kv: kv[1][0])
            for k, _ in ordered[: len(_NEG_CACHE) - NEG_CACHE_MAX]:
                _NEG_CACHE.pop(k, None)


def _neg_get(source: str, model: str) -> Optional[str]:
    """兼容旧调用：按原文身份查负缓存。"""
    clean = clean_source_for_translate(source)
    return _neg_get_key(_neg_key_src(clean, f"{PROMPT_VER}|{model}"))


def _neg_put(source: str, model: str, err: Any) -> None:
    """兼容旧调用：按原文身份写负缓存。"""
    clean = clean_source_for_translate(source)
    _neg_put_key(_neg_key_src(clean, f"{PROMPT_VER}|{model}"), err)


def _neg_clear(source: str, model: str, number: str = "", field: str = "title") -> None:
    """清对应原文键 / 番号键的负缓存（成功或显式重译后调用）。"""
    version = f"{PROMPT_VER}|{model}"
    clean = clean_source_for_translate(source)
    keys = [_neg_key_src(clean, version)]
    num = normalize_number(number) or extract_number(source)
    if num:
        keys.append(_neg_key_num(num, field, version))
    with _NEG_LOCK:
        for k in keys:
            _NEG_CACHE.pop(k, None)


def _neg_clear_all() -> None:
    with _NEG_LOCK:
        _NEG_CACHE.clear()


def clear_transient_state() -> None:
    """清空进程内失败负缓存（测试/配置重置用）。"""
    _neg_clear_all()


# ---------------------------------------------------------------------------
# HTTP 小工具
# ---------------------------------------------------------------------------

def _global_proxy() -> str:
    """复用应用里的全局代理（设置 → 网络代理）；没配就返回空。"""
    try:
        from ..services import siteconfig

        return str(siteconfig.global_proxy().get("url") or "").strip()
    except Exception:
        return ""


def _open_url(req: urllib.request.Request, timeout: float, proxy: str = ""):
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _clean_output(out: str) -> str:
    """清掉模型偶尔加的包裹：引号、「译文：」前缀、多行只取第一行。"""
    out = out.splitlines()[0].strip() if out else ""
    for p in ("译文：", "译文:", "翻译：", "翻译:"):
        if out.startswith(p):
            out = out[len(p):].strip()
    return out.strip().strip("「」“”\"'").strip()


def _chunks(text: str, limit: int) -> List[str]:
    """把长文本切成不超过 limit 的片段，按行/句末标点断开，尽量不拆句。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    seps = "。！？!?；;\n"
    out: List[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in seps and len(buf) >= limit // 2:
            out.append(buf.strip())
            buf = ""
        elif len(buf) >= limit:
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [c for c in out if c]


# ---------------------------------------------------------------------------
# 三种来源的调用
# ---------------------------------------------------------------------------

def _post_chat(
    cfg: Dict[str, Any], text: str, prompt: Optional[str] = None, allow_alt_retry: bool = True
) -> Tuple[str, str]:
    """
    真正发一次请求（OpenAI 兼容接口）。返回 (译文, 错误信息)，二者只有一个非空。

    主提示词命中内容审核拒答时最多改用中性转写提示词重试 1 次。
    """
    url = cfg["base_url"] + "/chat/completions"
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": prompt or SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "temperature": 0.0 if prompt else 0.2,
        "max_tokens": 400,
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + (cfg.get("api_key") or "none"),
        },
        method="POST",
    )

    _stats_upstream("llm", len(text))
    try:
        with _open_url(req, cfg["timeout"]) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:120]
        except Exception:
            pass
        # ⚠️ 401 的响应体会回显 key 前缀，这里只留状态码 + 前 120 字
        return "", f"接口返回 HTTP {e.code} {detail}".strip()
    except Exception as e:
        return "", f"接口请求失败：{type(e).__name__}: {e}"

    try:
        d = json.loads(raw)
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        out = str(msg.get("content") or "").strip()
    except Exception:
        return "", f"响应解析失败：{raw[:120]}"

    out = _clean_output(out)
    if not out:
        return "", "接口返回空译文"
    reason = _refusal_reason(text, out)
    if reason:
        if prompt is None and allow_alt_retry:
            return _post_chat(cfg, text, prompt=ALT_SYSTEM_PROMPT, allow_alt_retry=False)
        logger.info("标题翻译被拒答拦截 provider=llm reason=%s", reason)
        return "", _RefusalError(_REFUSAL_MSG)
    return out, ""


def _retry_backoff(retry_after: Any = None) -> None:
    """429 瞬时限流的小退避；Retry-After 为 0 或无法解析时不等待。"""
    delay = 0.1
    try:
        if retry_after not in (None, ""):
            delay = min(max(float(retry_after), 0.0), 1.0)
    except (TypeError, ValueError):
        pass
    if delay > 0:
        try:
            time.sleep(delay)
        except Exception:
            pass


#: MyMemory 全局在途请求上限（C3-3 小并发节流，降低 429 触发误标满额）
MYMEMORY_MAX_CONCURRENCY = 2
_MYMEMORY_SEM = threading.BoundedSemaphore(MYMEMORY_MAX_CONCURRENCY)


def _mymemory_chunk(
    cfg: Dict[str, Any], chunk: str, email: str = "", record_usage: bool = True
) -> Tuple[str, str]:
    params = {"q": chunk, "langpair": "ja|zh-CN"}
    if email:
        params["de"] = email
    url = MYMEMORY_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "teaching-translate/1.0"})
    with _MYMEMORY_SEM:
        out, err = _mymemory_chunk_http(cfg, chunk, email, req)
    if not err and record_usage:
        _record_usage(len(chunk), email)
    return out, err


def _mymemory_chunk_http(
    cfg: Dict[str, Any], chunk: str, email: str, req: urllib.request.Request
) -> Tuple[str, str]:
    raw = ""
    for attempt in range(2):
        try:
            with _open_url(req, cfg["timeout"], _global_proxy()) as r:
                raw = r.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            retry_after = None
            try:
                if e.headers is not None:
                    retry_after = e.headers.get("Retry-After")
            except Exception:
                pass
            if e.code == 429:
                if _looks_like_quota_text(body):
                    return "", _QuotaExceeded(_QUOTA_ERR, _parse_next_available(body))
                # 没有明确每日额度文案的 429 视为瞬时限流：退避重试一次，不标满、不换邮箱。
                if attempt == 0:
                    _retry_backoff(retry_after)
                    continue
                return "", "MyMemory 请求过于频繁（HTTP 429），请稍后再试"
            if _looks_like_quota_text(body):
                return "", _QuotaExceeded(_QUOTA_ERR, _parse_next_available(body))
            return "", f"MyMemory 返回 HTTP {e.code}"
        except Exception as e:
            return "", f"MyMemory 请求失败：{type(e).__name__}: {e}"
    else:
        return "", "MyMemory 请求过于频繁（HTTP 429），请稍后再试"

    try:
        d = json.loads(raw)
    except Exception:
        return "", f"MyMemory 响应解析失败：{raw[:120]}"

    status = str(d.get("responseStatus") or "")
    data = d.get("responseData") or {}
    out = html_mod.unescape(str(data.get("translatedText") or "")).strip()
    if status != "200":
        detail = str(d.get("responseDetails") or "").strip()
        combined = detail + "\n" + out
        if _looks_like_quota_text(combined):
            return "", _QuotaExceeded(_QUOTA_ERR, _parse_next_available(combined))
        return "", f"MyMemory 返回错误：{detail[:120] or status}"
    if _looks_like_quota_text(out):
        return "", _QuotaExceeded(_QUOTA_ERR, _parse_next_available(out))
    if "MYMEMORY WARNING" in out.upper():
        # 非额度类 warning（如 Invalid email）不能误判为每日额度用尽。
        return "", f"MyMemory 返回警告：{out[:120]}"
    if not out:
        return "", "MyMemory 返回空译文"
    reason = _refusal_reason(chunk, out)
    if reason:
        logger.info("标题翻译被拒答拦截 provider=mymemory reason=%s", reason)
        return "", _RefusalError(_REFUSAL_MSG)
    # 记账放在信号量释放后的 _mymemory_chunk 里，避免与用量锁嵌套。
    return out, ""


def _mymemory_chunk_any(cfg: Dict[str, Any], chunk: str) -> Tuple[str, str]:
    """按填写顺序用邮箱：当前邮箱被站点判额度用完时记满并自动换下一个。"""
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    attempts = len(emails) + 1 if emails else 1
    no_quota_err = _ALL_QUOTA_ERR if emails else _QUOTA_ERR
    for _ in range(attempts):
        email, reserved = _pick_and_reserve(cfg, len(chunk))
        if email is None:
            return "", no_quota_err
        _stats_upstream("mymemory", len(chunk))
        out, err = _mymemory_chunk(cfg, chunk, email, record_usage=False)
        if not err:
            return out, ""
        if reserved:
            _refund_usage(email, reserved)
        if err == _QUOTA_ERR:
            next_avail = getattr(err, "next_available", None)
            _mark_exhausted(cfg, email, next_available=next_avail)
            if not email:
                return "", _QUOTA_ERR
            continue
        return "", err
    return "", no_quota_err


#: 分块缓存键前缀：与整条译文缓存键（normalize 后的原文）区分，避免碰撞
CHUNK_CACHE_PREFIX = "chunk|"


def _chunk_cache_source(index: int, chunk: str) -> str:
    # 带分段序号：同一长文本重试时序号稳定，替换掉的相同片段也不会互相覆盖
    return f"{CHUNK_CACHE_PREFIX}{index}|{chunk}"


def _has_cached_chunk(cfg: Dict[str, Any], text: str) -> bool:
    """长文本是否已有任意分段命中 chunk 缓存（失败重试时应只补缺失段）。"""
    if (cfg.get("provider") or "mymemory") != "mymemory":
        return False
    chunks = _chunks(text, 450)
    if len(chunks) <= 1:
        return False
    model = model_tag(cfg)
    return any(
        cache_get(_chunk_cache_source(idx, chunk), model)
        for idx, chunk in enumerate(chunks)
    )


def _mymemory(cfg: Dict[str, Any], text: str, use_cache: bool = True) -> Tuple[str, str]:
    # MyMemory 单次请求上限约 500 字，按 450 字分段
    model = model_tag(cfg)
    parts: List[str] = []
    for idx, chunk in enumerate(_chunks(text, 450)):
        chunk_source = _chunk_cache_source(idx, chunk)
        if use_cache:
            hit = cache_get(chunk_source, model)
            if hit:
                _stats_bump("cache_hit_chunk", 1)
                parts.append(hit)
                continue
        out, err = _mymemory_chunk_any(cfg, chunk)
        if err:
            # 失败时已成功分段的 chunk 缓存保留，下次重试只补失败段
            return "", err
        if use_cache:
            cache_put(chunk_source, out, model, key_kind="chunk")
        parts.append(out)
    return "".join(parts), ""


_BAIDU_ERRORS = {
    "52001": "请求超时",
    "52002": "百度翻译系统错误",
    "52003": "APP ID 或密钥不正确",
    "54001": "签名错误（检查密钥是否填错）",
    "54003": "访问频率受限（标准版 QPS 为 1）",
    "54004": "账户余额不足",
    "54005": "请求过于频繁，请稍后再试",
    "58000": "IP 不在白名单或非法",
    "58001": "不支持的语言方向",
    "58002": "服务已关闭",
    "90107": "百度翻译账户未开通服务或未认证",
}


def _baidu_chunk(cfg: Dict[str, Any], chunk: str) -> Tuple[str, str]:
    appid = str(cfg.get("baidu_appid") or "").strip()
    secret = str(cfg.get("baidu_secret") or "").strip()
    salt = str(int(time.time() * 1000))
    sign = hashlib.md5((appid + chunk + salt + secret).encode("utf-8")).hexdigest()
    form = urllib.parse.urlencode(
        {"q": chunk, "from": "jp", "to": "zh", "appid": appid, "salt": salt, "sign": sign}
    ).encode("utf-8")
    req = urllib.request.Request(
        BAIDU_URL,
        data=form,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "teaching-translate/1.0",
        },
        method="POST",
    )
    _stats_upstream("baidu", len(chunk))
    try:
        with _open_url(req, cfg["timeout"]) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return "", f"百度翻译返回 HTTP {e.code}"
    except Exception as e:
        return "", f"百度翻译请求失败：{type(e).__name__}: {e}"

    try:
        d = json.loads(raw)
    except Exception:
        return "", f"百度翻译响应解析失败：{raw[:120]}"

    code = str(d.get("error_code") or "")
    if code and code != "52000":
        msg = _BAIDU_ERRORS.get(code) or str(d.get("error_msg") or "未知错误")
        return "", f"百度翻译错误 {code}：{msg}"
    out = "\n".join(
        str(it.get("dst") or "") for it in (d.get("trans_result") or []) if isinstance(it, dict)
    ).strip()
    if not out:
        return "", "百度翻译返回空译文"
    reason = _refusal_reason(chunk, out)
    if reason:
        logger.info("标题翻译被拒答拦截 provider=baidu reason=%s", reason)
        return "", _RefusalError(_REFUSAL_MSG)
    return out, ""


def _baidu(cfg: Dict[str, Any], text: str) -> Tuple[str, str]:
    appid = str(cfg.get("baidu_appid") or "").strip()
    secret = str(cfg.get("baidu_secret") or "").strip()
    if not appid or not secret:
        return "", "百度翻译未填写 APP ID 或密钥（设置 → 标题翻译）"
    parts: List[str] = []
    # 百度单次上限 6000 字符，保守按 1800 分段
    for chunk in _chunks(text, 1800):
        out, err = _baidu_chunk(cfg, chunk)
        if err:
            return "", err
        parts.append(out)
    return "".join(parts), ""


def _dispatch(cfg: Dict[str, Any], text: str, use_cache: bool = True) -> Tuple[str, str]:
    p = cfg.get("provider") or "mymemory"
    if p == "llm":
        if not cfg.get("base_url") or not cfg.get("model"):
            return "", "翻译接口未配置（缺少接口地址或模型）"
        out, err = _post_chat(cfg, text)
        if not err and _to_int(cfg.get("llm_daily_limit")) > 0:
            _record_provider_usage("llm", len(text))
        return out, err
    if p == "baidu":
        out, err = _baidu(cfg, text)
        if not err and _to_int(cfg.get("baidu_daily_limit")) > 0:
            _record_provider_usage("baidu", len(text))
        return out, err
    return _mymemory(cfg, text, use_cache=use_cache)


_FALLBACK_ORDER = ("llm", "baidu", "mymemory")


def _provider_configured(cfg: Dict[str, Any], provider: str, text: str) -> bool:
    """降级候选来源是否已正确配置且今日仍有额度（不发上游）。"""
    p = str(provider or "").strip().lower()
    if p == "llm":
        return bool(
            str(cfg.get("base_url") or "").strip() and str(cfg.get("model") or "").strip()
        )
    if p == "baidu":
        return bool(
            str(cfg.get("baidu_appid") or "").strip()
            and str(cfg.get("baidu_secret") or "").strip()
        )
    if p == "mymemory":
        cand = dict(cfg)
        cand["provider"] = "mymemory"
        return budget_precheck(cand, len(text)) == ""
    return False


def _dispatch_with_fallback(
    cfg: Dict[str, Any], text: str, use_cache: bool = True
) -> Tuple[str, str]:
    """按当前配置来源翻译；仅遇内容审核拒答时降级到其它已配置来源。

    顺序：当前来源 → llm → baidu（有 appid+secret）→ mymemory（有额度）。
    全部拒答返回拒答错误、不写缓存；非拒答错误按原逻辑直接返回。
    """
    primary = _norm_provider(cfg.get("provider") or "mymemory")
    order = [primary] + [p for p in _FALLBACK_ORDER if p != primary]
    last_refusal: Optional[_RefusalError] = None
    last_err = ""
    for p in order:
        if p != primary and not _provider_configured(cfg, p, text):
            continue
        pcfg = cfg if p == primary else {**cfg, "provider": p}
        out, err = _dispatch(pcfg, text, use_cache=use_cache)
        if not err:
            reason = _refusal_reason(text, out)
            if reason:
                logger.info("标题翻译被拒答拦截 provider=%s reason=%s", p, reason)
                err = _RefusalError(_REFUSAL_MSG)
            else:
                return out, ""
        if not isinstance(err, _RefusalError):
            if p == primary:
                return "", err
            last_err = err
            continue
        last_refusal = err
    if last_refusal is not None:
        return "", last_refusal
    return "", last_err or "没有可用的翻译来源"


#: 只认平假名/片假名文字（不含 ・(30FB)、ー(30FC) 等中文译文里也会出现的符号），
#: 与前端 posterTitle.js 的 hasKana 保持同一口径。
_KANA_RE = re.compile("[\u3041-\u3096\u30a1-\u30fa]")
#: 开头番号前缀：字母数字混合的番号 token（如 SSIS-334 / FC2-PPV-123），
#: 必须后面跟空白或冒号且还有正文，避免把以字母数字开头的真标题整段剥掉。
_CODE_PREFIX_RE = re.compile(
    r"^\s*(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)"
    r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*[\s:：]+(?=\S)"
)
_BRACKET_RE = re.compile(r"【[^】]*】")


def has_kana(text: Any) -> bool:
    """文本里是否含日文假名（判断是否需要日译中的统一口径）。"""
    return bool(_KANA_RE.search(str(text or "")))


#: 常见繁体 → 简体映射：只用于内容指纹（判断是否同一内容），不改变送上游原文。
_TRAD_TO_SIMP_MAP = {
    "愛":"爱", "礙":"碍", "襖":"袄", "罷":"罢", "擺":"摆", "敗":"败", "辦":"办", "幫":"帮", "寶":"宝", "報":"报", "備":"备", "貝":"贝",
    "筆":"笔", "畢":"毕", "閉":"闭", "邊":"边", "編":"编", "變":"变", "標":"标", "錶":"表", "別":"别", "賓":"宾", "並":"并", "補":"补",
    "財":"财", "參":"参", "慘":"惨", "倉":"仓", "層":"层", "產":"产", "長":"长", "嘗":"尝", "場":"场", "車":"车", "徹":"彻", "陳":"陈",
    "塵":"尘", "稱":"称", "懲":"惩", "遲":"迟", "衝":"冲", "蟲":"虫", "籌":"筹", "處":"处", "觸":"触", "傳":"传", "創":"创", "純":"纯",
    "詞":"词", "從":"从", "聰":"聪", "叢":"丛", "錯":"错", "達":"达", "帶":"带", "單":"单", "擔":"担", "膽":"胆", "當":"当", "檔":"档",
    "黨":"党", "導":"导", "島":"岛", "燈":"灯", "鄧":"邓", "敵":"敌", "遞":"递", "點":"点", "電":"电", "調":"调", "疊":"叠", "東":"东",
    "動":"动", "鬥":"斗", "獨":"独", "讀":"读", "斷":"断", "隊":"队", "對":"对", "頓":"顿", "兒":"儿", "發":"发", "罰":"罚", "閥":"阀",
    "範":"范", "販":"贩", "飯":"饭", "訪":"访", "飛":"飞", "廢":"废", "費":"费", "紛":"纷", "墳":"坟", "奮":"奋", "憤":"愤", "風":"风",
    "瘋":"疯", "縫":"缝", "諷":"讽", "鳳":"凤", "婦":"妇", "復":"复", "複":"复", "該":"该", "蓋":"盖", "幹":"干", "趕":"赶", "剛":"刚",
    "崗":"岗", "鋼":"钢", "綱":"纲", "個":"个", "給":"给", "宮":"宫", "貢":"贡", "構":"构", "購":"购", "夠":"够", "顧":"顾", "關":"关",
    "觀":"观", "館":"馆", "慣":"惯", "廣":"广", "歸":"归", "龜":"龟", "規":"规", "國":"国", "過":"过", "韓":"韩", "漢":"汉", "號":"号",
    "賀":"贺", "橫":"横", "轟":"轰", "紅":"红", "後":"后", "護":"护", "華":"华", "畫":"画", "話":"话", "懷":"怀", "壞":"坏", "歡":"欢",
    "環":"环", "黃":"黄", "揮":"挥", "輝":"辉", "會":"会", "匯":"汇", "繪":"绘", "機":"机", "積":"积", "擊":"击", "雞":"鸡", "級":"级",
    "極":"极", "際":"际", "繼":"继", "記":"记", "紀":"纪", "價":"价", "駕":"驾", "堅":"坚", "間":"间", "監":"监", "見":"见", "艦":"舰",
    "劍":"剑", "漸":"渐", "鍵":"键", "講":"讲", "獎":"奖", "醬":"酱", "膠":"胶", "階":"阶", "節":"节", "結":"结", "潔":"洁", "緊":"紧",
    "進":"进", "盡":"尽", "驚":"惊", "經":"经", "靜":"静", "鏡":"镜", "糾":"纠", "舊":"旧", "劇":"剧", "據":"据", "懼":"惧", "覺":"觉",
    "決":"决", "絕":"绝", "軍":"军", "開":"开", "凱":"凯", "課":"课", "懇":"恳", "誇":"夸", "塊":"块", "寬":"宽", "礦":"矿", "虧":"亏",
    "擴":"扩", "闊":"阔", "來":"来", "蘭":"兰", "攔":"拦", "欄":"栏", "爛":"烂", "勞":"劳", "樂":"乐", "類":"类", "離":"离", "禮":"礼",
    "裡":"里", "歷":"历", "勵":"励", "聯":"联", "連":"连", "蓮":"莲", "臉":"脸", "練":"练", "糧":"粮", "兩":"两", "輛":"辆", "療":"疗",
    "遼":"辽", "獵":"猎", "臨":"临", "鄰":"邻", "靈":"灵", "嶺":"岭", "領":"领", "劉":"刘", "龍":"龙", "樓":"楼", "盧":"卢", "錄":"录",
    "陸":"陆", "濾":"滤", "亂":"乱", "輪":"轮", "論":"论", "羅":"罗", "蘿":"萝", "媽":"妈", "馬":"马", "瑪":"玛", "買":"买", "賣":"卖",
    "邁":"迈", "滿":"满", "貓":"猫", "沒":"没", "夢":"梦", "麼":"么", "門":"门", "悶":"闷", "們":"们", "謎":"谜", "麵":"面", "廟":"庙",
    "滅":"灭", "鳴":"鸣", "銘":"铭", "謀":"谋", "畝":"亩", "納":"纳", "難":"难", "腦":"脑", "鬧":"闹", "內":"内", "擬":"拟", "鳥":"鸟",
    "寧":"宁", "農":"农", "濃":"浓", "歐":"欧", "盤":"盘", "龐":"庞", "賠":"赔", "噴":"喷", "鵬":"鹏", "騙":"骗", "飄":"飘", "頻":"频",
    "貧":"贫", "憑":"凭", "評":"评", "蘋":"苹", "僕":"仆", "撲":"扑", "鋪":"铺", "樸":"朴", "齊":"齐", "騎":"骑", "豈":"岂", "啟":"启",
    "氣":"气", "棄":"弃", "遷":"迁", "簽":"签", "錢":"钱", "淺":"浅", "槍":"枪", "牆":"墙", "強":"强", "橋":"桥", "喬":"乔", "親":"亲",
    "輕":"轻", "傾":"倾", "請":"请", "慶":"庆", "窮":"穷", "區":"区", "驅":"驱", "權":"权", "勸":"劝", "確":"确", "讓":"让", "熱":"热",
    "認":"认", "榮":"荣", "軟":"软", "銳":"锐", "灑":"洒", "賽":"赛", "傘":"伞", "喪":"丧", "掃":"扫", "殺":"杀", "紗":"纱", "曬":"晒",
    "傷":"伤", "賞":"赏", "燒":"烧", "紹":"绍", "攝":"摄", "設":"设", "誰":"谁", "審":"审", "聲":"声", "勝":"胜", "師":"师", "詩":"诗",
    "時":"时", "實":"实", "識":"识", "試":"试", "勢":"势", "視":"视", "適":"适", "書":"书", "輸":"输", "屬":"属", "術":"术", "樹":"树",
    "數":"数", "帥":"帅", "雙":"双", "順":"顺", "說":"说", "碩":"硕", "絲":"丝", "飼":"饲", "鬆":"松", "蘇":"苏", "訴":"诉", "雖":"虽",
    "隨":"随", "歲":"岁", "孫":"孙", "損":"损", "縮":"缩", "鎖":"锁", "臺":"台", "態":"态", "談":"谈", "嘆":"叹", "湯":"汤", "濤":"涛",
    "討":"讨", "騰":"腾", "題":"题", "體":"体", "條":"条", "鐵":"铁", "聽":"听", "廳":"厅", "頭":"头", "圖":"图", "團":"团", "塗":"涂",
    "託":"托", "脫":"脱", "駝":"驼", "萬":"万", "網":"网", "維":"维", "偉":"伟", "衛":"卫", "溫":"温", "聞":"闻", "問":"问", "穩":"稳",
    "窩":"窝", "烏":"乌", "無":"无", "務":"务", "霧":"雾", "誤":"误", "習":"习", "戲":"戏", "細":"细", "蝦":"虾", "嚇":"吓", "鮮":"鲜",
    "纖":"纤", "閒":"闲", "顯":"显", "現":"现", "線":"线", "縣":"县", "獻":"献", "鄉":"乡", "詳":"详", "響":"响", "項":"项", "蕭":"萧",
    "銷":"销", "曉":"晓", "協":"协", "寫":"写", "謝":"谢", "興":"兴", "須":"须", "虛":"虚", "許":"许", "敘":"叙", "緒":"绪", "續":"续",
    "選":"选", "學":"学", "訊":"讯", "訓":"训", "壓":"压", "亞":"亚", "煙":"烟", "嚴":"严", "顏":"颜", "鹽":"盐", "陽":"阳", "養":"养",
    "樣":"样", "遙":"遥", "藥":"药", "爺":"爷", "葉":"叶", "頁":"页", "業":"业", "醫":"医", "儀":"仪", "遺":"遗", "義":"义", "議":"议",
    "異":"异", "陰":"阴", "銀":"银", "應":"应", "營":"营", "優":"优", "憂":"忧", "郵":"邮", "猶":"犹", "遊":"游", "與":"与", "語":"语",
    "預":"预", "園":"园", "員":"员", "圓":"圆", "緣":"缘", "遠":"远", "願":"愿", "約":"约", "躍":"跃", "雲":"云", "運":"运", "雜":"杂",
    "災":"灾", "載":"载", "贊":"赞", "髒":"脏", "則":"则", "澤":"泽", "擇":"择", "賊":"贼", "贈":"赠", "紮":"扎", "張":"张", "帳":"帐",
    "戰":"战", "趙":"赵", "這":"这", "針":"针", "偵":"侦", "陣":"阵", "爭":"争", "證":"证", "鄭":"郑", "織":"织", "執":"执", "職":"职",
    "質":"质", "種":"种", "眾":"众", "週":"周", "轉":"转", "莊":"庄", "裝":"装", "狀":"状", "準":"准", "資":"资", "總":"总", "縱":"纵",
    "組":"组", "鑽":"钻", "碼":"码", "譯":"译", "為":"为", "於":"于", "幾":"几", "嗎":"吗", "註":"注", "冊":"册", "絡":"络", "庫":"库",
    "倫":"伦", "僑":"侨", "灣":"湾", "藝":"艺", "製":"制", "隻":"只", "蹤":"踪", "劃":"划", "淚":"泪", "豐":"丰", "艷":"艳", "麗":"丽",
    "髮":"发", "鬍":"胡", "鬚":"须", "魚":"鱼", "麥":"麦", "齒":"齿", "齡":"龄", "億":"亿", "僅":"仅", "儲":"储", "兌":"兑", "馮":"冯",
    "況":"况", "凍":"冻", "淨":"净", "涼":"凉", "減":"减", "湊":"凑", "凜":"凛", "刪":"删", "劑":"剂", "剝":"剥", "勁":"劲", "勳":"勋",
    "卻":"却", "廠":"厂", "厲":"厉", "厭":"厌", "廁":"厕", "廂":"厢", "廈":"厦", "廚":"厨", "廝":"厮", "囂":"嚣", "囉":"啰", "囑":"嘱",
    "圍":"围", "聖":"圣", "壇":"坛", "壩":"坝", "墜":"坠", "壘":"垒", "墾":"垦", "墊":"垫", "壎":"埙", "壟":"垄", "壯":"壮", "壺":"壶",
    "壽":"寿", "夥":"伙", "夾":"夹", "奪":"夺", "奧":"奥", "妝":"妆", "嫵":"妩", "嫻":"娴", "嬌":"娇", "嬸":"婶", "嬈":"娆", "嬪":"嫔",
    "嬰":"婴", "嬋":"婵", "孌":"娈", "孿":"孪", "寵":"宠", "憲":"宪", "寢":"寝", "尋":"寻", "將":"将", "爾":"尔", "堯":"尧", "尷":"尴",
    "測":"测", "計":"计", "額":"额", "驗":"验", "佈":"布", "輯":"辑", "薦":"荐", "專":"专", "誘":"诱", "襪":"袜", "褲":"裤", "癡":"痴", "換":"换", "純":"纯", "緣":"缘",
    "優":"优", "質":"质", "量":"量", "頁":"页", "傳":"传", "點":"点", "閱":"阅", "覽":"览",
    "獎":"奖", "勵":"励", "廣":"广", "播":"播", "戲":"戏", "劇":"剧", "場":"场", "館":"馆",
    "票":"票", "價":"价", "錢":"钱", "費":"费", "額":"额", "限":"限", "制":"制", "專":"专",
    "區":"区", "號":"号", "碼":"码", "檔":"档", "案":"案", "儲":"储", "存":"存", "刪":"删",
    "選":"选", "擇":"择", "設":"设", "置":"置", "記":"记", "錄":"录", "歷":"历", "史":"史",
    "屍":"尸", "屆":"届", "屜":"屉", "岡":"冈", "峴":"岘", "峽":"峡", "崍":"崃", "崢":"峥", "嵐":"岚", "嶼":"屿", "嶽":"岳", "鞏":"巩",
    "幣":"币", "幀":"帧", "幘":"帻", "幗":"帼", "幟":"帜", "彌":"弥", "彎":"弯", "彈":"弹", "彥":"彦", "徑":"径", "徠":"徕", "徵":"征",
    "憶":"忆", "懸":"悬", "懺":"忏", "懾":"慑", "戀":"恋", "恆":"恒", "惡":"恶", "惱":"恼", "悅":"悦", "慫":"怂", "慟":"恸", "憐":"怜",
    "憚":"惮", "憫":"悯", "懣":"懑", "懶":"懒",
}
_TRAD_TO_SIMP = str.maketrans(_TRAD_TO_SIMP_MAP)


def normalize_number(raw: Any) -> str:
    """番号归一：NFKC → 去所有非字母数字 → 大写。例：ＳＳＩＳ－３３４ → SSIS334。"""
    s = unicodedata.normalize("NFKC", str(raw or ""))
    return re.sub(r"[^A-Z0-9]", "", s.upper())


#: 行首番号 token（SSIS-334 / FC2-PPV-123 / ssis 334）：必须后面跟空白或冒号且还有正文
_NUMBER_TOKEN_RE = re.compile(r"^\s*([A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*)[\s:：]+(?=\S)")


def extract_number(raw: Any) -> str:
    """从原文开头番号前缀提取番号（best-effort，仅作未显式传 number 时的兜底）。"""
    s = unicodedata.normalize("NFKC", str(raw or ""))
    m = _NUMBER_TOKEN_RE.match(s)
    if not m:
        return ""
    token = m.group(1)
    if not any(ch.isalpha() for ch in token):
        return ""
    if not any(ch.isdigit() for ch in token):
        # 兼容「SSIS 334 标题」这种番号被空格拆开的写法
        rest = s[m.end():]
        m2 = re.match(r"(\d{2,7})[\s:：]+(?=\S)", rest)
        if not m2:
            return ""
        token += m2.group(1)
    return normalize_number(token)


_INVISIBLE_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_source_for_translate(text: Any) -> str:
    """
    送上游与落库的原文清洗：NFKC、去零宽/控制字符、去【…】、剥行首番号前缀、压缩空白。

    保留原文大小写与汉字字形 —— 只统一多入口口径，不改写要翻译的原文。
    """
    raw = unicodedata.normalize("NFKC", str(text or ""))
    raw = _INVISIBLE_RE.sub("", raw)
    raw = _CTRL_RE.sub("", raw).strip()
    if not raw:
        return ""
    # 先去【…】再剥番号：兼容「SSIS-334【期間限定】片名」这种番号后紧跟方括号的写法
    s = _BRACKET_RE.sub(" ", raw)
    s = _CODE_PREFIX_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or re.sub(r"\s+", " ", raw).strip()


#: 兼容旧名字：外部/测试仍按 normalize_translate_source 调用
normalize_translate_source = clean_source_for_translate


_FP_PUNCT_RE = re.compile(r"[。、，,.!?！？…~～]+")


def source_fingerprint(clean: Any) -> str:
    """
    内容指纹：只用于判断「是否同一内容」，不送上游。

    做 casefold、常见繁→简归一、去首尾/重复标点、压缩空白后取 sha1。
    """
    s = str(clean or "").casefold()
    s = s.translate(_TRAD_TO_SIMP)
    s = _FP_PUNCT_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


class _InflightCall:
    """同一原文的并发请求共享一次上游调用（C3-3）。"""

    __slots__ = ("event", "result", "fp")

    def __init__(self):
        self.event = threading.Event()
        self.result: Optional[Dict[str, Any]] = None
        self.fp: str = ""


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: Dict[Tuple[Any, ...], _InflightCall] = {}


def _is_quota_error(err: Any) -> bool:
    if not err:
        return False
    if isinstance(err, _QuotaExceeded):
        return True
    s = str(err)
    if s in (_QUOTA_ERR, _ALL_QUOTA_ERR, _PROVIDER_QUOTA_ERR):
        return True
    return "额度" in s or _looks_like_quota_text(s)


def _lookup_cache(
    cfg: Dict[str, Any],
    clean: str,
    fp: str,
    num: str,
    field: str,
    version: str,
    model: str,
) -> Optional[Dict[str, Any]]:
    """按 番号键 → 跨模型番号键 → 原文键 顺序查缓存；命中记统计并清负缓存。"""
    if num:
        row = cache_get_num(num, field, version)
        if row:
            zh = row["translated_text"]
            stale = bool(row.get("content_hash")) and row["content_hash"] != fp
            _stats_bump("cache_hit_num", 1)
            if row.get("src_chars"):
                _stats_bump("chars_saved", _to_int(row.get("src_chars")))
            if stale:
                _stats_bump("num_content_drift", 1)
            _neg_clear(clean, model, number=num, field=field)
            out: Dict[str, Any] = {
                "ok": True,
                "zh": zh,
                "cached": True,
                "key_kind": "num",
                "model": model,
                "ms": 0,
                "stale": stale,
            }
            reused_from = str(row.get("model_name") or "")
            if reused_from and reused_from != model:
                out["reused_from"] = reused_from
            return out

        if cfg.get("reuse_across_models", True):
            prev = cache_get_num_any_version(num, field)
            if prev and not _refusal_reason(clean, prev["translated_text"]):
                zh = prev["translated_text"]
                prev_model = str(prev.get("model_name") or "")
                # 复制到当前版本（番号键 + 原文键），不改旧行；
                # content_hash 必须保留旧行的原文指纹，否则换模型后 stale 永假。
                cache_put_num(
                    num, field, version, clean, zh,
                    str(prev.get("content_hash") or fp), len(clean),
                    model_name=prev_model or model,
                )
                cache_put(clean, zh, model)
                _stats_bump("cache_hit_num_other_model", 1)
                if prev.get("src_chars"):
                    _stats_bump("chars_saved", _to_int(prev.get("src_chars")))
                _neg_clear(clean, model, number=num, field=field)
                return {
                    "ok": True,
                    "zh": zh,
                    "cached": True,
                    "key_kind": "num",
                    "model": model,
                    "ms": 0,
                    "stale": bool(prev.get("content_hash")) and prev["content_hash"] != fp,
                    "reused_from": prev_model or model,
                }

    hit = cache_get(clean, model)
    if hit and not _refusal_reason(clean, hit):
        if num:
            # 旧原文键命中 → 懒迁移写回番号键（旧行保留，不删）
            cache_put_num(num, field, version, clean, hit, fp, len(clean), model_name=model)
            _stats_bump("cache_migrated", 1)
        _stats_bump("cache_hit_src", 1)
        _stats_bump("chars_saved", len(clean))
        _neg_clear(clean, model, number=num, field=field)
        return {
            "ok": True,
            "zh": hit,
            "cached": True,
            "key_kind": "src",
            "model": model,
            "ms": 0,
            "stale": False,
        }
    return None


def translate_title(
    text: str,
    use_cache: bool = True,
    force: bool = False,
    number: str = "",
    field: str = "title",
    cache_only: bool = False,
) -> Dict[str, Any]:
    """
    翻译一个片名（或简介）。

    返回 {ok, zh, cached, model, ms[, error, key_kind, reused_from, stale]}。
    失败不抛异常 —— 前端只要显示「翻译失败」+ 原因即可，
    详情页本身不该因为翻译挂了而报错。

    缓存身份：
      - 有番号（显式 number 或原文开头番号前缀）时主键为 (番号归一, field, version)，
        同一番号同一字段只向上游翻译一次，title / plot 字段隔离；
      - 无番号（或 cache_v2 关闭）时按原文哈希兜底，带番号翻译成功后同时写原文键；
      - version = PROMPT_VER|model_tag，换来源/模型后可只读复用旧译文。

    force=True 供手动重译绕过缓存、负缓存、「无假名视为中文」与 enabled 开关；
    cache_only=True 只查缓存，零上游零额度；enabled=False 时缓存命中仍返回。
    同一身份（番号/指纹 + 字段 + 版本 + use_cache）的并发请求只发一次上游。
    """
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "zh": "", "cached": False, "error": "没有可翻译的原文"}

    cfg = get_config()
    clean = clean_source_for_translate(raw)
    if not clean:
        return {"ok": False, "zh": "", "cached": False, "error": "没有可翻译的原文"}

    model = model_tag(cfg)
    version = f"{PROMPT_VER}|{model}"
    field = _norm_field(field)
    v2 = bool(cfg.get("cache_v2", True))
    num = (normalize_number(number) or extract_number(raw)) if v2 else ""
    fp = source_fingerprint(clean)
    key_kind = "num" if num else "src"
    src_neg_key = _neg_key_src(clean, version)
    num_neg_key = _neg_key_num(num, field, version) if num else None

    # 1) 缓存优先于 enabled 开关与假名校验；命中零成本返回
    if use_cache and not force:
        hit = _lookup_cache(cfg, clean, fp, num, field, version, model)
        if hit is not None:
            return hit
    if cache_only:
        return {
            "ok": False,
            "zh": "",
            "cached": False,
            "cache_only": True,
            "key_kind": key_kind,
            "model": model,
            "ms": 0,
            "error": "",
        }

    if not cfg["enabled"] and not force:
        return {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": "翻译功能未开启",
            "key_kind": key_kind,
        }

    # 无假名（纯中文/纯汉字/英文数字）不送上游，直接返回原文，省一次调用
    if not force and not has_kana(clean):
        return {"ok": True, "zh": raw, "cached": False, "model": "", "ms": 0}

    # 2) 失败短负缓存：临时失败短时间内不再打上游；额度错误不写这里。
    # 显式重译（force）或跳过缓存（use_cache=False）跳过负缓存；长文本已有成功分段时放行重试，只补失败段。
    if not force and use_cache:
        neg_err = _neg_get_key(num_neg_key) if num_neg_key else None
        if not neg_err:
            neg_err = _neg_get_key(src_neg_key)
        if neg_err and not _has_cached_chunk(cfg, clean):
            return {
                "ok": False,
                "zh": "",
                "cached": False,
                "model": model,
                "ms": 0,
                "error": neg_err,
                "key_kind": key_kind,
            }

    # 3) 额度快检：已耗尽直接拦截，不发上游、不写负缓存
    pre_err = budget_precheck(cfg, len(clean))
    if pre_err:
        _stats_bump("quota_rejected", 1)
        return {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": pre_err,
            "key_kind": key_kind,
        }

    # 4) single-flight：同身份并发只发一次上游（use_cache 不同不合并）
    inflight_key = (
        ("num", num, field, version, bool(use_cache), bool(force))
        if num
        else ("src", fp, version, bool(use_cache), bool(force))
    )
    with _INFLIGHT_LOCK:
        call = _INFLIGHT.get(inflight_key)
        if call is None:
            call = _InflightCall()
            _INFLIGHT[inflight_key] = call
            leader = True
        else:
            leader = False

    if not leader:
        wait_timeout = max(1.0, min(float(cfg.get("timeout") or 40), 60.0))
        if not call.event.wait(timeout=wait_timeout):
            return {
                "ok": False,
                "zh": "",
                "cached": False,
                "model": model,
                "ms": 0,
                "error": "翻译请求等待超时，请稍后重试",
                "key_kind": key_kind,
            }
        res = call.result or {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": "翻译请求异常中止",
        }
        out = dict(res)
        # 后到者：先到者翻的是同番号的另一份原文时，标记 stale 并记漂移
        if num and call.fp and call.fp != fp and out.get("ok"):
            out["stale"] = True
            _stats_bump("num_content_drift", 1)
            logger.info("num_content_drift field=%s cached_stale=true", field)
        return out

    call.fp = fp
    result: Optional[Dict[str, Any]] = None
    try:
        # leader double-check：排队期间可能已有并发请求写好缓存
        if use_cache and not force:
            hit = _lookup_cache(cfg, clean, fp, num, field, version, model)
            if hit is not None:
                result = hit

        if result is None:
            t0 = time.time()
            if use_cache and not force:
                _stats_bump("cache_miss", 1)
            if force or not use_cache:
                _stats_bump("retranslate", 1)
            zh, err = _dispatch_with_fallback(cfg, clean, use_cache=use_cache)
            if not err:
                reason = _refusal_reason(clean, zh)
                if reason:
                    logger.info("标题翻译被拒答拦截 provider=%s reason=%s", model, reason)
                    err = _RefusalError(_REFUSAL_MSG)
            ms = int((time.time() - t0) * 1000)

            if err:
                logger.warning(f"片名翻译失败：{err}")
                if _is_quota_error(err):
                    _stats_bump("quota_rejected", 1)
                elif _is_transient_error(err):
                    _neg_put_key(num_neg_key or src_neg_key, err)
                    if num_neg_key:
                        _neg_put_key(src_neg_key, err)
                result = {
                    "ok": False,
                    "zh": "",
                    "cached": False,
                    "model": model,
                    "ms": ms,
                    "error": err,
                    "key_kind": key_kind,
                }
            else:
                _neg_clear(clean, model, number=num, field=field)
                cache_put(clean, zh, model)
                if num:
                    cache_put_num(num, field, version, clean, zh, fp, len(clean), model_name=model)
                result = {
                    "ok": True,
                    "zh": zh,
                    "cached": False,
                    "model": model,
                    "ms": ms,
                    "key_kind": key_kind,
                }
    except Exception as e:  # pragma: no cover - _dispatch 已自行兜底，这里防意外
        err = f"翻译请求异常：{type(e).__name__}: {e}"
        logger.warning(f"片名翻译失败：{err}")
        _neg_put_key(num_neg_key or src_neg_key, err)
        result = {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": err,
            "key_kind": key_kind,
        }
    finally:
        if result is None:
            result = {
                "ok": False,
                "zh": "",
                "cached": False,
                "model": model,
                "ms": 0,
                "error": "翻译请求异常中止",
            }
        call.result = result
        with _INFLIGHT_LOCK:
            if _INFLIGHT.get(inflight_key) is call:
                del _INFLIGHT[inflight_key]
        call.event.set()
    return result


def translate_batch(items: List[Dict[str, Any]], max_items: int = 100) -> List[Dict[str, Any]]:
    """
    批量翻译（POST /api/translate/batch 的服务层）。

    先按 (番号, field) / 原文指纹去重，相同身份只调用一次 translate_title；
    去重键含请求选项（use_cache / force / cache_only / version），同号不同选项不复用；
    遇额度错误后剩余条目只查缓存（cache_only=True），不再发上游。
    按传入顺序返回 [{ok, zh, cached, key_kind, model, error, stale, reused_from}]。
    """
    src_items = [it for it in (items or []) if isinstance(it, dict)][: max(0, int(max_items or 0))]
    results: List[Dict[str, Any]] = []
    memo: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    quota_err = ""
    cfg = get_config()
    v2 = bool(cfg.get("cache_v2", True))
    version = f"{PROMPT_VER}|{model_tag(cfg)}"
    for item in src_items:
        text = str(item.get("text") or "").strip()
        if not text:
            results.append({
                "ok": False, "zh": "", "cached": False, "key_kind": "",
                "model": "", "error": "没有可翻译的原文",
            })
            continue
        raw_field = str(item.get("field") or "").strip().lower()
        if raw_field and raw_field not in ("title", "plot"):
            results.append({
                "ok": False, "zh": "", "cached": False, "key_kind": "",
                "model": "", "error": "field 只能是 title 或 plot",
            })
            continue
        field = _norm_field(raw_field)
        number = str(item.get("number") or "").strip()
        use_cache = item.get("use_cache", True)
        cache_only = bool(item.get("cache_only")) or bool(quota_err)
        item_flags = (bool(use_cache), bool(item.get("force")), cache_only, version)
        clean = clean_source_for_translate(text)
        ident_num = (normalize_number(number) or extract_number(text)) if v2 else ""
        ident: Tuple[Any, ...] = (
            ("num", ident_num, field, source_fingerprint(clean))
            if ident_num else ("src", source_fingerprint(clean))
        ) + item_flags
        if ident in memo:
            dup = dict(memo[ident])
            if dup.get("ok"):
                dup["cached"] = True
            results.append(dup)
            continue
        res = translate_title(
            text,
            use_cache=bool(use_cache),
            force=bool(item.get("force")),
            number=number,
            field=field,
            cache_only=cache_only,
        )
        if quota_err and not res.get("ok") and res.get("cache_only"):
            res = dict(res, error=quota_err)
        memo[ident] = res
        results.append(res)
        if not res.get("ok") and _is_quota_error(res.get("error")):
            quota_err = str(res.get("error") or "")
    return [
        {
            "ok": bool(r.get("ok")),
            "zh": str(r.get("zh") or ""),
            "cached": bool(r.get("cached")),
            "key_kind": str(r.get("key_kind") or ""),
            "model": str(r.get("model") or ""),
            "error": str(r.get("error") or ""),
            "stale": bool(r.get("stale")),
            "reused_from": str(r.get("reused_from") or ""),
        }
        for r in results
    ]


def purge_refusals() -> Dict[str, int]:
    """清理 translate 表里被上游拒答污染的译文行（含 chunk 行）。

    在 Python 侧按 `_refusal_reason` 判定、分批删除，只记数量不记原文/译文。
    返回 {"scanned": 扫描行数, "deleted": 删除行数}。
    """
    db = _db()
    try:
        rows = db.query(
            "SELECT cache_key, source_text, translated_text FROM translate "
            "WHERE translated_text<>''"
        )
    except Exception:
        logger.warning("扫描拒答翻译缓存失败", exc_info=True)
        return {"scanned": 0, "deleted": 0}
    scanned = 0
    bad_keys: List[str] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        scanned += 1
        out = str(row.get("translated_text") or "").strip()
        if out and _refusal_reason(str(row.get("source_text") or ""), out):
            key = str(row.get("cache_key") or "")
            if key:
                bad_keys.append(key)
    deleted = 0
    for i in range(0, len(bad_keys), 200):
        batch = bad_keys[i : i + 200]
        try:
            db.execute(
                "DELETE FROM translate WHERE cache_key IN ("
                + ",".join("?" for _ in batch)
                + ")",
                tuple(batch),
            )
        except Exception:
            logger.warning("删除拒答翻译缓存失败", exc_info=True)
            break
        deleted += len(batch)
    _neg_clear_all()
    logger.info("清理拒答翻译缓存：扫描 %d 条，删除 %d 条", scanned, deleted)
    return {"scanned": scanned, "deleted": deleted}


_PROVIDER_NAMES: Dict[str, str] = {
    "mymemory": "MyMemory",
    "baidu": "百度翻译",
    "llm": "自定义接口",
}


def ready_info(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    给刮削设置页用的翻译联动状态（不含任何密钥）。

    返回 enabled / provider / provider_name / model / configured / ready / reason。
    `ready` 才表示真的能翻；用户看到未就绪时前端会给出原因和「去设置标题翻译」入口。
    """
    cfg = cfg if isinstance(cfg, dict) else get_config()
    provider = _norm_provider(cfg.get("provider"))
    enabled = bool(cfg.get("enabled"))
    configured = True
    reason = ""
    available_today = True
    remaining: Optional[int] = None
    if provider == "mymemory":
        try:
            u = usage_info(cfg)
            remaining = int(u.get("remaining") or 0)
            available_today = bool(remaining > 0 and not u.get("exhausted"))
        except Exception:
            logger.debug("读取标题翻译今日额度失败", exc_info=True)
        if enabled and configured and not available_today:
            reason = "今日免费额度已用完，明天自动恢复"
    elif provider == "baidu":
        configured = bool(
            str(cfg.get("baidu_appid") or "").strip()
            and str(cfg.get("baidu_secret") or "").strip()
        )
        if not configured:
            reason = "百度翻译还没填 APP ID 和密钥"
    elif provider == "llm":
        configured = bool(
            str(cfg.get("base_url") or "").strip()
            and str(cfg.get("model") or "").strip()
        )
        if not configured:
            reason = "自定义翻译接口还没填地址和模型"
    if not enabled:
        reason = "「标题翻译」还没开启"
    ready = bool(enabled and configured and available_today)
    return {
        "enabled": enabled,
        "provider": provider,
        "provider_name": _PROVIDER_NAMES.get(provider, provider),
        "model": str(cfg.get("model") or "").strip() if provider == "llm" else "",
        "configured": configured,
        "available_today": available_today,
        "remaining": remaining,
        "ready": ready,
        "reason": "" if ready else reason,
    }


def test_config(cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """设置页「测试」按钮：拿一条固定日文片名试翻，不走缓存。"""
    cfg = get_config()
    if cfg_override:
        for k in ("provider", "base_url", "model", "timeout", "mymemory_email", "mymemory_emails", "baidu_appid"):
            if cfg_override.get(k) not in (None, "", []):
                cfg[k] = cfg_override[k]
        # 只看 override 里给的邮箱，别和已保存的混在一起
        if cfg_override.get("mymemory_emails") not in (None, "", []):
            cfg["mymemory_emails"] = _norm_emails(cfg_override.get("mymemory_emails"))
            cfg["mymemory_email"] = cfg["mymemory_emails"][0] if cfg["mymemory_emails"] else ""
        elif cfg_override.get("mymemory_email") not in (None, ""):
            cfg["mymemory_emails"] = _norm_emails([cfg_override.get("mymemory_email")])
            cfg["mymemory_email"] = cfg["mymemory_emails"][0] if cfg["mymemory_emails"] else ""
        cfg["provider"] = _norm_provider(cfg.get("provider"))
        # 测试时允许用界面上刚填但还没保存的密钥
        for k in ("api_key", "baidu_secret"):
            v = cfg_override.get(k)
            if v and str(v) != "__CLEAR__":
                cfg[k] = str(v)

    sample = "【期間限定】新人NO.1STYLE 専属デビュー 3時間スペシャル"
    t0 = time.time()
    zh, err = _dispatch(cfg, sample, use_cache=False)
    ms = int((time.time() - t0) * 1000)
    if err:
        return {"ok": False, "ms": ms, "error": err}
    return {"ok": True, "ms": ms, "sample": sample, "zh": zh}
