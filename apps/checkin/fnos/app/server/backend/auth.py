"""认证与同源校验（对齐 teaching 的 micro_app 安全边界）。"""

from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Header, Request

UI_HEADER = "x-checkin-ui"
GATEWAY_USER_HEADER = "x-trim-userid"
GATEWAY_ADMIN_HEADER = "x-trim-isadmin"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
TRUSTED_TUNNEL_DOMAINS = ("fnconnect.net", "5ddd.com")


def token_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "auth_token.txt"


def ensure_auth_token(data_dir: str | Path) -> str:
    path = token_path(data_dir)
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    except OSError:
        pass
    token = hashlib.sha256(str(os_urandom()).encode()).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os_open(path, 0o600)
    with os_fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return token


def os_urandom() -> bytes:
    import os
    return os.urandom(32)


def os_open(path: Path, mode: int) -> int:
    import os
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)


def os_fdopen(fd: int, mode: str, encoding: str = "utf-8"):
    import os
    return os.fdopen(fd, mode, encoding=encoding)


def provided_token(request: Request) -> str:
    authorization = (request.headers.get("authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (request.headers.get("x-auth-token") or "").strip()


def token_matches(provided: str, expected: str) -> bool:
    return bool(provided and expected) and hmac.compare_digest(provided.encode(), expected.encode())


def is_unix_gateway_scope(scope) -> bool:
    """用传输元数据判断 UDS 来源，不信任客户端转发头。"""
    if "client" not in scope or "server" not in scope or scope["client"] is not None:
        return False
    server = scope["server"]
    return server is None or (
        isinstance(server, (tuple, list))
        and len(server) == 2
        and isinstance(server[0], str)
        and server[0].startswith("/")
        and server[1] is None
    )


def is_gateway_authenticated(request: Request) -> bool:
    """可信 UDS 来源 + 单个规范 UID，拒绝任意非空字符串与重复头。"""
    values = request.headers.getlist(GATEWAY_USER_HEADER)
    return (
        is_unix_gateway_scope(request.scope)
        and len(values) == 1
        and re.fullmatch(r"[1-9][0-9]{0,9}", values[0]) is not None
        and int(values[0]) < 2**32 - 1
    )


def is_same_origin_ui(request: Request) -> bool:
    """GET/HEAD 保留内嵌浏览器兼容，永不放行写请求。"""
    return (
        request.method.upper() in {"GET", "HEAD"}
        and (request.headers.get(UI_HEADER) or "").strip() == "1"
    )


def same_origin_ok(scope) -> bool:
    """写请求严格比较来源主机/端口，兼容 fnOS 远程隧道与随机端口网关注入。"""
    def header(name: bytes) -> str:
        values = [v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name]
        return values[0] if len(values) == 1 else ("\x00" if values else "")

    origin = header(b"origin")
    referer = header(b"referer")
    source = origin or referer
    if not source:
        return True
    try:
        src = urlsplit(source)
        dst = urlsplit("//" + header(b"host"))
        if (
            src.scheme not in {"http", "https"}
            or not src.hostname
            or not dst.hostname
            or src.username is not None
            or src.password is not None
            or dst.username is not None
            or dst.password is not None
        ):
            return False
        if origin and (src.path not in {"", "/"} or src.query or src.fragment):
            return False
        src_host = (src.hostname or "").lower()
        for dom in TRUSTED_TUNNEL_DOMAINS:
            if src_host == dom or src_host.endswith("." + dom):
                return True
        default_port = 443 if src.scheme == "https" else 80
        if dst.port is None and is_unix_gateway_scope(scope):
            if referer:
                ref = urlsplit(referer)
                if (ref.scheme.lower(), (ref.hostname or "").lower(), ref.port) != (
                    src.scheme.lower(), src.hostname.lower(), src.port
                ):
                    return False
            return src.hostname.lower() == dst.hostname.lower()
        return (src.hostname.lower(), src.port or default_port) == (
            dst.hostname.lower(), dst.port or default_port
        )
    except ValueError:
        return False


def authorized(request: Request, data_dir: str | Path) -> bool:
    """写请求只认令牌/可信网关；只读 GET 兼容内嵌 WebView 标记头。"""
    if request.method.upper() in WRITE_METHODS and not same_origin_ok(request.scope):
        return False
    if token_matches(provided_token(request), ensure_auth_token(data_dir)):
        return True
    if is_gateway_authenticated(request):
        return True
    return is_same_origin_ui(request)
