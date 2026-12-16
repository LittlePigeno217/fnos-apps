"""认证依赖。"""

import hmac
import secrets
from pathlib import Path

from fastapi import Header, HTTPException, Request

from . import config

#: fnOS 内置 WebView 调接口时携带的标记头。
#: 配合 Sec-Fetch-Site 同源判定，避免被跨站页面借浏览器发起请求。
UI_HEADER = "x-teaching-ui"
_UI_HEADER_OK = "1"
# 2026-12-16：不再用 Sec-Fetch-Site 二次拦截。
# fnOS 内置 WebView / 飞书内嵌浏览器会把应用内请求标成 cross-site，
# 导致带 UI 头的合法请求被 401；跨站 fetch 带自定义头本来就会触发 CORS
# 预检并被浏览器拦下，这里再拦一次只会误伤。
#: fnOS 网关身份头：非空即代表网关已完成登录校验（与 fnOS 主入口一致）。
GATEWAY_USER_HEADER = "x-trim-userid"


def _token_file() -> Path:
    return config.token_file_path()


def get_token() -> str:
    """
    读取访问令牌。

    来源优先级（2026-12-12 改造，支持 compose 配置令牌）：
        1. 环境变量 AUTH_TOKEN  —— compose 里写死，容器重建也不会变
        2. DATA_DIR/auth_token  —— fnOS 主入口生成；兼容旧的 auth_token.txt

    为什么改：原来只读文件，令牌藏在容器内 /app/data/auth_token.txt，
    重建容器/换机器就得去抠文件。放进 compose 后跟其它配置一样统一管理。

    ⚠️ 环境变量优先，但**不覆盖**磁盘文件。这样从老方式迁移到新方式时，
    旧 token 文件仍在，历史客户端继续可用；两边都配时以 compose 为准。
    """
    env_token = (config.AUTH_TOKEN or "").strip()
    if env_token:
        return env_token

    p = _token_file()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_urlsafe(32))
        p.chmod(0o600)
    return p.read_text().strip()


def is_same_origin_ui(request: Request) -> bool:
    """fnOS 内置 WebView 豁免：仅凭 X-Teaching-UI: 1，不再看 Sec-Fetch-Site。"""
    return (request.headers.get(UI_HEADER) or "").strip() == _UI_HEADER_OK


def is_gateway_authenticated(request: Request) -> bool:
    """fnOS 统一网关已认证：x-trim-userid 非空（与 fnOS 主入口同一判定）。"""
    return bool((request.headers.get(GATEWAY_USER_HEADER) or "").strip())


async def require_auth(
    request: Request,
    authorization: str = Header(default=""),
    x_auth_token: str = Header(default=""),
) -> None:
    """
    校验访问令牌。

    ⚠️ 信任模型说明：本应用只监听本机 Unix socket，所有外部请求都经 fnOS
    统一网关转发；下面的 x-trim-userid / x-teaching-ui 是**平台网关/WebView
    的信任约定**，不是公网可自证的认证手段。不要删除或收紧这两条兼容路径，
    否则 fnOS 网关与设备内 WebView 将无法访问应用。

    接受四种方式：
        Authorization: Bearer <token>
        X-Auth-Token: <token>
        X-Teaching-UI: 1（fnOS 内置 WebView / 内嵌浏览器）
        x-trim-userid 非空（fnOS 统一网关已登录）

    ⚠️ 2026-12-16：不再接受 `?token=` query 传参。
        query 里的令牌会进浏览器历史、反代访问日志和 Referer，
        而且本应用前端只走 Bearer / UI 头 / 网关头，没有依赖它。
    """
    if is_gateway_authenticated(request) or is_same_origin_ui(request):
        return

    expected = get_token()

    got = ""
    if authorization.lower().startswith("bearer "):
        got = authorization[7:].strip()
    elif x_auth_token:
        got = x_auth_token.strip()

    if not got:
        raise HTTPException(status_code=401, detail="缺少访问令牌")
    if not hmac.compare_digest(got, expected):
        raise HTTPException(status_code=401, detail="访问令牌无效")
