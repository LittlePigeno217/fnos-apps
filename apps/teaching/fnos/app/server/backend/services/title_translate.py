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


def _usage_day() -> str:
    return time.strftime("%Y-%m-%d")


def _bucket_key(email: Any) -> str:
    return str(email or "").strip().lower()


def _usage_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """今天的 MyMemory 用量：{"day", "buckets": {邮箱小写或 "" : 已用字符数}}。

    旧格式 {"day", "chars"}（只有单个总计数）读到时归到当前第一个邮箱
    （没配邮箱归匿名桶），避免老数据丢掉。
    """
    cfg = cfg if isinstance(cfg, dict) else get_config()
    day = _usage_day()
    raw = _db().get_setting(USAGE_SETTING) or {}
    if not isinstance(raw, dict) or raw.get("day") != day:
        return {"day": day, "buckets": {}}
    buckets_raw = raw.get("buckets")
    if isinstance(buckets_raw, dict):
        buckets: Dict[str, int] = {}
        for k, v in buckets_raw.items():
            try:
                buckets[str(k)] = max(0, int(v or 0))
            except (TypeError, ValueError):
                continue
        return {"day": day, "buckets": buckets}
    try:
        chars = max(0, int(raw.get("chars") or 0))
    except (TypeError, ValueError):
        chars = 0
    if not chars:
        return {"day": day, "buckets": {}}
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    key = _bucket_key(emails[0]) if emails else ""
    return {"day": day, "buckets": {key: chars}}


def _save_usage(state: Dict[str, Any]) -> None:
    buckets = state.get("buckets") or {}
    _db().set_setting(
        USAGE_SETTING,
        {
            "day": state.get("day") or _usage_day(),
            "chars": sum(buckets.values()),
            "buckets": buckets,
        },
    )


def _usage_limit(cfg: Optional[Dict[str, Any]] = None) -> int:
    cfg = cfg if isinstance(cfg, dict) else get_config()
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    return EMAIL_DAILY_LIMIT * len(emails) if emails else ANON_DAILY_LIMIT


def usage_info(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """今日 MyMemory 用量（按邮箱分开计，按原文字符数，与站点每日额度口径一致）。"""
    cfg = cfg if isinstance(cfg, dict) else get_config()
    state = _usage_state(cfg)
    buckets = state["buckets"]
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    items: List[Dict[str, Any]] = []
    if emails:
        for e in emails:
            items.append(
                {"email": e, "chars": buckets.get(_bucket_key(e), 0), "limit": EMAIL_DAILY_LIMIT}
            )
    else:
        items.append({"email": "", "chars": buckets.get("", 0), "limit": ANON_DAILY_LIMIT})
    return {
        "day": state["day"],
        "chars": sum(it["chars"] for it in items),
        "limit": sum(it["limit"] for it in items),
        "items": items,
    }


def _pick_email(cfg: Dict[str, Any]) -> Optional[str]:
    """按填写顺序挑第一个今天还没用满的邮箱；没配邮箱返回 ""；全用满返回 None。"""
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    if not emails:
        return ""
    buckets = _usage_state(cfg)["buckets"]
    for e in emails:
        if buckets.get(_bucket_key(e), 0) < EMAIL_DAILY_LIMIT:
            return e
    return None


def _record_usage(chars: int, email: str = "") -> None:
    """记一次成功提交给 MyMemory 的字符数（按实际用的邮箱分桶）。失败不写库，不影响翻译主流程。"""
    try:
        n = max(0, int(chars or 0))
        if not n:
            return
        cfg = get_config()
        state = _usage_state(cfg)
        key = _bucket_key(email)
        state["buckets"][key] = state["buckets"].get(key, 0) + n
        _save_usage(state)
    except Exception:
        logger.debug("记录 MyMemory 用量失败", exc_info=True)


def _mark_exhausted(cfg: Dict[str, Any], email: str) -> None:
    """站点说这个邮箱额度用完了：本地直接记满，后面自动换下一个邮箱。"""
    try:
        key = _bucket_key(email)
        state = _usage_state(cfg)
        limit = EMAIL_DAILY_LIMIT if key else ANON_DAILY_LIMIT
        state["buckets"][key] = max(state["buckets"].get(key, 0), limit)
        _save_usage(state)
    except Exception:
        logger.debug("标记 MyMemory 邮箱额度用完失败", exc_info=True)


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


def _mymemory_chunk(cfg: Dict[str, Any], chunk: str, email: str = "") -> Tuple[str, str]:
    params = {"q": chunk, "langpair": "ja|zh-CN"}
    if email:
        params["de"] = email
    url = MYMEMORY_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "teaching-translate/1.0"})
    try:
        with _open_url(req, cfg["timeout"], _global_proxy()) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            return "", _QUOTA_ERR
        return "", f"MyMemory 返回 HTTP {e.code}"
    except Exception as e:
        return "", f"MyMemory 请求失败：{type(e).__name__}: {e}"

    try:
        d = json.loads(raw)
    except Exception:
        return "", f"MyMemory 响应解析失败：{raw[:120]}"

    status = str(d.get("responseStatus") or "")
    data = d.get("responseData") or {}
    out = html_mod.unescape(str(data.get("translatedText") or "")).strip()
    if status != "200":
        detail = str(d.get("responseDetails") or "").strip()[:120]
        if "quota" in detail.lower() or "limit" in detail.lower():
            return "", _QUOTA_ERR
        return "", f"MyMemory 返回错误：{detail or status}"
    if "MYMEMORY WARNING" in out.upper():
        return "", _QUOTA_ERR
    if not out:
        return "", "MyMemory 返回空译文"
    # 站点按提交的原文字符数计每日额度；只在成功拿到译文时记账（记到实际用的邮箱）。
    _record_usage(len(chunk), email)
    return out, ""


def _mymemory_chunk_any(cfg: Dict[str, Any], chunk: str) -> Tuple[str, str]:
    """按填写顺序用邮箱：当前邮箱被站点判额度用完时记满并自动换下一个。"""
    emails = _norm_emails(cfg.get("mymemory_emails")) or _norm_emails([cfg.get("mymemory_email")])
    for _ in range(len(emails) + 1):
        email = _pick_email(cfg)
        if email is None:
            return "", _ALL_QUOTA_ERR
        out, err = _mymemory_chunk(cfg, chunk, email)
        if not err:
            return out, ""
        if err == _QUOTA_ERR and email:
            _mark_exhausted(cfg, email)
            continue
        return "", err
    return "", _ALL_QUOTA_ERR


def _mymemory(cfg: Dict[str, Any], text: str) -> Tuple[str, str]:
    # MyMemory 单次请求上限约 500 字，按 450 字分段
    parts: List[str] = []
    for chunk in _chunks(text, 450):
        out, err = _mymemory_chunk_any(cfg, chunk)
        if err:
            return "", err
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


def _dispatch(cfg: Dict[str, Any], text: str) -> Tuple[str, str]:
    p = cfg.get("provider") or "mymemory"
    if p == "llm":
        if not cfg.get("base_url") or not cfg.get("model"):
            return "", "翻译接口未配置（缺少接口地址或模型）"
        return _post_chat(cfg, text)
    if p == "baidu":
        return _baidu(cfg, text)
    return _mymemory(cfg, text)


def translate_title(text: str, use_cache: bool = True) -> Dict[str, Any]:
    """
    翻译一个片名。

    返回 {ok, zh, cached, model, ms, error}。
    失败不抛异常 —— 前端只要显示「翻译失败」+ 原因即可，
    详情页本身不该因为翻译挂了而报错。
    """
    src = (text or "").strip()
    if not src:
        return {"ok": False, "zh": "", "cached": False, "error": "没有可翻译的原文"}

    cfg = get_config()
    if not cfg["enabled"]:
        return {"ok": False, "zh": "", "cached": False, "error": "翻译功能未开启"}

    # 纯英文/数字（已经是英文片名）不用翻，省一次调用
    if not any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff" for ch in src):
        return {"ok": True, "zh": src, "cached": False, "model": "", "ms": 0}

    model = model_tag(cfg)
    if use_cache:
        hit = cache_get(src, model)
        if hit:
            return {"ok": True, "zh": hit, "cached": True, "model": model, "ms": 0}

    t0 = time.time()
    zh, err = _dispatch(cfg, src)
    ms = int((time.time() - t0) * 1000)

    if err:
        logger.warning(f"片名翻译失败：{err}")
        return {"ok": False, "zh": "", "cached": False, "model": model, "ms": ms, "error": err}

    cache_put(src, zh, model)
    return {"ok": True, "zh": zh, "cached": False, "model": model, "ms": ms}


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
    if provider == "baidu":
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
    return {
        "enabled": enabled,
        "provider": provider,
        "provider_name": _PROVIDER_NAMES.get(provider, provider),
        "model": str(cfg.get("model") or "").strip() if provider == "llm" else "",
        "configured": configured,
        "ready": bool(enabled and configured),
        "reason": "" if (enabled and configured) else reason,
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
    zh, err = _dispatch(cfg, sample)
    ms = int((time.time() - t0) * 1000)
    if err:
        return {"ok": False, "ms": ms, "error": err}
    return {"ok": True, "ms": ms, "sample": sample, "zh": zh}
