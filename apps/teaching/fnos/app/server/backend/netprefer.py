"""
强制出站连接优先使用 IPv4。

## 为什么需要

这台 NAS 所在网络拿到的 AAAA 记录能解析但并不通（或者说通了也被
Cloudflare 判定为异常来源）。实测同一个请求：

    kp.m-team.cc  →  IPv6 2606:4700:20::681a:bfb  →  403 Forbidden
    api.m-team.cc →  IPv4 104.26.10.251           →  200 OK

而 MP 容器解析到的是 IPv4（104.17.96.9），所以它一直正常。
本服务默认优先 AAAA，于是所有对外请求都撞在 IPv6 上。

同类问题在本机历史上出现过（pip/pypi 仅 IPv6 不通 → 直连挂起）。

## 做法

monkey patch `socket.getaddrinfo`，当 family 未显式指定时强制 AF_INET；
解析不到 A 记录时**回退**到原始调用，避免把只有 IPv6 的站点也弄坏。

必须在任何网络请求发生之前 import（main.py 顶部第一件事）。
"""

import socket

_orig_getaddrinfo = socket.getaddrinfo
_installed = False


def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
    """family 未指定时只查 A 记录；查不到再退回原始行为。"""
    if family in (0, socket.AF_UNSPEC):
        try:
            res = _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
            if res:
                return res
        except (socket.gaierror, OSError):
            pass
        # 没有 A 记录（纯 IPv6 站点）→ 用原始调用
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    return _orig_getaddrinfo(host, port, family, type, proto, flags)


def install() -> bool:
    """安装 patch。重复调用幂等。返回是否首次安装。"""
    global _installed
    if _installed:
        return False
    socket.getaddrinfo = _ipv4_first
    _installed = True
    return True


def uninstall() -> None:
    """还原（测试用）。"""
    global _installed
    if _installed:
        socket.getaddrinfo = _orig_getaddrinfo
        _installed = False
