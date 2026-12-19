"""115 网盘助手 FPK —— 飞书 webhook 通知（由 notify.js 1:1 移植）。

向用户配置的 webhook URL POST 一段纯文本。通知永远是附加动作，
任何异常都吞掉记日志，不能把任务本身搞挂。
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class NotifyError(Exception):
    pass


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _js_truthy(v: Any) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v == 0 or v != v:
            return False
    if isinstance(v, str):
        return v != ""
    return True


class Notifier:
    def __init__(self, config_provider: Callable[[], Any], title_prefix: Any = None):
        self._configProvider = config_provider
        self._config_provider = config_provider
        self._titlePrefix = title_prefix or "115网盘助手"
        self._title_prefix = self._titlePrefix

    def _webhook(self) -> str:
        config = self._configProvider() or {}
        if not _js_truthy(_get(config, "feishu_enabled")):
            return ""
        value = _get(config, "feishu_webhook", "") or ""
        return str(value).strip()

    async def notify(self, headline: Any, *lines: Any) -> None:
        webhook = self._webhook()
        if not webhook:
            return
        body = "\n".join([str(headline)] + [str(x) for x in lines])
        text = f"**{self._titlePrefix}**\n{body}"
        try:
            await postJson(webhook, {"msg_type": "text", "content": {"text": text}}, 10000)
        except Exception as err:
            msg = getattr(err, "message", None) or str(err)
            print(f"飞书通知发送失败：{msg}", file=sys.stderr)

    async def test(self) -> str:
        webhook = self._webhook()
        if not webhook:
            raise NotifyError("飞书通知未启用或未配置 webhook")
        await self.notify("通知测试")
        return "已发送测试通知，请到飞书群确认"


def _post_json_sync(url: str, payload: Any, timeout_ms: Any) -> Any:
    target = urllib.parse.urlsplit(str(url))
    if not target.scheme or not target.netloc:
        raise ValueError(f"Invalid URL: {url}")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timeout_sec = float(timeout_ms or 10000) / 1000.0
    headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(data)),
    }
    req = urllib.request.Request(str(url), data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = raw
            if status is not None and status >= 400:
                raise RuntimeError(f"HTTP {status}: {raw[:200]}")
            return parsed
    except urllib.error.HTTPError as err:
        try:
            raw = err.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        raise RuntimeError(f"HTTP {err.code}: {raw[:200]}") from err
    except urllib.error.URLError as err:
        if isinstance(err.reason, (socket.timeout, TimeoutError)):
            raise TimeoutError("通知请求超时") from err
        raise
    except (socket.timeout, TimeoutError) as err:
        raise TimeoutError("通知请求超时") from err


async def postJson(url: str, payload: Any, timeoutMs: Any = 10000) -> Any:
    """通用 POST JSON，返回解析后的响应对象（不抛非 HTTP 错误以外的异常）。"""
    return await asyncio.to_thread(_post_json_sync, url, payload, timeoutMs)


post_json = postJson

__all__ = ["Notifier", "NotifyError", "postJson", "post_json"]
