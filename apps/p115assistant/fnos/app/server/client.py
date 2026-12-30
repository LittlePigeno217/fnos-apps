"""115 网盘客户端（client.js 的 Python 移植）。

与 client.js 逐方法对齐：登录（二维码 / Cookie / Open 授权）、目录浏览、上传
（秒传 / 分片 / OSS 签名）、取链下载、改名 / 建目录 / 删除、签到，以及底层
请求重试、429 / 访问上限处理与 token 持久化。

所有网络方法均为 async，文件读写通过 asyncio.to_thread 避免阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import json
import logging
import math
import os
import re
import time
import uuid
from email.utils import formatdate
from urllib.parse import quote, urlsplit

import httpx

try:
    from .crypto import rsa_encrypt, rsa_decrypt, to_id, pickcode_to_id
except ImportError:  # 作为顶层模块导入
    from crypto import rsa_encrypt, rsa_decrypt, to_id, pickcode_to_id

# limiter.py 由并行任务提供；缺失时提供无操作的兜底，保证模块可独立导入。
try:
    from . import limiter as _limiter_module
except ImportError:
    try:
        import limiter as _limiter_module
    except ImportError:
        _limiter_module = None


class _FallbackRequestPacer:
    def __init__(self, profile=None):
        self.profile = profile

    async def acquire(self, route, opts=None):
        return None

    async def acquire_directory_page(self, cancelled=None):
        return None

    acquireDirectoryPage = acquire_directory_page


def _fallback_get_rate_limit_profile(name):
    normalized = str(name or "").strip().lower()
    if normalized not in ("conservative", "fast"):
        normalized = "balanced"
    return {"name": normalized}


if _limiter_module is not None:
    RequestPacer = _limiter_module.RequestPacer
    getRateLimitProfile = getattr(_limiter_module, "getRateLimitProfile", None)
    if getRateLimitProfile is None:
        getRateLimitProfile = getattr(_limiter_module, "get_rate_limit_profile")
else:
    RequestPacer = _FallbackRequestPacer
    getRateLimitProfile = _fallback_get_rate_limit_profile

logger = logging.getLogger(__name__)

_MISSING = object()

DEFAULT_TIMEOUT = 20 * 1000

OSS_SUBRESOURCE_KEYS = {
    "acl", "uploads", "location", "cors", "logging", "website", "referer",
    "lifecycle", "delete", "append", "tagging", "objectMeta", "uploadId",
    "partNumber", "security-token", "position", "img", "style", "styleName",
    "replication", "versions", "versionId", "requestPayment", "x-oss-process",
    "sequential", "symlink", "restore", "callback", "callback-var", "qos",
    "bucketInfo", "comp", "vod", "startTime", "endTime", "x-oss-env-tags",
    "continuation-token", "response-cache-control", "response-content-disposition",
    "response-content-encoding", "response-content-language", "response-content-type",
    "response-expires",
}

_FORM_SAFE_BYTES = set(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789*-._"
)


# ───── JS 语义辅助函数 ─────
def _js_truthy(value):
    if value is _MISSING or value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return False
        return value != 0
    if isinstance(value, str):
        return len(value) > 0
    # JS 中对象 / 数组（Python dict/list）以及 Buffer 恒为真
    return True


def _js_string(value):
    if value is _MISSING:
        return "undefined"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, list):
        return ",".join(
            "" if (item is None or item is _MISSING) else _js_string(item)
            for item in value
        )
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _js_number(value):
    if value is _MISSING:
        return float("nan")
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return 0.0
        if s in ("Infinity", "+Infinity"):
            return float("inf")
        if s == "-Infinity":
            return float("-inf")
        if re.fullmatch(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+)", s):
            sign = -1 if s.startswith("-") else 1
            return float(int(s.lstrip("+-"), 0) * sign)
        try:
            return float(s)
        except ValueError:
            return float("nan")
    return float("nan")


def _js_number_or_zero(value):
    num = _js_number(value)
    if math.isnan(num) or num == 0:
        return 0.0
    return num


_INT_PREFIX_RE = re.compile(r"^[\s]*([+-]?[0-9]+)")
_FLOAT_PREFIX_RE = re.compile(
    r"^[\s]*([+-]?(?:Infinity|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?))"
)


def _parse_int(value, default=None):
    """对齐 JS parseInt(value, 10)（返回 None 代表 NaN）。"""
    if value is _MISSING or value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return default
        text = _js_string(value)
    else:
        text = _js_string(value)
    match = _INT_PREFIX_RE.match(text)
    if not match:
        return default
    try:
        return int(match.group(1))
    except ValueError:
        return default


def _parse_int_or_zero(value):
    parsed = _parse_int(value)
    return parsed if parsed else 0


def _js_parse_float(value, default=None):
    """对齐 JS parseFloat（返回 None 代表 NaN）。"""
    if value is _MISSING or value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return default
        return float(value)
    text = _js_string(value)
    match = _FLOAT_PREFIX_RE.match(text)
    if not match:
        return default
    try:
        return float(match.group(1))
    except ValueError:
        return default


def _js_strict_eq(value, expected):
    if expected is True or expected is False:
        return value is expected
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            if isinstance(value, float) and math.isnan(value):
                return False
            return value == expected
        return False
    if isinstance(expected, str):
        return isinstance(value, str) and value == expected
    return value is expected


def _js_loose_eq(value, target):
    if value is _MISSING or value is None:
        return False
    if isinstance(value, bool):
        return (1.0 if value else 0.0) == target
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return False
        return value == target
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return target == 0
        try:
            return float(s) == target
        except ValueError:
            return False
    return False


def _is_number_zero(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and value == 0
    )


def _is_number_one(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and value == 1
    )


def _field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    if obj is None:
        return default
    return getattr(obj, key, default)


def _field_undefined(obj, key):
    if isinstance(obj, dict):
        return obj.get(key, _MISSING)
    if obj is None or isinstance(
        obj, (str, int, float, bool, bytes, list, tuple)
    ):
        return _MISSING
    return getattr(obj, key, _MISSING)


def _has_field(obj, key):
    if isinstance(obj, dict):
        return key in obj
    if obj is None or isinstance(
        obj, (str, int, float, bool, bytes, list, tuple)
    ):
        return False
    return hasattr(obj, key)


def _opt_get(options, *names, default=None):
    if not isinstance(options, dict):
        return default
    for name in names:
        if name in options:
            return options[name]
    return default


def _object_entries(data):
    if isinstance(data, dict):
        return [(_js_string(k), v) for k, v in data.items()]
    if isinstance(data, (list, tuple)):
        return [(str(i), v) for i, v in enumerate(data)]
    if isinstance(data, str):
        return [(str(i), ch) for i, ch in enumerate(data)]
    return []


def _camel_to_snake(name):
    return re.sub(r"([A-Z]+)", lambda m: "_" + m.group(1).lower(), name)


def _snake_to_camel(name):
    leading = len(name) - len(name.lstrip("_"))
    prefix = name[:leading]
    rest = name[leading:]
    parts = rest.split("_")
    if len(parts) <= 1:
        return name
    camel = parts[0] + "".join(
        part[:1].upper() + part[1:] for part in parts[1:] if part
    )
    return prefix + camel


def _fspath(path):
    return os.fspath(path) if isinstance(path, os.PathLike) else path


def _err_message(err):
    message = getattr(err, "message", None)
    if message:
        return str(message)
    if isinstance(err, dict):
        msg = err.get("message")
        if msg:
            return str(msg)
    return str(err)


def _json_stringify(value):
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def _reject_json_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _json_parse(text):
    return json.loads(text, parse_constant=_reject_json_constant)


def _get_header(headers, name):
    if not headers:
        return None
    lname = name.lower()
    if isinstance(headers, dict):
        if name in headers:
            return headers[name]
        if lname in headers:
            return headers[lname]
        for key, value in headers.items():
            if str(key).lower() == lname:
                return value
        return None
    try:
        if lname in headers:
            return headers[lname]
    except Exception:
        pass
    return None


def _coerce_headers(headers):
    result = {}
    if not headers:
        return result
    for key, value in headers.items():
        if isinstance(value, bytes):
            result[str(key)] = value
        elif isinstance(value, str):
            result[str(key)] = value
        else:
            result[str(key)] = _js_string(value)
    return result


def _form_quote(value):
    raw = _js_string(value).encode("utf-8", errors="replace")
    out = []
    for byte in raw:
        if byte == 0x20:
            out.append("+")
        elif byte in _FORM_SAFE_BYTES:
            out.append(chr(byte))
        else:
            out.append("%%%02X" % byte)
    return "".join(out)


def _form_encode_pairs(pairs):
    encoded = []
    for key, value in pairs:
        encoded.append(f"{_form_quote(key)}={_form_quote(value)}")
    return "&".join(encoded)


def _url_search_params(mapping):
    pairs = []
    for key, value in mapping.items():
        pairs.append((_js_string(key), _js_string(value)))
    return _form_encode_pairs(pairs)


def _calc_sha1_sync(path, limit):
    hasher = hashlib.sha1()
    remaining = None if limit is None else limit
    offset = 0
    chunk_size = 1024 * 1024
    with open(path, "rb") as handle:
        while True:
            size = chunk_size if remaining is None else min(chunk_size, remaining)
            if size <= 0:
                break
            handle.seek(offset)
            data = handle.read(size)
            if not data:
                break
            hasher.update(data)
            offset += len(data)
            if remaining is not None:
                remaining -= len(data)
                if remaining <= 0:
                    break
    return hasher.hexdigest()


def _read_range_sync(path, offset, length):
    if length <= 0:
        return b""
    chunks = []
    total = 0
    with open(path, "rb") as handle:
        handle.seek(offset)
        while total < length:
            data = handle.read(length - total)
            if not data:
                break
            chunks.append(data)
            total += len(data)
    return b"".join(chunks)


# ───── 异常类与错误包装 ─────
class JsError(Exception):
    name = "Error"

    def __init__(self, message="", **attrs):
        self.message = _js_string(message)
        for key, value in attrs.items():
            setattr(self, key, value)
        super().__init__(self.message)


class HttpStatusError(JsError):
    name = "HttpStatusError"

    def __init__(self, message="", status=None, response=None):
        super().__init__(message)
        self.status = status
        self.statusCode = status
        self.status_code = status
        self.response = response


class NetworkError(JsError):
    name = "NetworkError"


class RequestTimeoutError(JsError):
    name = "RequestTimeoutError"


class U115AuthError(JsError):
    """115 认证失败（Cookie 失效 / Open 授权无效）。"""


class U115ApiError(JsError):
    """115 API 返回业务错误。"""


class U115IncompleteListingError(U115ApiError):
    """目录分页结果无法证明完整。"""


class U115AccessLimitError(U115ApiError):
    """触发 115 访问上限 / 并发任务中止。"""


class _U115OpenAuthError(U115ApiError):
    """Open 接口返回授权类错误码，需要恢复 token。"""


class _JsSet:
    def __init__(self, values=()):
        self._items = dict.fromkeys(values)

    def has(self, value):
        return value in self._items

    def add(self, value):
        self._items[value] = None

    def __contains__(self, value):
        return value in self._items

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)

    def __repr__(self):
        return f"Set({list(self._items)!r})"


class JsCompat:
    """让实例支持 JS 风格的 camelCase 属性名读写。"""

    def __getattr__(self, name):
        snake = _camel_to_snake(name)
        if snake != name:
            try:
                return object.__getattribute__(self, snake)
            except AttributeError:
                pass
        raise AttributeError(
            f"'{type(self).__name__}' object has no attribute '{name}'"
        )

    def __setattr__(self, name, value):
        snake = _camel_to_snake(name)
        if snake != name:
            name = snake
        object.__setattr__(self, name, value)


class HttpResponse(dict):
    def __init__(self, status, headers, body, data):
        super().__init__(status=status, headers=headers, body=body, data=data)

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class UploadResult(JsCompat):
    def __init__(self, success=False, reused=False, file_item=None, message="", **kwargs):
        if "fileItem" in kwargs:
            file_item = kwargs.pop("fileItem")
        self.success = bool(success)
        self.reused = bool(reused)
        self.file_item = file_item if _js_truthy(file_item) else None
        self.message = _js_string(message or "")


class PlaybackCopy(JsCompat):
    def __init__(self, file_id=None, pickcode=None, auth_mode="", **kwargs):
        if "fileId" in kwargs:
            file_id = kwargs.pop("fileId")
        if "authMode" in kwargs:
            auth_mode = kwargs.pop("authMode")
        self.file_id = file_id
        self.pickcode = pickcode
        self.auth_mode = _js_string(auth_mode or "")


# ───── HTTP 请求工具 ─────
_http_client = None
_http_client_loop = None


def _get_http_client():
    global _http_client, _http_client_loop
    loop = asyncio.get_running_loop()
    if (
        _http_client is None
        or _http_client.is_closed
        or _http_client_loop is not loop
    ):
        client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=None,
        )
        client.headers.clear()
        _http_client = client
        _http_client_loop = loop
    return _http_client


def _headers_from_httpx(headers):
    result = {}
    for key, value in headers.multi_items():
        lower = key.lower()
        if lower == "set-cookie":
            result.setdefault(lower, []).append(value)
        elif lower in result:
            result[lower] = f"{result[lower]}, {value}"
        else:
            result[lower] = value
    return result


def _parse_response_data(raw, headers):
    text = raw.decode("utf-8", errors="replace")
    data = None
    content_type = _js_string(_get_header(headers, "content-type") or "").lower()
    if "json" in content_type:
        try:
            data = _json_parse(text)
        except Exception:
            data = text
    elif text:
        try:
            data = _json_parse(text)
        except Exception:
            data = text
    return data


async def http_request(method, url, options=None):
    options = options or {}
    headers = dict(options.get("headers") or {})
    body = options.get("body")
    if body is None:
        body = ""
    if isinstance(body, str):
        body_bytes = body.encode("utf-8")
        headers["Content-Length"] = len(body_bytes)
    elif isinstance(body, (bytes, bytearray, memoryview)):
        body_bytes = bytes(body)
        headers["Content-Length"] = len(body_bytes)
    else:
        body_bytes = body

    timeout_raw = options.get("timeout")
    timeout_ms = timeout_raw if _js_truthy(timeout_raw) else DEFAULT_TIMEOUT
    timeout_num = _js_number(timeout_ms)
    if math.isnan(timeout_num) or timeout_num < 0:
        timeout_s = 0.0
    else:
        timeout_s = timeout_num / 1000.0

    send_headers = _coerce_headers(headers)
    client = _get_http_client()
    try:
        request_coro = client.request(
            method,
            url,
            headers=send_headers,
            content=body_bytes,
            timeout=httpx.Timeout(max(timeout_s, 0.001)),
        )
        response = await asyncio.wait_for(request_coro, timeout=timeout_s)
    except asyncio.TimeoutError:
        raise RequestTimeoutError("请求超时") from None
    except httpx.TimeoutException:
        raise RequestTimeoutError("请求超时") from None
    except httpx.HTTPError as exc:
        code = getattr(exc, "code", None)
        raise NetworkError(
            f"请求失败: {code or str(exc)}",
            code=code,
            cause=exc,
        ) from exc
    except OSError as exc:
        code = getattr(exc, "code", None) or getattr(exc, "errno", None)
        raise NetworkError(
            f"请求失败: {code or str(exc)}",
            code=code,
            cause=exc,
        ) from exc

    status = response.status_code
    response_headers = _headers_from_httpx(response.headers)
    raw = response.content
    data = _parse_response_data(raw, response_headers)
    result = HttpResponse(status, response_headers, raw, data)
    if 200 <= status < 300:
        return result
    raise http_request_error(method, url, status, result)


def response_snippet(response):
    if not _js_truthy(response):
        return ""
    try:
        text = ""
        data = _field(response, "data")
        if isinstance(data, str):
            text = data
        else:
            body = _field(response, "body")
            if _js_truthy(body):
                if isinstance(body, (bytes, bytearray)):
                    text = bytes(body).decode("utf-8", errors="replace")
                else:
                    text = _js_string(body)
        if not text:
            return ""
        trimmed = text.strip()
        code_match = re.search(r"<Code>([^<]*)</Code>", trimmed)
        message_match = re.search(r"<Message>([^<]*)</Message>", trimmed)
        code = code_match.group(1) if code_match else None
        message = message_match.group(1) if message_match else None
        if code or message:
            return (
                f"OSS <Code>{code or '?'}</Code> "
                f"<Message>{(message or '')[:160]}</Message>"
            )
        return trimmed[:200]
    except Exception:
        return ""


def http_request_error(method, url, status, response=None):
    snippet = response_snippet(response)
    message = f"HTTP {status}: {method} {url}" + (
        f" | {snippet}" if snippet else ""
    )
    err = HttpStatusError(
        message,
        status=status,
        response=response if _js_truthy(response) else None,
    )
    if status == 403 or status == 401:
        body = snippet or ""
        is_oss = re.search(r"aliyuncs\.com", _js_string(url or ""), re.I) is not None
        if re.search(r"<Code>\s*SecondLevelDomainForbidden", body, re.I) or (
            is_oss and re.search(r"<Code>\s*AccessDenied", body, re.I)
        ):
            if re.search("SecondLevelDomainForbidden", body, re.I):
                text = (
                    "115 对象存储拒绝了上传地址（必须用「桶名.域名」形态访问）。"
                    "这是对方策略收紧，重试也不会成功；请升级到最新版本，或换时间段再试"
                )
            else:
                text = (
                    "115 对象存储拒绝访问（签名或桶策略不认）。重试不会成功；"
                    "请重新登录 115 或换账号后重试"
                )
            policy_err = U115ApiError(text)
            policy_err.name = "OssPolicyError"
            policy_err.noRetry = True
            policy_err.no_retry = True
            policy_err.status = status
            policy_err.status_code = status
            policy_err.cause = err
            return policy_err
    return err


def is_http_status_error(err):
    if err is None:
        return False
    return _field(err, "name") == "HttpStatusError"


async def http_download_to_file(url, options=None, output_path=None, on_chunk=None):
    options = options or {}
    headers = dict(options.get("headers") or {})
    send_headers = _coerce_headers(headers)
    client = _get_http_client()
    current_url = url
    try:
        while True:
            async with client.stream(
                "GET",
                current_url,
                headers=send_headers,
                timeout=httpx.Timeout(60.0),
            ) as response:
                status = response.status_code
                location = response.headers.get("location")
                if 300 <= status < 400 and _js_truthy(location):
                    current_url = _js_string(location)
                    continue
                if status >= 400:
                    response_headers = _headers_from_httpx(response.headers)
                    err = http_request_error("GET", current_url, status)
                    err.response = {
                        "headers": response_headers,
                        "status": status,
                    }
                    raise err
                handle = open(output_path, "wb")
                try:
                    if response.is_stream_consumed:
                        for chunk in (response.content,):
                            if not chunk:
                                continue
                            if on_chunk:
                                on_chunk()
                            handle.write(chunk)
                    else:
                        async for chunk in response.aiter_raw():
                            if not chunk:
                                continue
                            if on_chunk:
                                on_chunk()
                            handle.write(chunk)
                finally:
                    try:
                        handle.close()
                    except Exception:
                        pass
                return
    except httpx.TimeoutException:
        raise JsError("下载请求超时") from None
    except asyncio.TimeoutError:
        raise JsError("下载请求超时") from None


# ───── 工具函数 ─────
def b64encode_as_string(data):
    raw = _js_string(data).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def http_date():
    return formatdate(usegmt=True)


def determine_part_size(total_size, preferred_size=None):
    defaults_part_size = 10 * 1024 * 1024
    min_part_size = 100 * 1024
    max_part_count = 10000
    if not preferred_size:
        preferred_size = defaults_part_size
    size = preferred_size
    if total_size < size:
        return total_size
    while size * max_part_count < total_size or size < min_part_size:
        size *= 2
    return size


async def sleep(seconds=0):
    if _js_truthy(seconds):
        num = _js_number(seconds)
    else:
        num = 0.0
    if math.isnan(num) or math.isinf(num):
        ms = 1
    else:
        ms = max(1, math.ceil(num * 1000))
    await asyncio.sleep(ms / 1000.0)


def canonicalize_oss_resource(object_path, sub_resources=None):
    resource = _js_string(object_path or "")
    if sub_resources is not None and isinstance(sub_resources, dict):
        pairs = []
        for key, value in sub_resources.items():
            if key not in OSS_SUBRESOURCE_KEYS:
                continue
            v = "" if value is None or value is _MISSING else _js_string(value)
            pairs.append(key if v == "" else f"{key}={v}")
        pairs.sort()
        if pairs:
            resource += "?" + "&".join(pairs)
    return resource


def posix_basename(path):
    trimmed = re.sub(r"/+$", "", _js_string(path or ""))
    idx = trimmed.rfind("/")
    return trimmed[idx + 1:] if idx >= 0 else trimmed


def random_base64_url(byte_length):
    raw = os.urandom(byte_length)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# ───── U115Client ─────
class U115Client(JsCompat):
    def __init__(self, options=None, **kwargs):
        if options is None:
            options = {}
        elif not isinstance(options, dict):
            options = dict(options)
        else:
            options = dict(options)
        if kwargs:
            options.update(kwargs)

        self.base_url = "https://proapi.115.com"
        self.passport_url = "https://passportapi.115.com"
        self.qrcode_status_url = "https://qrcodeapi.115.com/get/status/"
        self.qrcode_base_url = "https://qrcodeapi.115.com"
        self.points_sign_url = "https://proapi.115.com/android/2.0/user/points_sign"
        self.points_sign_headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://proapi.115.com",
        }
        self.web_copy_url = "https://webapi.115.com/files/copy"
        self.web_delete_url = "https://webapi.115.com/rb/delete"
        self.life_calendar_url = (
            "https://life.115.com/api/1.0/web/1.0/calendar/setoption"
        )
        self.life_behavior_ios_url = "https://proapi.115.com/ios/behavior/detail"
        self.life_behavior_web_url = "https://webapi.115.com/behavior/detail"
        self.cookie_download_url = (
            "https://proapi.115.com/android/2.0/ufile/download"
        )
        self.ios_user_agent = (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/20D502 UDown/38.0.2"
        )
        self.qrcode_client_types = _JsSet([
            "alipaymini",
            "wechatmini",
            "115android",
            "115ios",
            "web",
            "115ipad",
            "tv",
        ])

        self.read_retry_attempts = 6
        self.read_retry_delay = 2.0
        self.transient_http_statuses = _JsSet([
            408, 425, 429, 500, 502, 503, 504
        ])
        self.rate_limit_default_delay = 60.0
        self.rate_limit_delay_padding = 5.0
        self.open_access_limit_attempts = 6
        self.open_access_limit_delay = 70.0
        self.upload_request_timeout = 120.0
        self.upload_part_attempts = 3
        self.upload_part_retry_delay = 1.0
        self.download_endpoint = "/open/ufile/downurl"
        self.download_request_interval = 1.0
        self.directory_request_interval = 1 / 5
        self.directory_scan_workers = 6
        self.directory_scan_prefetch = 12
        self.delete_batch_size = 200
        self.playback_copy_discovery_delays = [0.0, 0.5, 1.0, 2.0]
        self.playback_copy_directory = "多端播放"

        self.cookie = _js_string(options.get("cookie") or "").strip()
        self.tokens = dict(options.get("tokens") or {})
        raw_client_type = _js_string(
            _opt_get(options, "client_type", "clientType", default="") or ""
        ).strip()
        self.client_type = (
            raw_client_type if raw_client_type in self.qrcode_client_types else ""
        )
        self._auth_state = None
        self._open_auth_busy = False
        self._open_auth_inflight = None
        self.rate_limit_profile = _js_string(
            _opt_get(
                options,
                "rate_limit_profile",
                "rateLimitProfile",
                default="balanced",
            )
            or "balanced"
        ).strip().lower()
        profile = getRateLimitProfile(self.rate_limit_profile)
        self._pacer = RequestPacer(profile)
        self._limit_state = None
        self._remote_dir_cache = {
            "/": {"fileid": "0", "path": "/", "name": "", "type": "dir"},
        }
        self._playback_dir_id = ""
        self._token_saver = (
            options.get("tokenSaver") or options.get("token_saver") or None
        )

    def export_tokens(self):
        return dict(self.tokens)

    def _persist_tokens(self, tokens):
        nxt = dict(tokens)
        if self._token_saver:
            self._token_saver(dict(nxt))
        self.tokens = nxt

    def is_authenticated(self):
        return bool(
            self.cookie
            or self.tokens.get("access_token")
            or self.tokens.get("refresh_token")
        )

    # ───── 二维码登录 ─────
    async def generate_qrcode(self, client_type=None):
        if client_type in self.qrcode_client_types:
            chosen_type = client_type
        else:
            chosen_type = "alipaymini"
        token_data = await self._fetch_qrcode_token(False)
        data = token_data["data"]
        fallback_msg = token_data["fallbackMsg"]
        uid = _js_string(data.get("uid") or "")
        timestamp = _js_string(data.get("time") or "")
        sign = _js_string(data.get("sign") or "")
        if not uid or not timestamp or not sign:
            legacy = await self._fetch_qrcode_token(True)
            legacy_data = legacy["data"]
            uid = uid or _js_string(legacy_data.get("uid") or "")
            timestamp = timestamp or _js_string(legacy_data.get("time") or "")
            sign = sign or _js_string(legacy_data.get("sign") or "")
            if uid and timestamp and sign:
                data = legacy_data
        if not uid or not timestamp or not sign:
            return {
                "success": False,
                "message": fallback_msg or "115 返回的二维码参数不完整",
            }
        self._auth_state = {
            "mode": "qrcode",
            "uid": uid,
            "time": timestamp,
            "sign": sign,
            "clientType": chosen_type,
            "deviceId": str(uuid.uuid4()),
        }
        return {
            "success": True,
            "data": {
                "code_content": data.get("qrcode")
                or f"https://115.com/scan/dg-{uid}",
                "client_type": chosen_type,
            },
        }

    async def _fetch_qrcode_token(self, legacy=False):
        url = (
            f"{self.qrcode_base_url}/get/token"
            if legacy
            else f"{self.qrcode_base_url}/api/1.0/web/1.0/token/"
        )
        try:
            payload = await self._request_url(
                "GET",
                url,
                {
                    "require_auth": False,
                    "no_error": True,
                    "headers": self.qrcode_request_headers(),
                },
            )
        except Exception as err:
            return {"data": {}, "fallbackMsg": _err_message(err)}
        if not _js_truthy(payload) or not isinstance(payload, (dict, list)):
            return {"data": {}, "fallbackMsg": "115 二维码接口返回了无效响应"}
        message = self._payload_message(payload)
        data = _field(payload, "data")
        return {
            "data": data if isinstance(data, (dict, list)) else {},
            "fallbackMsg": message,
        }

    def qrcode_request_headers(self):
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0 Safari/537.36"
            ),
            "Referer": "https://115.com/",
        }

    async def check_login(self):
        if not self._auth_state:
            if self.is_authenticated():
                return {"success": True, "data": {"status": 2, "tip": "已登录"}}
            return {"success": False, "message": "请先生成二维码"}
        if self._auth_state.get("mode") == "qrcode":
            return await self._check_qrcode_login()
        state = self._auth_state
        payload = await self._request_url(
            "GET",
            self.qrcode_status_url,
            {
                "require_auth": False,
                "no_retry": True,
                "timeout": 20000,
                "headers": self.qrcode_request_headers(),
                "params": {
                    "uid": state.get("uid"),
                    "time": state.get("time"),
                    "sign": state.get("sign"),
                },
            },
        )
        code_value = _field_undefined(payload, "code")
        data_value = _field_undefined(payload, "data")
        if not _js_loose_eq(code_value, 0) or not _js_truthy(
            None if data_value is _MISSING else data_value
        ):
            return {
                "success": False,
                "message": _field(payload, "message") or "检查登录状态失败",
            }
        data = data_value
        if _js_loose_eq(_field(data, "status"), 2):
            token_payload = await self._request(
                "POST",
                "/open/deviceCodeToToken",
                {
                    "base_url": self.passport_url,
                    "require_auth": False,
                    "form": True,
                    "data": {
                        "uid": state.get("uid"),
                        "code_verifier": state.get("codeVerifier"),
                    },
                },
            )
            if not _js_loose_eq(
                _field_undefined(token_payload, "code"), 0
            ):
                return {
                    "success": False,
                    "message": _field(token_payload, "message")
                    or "获取访问令牌失败",
                }
            token_data = dict(_field(token_payload, "data") or {})
            token_data["refresh_time"] = int(time.time())
            self._persist_tokens(token_data)
            self._auth_state = None
        return {
            "success": True,
            "data": {
                "status": _field(data, "status"),
                "tip": _field(data, "msg") or "",
            },
        }

    async def _check_qrcode_login(self):
        state = self._auth_state or {}
        client_type = _js_string(state.get("clientType") or "alipaymini")
        uid = _js_string(state.get("uid") or "")
        if not uid:
            return {"success": False, "message": "请先生成二维码"}
        channels = []
        for value in [client_type, *list(self.qrcode_client_types)]:
            if value and value not in channels:
                channels.append(value)
        last_message = ""
        for channel in channels:
            device_id = state.get("deviceId") or str(uuid.uuid4())
            result = await self._request_url(
                "POST",
                f"{self.qrcode_base_url}/app/1.0/{channel}/1.0/login/qrcode/",
                {
                    "require_auth": False,
                    "no_retry": True,
                    "no_error": True,
                    "timeout": 10000,
                    "form": True,
                    "data": {
                        "account": uid,
                        "passwd": uid,
                        "country": "CN",
                        "device": "Web Browser",
                        "device_id": device_id,
                        "os": "10.0",
                        "version": "1.0",
                        "app": "web",
                    },
                },
            )
            code = _js_number(_field_undefined(result, "code"))
            if code == 40101017:
                last_message = "等待扫码"
                continue
            state_value = _field_undefined(result, "state")
            if not _js_strict_eq(state_value, 1) and not _js_strict_eq(code, 0):
                last_message = (
                    _field(result, "message")
                    or _field(result, "error")
                    or "检查登录状态失败"
                )
                continue
            result_data = _field(result, "data") or {}
            cookie_data = (
                _field(result_data, "cookie")
                if _js_truthy(result_data)
                else None
            )
            if not isinstance(cookie_data, dict):
                last_message = (
                    _field(result, "message") or "115 未返回登录 Cookie"
                )
                continue
            parts = []
            for key, value in cookie_data.items():
                if _js_truthy(key) and _js_truthy(value):
                    parts.append(f"{key}={_js_string(value)}")
            cookie = "; ".join(parts)
            if not cookie:
                last_message = "115 未返回有效登录 Cookie"
                continue
            self.cookie = cookie
            self.tokens = {}
            self.client_type = channel
            self._auth_state = None
            return {
                "success": True,
                "data": {"status": 2, "tip": "登录成功"},
            }
        return {
            "success": True,
            "data": {"status": 0, "tip": last_message or "等待扫码"},
        }

    # ───── Open 授权 ─────
    def _run_open_auth_single_flight(self, operation):
        if self._open_auth_inflight is not None:
            return self._open_auth_inflight
        self._open_auth_busy = True

        async def runner():
            try:
                result = operation()
                if inspect.isawaitable(result):
                    result = await result
                return result
            finally:
                self._open_auth_inflight = None
                self._open_auth_busy = False

        try:
            task = asyncio.get_running_loop().create_task(runner())
        except RuntimeError:
            task = runner()
        self._open_auth_inflight = task
        return task

    async def _await_open_auth_inflight(self):
        inflight = self._open_auth_inflight
        if inflight is None:
            return
        try:
            await inflight
        except Exception:
            pass

    async def refresh_access_token(self):
        if self._open_auth_inflight is not None:
            await self._await_open_auth_inflight()
            return not self._open_token_expired()

        async def operation():
            refresh_token = self.tokens.get("refresh_token")
            if not refresh_token:
                return False
            try:
                payload = await self._request(
                    "POST",
                    "/open/refreshToken",
                    {
                        "base_url": self.passport_url,
                        "rate_limit_route": "auth",
                        "require_auth": False,
                        "no_error": True,
                        "form": True,
                        "data": {"refresh_token": refresh_token},
                    },
                )
            except Exception as err:
                if isinstance(err, U115AccessLimitError):
                    raise
                return False
            message = _js_string(
                _field(payload, "message") or _field(payload, "error") or ""
            )
            if self._is_access_limit_message(message):
                raise U115AccessLimitError(message)
            data = _field(payload, "data") or {}
            if (
                not _js_loose_eq(_field_undefined(payload, "code"), 0)
                or not isinstance(data, (dict, list))
                or not _field(data, "access_token")
            ):
                return False
            next_tokens = dict(data)
            next_tokens["refresh_time"] = int(time.time())
            self._persist_tokens(next_tokens)
            return True

        ok = await self._run_open_auth_single_flight(operation)
        return bool(ok)

    @staticmethod
    def _open_client_id():
        return "100197847"

    async def _authorize_open_from_cookie(self):
        self._ensure_cookie_auth()
        if self._open_auth_inflight is not None:
            await self._await_open_auth_inflight()
            if self._open_token_expired():
                raise U115AuthError("115 Open 授权未完成，请重新扫码登录")
            return

        async def operation():
            code_verifier = random_base64_url(96)[:128]
            code_challenge = base64.b64encode(
                hashlib.sha256(code_verifier.encode("utf-8")).digest()
            ).decode("ascii")
            device_payload = await self._request_url(
                "POST",
                f"{self.passport_url}/open/authDeviceCode",
                {
                    "require_auth": False,
                    "rate_limit_route": "auth",
                    "form": True,
                    "data": {
                        "client_id": self._open_client_id(),
                        "code_challenge": code_challenge,
                        "code_challenge_method": "sha256",
                    },
                },
            )
            device_data = _field(device_payload, "data") or {}
            uid = _js_string(_field(device_data, "uid") or "") or ""
            if not uid:
                raise U115AuthError("115 未返回 Open 授权设备码")
            await self._request_url(
                "GET",
                f"{self.qrcode_base_url}/api/2.0/prompt.php",
                {"params": {"uid": uid}},
            )
            await self._request_url(
                "GET",
                f"{self.qrcode_base_url}/api/2.0/slogin.php",
                {"params": {"key": uid, "uid": uid, "client": 0}},
            )
            token_payload = await self._request_url(
                "POST",
                f"{self.passport_url}/open/deviceCodeToToken",
                {
                    "require_auth": False,
                    "rate_limit_route": "auth",
                    "form": True,
                    "data": {"uid": uid, "code_verifier": code_verifier},
                },
            )
            token_data = _field(token_payload, "data") or {}
            if not isinstance(token_data, (dict, list)) or not _field(
                token_data, "access_token"
            ):
                raise U115AuthError("115 未返回有效 Open 访问令牌")
            next_tokens = dict(token_data)
            next_tokens["refresh_time"] = int(time.time())
            self._persist_tokens(next_tokens)

        await self._run_open_auth_single_flight(operation)
        if self._open_token_expired():
            raise U115AuthError("115 Open 授权未完成，请重新扫码登录")

    def _open_token_expired(self):
        if not self.tokens.get("access_token"):
            return True
        expires_in = _parse_int(self.tokens.get("expires_in")) or 0
        refresh_time = _parse_int(self.tokens.get("refresh_time")) or 0
        if not expires_in or not refresh_time:
            return False
        return int(time.time()) >= refresh_time + max(0, expires_in - 60)

    async def _ensure_open_auth(self):
        if not self._open_token_expired():
            return
        if (
            self.tokens.get("refresh_token")
            and await self.refresh_access_token()
            and not self._open_token_expired()
        ):
            return
        if self.cookie:
            try:
                await self._authorize_open_from_cookie()
                if self._open_token_expired():
                    raise U115AuthError("115 Open 授权未完成，请重新扫码登录")
                return
            except Exception as err:
                if isinstance(err, U115AccessLimitError):
                    raise
                raise U115AuthError(
                    f"无法使用 115 Cookie 获取 Open 授权: {_err_message(err)}"
                ) from None
        raise U115AuthError("缺少有效的 115 Open 授权，请重新扫码登录")

    @staticmethod
    def _is_open_auth_error(err):
        if is_http_status_error(err):
            status = _field(err, "status")
        else:
            response = _field(err, "response")
            status = (
                _field(response, "status")
                if _js_truthy(response)
                else None
            )
        return status == 401 or status == 403

    @staticmethod
    def _is_open_auth_payload(payload):
        code = _js_string(
            _field(payload, "code") or _field(payload, "errno") or ""
        )
        return code in ("401", "403", "40140125")

    async def _recover_open_auth(self, failed_access_token, err):
        current = _js_string(self.tokens.get("access_token") or "")
        if current and current != failed_access_token:
            return
        if await self.refresh_access_token():
            return
        if not self.cookie:
            raise U115AuthError("115 Open 授权已失效，请重新扫码登录")
        try:
            await self._authorize_open_from_cookie()
        except Exception as auth_err:
            if isinstance(auth_err, U115AccessLimitError):
                raise
            raise U115AuthError(
                f"无法使用 115 Cookie 获取 Open 授权: {_err_message(auth_err)}"
            ) from None

    async def ensure_upload_ready(self):
        await self._request(
            "GET",
            "/open/user/info",
            {"rate_limit_route": "upload_control"},
        )

    # ───── 共享访问上限状态 ─────
    def new_access_limit_state(self):
        return {"event": False, "message": ""}

    async def run_with_access_limit_state(self, state, operation):
        previous = self._limit_state
        self._limit_state = state
        try:
            self._raise_if_shared_access_limited()
            result = operation()
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as err:
            if isinstance(err, U115AccessLimitError):
                self._mark_shared_access_limited(err)
            raise
        finally:
            self._limit_state = previous

    def _raise_if_shared_access_limited(self):
        state = self._limit_state
        if not _js_truthy(state):
            return
        if not _js_truthy(_state_get(state, "event")):
            return
        message = _js_string(_state_get(state, "message", "") or "").strip()
        raise U115AccessLimitError(message or "115 并发任务因访问上限中止")

    def _mark_shared_access_limited(self, error):
        state = self._limit_state
        if not _js_truthy(state):
            return False
        if _js_truthy(error) and not _js_truthy(_state_get(state, "message")):
            _state_set(state, "message", _err_message(error))
        first = not _js_truthy(_state_get(state, "event"))
        _state_set(state, "event", True)
        return first

    def _request_cancelled(self):
        state = self._limit_state
        return bool(
            _js_truthy(state) and _js_truthy(_state_get(state, "event"))
        )

    async def _wait_for_request_retry(self, delay):
        state = self._limit_state
        delay = max(0, _js_number_or_zero(delay))
        if not _js_truthy(state):
            await sleep(delay)
            return
        step_ms = 100
        total_ms = math.floor(delay * 1000)
        waited = 0
        while waited < total_ms:
            if self._request_cancelled():
                self._raise_if_shared_access_limited()
                raise U115AccessLimitError("115 并发任务因访问上限中止")
            await sleep(step_ms / 1000)
            waited += step_ms

    # ───── 目录浏览 ─────
    async def get_dir_list(self, cid=None):
        t0 = time.monotonic()
        try:
            out = await self._get_open_dir_list(cid or "0")
            elapsed = int((time.monotonic() - t0) * 1000)
            if elapsed > 5000:
                count = len(out) if isinstance(out, list) else 0
                logger.info(
                    "[SLOW] getDirList cid=%s %dms ok items=%d",
                    _js_string(cid or "0"),
                    elapsed,
                    count,
                )
            return out
        except Exception as err:
            elapsed = int((time.monotonic() - t0) * 1000)
            if elapsed > 5000:
                logger.info(
                    "[SLOW] getDirList cid=%s %dms FAIL %s",
                    _js_string(cid or "0"),
                    elapsed,
                    _err_message(err),
                )
            raise

    async def _get_open_dir_list(self, cid):
        items = []
        offset = 0
        page_size = 1150
        max_pages = 2000
        pages = 0
        while True:
            payload = await self._request(
                "GET",
                "/open/ufile/files",
                {
                    "rate_limit_route": "directory",
                    "params": {
                        "cid": _js_string(cid or "0"),
                        "limit": page_size,
                        "offset": offset,
                        "show_dir": 1,
                        "o": "user_utime",
                        "asc": 0,
                    },
                },
            )
            data = self._response_data(payload)
            if not isinstance(data, list):
                raise U115ApiError("115 Open 目录分页返回了无效响应")
            batch = list(data)
            items.extend(batch)
            pages += 1
            next_offset = offset + len(batch)
            total = -1
            count_value = _field_undefined(payload, "count")
            if count_value is not _MISSING and count_value is not None:
                parsed = _parse_int(count_value)
                if parsed is not None:
                    total = parsed
            if total >= 0:
                if next_offset >= total:
                    return items
                if len(batch) < page_size:
                    raise U115IncompleteListingError(
                        f"115 目录分页不完整（cid {cid or '0'}）："
                        f"第 {pages} 页 offset={offset} 只返回 "
                        f"{len(batch)}/{page_size} 条，已取 {next_offset}/{total} 条，"
                        f"结果不完整"
                    )
            elif not batch or len(batch) < page_size:
                return items
            if pages >= max_pages:
                raise U115IncompleteListingError(
                    f"115 目录分页超过 {max_pages} 页仍未收敛"
                    f"（cid {cid or '0'}），结果不完整"
                )
            offset = next_offset
            await self._pacer_acquire_directory_page()
            self._raise_if_shared_access_limited()

    async def get_item(self, path_name):
        normalized = self._normalize_cloud_path(path_name)
        payload = await self._request(
            "POST",
            "/open/folder/get_info",
            {
                "no_error": True,
                "rate_limit_route": "metadata",
                "form": True,
                "data": {"path": normalized},
            },
        )
        return self._parse_open_item(payload, normalized, True)

    async def get_item_by_id(self, file_id):
        normalized_id = _js_string(file_id or "").strip()
        if not normalized_id:
            raise JsError("115 文件 ID 不能为空")
        if normalized_id == "0":
            return {
                "fileid": "0",
                "parent_id": "0",
                "path": "/",
                "type": "dir",
                "name": "",
                "pickcode": "",
                "size": None,
                "mtime": 0,
            }
        payload = await self._request(
            "POST",
            "/open/folder/get_info",
            {
                "no_error": True,
                "rate_limit_route": "metadata",
                "form": True,
                "data": {"file_id": normalized_id},
            },
        )
        return self._parse_open_item(payload, "", False)

    def _parse_open_item(self, payload, requested_path, strict=None):
        strict = strict is not False
        if not self._is_response_success(payload):
            code = _js_string(
                _field(payload, "code") or _field(payload, "errno") or ""
            )
            message = _js_string(
                _field(payload, "message")
                or _field(payload, "error")
                or _json_stringify(payload)
            )
            if code in ("10014", "20018", "404", "430004") or re.search(
                "不存在|未找到|找不到", message
            ):
                return None
            raise U115ApiError(message)
        data = _field(payload, "data")
        if not _js_truthy(data):
            return None
        if not isinstance(data, (dict, list)):
            raise U115ApiError("115 文件信息响应无效")
        file_id = self._item_id(data)
        category = _field_undefined(data, "file_category")
        if category is _MISSING:
            category = _field_undefined(data, "fc")
        if category is _MISSING or category is None or (
            isinstance(category, str) and category == ""
        ):
            category = (
                "1"
                if (
                    _field(data, "pick_code")
                    or _field(data, "pickcode")
                    or _field(data, "pc")
                )
                else "0"
            )
        name = self._item_name(data)
        path = requested_path or self._path_from_open_info(data)
        if not file_id or (not name and path != "/"):
            raise U115ApiError("115 文件信息字段不完整")
        category = _js_string(category)
        if category != "0" and category != "1":
            raise U115ApiError(f"115 文件信息类型无效: {category}")
        if strict and self._item_mtime(data) <= 0:
            raise U115ApiError("115 文件信息缺少有效修改时间")
        if category == "1":
            pick = _js_string(
                _field(data, "pick_code")
                or _field(data, "pickcode")
                or _field(data, "pc")
                or ""
            ).strip()
            if not pick and strict:
                raise U115ApiError("115 文件信息缺少 pick_code")
            size = self._item_size(data)
            if (size is None or size < 0) and strict:
                raise U115ApiError("115 文件信息缺少有效文件大小")
        item = self._item_from_info(data, path)
        paths = _field(data, "paths")
        if isinstance(paths, list) and paths:
            parent = paths[-1]
            if _js_truthy(parent) and isinstance(parent, (dict, list)):
                item["parent_id"] = _js_string(
                    _field(parent, "file_id")
                    or _field(parent, "cid")
                    or _field(parent, "id")
                    or "0"
                )
        if "parent_id" not in item:
            item["parent_id"] = _js_string(
                _field(data, "parent_id") or _field(data, "pid") or "0"
            )
        return item

    def _path_from_open_info(self, info):
        direct = _field(info, "path") or _field(info, "file_path")
        if isinstance(direct, str) and direct.strip():
            normalized = self._normalize_cloud_path(direct)
            name = self._item_name(info)
            if name and posix_basename(normalized) != name:
                normalized = self._normalize_cloud_path(
                    f"{normalized.rstrip('/')}/{name}"
                )
            return normalized
        path_value = _field(info, "paths")
        if isinstance(path_value, str) and path_value.strip():
            normalized = self._normalize_cloud_path(path_value)
            name = self._item_name(info)
            if name and posix_basename(normalized) != name:
                normalized = self._normalize_cloud_path(
                    f"{normalized.rstrip('/')}/{name}"
                )
            return normalized
        parts = []
        if isinstance(path_value, list):
            for entry in path_value:
                if _js_truthy(entry) and isinstance(entry, (dict, list)):
                    entry_id = _js_string(
                        _field(entry, "file_id")
                        or _field(entry, "cid")
                        or _field(entry, "id")
                        or ""
                    )
                    entry_name = _js_string(
                        _field(entry, "file_name")
                        or _field(entry, "name")
                        or _field(entry, "n")
                        or ""
                    )
                    entry_name = re.sub(r"^/+|/+$", "", entry_name)
                    if entry_id == "0" or entry_name in (
                        "根目录", "全部文件", "文件"
                    ):
                        continue
                    if entry_name:
                        parts.append(entry_name)
                elif isinstance(entry, str):
                    parts.extend(
                        [
                            chunk
                            for chunk in entry.replace("\\", "/").split("/")
                            if chunk
                        ]
                    )
        name = self._item_name(info)
        if name and (not parts or parts[-1] != name):
            parts.append(name)
        if not parts:
            raise U115ApiError("115 文件信息缺少完整路径")
        return self._normalize_cloud_path("/" + "/".join(parts))

    # ───── 生活事件 ─────
    async def enable_life_events(self):
        payload = await self._request_url(
            "POST",
            self.life_calendar_url,
            {
                "rate_limit_route": "mutation",
                "form": True,
                "data": {"locus": 1, "open_life": 1},
                "headers": {"User-Agent": self.ios_user_agent},
            },
        )
        if not self._is_response_success(payload):
            message = _js_string(
                _field(payload, "message")
                or _field(payload, "error")
                or _json_stringify(payload)
            )
            raise U115ApiError(f"开启 115 生活事件失败: {message}")

    async def get_life_events_page(self, opts=None):
        opts = opts or {}
        app = _js_string(_field(opts, "app") or "ios").strip().lower()
        if app not in ("ios", "web"):
            raise JsError(f"不支持的 115 生活事件接口: {app}")
        url = (
            self.life_behavior_web_url
            if app == "web"
            else self.life_behavior_ios_url
        )
        limit_parsed = _parse_int(_opt_get(opts, "limit"))
        if not limit_parsed:
            limit_parsed = 1000
        offset_parsed = _parse_int(_opt_get(opts, "offset"))
        params = {
            "type": _js_string(
                _opt_get(opts, "event_type", "eventType", default="") or ""
            ),
            "date": _js_string(_field(opts, "date") or ""),
            "limit": min(1000, max(1, limit_parsed)),
            "offset": max(0, offset_parsed if offset_parsed else 0),
        }
        payload = await self._request_url(
            "GET",
            url,
            {
                "rate_limit_route": "life_web" if app == "web" else "life_ios",
                "params": params,
                "headers": {"User-Agent": self.ios_user_agent},
            },
        )
        data = _field(payload, "data")
        if (
            not _js_truthy(data)
            or not isinstance(data, (dict, list))
            or not isinstance(_field(data, "list"), list)
        ):
            raise U115ApiError("115 生活事件响应无效")
        events = [
            item
            for item in _field(data, "list")
            if _js_truthy(item) and isinstance(item, (dict, list))
        ]
        return {
            "events": events,
            "count": _parse_int_or_zero(_field(data, "count")),
        }

    # ───── 目录创建 ─────
    async def ensure_remote_dir(self, path_name):
        cloud_path = self._normalize_cloud_path(path_name)
        current = self._cached_remote_dir("/")
        if cloud_path == "/":
            return current
        for name in [part for part in cloud_path.split("/") if part]:
            child_path = f"{_js_string(current.get('path')).rstrip('/')}/{name}"
            cached = self._cached_remote_dir(child_path)
            if cached:
                current = cached
                continue
            found = await self._find_open_directory(
                current.get("fileid"), name
            )
            if found:
                current = {
                    "fileid": self._item_id(found),
                    "path": child_path,
                    "name": name,
                    "type": "dir",
                }
                self._remember_remote_dir(current)
                continue
            payload = await self._request(
                "POST",
                "/open/folder/add",
                {
                    "no_error": True,
                    "rate_limit_route": "upload_control",
                    "form": True,
                    "data": {
                        "pid": _js_string(current.get("fileid") or "0"),
                        "file_name": name,
                    },
                },
            )
            data = self._response_data(payload)
            if self._is_existing_directory_response(payload):
                found = await self._find_open_directory(
                    current.get("fileid"), name
                )
                if not found:
                    raise U115ApiError(
                        f"创建 115 目录失败: {name}（目录已存在但无法读取）"
                    )
                data = found
            elif (
                not _js_truthy(data)
                or not isinstance(data, (dict, list))
                or not self._item_id(data)
            ):
                message = _js_string(
                    _field(payload, "message")
                    or _field(payload, "error")
                    or _json_stringify(payload)
                )
                raise U115ApiError(
                    f"创建 115 目录失败: {name}，原因：{message}"
                )
            current = {
                "fileid": self._item_id(data),
                "path": child_path,
                "name": name,
                "type": "dir",
            }
            self._remember_remote_dir(current)
        return current

    def _cached_remote_dir(self, path_name):
        item = self._remote_dir_cache.get(path_name)
        return dict(item) if item is not None else None

    def _remember_remote_dir(self, item):
        normalized_path = self._normalize_cloud_path(
            _js_string(item.get("path") or "/")
        )
        self._remote_dir_cache[normalized_path] = dict(item)

    def clear_remote_dir_cache(self):
        self._remote_dir_cache = {
            "/": {"fileid": "0", "path": "/", "name": "", "type": "dir"},
        }

    async def _find_open_directory(self, parent_id, name):
        items = await self._get_open_dir_list(parent_id)
        for item in items:
            if self._is_directory(item) and self._item_name(item) == name:
                return item
        return None

    # ───── 上传 ─────
    async def upload_file(self, target_dir, local_path):
        await self._ensure_open_auth()
        local_path = _fspath(local_path)
        stat = os.stat(local_path)
        file_size = stat.st_size
        file_sha1 = await self._calc_sha1(local_path, None)
        preid = await self._calc_sha1(local_path, 128 * 1024)
        target_cid = _js_string(
            (
                _field(target_dir, "fileid")
                if _js_truthy(target_dir)
                else None
            )
            or "0"
        )
        file_name = posix_basename(local_path)
        init_data = {
            "file_name": file_name,
            "file_size": file_size,
            "target": f"U_1_{target_cid}",
            "fileid": file_sha1,
            "preid": preid,
        }
        payload = await self._request(
            "POST",
            "/open/upload/init",
            {
                "rate_limit_route": "upload_control",
                "form": True,
                "data": init_data,
                "timeout": self.upload_request_timeout * 1000,
            },
        )
        init_result = self._response_data(payload)
        if not _js_truthy(init_result) or not isinstance(
            init_result, (dict, list)
        ):
            return UploadResult(False, False, None, "115 上传初始化失败")
        init_code = _parse_int_or_zero(_field(init_result, "code"))
        if init_code in (700, 701) and _js_truthy(
            _field(init_result, "sign_check")
        ):
            first_init_result = (
                dict(init_result) if isinstance(init_result, dict) else {}
            )
            sign_check_data = await self._build_sign_check_data(
                local_path, init_result
            )
            init_data.update(sign_check_data)
            payload = await self._request(
                "POST",
                "/open/upload/init",
                {
                    "rate_limit_route": "upload_control",
                    "form": True,
                    "data": init_data,
                    "timeout": self.upload_request_timeout * 1000,
                },
            )
            if not self._is_response_success(payload):
                message = (
                    self._payload_message(payload) or "115 上传二次认证失败"
                )
                return UploadResult(False, False, None, message)
            second_init_result = self._response_data(payload)
            if not _js_truthy(second_init_result) or not isinstance(
                second_init_result, (dict, list)
            ):
                return UploadResult(False, False, None, "115 上传二次认证失败")
            second_code = _parse_int_or_zero(
                _field(second_init_result, "code")
            )
            if second_code != 0:
                message = (
                    self._payload_message(second_init_result)
                    or self._payload_message(payload)
                    or (
                        f"115 上传二次认证仍要求签名校验（code={second_code}）"
                        if _js_truthy(_field(second_init_result, "sign_check"))
                        else f"115 上传二次认证失败（code={second_code}）"
                    )
                )
                return UploadResult(False, False, None, message)
            init_result = self._merge_upload_init_results(
                first_init_result, second_init_result
            )
        file_item = self._upload_file_item(init_result, file_name)
        if _parse_int(_field(init_result, "status")) == 2:
            return UploadResult(True, True, file_item, "")
        await self._upload_to_oss(
            local_path,
            file_size,
            file_sha1,
            init_data["target"],
            init_result,
        )
        return UploadResult(True, False, file_item, "")

    @staticmethod
    def _upload_file_item(data, file_name):
        file_id = (
            _field(data, "file_id")
            or _field(data, "fileid")
            or _field(data, "fid")
        )
        pickcode = (
            _field(data, "pick_code")
            or _field(data, "pickcode")
            or _field(data, "pc")
        )
        if not _js_truthy(file_id) and not _js_truthy(pickcode):
            return None
        item = {"name": file_name}
        if _js_truthy(file_id):
            item["fileid"] = _js_string(file_id)
        if _js_truthy(pickcode):
            item["pickcode"] = _js_string(pickcode)
        return item

    @staticmethod
    def _merge_upload_init_results(first, second):
        merged = {}
        if isinstance(first, dict):
            merged.update(first)
        if isinstance(second, dict):
            merged.update(second)
        for key in ("bucket", "object", "callback", "pick_code"):
            value = _field(first, key)
            if _js_truthy(value):
                merged[key] = value
        return merged

    async def _build_sign_check_data(self, local_path, init_result):
        parts = _js_string(_field(init_result, "sign_check")).split("-", 2)[:2]
        start_text = parts[0] if len(parts) > 0 else None
        end_text = parts[1] if len(parts) > 1 else None
        start = _parse_int(start_text)
        end = _parse_int(end_text)
        if start is None or end is None:
            raise JsError("无效的上传签名区间")
        length = end - start + 1
        if length < 0:
            raise JsError("无效的上传签名区间")
        data = await asyncio.to_thread(
            _read_range_sync, _fspath(local_path), start, length
        )
        sign_value = hashlib.sha1(data).hexdigest().upper()
        return {
            "pick_code": _js_string(_field(init_result, "pick_code") or ""),
            "sign_key": _js_string(_field(init_result, "sign_key") or ""),
            "sign_val": sign_value,
        }

    async def _calc_sha1(self, local_path, limit):
        return await asyncio.to_thread(
            _calc_sha1_sync, _fspath(local_path), limit
        )

    # ───── OSS 分片上传 ─────
    async def _get_upload_token(self):
        required = [
            "AccessKeyId",
            "AccessKeySecret",
            "SecurityToken",
            "endpoint",
        ]
        delays = [0.3, 0.8, 1.5]
        last_reason = ""
        for attempt in range(len(delays) + 1):
            payload = await self._request(
                "GET",
                "/open/upload/get_token",
                {
                    "rate_limit_route": "upload_control",
                    "timeout": self.upload_request_timeout * 1000,
                },
            )
            token = self._response_data(payload)
            if _js_truthy(token) and isinstance(token, (dict, list)):
                if isinstance(token, dict):
                    missing = [
                        key for key in required
                        if not _js_truthy(token.get(key))
                    ]
                else:
                    missing = list(required)
                if not missing:
                    return token
                last_reason = "缺少字段 " + "/".join(missing)
            else:
                last_reason = "响应里没有凭证对象"
            if attempt < len(delays):
                await sleep(delays[attempt])
        raise U115ApiError(
            "115 未返回对象存储凭证（"
            + (last_reason or "未知原因")
            + "），已短退避重试 3 次仍失败；"
            + "常见于账号权限受限或 115 接口临时异常，本次跳过该文件，稍后再试"
        )

    def _sign_oss_request(self, method, object_path, headers, token, sub_resources):
        access_key_id = _field(token, "AccessKeyId")
        access_key_secret = _field(token, "AccessKeySecret")
        canonicalized_resource = canonicalize_oss_resource(
            object_path, sub_resources
        )
        canon_oss_headers = []
        for key, value in headers.items():
            lower_key = _js_string(key).lower()
            if lower_key.startswith("x-oss-"):
                canon_oss_headers.append((lower_key, _js_string(value)))
        canon_oss_headers.sort(key=lambda pair: pair[0])
        canon_headers = ""
        if canon_oss_headers:
            canon_headers = (
                "\n".join(f"{k}:{v}" for k, v in canon_oss_headers) + "\n"
            )
        content_md5 = headers.get("Content-MD5") or ""
        content_type = headers.get("Content-Type") or ""
        date = headers.get("Date") or ""
        string_to_sign = "\n".join(
            [
                method,
                _js_string(content_md5),
                _js_string(content_type),
                _js_string(date),
                canon_headers + canonicalized_resource,
            ]
        )
        signature = base64.b64encode(
            hmac.new(
                _js_string(access_key_secret).encode("utf-8"),
                string_to_sign.encode("utf-8"),
                hashlib.sha1,
            ).digest()
        ).decode("ascii")
        return f"OSS {_js_string(access_key_id)}:{signature}"

    @staticmethod
    def _oss_resource_path(bucket_name, object_name):
        return f"/{bucket_name}/{object_name}"

    @staticmethod
    def _oss_endpoint_url(endpoint, bucket_name):
        parsed = urlsplit(_js_string(endpoint))
        scheme = parsed.scheme.lower()
        host = parsed.netloc
        if not scheme or not host:
            raise JsError("Invalid URL")
        protocol = f"{scheme}:"
        bucket = _js_string(bucket_name or "").strip()
        if bucket and host.lower().startswith(bucket.lower() + "."):
            return f"{protocol}//{host}"
        return f"{protocol}//{bucket}.{host}"

    @staticmethod
    def _oss_url_path(object_name):
        safe = "-_.!~*'()"
        return f"/{quote(_js_string(object_name), safe=safe)}"

    async def _init_multipart_upload(self, object_name, token, bucket_name):
        params = {"encoding-type": "url", "sequential": "", "uploads": ""}
        headers = {
            "Date": http_date(),
            "x-oss-security-token": _field(token, "SecurityToken"),
        }
        resource_path = self._oss_resource_path(bucket_name, object_name)
        url_path = self._oss_url_path(object_name)
        oss_endpoint = self._oss_endpoint_url(_field(token, "endpoint"), bucket_name)
        authorization = self._sign_oss_request(
            "POST", resource_path, headers, token, params
        )
        url = f"{oss_endpoint}{url_path}?{_url_search_params(params)}"
        request_headers = dict(headers)
        request_headers["Authorization"] = authorization
        request_headers["Content-Length"] = 0
        res = await http_request(
            "POST", url, {
                "headers": request_headers,
                "body": "",
                "timeout": self._upload_timeout_ms(),
            }
        )
        upload_id = ""
        res_data = _field(res, "data")
        if _js_truthy(res_data) and isinstance(res_data, (dict, list)):
            candidate = _field(res_data, "UploadId")
            if _js_truthy(candidate):
                upload_id = _js_string(candidate)
        if not upload_id:
            res_body = _field(res, "body")
            if isinstance(res_body, (str, bytes, bytearray)):
                xml = (
                    bytes(res_body).decode("utf-8", errors="replace")
                    if isinstance(res_body, (bytes, bytearray))
                    else res_body
                )
                match = re.search(
                    r"<UploadId[^>]*>([^<]*)</UploadId>", xml, re.I
                )
                if match:
                    upload_id = match.group(1)
        if not upload_id:
            raise U115ApiError("115 未返回分片上传 ID")
        return upload_id

    async def _upload_part(
        self,
        object_name,
        upload_id,
        part_number,
        local_path,
        offset,
        size,
        token,
        bucket_name,
    ):
        buf = await asyncio.to_thread(
            _read_range_sync, _fspath(local_path), offset, size
        )
        if len(buf) != size:
            raise U115ApiError(f"分片 {part_number} 读取不完整")
        params = {"partNumber": _js_string(part_number), "uploadId": upload_id}
        headers = {
            "Date": http_date(),
            "Content-Length": len(buf),
            "x-oss-security-token": _field(token, "SecurityToken"),
        }
        resource_path = self._oss_resource_path(bucket_name, object_name)
        url_path = self._oss_url_path(object_name)
        oss_endpoint = self._oss_endpoint_url(_field(token, "endpoint"), bucket_name)
        authorization = self._sign_oss_request(
            "PUT", resource_path, headers, token, params
        )
        query = _form_encode_pairs(
            [("uploadId", _js_string(upload_id)), ("partNumber", _js_string(part_number))]
        )
        url = f"{oss_endpoint}{url_path}?{query}"
        request_headers = dict(headers)
        request_headers["Authorization"] = authorization
        res = await http_request(
            "PUT", url, {
                "headers": request_headers,
                "body": buf,
                "timeout": self._upload_timeout_ms(),
            }
        )
        res_headers = _field(res, "headers")
        etag = _js_string(_get_header(res_headers, "etag") or "")
        etag = re.sub(r'^"|"$', "", etag)
        if not etag:
            raise U115ApiError(f"115 分片 {part_number} 上传未返回 ETag")
        return {"partNumber": part_number, "etag": etag}

    def _complete_upload_xml(self, parts):
        ordered = sorted(
            parts, key=lambda part: _js_number(_field(part, "partNumber"))
        )
        xml = '<?xml version="1.0" encoding="UTF-8"?>\n<CompleteMultipartUpload>'
        for part in ordered:
            part_number = _field(part, "partNumber")
            etag = _field(part, "etag")
            xml += (
                f"<Part><PartNumber>{_js_string(part_number)}</PartNumber>"
                f'<ETag>"{_js_string(etag)}"</ETag></Part>'
            )
        xml += "</CompleteMultipartUpload>"
        return xml

    async def _complete_multipart_upload(
        self, object_name, upload_id, parts, callback, token, bucket_name
    ):
        params = {"uploadId": upload_id}
        body = self._complete_upload_xml(parts)
        headers = {
            "Date": http_date(),
            "Content-Length": len(body.encode("utf-8")),
            "X-oss-callback": b64encode_as_string(
                _field(callback, "callback")
            ),
            "x-oss-callback-var": b64encode_as_string(
                _field(callback, "callback_var")
            ),
            "x-oss-forbid-overwrite": "false",
            "x-oss-security-token": _field(token, "SecurityToken"),
        }
        resource_path = self._oss_resource_path(bucket_name, object_name)
        url_path = self._oss_url_path(object_name)
        oss_endpoint = self._oss_endpoint_url(_field(token, "endpoint"), bucket_name)
        authorization = self._sign_oss_request(
            "POST", resource_path, headers, token, params
        )
        query = _form_encode_pairs(
            [("uploadId", _js_string(upload_id))]
        )
        url = f"{oss_endpoint}{url_path}?{query}"
        request_headers = dict(headers)
        request_headers["Authorization"] = authorization
        res = await http_request(
            "POST", url, {
                "headers": request_headers,
                "body": body,
                "timeout": self._upload_timeout_ms(),
            }
        )
        return res

    async def _abort_multipart_upload(
        self, object_name, upload_id, token, bucket_name
    ):
        try:
            params = {"uploadId": upload_id}
            headers = {
                "Date": http_date(),
                "x-oss-security-token": _field(token, "SecurityToken"),
            }
            resource_path = self._oss_resource_path(bucket_name, object_name)
            url_path = self._oss_url_path(object_name)
            oss_endpoint = self._oss_endpoint_url(
                _field(token, "endpoint"), bucket_name
            )
            authorization = self._sign_oss_request(
                "DELETE", resource_path, headers, token, params
            )
            query = _form_encode_pairs(
                [("uploadId", _js_string(upload_id))]
            )
            url = f"{oss_endpoint}{url_path}?{query}"
            request_headers = dict(headers)
            request_headers["Authorization"] = authorization
            await http_request(
                "DELETE", url, {
                    "headers": request_headers,
                    "body": "",
                    "timeout": self._upload_timeout_ms(),
                }
            )
        except Exception as err:
            logger.warning(
                "【115 上传】清理失败的分片任务异常: %s", _err_message(err)
            )

    def is_credential_error(self, err):
        if is_http_status_error(err):
            response = _field(err, "response")
            body = (
                _field(response, "data")
                if _js_truthy(response)
                else None
            )
            code = ""
            if _js_truthy(body) and isinstance(body, (dict, list)):
                code = _js_string(_field(body, "Code") or "")
            elif isinstance(body, str):
                match = re.search(r"<Code>([^<]*)</Code>", body)
                code = match.group(1) if match else ""
            return code in ("SecurityTokenExpired", "InvalidAccessKeyId")
        return False

    def _upload_timeout_ms(self):
        seconds = _js_number(self.upload_request_timeout)
        if not seconds or math.isnan(seconds) or seconds <= 0:
            seconds = 120.0
        return int(seconds * 1000)

    def _is_upload_retryable_error(self, err):
        """只有超时、429/5xx 和可刷新凭据的错误才重试；访问上限等原样上抛。"""
        if isinstance(err, U115AccessLimitError):
            return False
        if getattr(err, "noRetry", False) is True or getattr(
            err, "no_retry", False
        ) is True:
            return False
        if isinstance(err, RequestTimeoutError):
            return True
        if self.is_credential_error(err):
            return True
        status = None
        for attr in ("status", "statusCode", "status_code"):
            raw = getattr(err, attr, None)
            if raw is not None:
                try:
                    status = int(raw)
                except Exception:
                    status = None
                break
        if status is None and is_http_status_error(err):
            response = getattr(err, "response", None)
            raw = getattr(response, "status", None) if response else None
            try:
                status = int(raw) if raw is not None else None
            except Exception:
                status = None
        return status in (408, 425, 429, 500, 502, 503, 504)

    async def _retry_with_delay(self, fn, attempts):
        attempts = max(1, attempts)
        last_error = None
        for attempt in range(1, attempts + 1):
            try:
                result = fn(attempt)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except Exception as err:
                last_error = err
                if not self._is_upload_retryable_error(err):
                    raise
                if attempt < attempts:
                    backoff = self.upload_part_retry_delay * (
                        2 ** max(0, attempt - 1)
                    )
                    await sleep(min(backoff, 30))
        raise last_error

    async def _upload_to_oss(
        self, local_path, file_size, file_sha1, target, init_result
    ):
        bucket_name = _js_string(_field(init_result, "bucket") or "")
        object_name = _js_string(_field(init_result, "object") or "")
        if not bucket_name or not object_name:
            raise U115ApiError("115 上传初始化响应缺少对象存储信息")
        token = await self._get_upload_token()
        pick_code = _field(init_result, "pick_code")
        resume_payload = await self._request(
            "POST",
            "/open/upload/resume",
            {
                "no_error": True,
                "rate_limit_route": "upload_control",
                "form": True,
                "timeout": self.upload_request_timeout * 1000,
                "data": {
                    "file_size": file_size,
                    "target": target,
                    "fileid": file_sha1,
                    "pick_code": pick_code,
                },
            },
        )
        resume = self._response_data(resume_payload)
        resume_callback = (
            _field(resume, "callback")
            if _js_truthy(resume) and isinstance(resume, (dict, list))
            else None
        )
        if _js_truthy(resume_callback):
            callback = resume_callback
        else:
            init_callback = _field(init_result, "callback")
            if _js_truthy(init_callback):
                callback = init_callback
            else:
                callback = {}
        if (
            not _js_truthy(callback)
            or not isinstance(callback, (dict, list))
            or not _js_string(_field(callback, "callback") or "").strip()
            or not _js_string(_field(callback, "callback_var") or "").strip()
        ):
            raise U115ApiError("115 上传初始化响应缺少有效回调参数")
        part_size = determine_part_size(file_size, 10 * 1024 * 1024)
        attempts = max(1, self.upload_part_attempts)
        upload_id = ""
        upload_completed = False

        async def refresh_token():
            nonlocal token
            token = await self._get_upload_token()

        try:
            async def init_op(_attempt):
                nonlocal upload_id
                try:
                    upload_id = await self._init_multipart_upload(
                        object_name, token, bucket_name
                    )
                except Exception as err:
                    if self.is_credential_error(err):
                        await refresh_token()
                    raise

            await self._retry_with_delay(init_op, attempts)
            if not upload_id:
                raise U115ApiError("115 未返回分片上传 ID")

            parts = []
            offset = 0
            part_number = 1
            while offset < file_size:
                size = min(part_size, file_size - offset)

                async def part_op(_attempt, pn=part_number, off=offset, sz=size):
                    try:
                        return await self._upload_part(
                            object_name,
                            upload_id,
                            pn,
                            local_path,
                            off,
                            sz,
                            token,
                            bucket_name,
                        )
                    except Exception as err:
                        if self.is_credential_error(err):
                            await refresh_token()
                        raise

                part = await self._retry_with_delay(part_op, attempts)
                parts.append(part)
                part_number += 1
                offset += size

            complete_result = None

            async def complete_op(_attempt):
                nonlocal complete_result, upload_completed
                try:
                    complete_result = await self._complete_multipart_upload(
                        object_name, upload_id, parts, callback, token, bucket_name
                    )
                    status = _field(complete_result, "status")
                    if not _js_strict_eq(status, 200):
                        raise U115ApiError(
                            f"完成 115 分片上传失败，HTTP 状态 {_js_string(status)}"
                        )
                    upload_completed = True
                except Exception as err:
                    if self.is_credential_error(err):
                        await refresh_token()
                    raise

            await self._retry_with_delay(complete_op, attempts)

            callback_payload = _field(complete_result, "data")
            if (
                not _js_truthy(callback_payload)
                or not isinstance(callback_payload, (dict, list))
                or not self._is_upload_callback_success(callback_payload)
            ):
                if _js_truthy(callback_payload) and isinstance(
                    callback_payload, (dict, list)
                ):
                    raw_message = (
                        _field(callback_payload, "message")
                        or _field(callback_payload, "error")
                        or _json_stringify(callback_payload)
                    )
                else:
                    raw_message = _js_string(callback_payload)
                raise U115ApiError(
                    f"115 上传回调失败: {_js_string(raw_message)}"
                )
        except Exception:
            if upload_id and not upload_completed:
                await self._abort_multipart_upload(
                    object_name, upload_id, token, bucket_name
                )
            raise

    # ───── 302 取链 / 播放 ─────
    def _playback_auth_mode(self, mode):
        mode = _js_string(mode or "").strip().lower()
        if not mode:
            mode = "cookie" if self.cookie else "open"
        if mode != "cookie" and mode != "open":
            raise JsError(f"不支持的 302 取链模式: {mode}")
        if mode == "cookie":
            self._ensure_cookie_auth()
        return mode

    async def get_download_url(self, pickcode, user_agent=None, mode=None):
        if not _js_truthy(pickcode):
            return None
        mode = self._playback_auth_mode(mode)
        if mode == "cookie":
            return await self._get_cookie_download_url(pickcode, user_agent)
        return await self._get_open_download_url(pickcode, user_agent)

    async def _get_cookie_download_url(self, pickcode, user_agent):
        encrypted = rsa_encrypt(
            _json_stringify({"pick_code": pickcode}).encode("utf-8")
        )
        payload = await self._request_url(
            "POST",
            self.cookie_download_url,
            {
                "rate_limit_route": "download_link",
                "form": True,
                "data": {"data": encrypted},
                "headers": {"User-Agent": user_agent},
            },
        )
        encrypted_data = _field(payload, "data")
        if not _js_truthy(encrypted_data):
            raise U115ApiError("115 Cookie 取链未返回加密数据")
        try:
            decrypted = rsa_decrypt(_js_string(encrypted_data))
            data = _json_parse(decrypted.decode("utf-8"))
        except Exception:
            raise U115ApiError("115 Cookie 下载地址解析失败") from None
        if not _js_truthy(data) or not isinstance(data, (dict, list)):
            raise U115ApiError("115 Cookie 下载地址响应无效")
        return self._extract_download_url(data)

    @staticmethod
    def _extract_download_url(data):
        if not _js_truthy(data) or not isinstance(data, (dict, list)):
            return None
        candidates = [data]
        if isinstance(data, dict):
            values = list(data.values())
        else:
            values = list(data)
        for value in values:
            if _js_truthy(value) and isinstance(value, (dict, list)):
                candidates.append(value)
        for candidate in candidates:
            url = _field(candidate, "url")
            if _js_truthy(url) and isinstance(url, (dict, list)):
                url = _field(url, "url")
            if isinstance(url, str) and url:
                return url
        return None

    async def _get_open_download_url(self, pickcode, user_agent):
        payload = await self._request(
            "POST",
            self.download_endpoint,
            {
                "no_error": True,
                "rate_limit_route": "download_link",
                "form": True,
                "data": {"pick_code": pickcode},
                "headers": {"User-Agent": user_agent},
            },
        )
        data = self._response_data(payload)
        return self._extract_download_url(data)

    async def download_file(
        self, pickcode, output_path, create_parent=None, expected_size=None
    ):
        t0 = time.monotonic()
        try:
            return await self._download_file_inner(
                pickcode, output_path, create_parent, expected_size
            )
        except Exception as err:
            elapsed = int((time.monotonic() - t0) * 1000)
            if elapsed > 5000:
                logger.info(
                    "[SLOW] downloadFile %s %dms FAIL %s",
                    _js_string(pickcode),
                    elapsed,
                    _err_message(err),
                )
            raise

    async def _download_file_inner(
        self, pickcode, output_path, create_parent, expected_size
    ):
        user_agent = self.ios_user_agent
        url = await self.get_download_url(pickcode, user_agent)
        if not url:
            raise U115ApiError("未获取到 115 下载地址")
        output_path = _fspath(output_path)
        if create_parent is not False:
            parent_dir = os.path.dirname(output_path) or "."
            os.makedirs(parent_dir, exist_ok=True)
        temp_output = f"{output_path}.{os.getpid()}.tmp"
        try:
            await http_download_to_file(
                url,
                {"headers": {"User-Agent": user_agent}},
                temp_output,
                lambda: self._raise_if_shared_access_limited(),
            )
            if expected_size is not None:
                want = _js_number(expected_size)
                got = os.stat(temp_output).st_size
                if want > 0 and got != want:
                    raise U115ApiError(
                        f"下载文件大小不符（期望 {_js_string(want)}，"
                        f"实际 {got}），已丢弃不完整下载"
                    )
            os.replace(temp_output, output_path)
        except Exception as err:
            if is_http_status_error(err) and _field(err, "status") == 429:
                raise U115AccessLimitError(
                    "115 文件下载返回 HTTP 429，已停止本次任务"
                ) from None
            raise
        finally:
            try:
                os.unlink(temp_output)
            except OSError:
                pass

    @staticmethod
    def _pickcode_to_file_id(pickcode):
        try:
            parsed = _parse_int(to_id(pickcode))
            return parsed if parsed is not None else float("nan")
        except Exception:
            raise U115ApiError(
                "缺少 p115pickcode 依赖，无法启用多端播放"
            ) from None

    async def _playback_directory_id(self):
        if self._playback_dir_id:
            return self._playback_dir_id
        directory = await self.ensure_remote_dir(self.playback_copy_directory)
        self._playback_dir_id = _js_string(
            _field(directory, "fileid") or ""
        )
        if not self._playback_dir_id:
            raise U115ApiError("创建 115 多端播放目录失败")
        return self._playback_dir_id

    async def create_playback_copy(self, pickcode, mode=None):
        mode = self._playback_auth_mode(mode)
        target_cid = await self._playback_directory_id()
        source_file_id = self._pickcode_to_file_id(pickcode)
        baseline_item = await self._latest_playback_copy_item(target_cid)
        baseline_file_id = self._playback_copy_file_id(baseline_item or {})
        if mode == "cookie":
            await self._request_url(
                "POST",
                self.web_copy_url,
                {
                    "rate_limit_route": "mutation",
                    "form": True,
                    "data": {
                        "fid": source_file_id,
                        "pid": _js_string(target_cid or "0"),
                    },
                    "headers": {"User-Agent": self.ios_user_agent},
                },
            )
        else:
            await self._request(
                "POST",
                "/open/ufile/copy",
                {
                    "rate_limit_route": "mutation",
                    "form": True,
                    "data": {
                        "file_id": source_file_id,
                        "pid": _js_string(target_cid or "0"),
                    },
                    "headers": {"User-Agent": self.ios_user_agent},
                },
            )
        confirmed_file_id = ""
        last_error = None
        for delay in self.playback_copy_discovery_delays:
            if delay:
                await sleep(delay)
            item = await self._latest_playback_copy_item(target_cid)
            if not _js_truthy(item):
                continue
            candidate_file_id = self._playback_copy_file_id(item)
            if not candidate_file_id or candidate_file_id == baseline_file_id:
                continue
            try:
                copy = self._playback_copy_from_item(item)
                return PlaybackCopy(copy["fileId"], copy["pickcode"], mode)
            except Exception as err:
                confirmed_file_id = candidate_file_id
                last_error = err
        if confirmed_file_id:
            try:
                await self.delete_file(confirmed_file_id, mode)
            except Exception as cleanup_err:
                raise U115ApiError(
                    "读取多端播放副本失败，且无法清理临时副本: "
                    f"{_err_message(cleanup_err)}"
                ) from None
        if last_error is not None:
            raise last_error
        raise U115ApiError("复制多端 STRM 后未发现新副本")

    async def _latest_playback_copy_item(self, target_cid):
        params = {
            "cid": _js_string(target_cid or "0"),
            "limit": 1,
            "offset": 0,
            "cur": 1,
            "show_dir": 1,
            "o": "user_ptime",
            "asc": 0,
            "custom_order": 2,
        }
        payload = await self._request(
            "GET",
            "/open/ufile/files",
            {
                "rate_limit_route": "directory",
                "params": params,
                "headers": {"User-Agent": self.ios_user_agent},
            },
        )
        data = self._response_data(payload)
        if (
            not isinstance(data, list)
            or not data
            or not isinstance(data[0], (dict, list))
        ):
            return None
        return data[0]

    @staticmethod
    def _playback_copy_file_id(item):
        return _js_string(
            _field(item, "fid") or _field(item, "file_id") or ""
        )

    @staticmethod
    def _playback_copy_from_item(item):
        copied_pickcode = _js_string(
            _field(item, "pc")
            or _field(item, "pick_code")
            or _field(item, "pickcode")
            or ""
        )
        copied_file_id = U115Client._playback_copy_file_id(item)
        if not copied_pickcode or not copied_file_id:
            raise U115ApiError("115 多端播放副本信息不完整")
        return {"fileId": copied_file_id, "pickcode": copied_pickcode}

    @staticmethod
    def _normalize_delete_ids(file_id):
        raw = list(file_id) if isinstance(file_id, list) else [file_id]
        normalized = []
        seen = set()
        for value in raw:
            text = _js_string(value or "").strip()
            if not text:
                continue
            if not re.fullmatch(r"[0-9]{1,20}", text):
                raise JsError(f"无效的 115 文件 ID: {text}")
            if re.fullmatch(r"0+", text):
                raise JsError(f"拒绝删除非法的 115 文件 ID: {text}")
            if text in seen:
                continue
            seen.add(text)
            normalized.append(text)
        return normalized

    async def rename_item(self, file_id, name):
        target = _js_string(file_id).strip()
        new_name = _js_string(name).strip()
        if not target:
            raise JsError("要改名的文件 ID 不能为空")
        if not new_name:
            raise JsError("新名字不能为空")
        if "/" in new_name or new_name == "." or new_name == "..":
            raise JsError("名字里不能带路径分隔符")
        await self._request(
            "POST",
            "/open/ufile/update",
            {
                "rate_limit_route": "mutation",
                "form": True,
                "data": {
                    "file_id": _js_string(target),
                    "file_name": new_name,
                },
                "headers": {"User-Agent": self.ios_user_agent},
            },
        )

    async def create_child_dir(self, parent_id, name):
        parent = _js_string(parent_id or "").strip() or "0"
        new_name = _js_string(name).strip()
        if not new_name:
            raise JsError("目录名不能为空")
        if "/" in new_name or new_name == "." or new_name == "..":
            raise JsError("目录名里不能带路径分隔符")
        payload = await self._request(
            "POST",
            "/open/folder/add",
            {
                "rate_limit_route": "mutation",
                "form": True,
                "data": {
                    "pid": _js_string(parent),
                    "file_name": new_name,
                },
                "headers": {"User-Agent": self.ios_user_agent},
            },
        )
        data = self._response_data(payload)
        return data if _js_truthy(data) and isinstance(
            data, (dict, list)
        ) else {}

    async def delete_file(self, file_id, mode=None):
        file_ids = self._normalize_delete_ids(file_id)
        if not file_ids:
            return
        mode = self._playback_auth_mode(mode)
        batch_size = max(1, self.delete_batch_size)
        for offset in range(0, len(file_ids), batch_size):
            batch = file_ids[offset:offset + batch_size]
            if mode == "cookie":
                data = {}
                for index, value in enumerate(batch):
                    data[f"fid[{index}]"] = value
                data["ignore_warn"] = 1
                await self._request_url(
                    "POST",
                    self.web_delete_url,
                    {
                        "rate_limit_route": "mutation",
                        "form": True,
                        "data": data,
                        "headers": {"User-Agent": self.ios_user_agent},
                    },
                )
            else:
                await self._request(
                    "POST",
                    "/open/ufile/delete",
                    {
                        "rate_limit_route": "mutation",
                        "form": True,
                        "data": {"file_ids": ",".join(batch)},
                        "headers": {"User-Agent": self.ios_user_agent},
                    },
                )

    async def checkin(self, attempts=_MISSING, retry_delay=_MISSING):
        if attempts is _MISSING:
            attempts = 3
        else:
            parsed_attempts = _parse_int(attempts)
            attempts = (
                max(1, parsed_attempts)
                if parsed_attempts is not None
                else 0
            )
        if retry_delay is _MISSING:
            retry_delay = 3.0
        else:
            retry_delay = _js_number(retry_delay)
        self._ensure_cookie_auth()
        user_id = self._cookie_user_id()
        is_signed_today = False
        data = None
        try:
            current = await self._request_url(
                "GET",
                self.points_sign_url,
                {
                    "rate_limit_route": "metadata",
                    "headers": self.points_sign_headers,
                },
            )
            data = _field(current, "data")
            if not _js_truthy(data) or not isinstance(data, (dict, list)):
                raise U115ApiError("115 签到状态返回数据无效")
            is_signed_today = _parse_int(_field(data, "is_sign_today")) == 1
        except Exception as err:
            if isinstance(err, (U115AuthError, U115AccessLimitError)):
                raise
            raise U115ApiError(
                f"查询 115 签到状态失败: {_err_message(err)}"
            ) from None
        if is_signed_today:
            return {
                "already": True,
                "message": "今日已签到",
                "continuous_day": _parse_int_or_zero(
                    _field(data, "continuous_day")
                ),
                "points_num": _parse_int_or_zero(_field(data, "points_num")),
            }
        last_error = None
        attempt = 1
        while attempt <= attempts:
            try:
                token_time = int(time.time())
                token_source = (
                    f"{_js_string(user_id)}-Points_Sign@#115-{token_time}"
                )
                token = hashlib.sha1(
                    token_source.encode("utf-8")
                ).hexdigest()
                payload = await self._request_url(
                    "POST",
                    self.points_sign_url,
                    {
                        "rate_limit_route": "mutation",
                        "headers": self.points_sign_headers,
                        "form": True,
                        "data": {"token": token, "token_time": token_time},
                    },
                )
                sign_data = _field(payload, "data")
                if not _js_truthy(sign_data) or not isinstance(
                    sign_data, (dict, list)
                ):
                    raise U115ApiError("115 签到返回数据无效")
                continuous = _field(sign_data, "continuous_day")
                points = _field(sign_data, "points_num")
                return {
                    "already": False,
                    "continuous_day": continuous if _js_truthy(continuous) else 0,
                    "points_num": points if _js_truthy(points) else 0,
                    "message": "签到成功",
                }
            except Exception as err:
                if isinstance(err, U115AccessLimitError):
                    raise
                last_error = err
                if attempt < attempts:
                    await sleep(retry_delay)
            attempt += 1
        if last_error is not None:
            raise last_error
        raise U115ApiError("115 签到失败")

    def _cookie_user_id(self):
        for part in _js_string(self.cookie or "").split(";"):
            idx = part.find("=")
            key = (part[:idx] if idx >= 0 else part).strip().upper()
            value = part[idx + 1:] if idx >= 0 else ""
            if key != "UID":
                continue
            user_id_text = value.split("_", 1)[0]
            if re.fullmatch(r"[0-9]+", user_id_text):
                return int(user_id_text)
            break
        raise U115AuthError("115 Cookie 缺少有效 UID，请重新扫码登录")

    # ───── 核心请求管线 ─────
    async def _request(self, method, endpoint, options=None):
        options = options or {}
        base_url = (
            _opt_get(options, "base_url", "baseUrl") or self.base_url
        )
        url = f"{base_url}{endpoint}"
        require_auth = (
            _opt_get(
                options, "require_auth", "requireAuth", default=_MISSING
            )
            is not False
        )
        if not require_auth:
            forward = {}
            forward["require_auth"] = False
            for src, dst in (
                (("no_error", "noError"), "no_error"),
                (("rate_limit_route", "rateLimitRoute"), "rate_limit_route"),
                (("params",), "params"),
                (("data",), "data"),
                (("form",), "form"),
                (("headers",), "headers"),
                (("timeout",), "timeout"),
            ):
                value = _opt_get(options, *src, default=_MISSING)
                if value is not _MISSING:
                    forward[dst] = value
            forward["rate_limit_is_open"] = False
            return await self._request_url(method, url, forward)
        await self._ensure_open_auth()
        failed_access_token = _js_string(
            self.tokens.get("access_token") or ""
        )
        if not failed_access_token:
            raise U115AuthError("缺少有效的 115 Open 授权，请重新扫码登录")
        no_error = _opt_get(options, "no_error", "noError", default=None)
        route = (
            _opt_get(options, "rate_limit_route", "rateLimitRoute")
            or "other_open"
        )
        try:
            return await self._request_open_with_token(
                method,
                url,
                failed_access_token,
                no_error,
                route,
                options,
            )
        except Exception as err:
            if isinstance(err, _U115OpenAuthError):
                await self._recover_open_auth(failed_access_token, err)
            elif is_http_status_error(err) and self._is_open_auth_error(err):
                await self._recover_open_auth(failed_access_token, err)
            else:
                raise
        access_token = _js_string(self.tokens.get("access_token") or "")
        if not access_token:
            raise U115AuthError("缺少有效的 115 Open 授权，请重新扫码登录")
        try:
            return await self._request_open_with_token(
                method,
                url,
                access_token,
                no_error,
                route,
                options,
            )
        except Exception as err:
            if isinstance(err, _U115OpenAuthError):
                raise U115AuthError(
                    "115 Open 授权恢复后仍然无效，请重新扫码登录"
                ) from None
            if is_http_status_error(err) and self._is_open_auth_error(err):
                raise U115AuthError(
                    "115 Open 授权恢复后仍然无效，请重新扫码登录"
                ) from None
            raise

    async def _request_open_with_token(
        self,
        method,
        url,
        access_token,
        no_error,
        rate_limit_route,
        options,
    ):
        scoped_headers = self._scoped_auth_headers(
            _opt_get(options, "headers"), "", access_token
        )
        total_attempts = max(1, self.open_access_limit_attempts)
        for attempt in range(1, total_attempts + 1):
            self._raise_if_shared_access_limited()
            request_options = {
                "require_auth": False,
                "no_error": True,
                "rate_limit_route": rate_limit_route,
                "rate_limit_is_open": True,
                "headers": scoped_headers,
            }
            for key in ("params", "data", "form", "timeout"):
                value = _opt_get(options, key, default=_MISSING)
                if value is not _MISSING:
                    request_options[key] = value
            payload = await self._request_url(
                method, url, request_options
            )
            if self._is_response_success(payload):
                return payload
            if self._is_open_auth_payload(payload):
                code = (
                    _field(payload, "code")
                    or _field(payload, "errno")
                    or ""
                )
                message = _js_string(
                    _field(payload, "message")
                    or _field(payload, "error")
                    or _json_stringify(payload)
                )
                raise _U115OpenAuthError(
                    f"{_js_string(code)}: {message}"
                    if _js_truthy(code)
                    else message
                )
            message = _js_string(
                _field(payload, "message")
                or _field(payload, "error")
                or _json_stringify(payload)
            )
            if self._is_access_limit_message(message):
                limit_error = U115AccessLimitError(
                    f"{message}（并发任务已停止本次任务）"
                )
                if self._mark_shared_access_limited(limit_error):
                    raise limit_error
                self._raise_if_shared_access_limited()
                if attempt >= total_attempts:
                    raise U115AccessLimitError(
                        f"{message}（已按上游策略尝试 {total_attempts} 次）"
                    )
                delay = max(
                    0, _js_number_or_zero(self.open_access_limit_delay)
                )
                logger.info(
                    "【115 Open API】达到当前访问上限，等待 %s 秒后重试（%d/%d）",
                    _js_string(delay),
                    attempt,
                    total_attempts - 1,
                )
                await self._wait_for_request_retry(delay)
                continue
            if not _js_truthy(no_error):
                raise U115ApiError(message)
            return payload
        raise U115AccessLimitError("115 Open API 访问上限重试未返回结果")

    async def _request_url(self, method, url, options=None):
        options = dict(options or {})
        params = _opt_get(options, "params")
        if _js_truthy(params) and isinstance(params, (dict, list)):
            pairs = []
            for key, value in _object_entries(params):
                if value is not None:
                    pairs.append((_js_string(key), _js_string(value)))
            qs = _form_encode_pairs(pairs)
            if qs:
                url += ("&" if "?" in url else "?") + qs
            options.pop("params", None)
        require_auth = (
            _opt_get(
                options, "require_auth", "requireAuth", default=_MISSING
            )
            is not False
        )
        no_error = (
            _opt_get(
                options, "no_error", "noError", default=_MISSING
            )
            is True
        )
        cookie_request = require_auth
        if require_auth:
            self._ensure_cookie_auth()
            options["headers"] = self._scoped_auth_headers(
                _opt_get(options, "headers"), self.cookie, ""
            )
        method = _js_string(method or "GET").upper()
        transient_attempts = (
            max(1, self.read_retry_attempts)
            if method in ("GET", "HEAD")
            else 1
        )
        attempt = 0
        while True:
            try:
                self._raise_if_shared_access_limited()
                route = _opt_get(
                    options,
                    "rate_limit_route",
                    "rateLimitRoute",
                    default=_MISSING,
                )
                if route is not _MISSING and route is not None:
                    is_open = bool(
                        _js_truthy(
                            _opt_get(
                                options,
                                "rate_limit_is_open",
                                "rateLimitIsOpen",
                                default=None,
                            )
                        )
                    )
                    await self._pacer_acquire(route, is_open)
                    self._raise_if_shared_access_limited()
                response = await self._http_json(method, url, options)
                payload = _field(response, "data")
                if not _js_truthy(payload) or not isinstance(
                    payload, (dict, list)
                ):
                    raise U115ApiError("115 返回了无效响应")
                if not self._is_response_success(payload):
                    message = self._payload_message(payload)
                    if (
                        cookie_request or not no_error
                    ) and self._is_access_limit_message(message):
                        limit_error = U115AccessLimitError(
                            f"{message}（并发任务已停止本次任务）"
                        )
                        if self._mark_shared_access_limited(limit_error):
                            raise limit_error
                        self._raise_if_shared_access_limited()
                        raise U115AccessLimitError(message)
                    if (
                        not no_error
                        and cookie_request
                        and self._is_cookie_auth_error(payload, message)
                    ):
                        raise U115AuthError(
                            "115 Cookie 已失效，请重新扫码登录"
                        )
                    if not no_error:
                        raise U115ApiError(message)
                return payload
            except Exception as err:
                if is_http_status_error(err):
                    status_code = _field(err, "status")
                    if status_code == 429:
                        limit_error = U115AccessLimitError(
                            "115 并发任务返回 HTTP 429，已停止本次任务"
                        )
                        if self._mark_shared_access_limited(limit_error):
                            raise limit_error
                        self._raise_if_shared_access_limited()
                        if attempt >= transient_attempts - 1:
                            raise U115AccessLimitError(
                                "115 触发访问频率限制（HTTP 429），"
                                "已达重试上限，请稍后再试"
                            )
                        attempt += 1
                        delay = self._http_status_retry_delay(err, attempt)
                        logger.info(
                            "【115 HTTP】请求返回 429，等待 %s 秒后重试（%d/%d）",
                            _js_string(delay),
                            attempt,
                            transient_attempts - 1,
                        )
                        await self._wait_for_request_retry(delay)
                        continue
                    if (
                        status_code in self.transient_http_statuses
                        and attempt < transient_attempts - 1
                    ):
                        attempt += 1
                        delay = self._http_status_retry_delay(err, attempt)
                        logger.info(
                            "【115 HTTP】请求返回临时状态 %s，等待 %s 秒后重试（%d/%d）",
                            _js_string(status_code),
                            _js_string(delay),
                            attempt,
                            transient_attempts - 1,
                        )
                        await self._wait_for_request_retry(delay)
                        continue
                    raise
                if _js_truthy(
                    _opt_get(
                        options, "no_retry", "noRetry", default=None
                    )
                ):
                    raise
                if attempt >= transient_attempts - 1:
                    raise
                attempt += 1
                await self._wait_for_request_retry(
                    self.read_retry_delay * attempt
                )

    def _http_status_retry_delay(self, err, attempt):
        status = _field(err, "status")
        if status == 429:
            response = _field(err, "response")
            headers = (
                _field(response, "headers")
                if _js_truthy(response)
                else None
            )
            reset_value = _get_header(headers, "x-ratelimit-reset")
            reset_delay = self.rate_limit_default_delay
            if reset_value is not None and reset_value != "":
                parsed = _js_parse_float(reset_value)
                if parsed is not None and not math.isnan(parsed):
                    reset_delay = parsed
            return max(0, reset_delay) + max(
                0, self.rate_limit_delay_padding
            )
        return max(0, self.read_retry_delay) * (
            2 ** max(0, attempt - 1)
        )

    def _ensure_cookie_auth(self):
        if not self.cookie:
            raise U115AuthError("缺少有效的 115 Cookie，请重新扫码登录")

    async def _http_json(self, method, url, options=None):
        options = options or {}
        headers = dict(_opt_get(options, "headers") or {})
        params = _opt_get(options, "params")
        final_url = url
        if _js_truthy(params) and isinstance(params, (dict, list)):
            keys = len(params) if hasattr(params, "__len__") else 0
            if keys:
                pairs = []
                for key, value in _object_entries(params):
                    if value is not None:
                        pairs.append((_js_string(key), _js_string(value)))
                qs_text = _form_encode_pairs(pairs)
                if qs_text:
                    final_url += (
                        "&" if "?" in final_url else "?"
                    ) + qs_text
        data = _opt_get(options, "data", default=_MISSING)
        body = ""
        if data is not _MISSING and data is not None:
            if _js_truthy(_opt_get(options, "form")):
                pairs = []
                for key, value in _object_entries(data):
                    if value is not None:
                        pairs.append((key, _js_string(value)))
                body = _form_encode_pairs(pairs)
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                body = _json_stringify(data)
                headers["Content-Type"] = "application/json"
        if not _js_truthy(headers.get("User-Agent")):
            headers["User-Agent"] = "P115LiteAssistant/1.0"
        return await http_request(
            method,
            final_url,
            {
                "headers": headers,
                "body": body,
                "timeout": _opt_get(options, "timeout"),
            },
        )

    def _scoped_auth_headers(self, headers, cookie, bearer):
        scoped = dict(headers or {})
        for key in list(scoped.keys()):
            lower_key = _js_string(key).lower()
            if lower_key == "authorization" or lower_key == "cookie":
                del scoped[key]
        if cookie:
            scoped["Cookie"] = cookie
        if bearer:
            scoped["Authorization"] = f"Bearer {bearer}"
        return scoped

    @staticmethod
    def _payload_message(payload):
        message = _js_string(
            _field(payload, "message")
            or _field(payload, "msg")
            or _field(payload, "error")
            or ""
        )
        return re.sub(r"\s+", " ", message).strip()

    @staticmethod
    def _is_cookie_auth_error(payload, message):
        errno = _field(payload, "errno") or _field(payload, "code")
        return (
            errno == 990001
            or errno == "990001"
            or re.search(
                "登录超时|请重新登录|重新扫码|登录状态已失效",
                _js_string(message or ""),
            )
            is not None
        )

    @staticmethod
    def _is_access_limit_message(message):
        return "已达到当前访问上限" in _js_string(message or "")

    @staticmethod
    def _is_response_success(payload):
        code = _field_undefined(payload, "code")
        if (
            code is _MISSING
            or code is None
            or (isinstance(code, str) and code == "")
        ) and _has_field(payload, "errno"):
            code = _field_undefined(payload, "errno")
        if (
            code is not _MISSING
            and code is not None
            and not (isinstance(code, str) and code == "")
            and not _is_number_zero(code)
            and not (isinstance(code, str) and code == "0")
        ):
            return False
        state = _field_undefined(payload, "state")
        if (
            state is False
            or _is_number_zero(state)
            or (isinstance(state, str) and state == "0")
        ):
            return False
        if (
            state is True
            or _is_number_one(state)
            or (isinstance(state, str) and state == "1")
        ):
            return True
        return (
            code is _MISSING
            or code is None
            or (isinstance(code, str) and code == "")
            or _is_number_zero(code)
            or (isinstance(code, str) and code == "0")
        )

    @staticmethod
    def _is_upload_callback_success(payload):
        code = _field_undefined(payload, "code")
        if (
            code is _MISSING
            or code is None
            or (isinstance(code, str) and code == "")
        ) and _has_field(payload, "errno"):
            code = _field_undefined(payload, "errno")
        if (
            code is not _MISSING
            and code is not None
            and not (isinstance(code, str) and code == "")
            and not _is_number_zero(code)
            and not (isinstance(code, str) and code == "0")
        ):
            return False
        state = _field_undefined(payload, "state")
        if (
            state is not _MISSING
            and state is not None
            and not (isinstance(state, str) and state == "")
            and not (
                state is True
                or _is_number_one(state)
                or (isinstance(state, str) and state == "1")
            )
        ):
            return False
        return (
            _is_number_zero(code)
            or (isinstance(code, str) and code == "0")
            or state is True
            or _is_number_one(state)
            or (isinstance(state, str) and state == "1")
        )

    @staticmethod
    def _is_existing_directory_response(payload):
        code = _field(payload, "code") or _field(payload, "errno")
        return _js_string(code) == "20004"

    @staticmethod
    def _response_data(payload):
        if (
            _js_truthy(payload)
            and isinstance(payload, (dict, list))
            and _has_field(payload, "data")
        ):
            return _field(payload, "data")
        return payload

    @staticmethod
    def _is_directory(item):
        category = _field_undefined(item, "fc")
        if category is _MISSING:
            category = _field_undefined(item, "file_category")
        if (
            category is not _MISSING
            and category is not None
            and not (isinstance(category, str) and category == "")
        ):
            return _js_string(category) == "0"
        cid = _field_undefined(item, "cid")
        fid = _field_undefined(item, "fid")
        return cid is not _MISSING and cid is not None and fid is _MISSING

    @staticmethod
    def _item_name(item):
        return _js_string(
            _field(item, "fn")
            or _field(item, "file_name")
            or _field(item, "n")
            or _field(item, "category_name")
            or ""
        )

    @staticmethod
    def _item_id(item):
        if U115Client._is_directory(item):
            return _js_string(
                _field(item, "cid")
                or _field(item, "file_id")
                or _field(item, "fid")
                or _field(item, "category_id")
                or ""
            )
        for key in ("fid", "file_id", "fileid"):
            value = _field_undefined(item, key)
            if value is _MISSING or value is None:
                continue
            if isinstance(value, str) and value == "":
                continue
            if _is_number_zero(value):
                continue
            if isinstance(value, str) and value == "0":
                continue
            return _js_string(value)
        return ""

    @staticmethod
    def _item_mtime(item):
        for key in (
            "uet", "user_utime", "utime", "mtime", "upt", "tu", "t"
        ):
            value = _field_undefined(item, key)
            if (
                value is _MISSING
                or value is None
                or (isinstance(value, str) and value == "")
            ):
                continue
            parsed = _js_number(value)
            if not math.isnan(parsed):
                try:
                    return int(math.floor(parsed))
                except (OverflowError, ValueError):
                    return 0
        return 0

    @staticmethod
    def _item_size(item):
        for key in ("size_byte", "file_size", "size", "fs"):
            value = _field_undefined(item, key)
            if value is not _MISSING and value is not None:
                parsed = _parse_int(value)
                return parsed if parsed is not None else None
        return None

    @staticmethod
    def _normalize_cloud_path(p):
        value = p if _js_truthy(p) else "/"
        normalized = _js_string(value).replace("\\", "/")
        normalized = re.sub(r"/+", "/", normalized)
        if normalized == "." or normalized == "":
            normalized = "/"
        if not normalized.startswith("/"):
            normalized = "/" + normalized
        return normalized

    @staticmethod
    def _item_from_info(info, p):
        category_value = _field_undefined(info, "file_category")
        if category_value is _MISSING:
            category_value = _field_undefined(info, "fc")
        if category_value is _MISSING:
            category_value = "1"
        category = _js_string(category_value)
        pickcode = (
            _field(info, "pick_code")
            or _field(info, "pickcode")
            or _field(info, "pc")
            or ""
        )
        return {
            "fileid": U115Client._item_id(info),
            "path": p,
            "type": "dir" if category == "0" else "file",
            "name": U115Client._item_name(info) or posix_basename(p),
            "pickcode": pickcode,
            "size": U115Client._item_size(info),
            "mtime": U115Client._item_mtime(info),
        }

    # ───── 限流 pacer 适配 ─────
    async def _pacer_acquire(self, route, is_open=False):
        acquire = getattr(self._pacer, "acquire")
        cancelled = lambda: self._request_cancelled()
        opts = {
            "isOpen": bool(is_open),
            "is_open": bool(is_open),
            "cancelled": cancelled,
        }
        try:
            result = acquire(route, opts)
        except TypeError:
            try:
                result = acquire(
                    route, isOpen=bool(is_open), cancelled=cancelled
                )
            except TypeError:
                result = acquire(route)
        if inspect.isawaitable(result):
            await result

    async def _pacer_acquire_directory_page(self):
        fn = getattr(self._pacer, "acquire_directory_page", None)
        if fn is None:
            fn = getattr(self._pacer, "acquireDirectoryPage", None)
        if fn is None:
            return
        cancelled = lambda: self._request_cancelled()
        try:
            result = fn(cancelled)
        except TypeError:
            result = fn()
        if inspect.isawaitable(result):
            await result


def _state_get(state, key, default=None):
    if isinstance(state, dict):
        return state.get(key, default)
    return getattr(state, key, default)


def _state_set(state, key, value):
    if isinstance(state, dict):
        state[key] = value
    else:
        setattr(state, key, value)


# ───── camelCase 方法别名 ─────
def _install_camel_aliases(cls):
    for name in list(cls.__dict__.keys()):
        if name.startswith("__") and name.endswith("__"):
            continue
        if "_" not in name:
            continue
        alias = _snake_to_camel(name)
        if alias == name or alias in cls.__dict__:
            continue
        raw = cls.__dict__.get(name)
        if isinstance(raw, staticmethod):
            setattr(cls, alias, staticmethod(raw.__func__))
        elif isinstance(raw, classmethod):
            setattr(cls, alias, classmethod(raw.__func__))
        elif isinstance(raw, property):
            continue
        elif callable(raw):
            setattr(cls, alias, raw)


_install_camel_aliases(U115Client)

# 导出函数 / 常量的 camelCase 别名
httpRequest = http_request
httpRequestError = http_request_error
httpDownloadToFile = http_download_to_file
isHttpStatusError = is_http_status_error
responseSnippet = response_snippet
b64encodeAsString = b64encode_as_string
httpDate = http_date
determinePartSize = determine_part_size
posixBasename = posix_basename
randomBase64Url = random_base64_url
canonicalizeOssResource = canonicalize_oss_resource

__all__ = [
    "U115Client",
    "HttpStatusError",
    "NetworkError",
    "RequestTimeoutError",
    "HttpResponse",
    "UploadResult",
    "PlaybackCopy",
    "U115AuthError",
    "U115ApiError",
    "U115IncompleteListingError",
    "U115AccessLimitError",
    "_U115OpenAuthError",
    "httpRequestError",
    "http_request_error",
    "httpRequest",
    "http_request",
    "httpDownloadToFile",
    "http_download_to_file",
    "isHttpStatusError",
    "is_http_status_error",
    "responseSnippet",
    "response_snippet",
    "b64encodeAsString",
    "b64encode_as_string",
    "httpDate",
    "http_date",
    "determinePartSize",
    "determine_part_size",
    "sleep",
    "posixBasename",
    "posix_basename",
    "randomBase64Url",
    "random_base64_url",
    "canonicalizeOssResource",
    "canonicalize_oss_resource",
    "OSS_SUBRESOURCE_KEYS",
]
