"""认证依赖：只读 WebView 兼容、可信 UDS 网关身份与访问令牌。"""

import hmac
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Header, HTTPException, Request

from . import config

# UI 标记只兼容只读，不是写请求身份凭证。
UI_HEADER = "x-teaching-ui"
GATEWAY_USER_HEADER = "x-trim-userid"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# fnOS 官方远程访问隧道域名：隧道会把 Host 改写为内网 IP，Origin 仍是隧道域名，
# 与 p115assistant 同口径信任（写请求仍须通过网关身份/管理员校验）。
TRUSTED_TUNNEL_DOMAINS = ("fnconnect.net", "5ddd.com")
# 管理写改变全局运行环境/凭据/系统文件；普通下载订阅不要求管理员。
ADMIN_WRITE_PATHS = (
    "/api/update", "/api/config", "/api/proxy",
    "/api/javdb/settings", "/api/javdb/clear-ban", "/api/javdb/login",
    "/api/javdb/web-login", "/api/javdb/cli-login", "/api/javdb/logout",
    "/api/javdb/captcha", "/api/javdb/image-search",
    "/api/javdb/models/install", "/api/javdb/cache/clean",
    "/api/models/install", "/api/cache", "/api/cache/clean", "/api/sites", "/api/downloaders",
    "/api/bt-sources", "/api/rule", "/api/translate", "/api/scrape",
    "/api/library/config", "/api/library/link", "/api/library/unlink",
)


def _token_file() -> Path:
    return config.token_file_path()


def get_token() -> str:
    """所有消费者共用单一令牌读写入口。"""
    return config.ensure_auth_token()


def is_same_origin_ui(request: Request) -> bool:
    """GET/HEAD 保留内嵌浏览器兼容，永不放行写请求。"""
    return (request.method.upper() in {"GET", "HEAD"}
            and (request.headers.get(UI_HEADER) or "").strip() == "1")


def is_unix_gateway_scope(scope) -> bool:
    if "client" not in scope or "server" not in scope or scope["client"] is not None:
        return False
    server = scope["server"]
    return server is None or (
        isinstance(server, (tuple, list)) and len(server) == 2
        and isinstance(server[0], str) and server[0].startswith("/") and server[1] is None
    )


def is_unix_gateway(request: Request) -> bool:
    """使用服务器传输元数据判断 UDS，不信任客户端转发头。

    uvicorn 旧版 UDS client/server 为 None，新版 server 为 (路径, None)。
    Socket 权限和网关覆盖/剥离客户端 X-Trim-* 头仍须 NAS 真机确认；
    UDS 来源不是任意本机进程的身份认证，服务不可暴露为 TCP 后信头。
    """
    return is_unix_gateway_scope(request.scope)


def is_gateway_authenticated(request: Request) -> bool:
    """可信 UDS 来源 + 单个规范 UID，拒绝任意非空字符串与重复头。"""
    values = request.headers.getlist(GATEWAY_USER_HEADER)
    return (is_unix_gateway(request) and len(values) == 1
            and re.fullmatch(r"[1-9][0-9]{0,9}", values[0]) is not None
            and int(values[0]) < 2**32 - 1)


def is_admin_write(request) -> bool:
    """判断写请求是否属于管理员写；兼容传 Request 或带前缀的路径字符串。"""
    if isinstance(request, str):
        path = request
        method = 'POST'
    else:
        path = request.url.path
        method = request.method.upper()
    if path == "/app/teaching" or path.startswith("/app/teaching/"):
        path = path[len("/app/teaching"):] or "/"
    return method in WRITE_METHODS and any(
        path == prefix or path.startswith(prefix + "/") for prefix in ADMIN_WRITE_PATHS
    )


def is_gateway_admin(request: Request) -> bool:
    return is_gateway_authenticated(request) and request.headers.getlist("x-trim-isadmin") == ["true"]


def provided_token(request: Request) -> str:
    authorization = (request.headers.get("authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (request.headers.get("x-auth-token") or "").strip()


def token_matches(provided: str, expected: str) -> bool:
    return bool(provided and expected) and hmac.compare_digest(provided.encode(), expected.encode())


def same_origin_ok(scope) -> bool:
    """严格比较来源主机/端口；UI/Bearer 不豁免跨站来源。

    网关终止 TLS，不用 UDS http scheme 推断外部协议；来源须 http(s)。
    无来源请求仍须令牌或可信 UDS 身份校验，保留原生 WebView 能力。
    """
    def header(name):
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
        if (src.scheme not in {"http", "https"} or not src.hostname or not dst.hostname
                or src.username is not None or src.password is not None
                or dst.username is not None or dst.password is not None):
            return False
        if origin and (src.path not in {"", "/"} or src.query or src.fragment):
            return False
        # fnOS 远程访问隧道：Host 被改写为内网 IP，Origin 仍是 *.5ddd.com / *.fnconnect.net
        src_host = (src.hostname or "").lower()
        for dom in TRUSTED_TUNNEL_DOMAINS:
            if src_host == dom or src_host.endswith("." + dom):
                return True
        default_port = 443 if src.scheme == "https" else 80
        # fnOS 网关（nginx /app/ 用 proxy_set_header Host $host）和内置浏览器会
        # 丢掉 Host 端口，而 Origin/Referer 带网关分配的随机端口（https 远程或
        # http 局域网，如 http://10.10.10.3:53892）。仅可信 UDS 网关 + Host 无端口
        # 时按主机名放行；不同主机名、TCP 直连仍严格执行主机+端口一致。
        if dst.port is None and is_unix_gateway_scope(scope):
            # 仅当 Origin/Referer 互相一致（不出现互相矛盾的来源）时按主机名放行；
            # 不同主机名、TCP 直连、来源冲突仍严格执行主机+端口一致。
            if referer:
                ref = urlsplit(referer)
                if (ref.scheme.lower(), (ref.hostname or '').lower(), ref.port) != (
                        src.scheme.lower(), src.hostname.lower(), src.port):
                    return False
            return src.hostname.lower() == dst.hostname.lower()
        return (src.hostname.lower(), src.port or default_port) == (dst.hostname.lower(), dst.port or default_port)
    except ValueError:
        return False


async def require_auth(
    request: Request,
    authorization: str = Header(default=""),
    x_auth_token: str = Header(default=""),
) -> None:
    """写请求只认令牌/可信网关，管理写另需管理员；不接受 URL query 令牌。"""
    if request.method.upper() in WRITE_METHODS and not same_origin_ok(request.scope):
        raise HTTPException(403, detail={"code": "cross_site_forbidden", "message": "跨站请求被拒绝"})
    if token_matches(provided_token(request), get_token()):
        return
    if is_gateway_authenticated(request):
        if is_admin_write(request) and not is_gateway_admin(request):
            raise HTTPException(403, detail={"code": "admin_required", "message": "此操作需要管理员身份"})
        return
    if is_same_origin_ui(request):
        return
    raise HTTPException(401, detail="访问令牌无效" if provided_token(request) else "缺少访问令牌")
