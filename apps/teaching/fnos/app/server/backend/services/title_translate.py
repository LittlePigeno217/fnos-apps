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

**按原文哈希缓存**：同一部片第二次打开 0 成本、0 延迟。

调用时机
--------
设置里开启标题翻译后，打开媒体详情页会自动翻原标题（按原文缓存，
同一部片第二次打开不会再发请求）；不需要用户再点「译成中文」。
关闭翻译时，详情页仍保留手动翻译入口。

缓存表
------
用 schema 里预留的 `translate` 表（cache_key 主键）。
cache_key = sha1(提示词版本 + 模型标识 + 原文)，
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
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 提示词版本：改提示词必须 +1，否则老缓存会被继续命中
PROMPT_VER = "1"

SYSTEM_PROMPT = (
    "你是日本成人影片片名的中文翻译。"
    "把用户给的日文片名译成简洁、自然、符合中文习惯的片名。"
    "要求："
    "1) 保留番号、人名、英文缩写、数字原样；"
    "2) 人名用中文圈通用译名（如 明里つむぎ→明里紬、楓カレン→枫可怜）；"
    "3) 不解释、不加引号、不加「译：」之类前缀；"
    "4) 只输出一行译文。"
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
        "enabled": bool(payload.get("enabled")),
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

    _db().set_setting("translate", out)
    # 配置变更后清掉失败负缓存，避免用旧配置的临时失败拦截新配置重试
    _neg_clear_all()
    return get_config()


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------

def model_tag(cfg: Dict[str, Any]) -> str:
    """缓存/展示用的来源标识：llm 用模型名，其它用来源名。"""
    if cfg.get("provider") == "llm":
        return str(cfg.get("model") or "llm")
    return str(cfg.get("provider") or "mymemory")


def _cache_key(source: str, model: str) -> str:
    h = hashlib.sha1()
    h.update(f"{PROMPT_VER}|{model}|{source}".encode("utf-8"))
    return h.hexdigest()


def cache_get(source: str, model: str) -> Optional[str]:
    """查缓存。命中返回译文，未命中返回 None。"""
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
    return v or None


def cache_put(source: str, translated: str, model: str) -> None:
    try:
        _db().execute(
            "INSERT INTO translate(cache_key, source_text, translated_text, "
            "model_name, quality_tier, created_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "translated_text=excluded.translated_text, created_at=excluded.created_at",
            (
                _cache_key(source, model),
                source,
                translated,
                model,
                "llm" if model and model not in ("mymemory", "baidu") else model,
                time.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    except Exception:
        logger.warning("写翻译缓存失败", exc_info=True)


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
    _db().set_setting(
        USAGE_SETTING,
        {
            "day": state.get("day") or _usage_day(),
            "chars": sum(int(b.get("used") or 0) for b in clean.values()),
            "buckets": clean,
        },
    )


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
    """在锁内完成「选邮箱 + 预扣字符数」，避免并发请求同时选中同一额度或互相覆盖。"""
    with _USAGE_LOCK:
        state = _usage_state(cfg)
        email = _pick_email_locked(cfg, state)
        if email is None:
            return None, 0
        key = _bucket_key(email)
        limit = _bucket_limit(key)
        b = state["buckets"].setdefault(key, {"used": 0, "exhausted": False})
        before = max(0, int(b.get("used") or 0))
        after = min(limit, before + max(0, int(chars or 0)))
        if after <= before and before >= limit:
            return None, 0
        b["used"] = after
        _save_usage(state)
        return email, max(0, after - before)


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


# ---------------------------------------------------------------------------
# 失败短负缓存（C1-4）
# ---------------------------------------------------------------------------
# 网络异常/超时/临时限流失败后短时间内不再打上游；额度错误由 _mark_exhausted
# 处理，不进入这里。只在进程内存保存（单实例），带 TTL 和容量上限。

NEG_CACHE_TTL = 300.0  # 5 分钟
NEG_CACHE_MAX = 2048
_NEG_LOCK = threading.Lock()
_NEG_CACHE: Dict[Tuple[str, str], Tuple[float, str]] = {}


def _is_transient_error(err: Any) -> bool:
    """只把网络/超时/临时错误放进负缓存；额度与配置/鉴权类错误排除。"""
    if isinstance(err, _QuotaExceeded):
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


def _neg_get(source: str, model: str) -> Optional[str]:
    key = (source, model)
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


def _neg_put(source: str, model: str, err: Any) -> None:
    if not _is_transient_error(err):
        return
    now = _now()
    key = (source, model)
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


def _neg_clear(source: str, model: str) -> None:
    with _NEG_LOCK:
        _NEG_CACHE.pop((source, model), None)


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

def _post_chat(cfg: Dict[str, Any], text: str) -> Tuple[str, str]:
    """
    真正发一次请求（OpenAI 兼容接口）。返回 (译文, 错误信息)，二者只有一个非空。
    """
    url = cfg["base_url"] + "/chat/completions"
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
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
                parts.append(hit)
                continue
        out, err = _mymemory_chunk_any(cfg, chunk)
        if err:
            # 失败时已成功分段的 chunk 缓存保留，下次重试只补失败段
            return "", err
        if use_cache:
            cache_put(chunk_source, out, model)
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
        return _post_chat(cfg, text)
    if p == "baidu":
        return _baidu(cfg, text)
    return _mymemory(cfg, text, use_cache=use_cache)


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


def normalize_translate_source(text: Any) -> str:
    """
    统一翻译原文：去开头番号前缀、去【…】标记、压缩连续空白。

    海报标题 / 详情标题 / 刮削标题走同一规则，同一部片得到相同缓存键，
    避免同一句日文被重复送上游扣额度。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    # 先去【…】再剥番号：兼容「SSIS-334【期間限定】片名」这种番号后紧跟方括号的写法
    s = _BRACKET_RE.sub(" ", raw)
    s = _CODE_PREFIX_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or re.sub(r"\s+", " ", raw).strip()


class _InflightCall:
    """同一原文的并发请求共享一次上游调用（C3-3）。"""

    __slots__ = ("event", "result")

    def __init__(self):
        self.event = threading.Event()
        self.result: Optional[Dict[str, Any]] = None


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: Dict[Tuple[str, str, bool], _InflightCall] = {}


def translate_title(text: str, use_cache: bool = True, force: bool = False) -> Dict[str, Any]:
    """
    翻译一个片名。

    返回 {ok, zh, cached, model, ms, error}。
    失败不抛异常 —— 前端只要显示「翻译失败」+ 原因即可，
    详情页本身不该因为翻译挂了而报错。

    force=True 供手动翻译按钮绕过「无假名视为中文」与 enabled 开关；
    自动流程永远不传 force，no_cache 只由用户主动重译触发。
    同一 (normalized_source, model, use_cache) 的并发请求只发一次上游，
    等待者复用先到者的结果（force 不单独作为去重键，合并时以先到者语义为准）。
    """
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "zh": "", "cached": False, "error": "没有可翻译的原文"}

    cfg = get_config()
    if not cfg["enabled"] and not force:
        return {"ok": False, "zh": "", "cached": False, "error": "翻译功能未开启"}

    src = normalize_translate_source(raw)
    if not src:
        return {"ok": False, "zh": "", "cached": False, "error": "没有可翻译的原文"}

    # 无假名（纯中文/纯汉字/英文数字）不送上游，直接返回原文，省一次调用
    if not force and not has_kana(src):
        return {"ok": True, "zh": raw, "cached": False, "model": "", "ms": 0}

    model = model_tag(cfg)
    if use_cache:
        hit = cache_get(src, model)
        if hit:
            _neg_clear(src, model)
            return {"ok": True, "zh": hit, "cached": True, "model": model, "ms": 0}

    # 失败短负缓存：临时失败短时间内不再打上游；额度错误不会写进这里。
    # 长文本已有成功分段缓存时放行重试，只补失败分段（C1-3 与 C1-4 配合）。
    neg_err = _neg_get(src, model)
    if neg_err and not _has_cached_chunk(cfg, src):
        return {"ok": False, "zh": "", "cached": False, "model": model, "ms": 0, "error": neg_err}

    inflight_key = (src, model, bool(use_cache))
    with _INFLIGHT_LOCK:
        call = _INFLIGHT.get(inflight_key)
        if call is None:
            call = _InflightCall()
            _INFLIGHT[inflight_key] = call
            leader = True
        else:
            leader = False

    if not leader:
        call.event.wait()
        res = call.result or {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": "翻译请求异常中止",
        }
        return dict(res)

    result: Optional[Dict[str, Any]] = None
    try:
        t0 = time.time()
        zh, err = _dispatch(cfg, src, use_cache=use_cache)
        ms = int((time.time() - t0) * 1000)

        if err:
            logger.warning(f"片名翻译失败：{err}")
            if _is_transient_error(err):
                _neg_put(src, model, err)
            result = {
                "ok": False,
                "zh": "",
                "cached": False,
                "model": model,
                "ms": ms,
                "error": err,
            }
        else:
            _neg_clear(src, model)
            cache_put(src, zh, model)
            result = {
                "ok": True,
                "zh": zh,
                "cached": False,
                "model": model,
                "ms": ms,
            }
    except Exception as e:  # pragma: no cover - _dispatch 已自行兜底，这里防意外
        err = f"翻译请求异常：{type(e).__name__}: {e}"
        logger.warning(f"片名翻译失败：{err}")
        _neg_put(src, model, err)
        result = {
            "ok": False,
            "zh": "",
            "cached": False,
            "model": model,
            "ms": 0,
            "error": err,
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
