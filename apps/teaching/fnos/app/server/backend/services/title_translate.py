"""
片名日译中。

为什么单独做一层
----------------
javdb 没有中文译名 —— 实测它的 `title` 和 `origin_title` 是同一个日文串，
切 locale=zh-CN 只翻 UI 不翻片名。所以详情页标题只能是日文原文。

这里用 OpenAI 兼容接口（任意 OpenAI 兼容服务）翻一条，
**按原文哈希缓存**：同一部片第二次打开 0 成本、0 延迟。

调用时机
--------
用户点详情页标题旁的「译」按钮才翻，不自动翻。
理由：详情页本身要秒开，翻译是一次额外 LLM 调用（1-3 秒），
不该在用户只是想看种子时也付这个代价。

缓存表
------
用 schema 里预留的 `translate` 表（cache_key 主键）。
cache_key = sha1(模型 + 提示词版本 + 原文)，
换模型或改提示词自动失效，不会把旧译名当新结果返回。

⚠️ 不要把 key 打进日志。错误信息里只保留 HTTP 状态码和响应前 120 字，
   OpenAI 兼容服务在 401 时会把 key 前缀回显在错误体里。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, Optional, Tuple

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

#: 默认配置。base_url 指向本机 AI 网关，模型用 main-fast
#: （实测 1.3-2.6 秒/条，长 prompt 也不会拖到 30 秒）。
DEFAULT_CFG: Dict[str, Any] = {
    "enabled": True,
    "base_url": "http://127.0.0.1:3065/v1",
    "model": "main-fast",
    "api_key": "",
    "timeout": 40,
}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def _db():
    from ..runtime import db

    return db


def get_config() -> Dict[str, Any]:
    """
    读翻译配置。

    api_key 是密文存储（secretbox），这里返回**明文**给内部调用用；
    API 层必须再脱敏，绝不能整串回传前端。
    """
    from ..core import secretbox

    cfg = dict(DEFAULT_CFG)
    raw = _db().get_setting("translate") or {}
    if isinstance(raw, dict):
        for k in DEFAULT_CFG:
            if k in raw:
                cfg[k] = raw[k]

    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["base_url"] = str(cfg.get("base_url") or "").rstrip("/")
    cfg["model"] = str(cfg.get("model") or "")
    cfg["timeout"] = max(5, min(120, int(cfg.get("timeout") or 40)))
    cfg["api_key"] = secretbox.decrypt(str(cfg.get("api_key") or ""))

    # 环境变量兜底：没在界面里填 key 时，允许用容器环境注入
    if not cfg["api_key"]:
        cfg["api_key"] = os.environ.get("TRANSLATE_API_KEY") or ""

    return cfg


def save_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    保存配置。

    api_key 的特殊约定（和站点凭证一致）：
      字段缺失 / 空串 → 保留原 key 不动（用户没改）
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
        "base_url": str(payload.get("base_url") or "").strip().rstrip("/"),
        "model": str(payload.get("model") or "").strip(),
        "timeout": max(5, min(120, int(payload.get("timeout") or 40))),
    }

    new_key = payload.get("api_key")
    if new_key is None or new_key == "":
        out["api_key"] = cur.get("api_key") or ""
    elif str(new_key) == "__CLEAR__":
        out["api_key"] = ""
    else:
        out["api_key"] = secretbox.encrypt(str(new_key).strip())

    _db().set_setting("translate", out)
    return get_config()


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------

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
                "llm",
                time.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    except Exception:
        logger.warning("写翻译缓存失败", exc_info=True)


# ---------------------------------------------------------------------------
# 调用
# ---------------------------------------------------------------------------

def _post_chat(cfg: Dict[str, Any], text: str) -> Tuple[str, str]:
    """
    真正发一次请求。返回 (译文, 错误信息)，二者只有一个非空。

    只用标准库 urllib：容器里没装 httpx/openai，
    为了一个翻译请求多引一个依赖不值得。
    """
    import urllib.error
    import urllib.request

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
        with urllib.request.urlopen(req, timeout=cfg["timeout"]) as r:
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

    # 清掉模型偶尔加的包裹：引号、「译文：」前缀、多行只取第一行
    out = out.splitlines()[0].strip() if out else ""
    for p in ("译文：", "译文:", "翻译：", "翻译:"):
        if out.startswith(p):
            out = out[len(p):].strip()
    out = out.strip().strip("「」“”\"'").strip()

    if not out:
        return "", "接口返回空译文"
    return out, ""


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
    if not cfg["base_url"] or not cfg["model"]:
        return {"ok": False, "zh": "", "cached": False, "error": "翻译接口未配置"}

    # 纯英文/数字（已经是英文片名）不用翻，省一次调用
    if not any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff" for ch in src):
        return {"ok": True, "zh": src, "cached": False, "model": "", "ms": 0}

    model = cfg["model"]
    if use_cache:
        hit = cache_get(src, model)
        if hit:
            return {"ok": True, "zh": hit, "cached": True, "model": model, "ms": 0}

    t0 = time.time()
    zh, err = _post_chat(cfg, src)
    ms = int((time.time() - t0) * 1000)

    if err:
        logger.warning(f"片名翻译失败：{err}")
        return {"ok": False, "zh": "", "cached": False, "model": model, "ms": ms, "error": err}

    cache_put(src, zh, model)
    return {"ok": True, "zh": zh, "cached": False, "model": model, "ms": ms}


def test_config(cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """设置页「测试」按钮：拿一条固定日文片名试翻，不走缓存。"""
    cfg = get_config()
    if cfg_override:
        for k in ("base_url", "model", "timeout"):
            if cfg_override.get(k):
                cfg[k] = cfg_override[k]
        # 测试时允许用界面上刚填但还没保存的 key
        k = cfg_override.get("api_key")
        if k and str(k) != "__CLEAR__":
            cfg["api_key"] = str(k)

    sample = "【期間限定】新人NO.1STYLE 専属デビュー 3時間スペシャル"
    t0 = time.time()
    zh, err = _post_chat(cfg, sample)
    ms = int((time.time() - t0) * 1000)
    if err:
        return {"ok": False, "ms": ms, "error": err}
    return {"ok": True, "ms": ms, "sample": sample, "zh": zh}
