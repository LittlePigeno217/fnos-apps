"""
图片代理。

图床都校验 Referer，浏览器直连会 403。本模块带正确的 Referer 去取图，
并做 host 白名单防 SSRF。

Referer 映射表照抄原插件 imgproxy.py（实测数据，勿改）。
"""

from contextlib import contextmanager
from ..core.site_budget import (is_javdb_host, acquire_javdb, report_javdb,
                                BudgetBlocked, Priority, request_denial)
from ..core import offline_cache
import hashlib
import http.client
import ipaddress
import logging
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import cache as _cache_svc

logger = logging.getLogger(__name__)

#: 回源并发上限（照原插件 v1.1.5 默认值 8）。
#:
#: 为什么是 8：详情页一次开 30~40 张图，但真正需要同时拉的不必这么多 ——
#: 图床单连接就要几百毫秒到几秒，8 个并发足够跑满带宽，
#: 再多只会把 uvicorn 的线程池占满，拖慢其它接口。
UPSTREAM_CONCURRENCY = 8

#: 排队最长等待秒数。超过就放弃（返回 None，前端走占位图），
#: 避免请求无限堆积把服务拖死。
UPSTREAM_WAIT = 20.0

#: 全局回源闸门。线程池里的 fetch 是同步阻塞的，用 BoundedSemaphore 最直接。
_upstream_sem = threading.BoundedSemaphore(UPSTREAM_CONCURRENCY)

#: 精确匹配的图床域
#:
#: ⚠️ 2026-12-16 P2-3 加固：`_allowed` 改成「标签边界」匹配 ——
#:   host 必须**精确等于**白名单项，或以 "." + 白名单项结尾（合法子域）。
#:   原来的 `host.endswith(sfx)` 会把 `evilraw.githubusercontent.com`
#:   也放进来（没有点号边界），等于白名单形同虚设。
ALLOWED_HOSTS = {
    "tp.spfcas.com",
    "tp.mllsh.com",          # JavDB 当前主力图床（2026-12 实测）
    "images.projectjav.com",
    "cf.javfree.me",
    "img.j-cdn.com",
    "raw.githubusercontent.com",
    "cdn.jsdelivr.net",
    "img.m-team.cc",
}

#: 后缀匹配（必须以 . 开头；按点号边界匹配，见 _allowed）
ALLOWED_SUFFIXES = (
    ".jdbstatic.com",
    ".dmm.co.jp",
)

#: 通用域（代码托管 / 通用 CDN）的路径前缀白名单。
#:
#: ⚠️ 2026-12-16 P2-3：这类域名不是图床 —— raw.githubusercontent.com 上
#:   任何 GitHub 仓库的任意文件都能取，jsdelivr 能代理任意 npm/GitHub 包。
#:   只放行「本应用真正会用到」的路径前缀，且路径必须是图片扩展名
#:   （见 _generic_path_ok），其它路径一律拒绝。
#:
#: 本应用内用到这些域的地方：
#:   · raw.githubusercontent.com → 本仓库（LittlePigeno217/fnos-apps）里的图片
#:   · cdn.jsdelivr.net          → 同仓库的 GitHub 镜像 / npm 图片资源
#: 未列出的通用域默认拒绝所有路径（宁可裂一张图，也不给任意文件做代理）。
GENERIC_HOST_PATH_PREFIXES: Dict[str, Tuple[str, ...]] = {
    "raw.githubusercontent.com": ("/LittlePigeno217/fnos-apps/",),
    "cdn.jsdelivr.net": ("/gh/LittlePigeno217/fnos-apps", "/npm/"),
}

#: 通用域只允许取这些扩展名的文件（图片代理只该代理图片）
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".svg")

#: 各图床要带的 Referer（空串 = 不发 Referer 头）
REFERERS: Dict[str, str] = {
    "tp.spfcas.com": "https://javdb.com/",
    "images.projectjav.com": "https://projectjav.com/",
    "cf.javfree.me": "",
    "img.j-cdn.com": "https://javtxt.net/",
    "raw.githubusercontent.com": "",
    "img.m-team.cc": "https://kp.m-team.cc/",
    "pics.dmm.co.jp": "",
    "awsimgsrc.dmm.co.jp": "",
}

REFERER_SUFFIXES: Dict[str, str] = {
    ".jdbstatic.com": "",
    ".dmm.co.jp": "",
}

DEFAULT_REFERER = "https://javdb.com/"

#: 直连白名单 —— 这些图床**不走代理**。
#:
#: 2026-12-12 事故（第一轮）：一批图片全部加载不出来，全是裂图。
#: 根因：图片代理统一走全局代理，
#: 但 tp.mllsh.com 是国内 CDN（电信/联通节点 58.20.x / 60.13.x），
#: 走境外代理反而极慢 —— 实测 8-10 秒只吐 0~16KB 就断流，
#: 直连 0.2-0.6 秒拿完整 156KB。
#:
#: 2026-12-12 事故（第二轮）：发现页修好了，但**广场页还是不出图**。
#: 广场封面 host 分布：dmm 系占 60%（awsimgsrc 63 次 + pics 54 次），
#: 而这批 dmm 域名同样不该走代理：
#:     pics.dmm.co.jp      直连 0.74s / 181KB   代理 12s 超时 / 0 字节
#:     awsimgsrc.dmm.co.jp 直连 0.40s           代理 0.27s（这个两边都行）
#: 所以 dmm 也要加进直连白名单。
#:
#: 判断依据（实测）：
#:   直连快 → 国内 CDN、dmm（日本，走代理反而绕远）
#:   必须代理 → projectjav / javfree / m-team（直连 Connection reset）
DIRECT_HOSTS = {
    "tp.mllsh.com",          # 国内 CDN，直连最快
    "tp.spfcas.com",         # 同上，JavDB 备用图床
    "img.j-cdn.com",         # 国内 CDN
}

#: 直连域名后缀 —— dmm 系列（日本站点，直连比绕代理快得多）
#:
#: ⚠️ 2026-12-18：`.jdbstatic.com` 从这里移除。
#: 之前按「国内图床直连快」把它设为直连，但真机复测已反向：
#: 同一批 JavDB 封面直连 12 秒超时且只传一半，走代理 0.3-0.8 秒拿完整图。
#: 现在它走「代理优先、失败回落直连」（见 _fetch_uncached 末尾的兜底）。
DIRECT_SUFFIXES = (
    ".dmm.co.jp",            # pics.dmm.co.jp / awsimgsrc.dmm.co.jp 等
)


def should_direct(host: str) -> bool:
    """这个图床是否应该直连（不走代理）。"""
    if host in DIRECT_HOSTS:
        return True
    return any(host.endswith(sfx) for sfx in DIRECT_SUFFIXES)


UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

TIMEOUT = 20
MAX_BYTES = 12 * 1024 * 1024

# ---------------------------------------------------------------
# 回源限速（照原插件 v1.1.5 的「每 IP 限速」，但做成全局令牌桶）
# ---------------------------------------------------------------
# 为什么需要：一页 40 张卡片同时打开，浏览器会并发拉 40 张图。
# 图床看到同一 IP 短时间几十个请求，轻则限流、重则封 IP。
# 原插件按 IP 限速 20 次/秒（突发 = 速率 × 6 秒）。
#
# 我们**不做按 IP 分桶**：这个服务只有本人用，按 IP 分桶没有意义，
# 全局令牌桶更简单也够用。真正保护图床的是「每秒最多发几个请求」。
RATE_LIMIT_PER_SEC = 20.0
RATE_BURST = RATE_LIMIT_PER_SEC * 6      # 120 个突发额度

#: 令牌桶状态（tokens, last_ts）
_bucket = [RATE_BURST, 0.0]
_bucket_lock = threading.Lock()


def _take_token() -> float:
    """
    取一个令牌；不够就返回需要等待的秒数（0 = 拿到了）。

    标准令牌桶：按经过时间补 token，上限 RATE_BURST。
    """
    with _bucket_lock:
        now = time.monotonic()
        if _bucket[1] == 0.0:
            _bucket[1] = now
        elapsed = now - _bucket[1]
        _bucket[1] = now
        _bucket[0] = min(RATE_BURST, _bucket[0] + elapsed * RATE_LIMIT_PER_SEC)
        if _bucket[0] >= 1.0:
            _bucket[0] -= 1.0
            return 0.0
        return (1.0 - _bucket[0]) / RATE_LIMIT_PER_SEC

# ---------------------------------------------------------------
# 按 HTTP 状态码分档重试（照原插件 v1.1.8）
# ---------------------------------------------------------------
# 原插件实测：图床在 TLS 握手阶段**高比例瞬断**，一次失败就永久失败
# 会让缓存里留下「这张图永远坏」的记录。
#
#   502 / 503 / 504  网关抖动  → 值得重试（1.0s 后）
#   429              限流      → 必须退避久一点（2.0s），否则越重试越封
#   403              Referer/防盗链 → 不重试，重试也一样
#   404              图真没了  → 不重试
_RETRY_STATUS = {
    429: 2.0,
    500: 1.0,
    502: 1.0,
    503: 1.0,
    504: 1.0,
}


# 内存缓存（图片小，放内存；重启失效没关系）
_cache: Dict[str, Tuple[bytes, str, float]] = {}
_lock = threading.Lock()
TTL = 86400  # 24 小时
MAX_ITEMS = 800


#: 值得重试的瞬时错误（对端掐连接 / 连接被重置）。
#:
#: ⚠️ 读超时**不在此列**：图床慢起来没上限，重试只会让图片请求堆积，
#:   反而拖垮整页首屏。超时就让它裂一张图，比整页转圈好。
_RETRYABLE_NAMES = (
    "ConnectionResetError",
    "ConnectionAbortedError",
    "ConnectionError",
    "RemoteDisconnected",
    "IncompleteRead",
    "BadStatusLine",
)


def _retryable(exc: BaseException) -> bool:
    """判断异常是否值得重试一次。"""
    name = type(exc).__name__
    if name in _RETRYABLE_NAMES:
        return True
    # socket.timeout / TimeoutError 明确不重试
    if isinstance(exc, (TimeoutError,)):
        return False
    # urllib 把对端断开包成 URLError(reason=ConnectionResetError)
    reason = getattr(exc, "reason", None)
    if reason is not None and type(reason).__name__ in _RETRYABLE_NAMES:
        return True
    return False


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def _host_matches(host: str, item: str) -> bool:
    """
    标签边界匹配：host 精确等于白名单项，或是它的合法子域。

    ⚠️ 2026-12-16 P2-3：不能用裸 `endswith` ——
       `evilraw.githubusercontent.com`.endswith("raw.githubusercontent.com")
       为真，白名单就被绕过了。子域必须带点号边界：
       `x.raw.githubusercontent.com` 匹配，`evilraw...` 不匹配。
    """
    if not host or not item:
        return False
    item = item.lower().lstrip(".").rstrip(".")
    return host == item or host.endswith("." + item)


def _resolve_rejects(host: str) -> bool:
    """P2-3 DNS rebinding 防护：域名解析出的 IP 若全是私网/环回/链路本地则拒绝。

    只对「非字面 IP 的域名」解析校验 —— 字面 IP（如测试用的 127.0.0.1，
    或白名单里显式的内网地址）没有 DNS 环节，交回原有白名单判定，
    否则会把本地 SSRF 单测和合法内网图床全部拦死。

    解析失败/拿不到地址时不拦（让后续 urllib 自己报错），避免 DNS 抖动
    造成正常图片裂图。取「全部地址都不可路由」才拒，防止 DNS 轮询里
    混入一个公网 IP 却被误杀。
    """
    import ipaddress as _ip
    try:
        _ip.ip_address(host)  # 字面 IP：跳过 DNS 校验
        return False
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    addrs = {info[4][0] for info in infos if info and info[4]}
    if not addrs:
        return False
    try:
        return all(
            _ip.ip_address(a).is_private
            or _ip.ip_address(a).is_loopback
            or _ip.ip_address(a).is_link_local
            or _ip.ip_address(a).is_reserved
            or _ip.ip_address(a).is_multicast
            for a in addrs
        )
    except ValueError:
        return False


def _host_allowed(host: str) -> bool:
    """host 是否在白名单内（只判域名，不判路径）。"""
    if not host:
        return False
    if is_javdb_host(host):
        return True
    if any(_host_matches(host, item) for item in ALLOWED_HOSTS):
        return True
    return any(_host_matches(host, sfx) for sfx in ALLOWED_SUFFIXES)


def _generic_prefixes(host: str) -> Optional[Tuple[str, ...]]:
    """通用域对应的路径前缀白名单；不是通用域返回 None。"""
    for generic, prefixes in GENERIC_HOST_PATH_PREFIXES.items():
        if _host_matches(host, generic):
            return prefixes
    return None


def _generic_path_ok(host: str, path: str) -> bool:
    """
    通用域只允许已知路径前缀 + 图片扩展名。

    raw.githubusercontent.com / cdn.jsdelivr.net 是代码托管/CDN，
    任意仓库任意文件都能取；不限制路径等于给任意文本文件做匿名代理。
    """
    prefixes = _generic_prefixes(host)
    if prefixes is None:
        return True
    p = urllib.parse.unquote(path or "")
    if not p.startswith("/"):
        return False
    # 先做一次 ../ 规范化，防止 /LittlePigeno217/fnos-apps/../.. 绕过前缀
    p = urllib.parse.urljoin("/", p)
    if not p.startswith("/"):
        return False
    if not p.startswith(prefixes):
        return False
    return p.lower().endswith(_IMAGE_EXTS)


def _allowed(host: str) -> bool:
    """兼容旧调用：只判域名白名单。"""
    return _host_allowed(host)


def is_allowed(url: str) -> bool:
    """
    公开白名单判定（给其他模块用，如 PT 广场筛封面、长图代理）。

    传完整 URL：域名过白名单，通用域还要过路径前缀 + 图片扩展名。
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except Exception:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if not _host_allowed(host):
        return False
    if is_javdb_host(host) and not parts.path.lower().endswith(_IMAGE_EXTS):
        return False
    return _generic_path_ok(host, parts.path)


def _referer_for(host: str) -> str:
    if host in REFERERS:
        return REFERERS[host]
    for sfx, ref in REFERER_SUFFIXES.items():
        if host.endswith(sfx):
            return ref
    return DEFAULT_REFERER


def _cache_key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> Optional[Tuple[bytes, str]]:
    with _lock:
        item = _cache.get(key)
        if not item:
            return None
        data, ctype, exp = item
        if time.time() > exp:
            _cache.pop(key, None)
            return None
        return data, ctype


def _cache_set(key: str, data: bytes, ctype: str) -> None:
    with _lock:
        if len(_cache) >= MAX_ITEMS:
            # 简单淘汰：清掉最早的四分之一
            for k in list(_cache.keys())[: MAX_ITEMS // 4]:
                _cache.pop(k, None)
        _cache[key] = (data, ctype, time.time() + TTL)


# ---------------------------------------------------------------- 磁盘缓存
#
# ⚠️ 2026-12-15 新增 / 12-15 二次改造（用户要求「命名有规则点」）
# ------------------------------------------------------------
# 第一版用 URL 的 sha1 当文件名，问题是**无法反查** —— 知道番号也找不到图，
# 刮削时没法复用，跟「一张临时缓存」没区别。
#
# 改成按番号分目录，一眼能看出是什么：
#
#   <CACHE_ROOT>/images/SSIS-001/poster.<url短hash>.jpg      封面（3:4 竖版）
#   <CACHE_ROOT>/images/SSIS-001/fanart.<url短hash>.jpg      剧照（样品图第一张）
#   <CACHE_ROOT>/images/SSIS-001/sample-1.<url短hash>.jpg    样品图
#   <CACHE_ROOT>/images/SSIS-001/sample-1-large.<url短hash>.jpg 大图
#   <CACHE_ROOT>/images/SSIS-001/long.<url短hash>.jpg        长缩略图
#   <CACHE_ROOT>/images/SSIS-001/<sha1>.jpg               无番号兜底（演员头像等）
#
# ⚠️ 2026-12-18 P1-4：带 slot 的文件名必须拼 URL 短哈希 ——
#   之前只按 number+slot 命名，同一番号换了源地址（或 poster/thumb 共用一个
#   slot）会直接命中旧文件，24 小时内一直返回错图。短哈希后不同源地址落到
#   不同文件；读取时按全部已知扩展名探测，WebP/PNG/GIF 写入后也能读回。
#
# CACHE_ROOT 默认 /cache（compose 挂到 /vol1/1000/Docker缓存/avhelper-standalone）。
# 放在 Docker 配置目录之外，是为了让它能被单独清理/迁移，
# 且不跟 teaching.db 抢同一个卷的 IO。
#
# 番号从哪来：前端调 /api/img 时带 &number=SSIS-001。
# 没带就退回 sha1 命名 —— 不强求，但带了就能复用。

#: 磁盘缓存 TTL，和内存一致
DISK_TTL = 7 * 86400

#: 单个文件超过这个大小不进磁盘缓存（长图偶尔几 MB，不值得占配额）
DISK_MAX_BYTES = 3 * 1024 * 1024

#: 写盘失败（配额满 / 只读）后安静 5 分钟再试，避免每次请求都报错刷日志
_disk_warn_until = [0.0]

_EXT_BY_CTYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

#: 读取磁盘缓存时按这些扩展名逐个探测（_disk_set 会按真实类型写不同后缀）
_EXT_VALUES = tuple(dict.fromkeys(_EXT_BY_CTYPE.values()))

#: 番号清洗：只留字母数字和连字符，避免路径穿越和非法字符
_RE_NUMBER_SAFE = re.compile(r"[^A-Za-z0-9\-]")


def safe_number(number: str) -> str:
    """
    番号规整成安全的目录名。

    SSIS-001 → SSIS-001        ssis 001 → SSIS-001
    ../../etc/passwd → ETC-PASSWD（危险字符全被清掉，不可能穿越）
    返回空串表示不像番号，调用方应退回 sha1 命名。
    """
    s = str(number or "").strip().upper()
    if not s:
        return ""
    s = _RE_NUMBER_SAFE.sub("-", s.replace("_", "-").replace(" ", "-"))
    s = re.sub(r"-{2,}", "-", s).strip("-")
    # 太短/太长都不像番号
    if not (2 <= len(s) <= 40) or not any(c.isdigit() for c in s):
        return ""
    return s


#: 演员名目录的清洗规则：保留中日韩文、字母数字、连字符
#: （番号只认 ASCII，演员名必须能保留原文 —— 「三上悠亜」不能变成空）
_RE_ACTOR_SAFE = re.compile(r"[^\w\u3000-\u9fff\-]", re.UNICODE)


def safe_actor(name: str) -> str:
    """
    演员名规整成安全的目录名（保留中日韩文）。

    演员名不是番号 —— 不能套 safe_number 的「必须含数字」规则，
    也不该丢掉汉字（「三上悠亜」丢了就不是同一个演员了）。

    安全边界：只留 \\w + 汉字 + 连字符，斜杠点号全被清掉，不可能穿越目录。
    名字本身作为子目录，头像固定叫 avatar.jpg。
    """
    s = str(name or "").strip()
    if not s:
        return ""
    s = _RE_ACTOR_SAFE.sub("_", s)
    s = re.sub(r"_+", "_", s).strip("_-")
    if not (1 <= len(s) <= 40):
        return ""
    return s


def cache_root() -> Optional[Path]:
    """图片缓存根目录（与设置页「缓存目录」配置同源；留空 = data/cache）。不可用返回 None。"""
    try:
        # 统一走 cache service：配置后用它，留空时用 data_root/cache
        root = _cache_svc.configured_root() / "images"
        root.mkdir(parents=True, exist_ok=True)
        return root
    except Exception:
        return None


def _sha1_dir(key: str) -> str:
    """无番号时的兜底目录名：按 sha1 前 2 位分桶，避免单目录文件过多。"""
    return "_" + key[:2]


#: 演员目录前缀（number 参数里用它区分「演员名」和「番号」）
ACTOR_PREFIX = "actor:"


def _disk_tag(key: str) -> str:
    """
    URL 缓存键的短标签（前 8 位）。

    key 正常是 URL 的 sha1 十六进制串；万一调用方传了别的字符串，
    再哈希一次保证仍是稳定的 8 位十六进制，避免文件名里出现非法字符。
    """
    k = str(key or "").strip()
    if not k:
        return ""
    if re.fullmatch(r"[0-9a-fA-F]{40}", k):
        return k[:8].lower()
    return hashlib.sha1(k.encode("utf-8")).hexdigest()[:8]


_VALID_SLOT_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")


def _valid_slot(slot: str) -> bool:
    return bool(slot) and _VALID_SLOT_RE.fullmatch(str(slot)) is not None


def _resolve_target(number: str, slot: str, key: str, ctype: str) -> Optional[Tuple[str, str]]:
    """
    把 (number, slot, key) 解析成 (目录名, 文件名)。返回 None 表示只能走 sha1 兜底。

    规则（⚠️ 2026-12-18 P1-4：slot 文件名拼 URL 短哈希，防止同 slot 不同源串图）：
      番号 SSIS-001 + slot poster  → (SSIS-001, poster.<key8>.jpg)
      演员 actor:三上悠亜 + avatar → (actors/三上悠亜, avatar.<key8>.jpg)
      只有番号没 slot             → (<番号>, <完整sha1>.jpg)（本身就按 URL 区分）
      都没有                      → sha1 分桶
    """
    slot = str(slot or "")
    if slot and not _valid_slot(slot):
        return None
    raw = str(number or "").strip()
    ext = _EXT_BY_CTYPE.get(ctype or "image/jpeg", ".jpg")
    tag = _disk_tag(key)
    suffix = ("." + tag) if tag else ""

    # ---- 演员头像：actors/<名字>/avatar.<key8>.jpg ----
    if raw.lower().startswith(ACTOR_PREFIX):
        nm = safe_actor(raw[len(ACTOR_PREFIX):])
        if not nm:
            return None
        return ("actors/" + nm, (slot or "avatar") + suffix + ext)

    # ---- 番号 ----
    num = safe_number(raw)
    if num:
        if slot:
            return (num, slot + suffix + ext)
        return (num, key + ext)

    return None


def _disk_path(key: str, ctype: str = "", number: str = "", slot: str = "") -> Optional[Path]:
    """
    缓存文件路径。

    :param key:    URL 的 sha1（无番号时的文件名）
    :param ctype:  给了就带对应扩展名；不给则由读取方逐个试
    :param number: 番号（有则用番号做目录名并直接用固定文件名）
    :param slot:   poster / thumb / fanart / long / sample-1 等用途名
    """
    if slot and not _valid_slot(slot):
        return None
    root = cache_root()
    if root is None:
        return None
    hit = _resolve_target(number, slot, key, ctype)
    if hit:
        return root / hit[0] / hit[1]
    sub = root / _sha1_dir(key)
    if re.fullmatch(r"[A-Za-z0-9\-]+", key or ""):
        return sub / (key + _EXT_BY_CTYPE.get(ctype or "image/jpeg", ".jpg"))
    return None


def _disk_candidates(root: Path, key: str, number: str = "", slot: str = ""):
    """
    依次产出 (候选文件路径, 扩展名)。

    番号/演员目录模式下按 _EXT_BY_CTYPE 的全部扩展名探测 ——
    之前固定拼 .jpg，图床返回 WebP/PNG/GIF 时 _disk_set 写进了 .webp，
    _disk_get 却只找 .jpg，写进去的图永远读不回来。
    没番号时退回 sha1 分桶，规则相同。
    """
    if slot and not _valid_slot(slot):
        return
    hit = _resolve_target(number, slot, key, "image/jpeg")
    if hit:
        d, fname = hit
        base = fname[:-len(".jpg")] if fname.endswith(".jpg") else fname
        for ext in _EXT_VALUES:
            yield root / d / (base + ext), ext
        return

    sub = root / _sha1_dir(key)
    if not sub.is_dir():
        return
    for ext in _EXT_VALUES:
        yield sub / (key + ext), ext


def _disk_get(key: str, number: str = "", slot: str = "") -> Optional[Tuple[bytes, str]]:
    """
    读磁盘缓存。命中返回 (data, ctype)，否则 None。

    过期判断用 mtime：超过 DISK_TTL 就当没命中（文件不在这里删，
    交给 cache.py 的过期清理统一处理，避免两个模块抢着删文件）。

    ⚠️ 2026-12-15：解析规则统一交给 _resolve_target，
       这样番号目录、演员目录、sha1 兜底三种情况只有一份逻辑。
    ⚠️ 2026-12-18 P1-4：按全部已知扩展名探测，非 JPEG 也能读回。
    """
    root = cache_root()
    if root is None:
        return None
    now = time.time()

    for f, _ext in _disk_candidates(root, key, number, slot):
        try:
            st = f.stat()
        except OSError:
            continue
        if not f.is_file() or st.st_size <= 0 or st.st_size > DISK_MAX_BYTES:
            continue
        if now - st.st_mtime > DISK_TTL:
            continue
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if data:
            mt = media_type(data)
            return data, mt if mt != "application/octet-stream" else "image/jpeg"
    return None


def etag_for(url: str, number: str = "", slot: str = "") -> str:
    """
    图片的 ETag：由 URL + 番号 + slot + 磁盘缓存写入状态（大小/mtime）算出来。

    ⚠️ 2026-12-18 P1-4：之前只按 URL 算 ETag ——
      · 同一源地址被 poster/thumb 两个 slot 使用时 ETag 撞在一起；
      · 同一 URL 的缓存换图/重新取图后 ETag 不变，浏览器带旧 If-None-Match
        永远收到 304，拿不到新图（超过 max-age 也一样）。
    把 number/slot 和缓存文件写入状态一起算进去，缓存内容一变 ETag 就变。
    过期缓存（超过 DISK_TTL）不参与计算，避免 304 把过期副本继续续命。
    """
    key = _cache_key(url)
    state = ""
    try:
        root = cache_root()
    except Exception:
        root = None
    if root is not None:
        now = time.time()
        for f, ext in _disk_candidates(root, key, number, slot):
            try:
                st = f.stat()
            except OSError:
                continue
            if now - st.st_mtime > DISK_TTL:
                continue
            state = f"{ext}:{st.st_size}:{st.st_mtime_ns}"
            break
    raw = f"{url}\n{number}\n{slot}\n{state}"
    return '"' + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16] + '"'


#: 缓存目录/文件的属主（PUID:PGID，和 compose 保持一致）
_CACHE_UID = 1000
_CACHE_GID = 1001


def _fix_mode(path: Path) -> None:
    """
    把缓存目录/文件改成可读可共享的权限。

    ⚠️ 为什么需要：容器以 root 跑，mkdir 出来是 0755 root:root ——
       宿主机上普通用户（uid 1000）读不了，将来改成非 root 运行也写不进。
       这里统一 chown 到 PUID:PGID + 0644/0755，和媒体库那边的做法一致。

       失败不抛异常（缓存不是关键路径，权限修不了也不能让图片请求失败）。
    """
    try:
        root = cache_root()
        if root is None:
            return
        base = root.resolve()
        target = path.resolve(strict=False)
        parent = target.parent.resolve(strict=False)
        if target != base and base not in target.parents:
            return
        if parent != base and base not in parent.parents:
            return
    except Exception:
        return
    try:
        os.chown(parent, _CACHE_UID, _CACHE_GID)
    except Exception:
        pass
    try:
        os.chmod(parent, 0o755)
    except Exception:
        pass
    try:
        os.chown(target, _CACHE_UID, _CACHE_GID)
        os.chmod(target, 0o644)
    except Exception:
        pass


def _disk_set(key: str, data: bytes, ctype: str, number: str = "", slot: str = "") -> None:
    """写磁盘缓存。失败只记一次日志，不影响请求。"""
    if not data or len(data) > DISK_MAX_BYTES:
        return
    if time.time() < _disk_warn_until[0]:
        return
    target = _disk_path(key, ctype, number, slot)
    if target is None:
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再 rename：避免并发读到写了一半的图（裂图）
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(target)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        # 同一 URL 的旧文件可能是另一种扩展名（图床改了返回格式）：
        # 删掉兄弟扩展名，避免读取时按探测顺序撞回旧图。
        try:
            for ext in _EXT_VALUES:
                if ext == target.suffix.lower():
                    continue
                alt = target.with_suffix(ext)
                try:
                    alt.unlink()
                except OSError:
                    pass
        except Exception:
            pass
        _fix_mode(target)
    except Exception:
        _disk_warn_until[0] = time.time() + 300
        logger.warning("图片磁盘缓存写入失败（5 分钟内不再重试）", exc_info=True)

class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """重定向白名单校验（防 SSRF 绕过）。

    为什么需要：urllib 默认会自动跟随 3xx。fetch() 开头只校验了**原始 URL**
    的 host，白名单图床一旦返回 302 到 http://127.0.0.1:... /
    http://169.254.169.254/... 或任意内网地址，就能绕过白名单打到本机/内网。

    这里在跟随前校验跳转目标：scheme 只允许 http/https，host 必须在白名单内。
    不合法时抛 HTTPError(403)，由 fetch 的 HTTPError 分支捕获 ——
    不重试、不读 body，返回可读错误。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = (urllib.parse.urlsplit(newurl).scheme or "").lower()
        if scheme not in ("http", "https"):
            self._reject(newurl, msg, "redirect scheme not allowed", headers, fp)
        # P2-3：逐跳按完整 URL 校验 —— 相对跳转先拼成绝对地址。
        # 通用域（raw.githubusercontent.com）的跨路径跳转也要过路径前缀。
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        if is_javdb_host(_host_of(abs_url)) or is_javdb_host(_host_of(req.full_url)):
            self._reject(newurl, msg, "JavDB 图片跳转需重新排队", headers, fp)
        if not is_allowed(abs_url):
            self._reject(newurl, msg, "redirect URL not allowed", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    @staticmethod
    def _reject(newurl, msg, reason, headers, fp):
        # 不跟随跳转：关掉重定向响应再抛 403，避免连接泄漏
        try:
            if fp is not None:
                fp.close()
        except Exception:
            pass
        raise urllib.error.HTTPError(newurl, 403, reason, headers, None)


def _build_opener(proxy: str = "") -> urllib.request.OpenerDirector:
    """
    构造带白名单重定向校验的 opener。

    传入 _CheckedRedirectHandler 实例后，build_opener 不会再装默认的
    HTTPRedirectHandler（默认处理器遇到同名类型会被跳过）。
    """
    handlers = [_CheckedRedirectHandler()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


_image_flights = {}
_image_cv = threading.Condition()


def fetch(url, proxy='', number='', slot=''):
    key = _cache_key(url)
    neg = offline_cache.load('neg:img:' + key)
    if neg and time.time() < neg.get('expire_at', 0):
        return None, '', neg['error']
    with _image_cv:
        existing = _image_flights.get(key)
        if existing is not None:
            if not _image_cv.wait_for(lambda: 'result' in existing, timeout=UPSTREAM_WAIT):
                return None, '', '图片请求排队中'
            return existing['result']
        flight = {}
        _image_flights[key] = flight
    result = (None, '', '图片请求中断')
    try:
        result = _fetch_single(url, proxy, number, slot)
        if result[2] in ('HTTP 403', 'HTTP 404'):
            ttl = 600 if result[2] == 'HTTP 403' else 86400
            offline_cache.save('neg:img:' + key, dict(error=result[2], expire_at=time.time() + ttl))
        return result
    finally:
        with _image_cv:
            flight['result'] = result
            _image_flights.pop(key, None)
            _image_cv.notify_all()


@contextmanager
def _image_open(opener, req, timeout):
    ticket = None
    if is_javdb_host(_host_of(req.full_url)):
        # 图片拒绝走缓存/占位，不把内部预算拒绝变成页面请求的 429。
        token = request_denial.set(None)
        try:
            ticket = acquire_javdb(priority=Priority.PREFETCH, timeout=0)
        finally:
            request_denial.reset(token)
    status, error = None, ''
    captured = []
    class Response:
        def __init__(self, response):
            self.response = response
            ctype = getattr(response, 'headers', {}).get('Content-Type', '').split(';')[0].strip().lower()
            self.is_text = ctype.startswith('text/') or ctype == 'application/xhtml+xml'
        def __getattr__(self, key):
            return getattr(self.response, key)
        def read(self, *args):
            data = self.response.read(*args)
            if ticket and self.is_text:
                captured.append(data[:8000].decode('utf-8', 'replace'))
            return data
    try:
        with opener.open(req, timeout=timeout) as response:
            status = getattr(response, 'status', 200)
            yield Response(response)
    except urllib.error.HTTPError as e:
        status = e.code
        raise
    except Exception as e:
        error = type(e).__name__
        raise
    finally:
        if ticket:
            report_javdb(ticket, status=status, text=''.join(captured), error=error, source='image')


def _fetch_single(url: str, proxy: str = "", number: str = "", slot: str = "") -> Tuple[Optional[bytes], str, str]:
    """
    取图片。返回 (bytes, content_type, error)。

    安全：host 必须在白名单内（防 SSRF）；重定向的每一跳也校验 host，
    读 body 前再核对最终 host（纵深防御）。

    ⚠️ 2026-12-08 加了并发闸门（照原插件 v1.1.5 的「回源并发上限」）
    ------------------------------------------------------------
    为什么需要：详情页一开就是几十张图同时请求，每个都占一个线程池 worker
    去拉图床。图床慢的时候（3~10 秒）线程池会被占满，
    结果**其它接口全部排队** —— 这是我们之前 502 的同一类问题。

    原插件 v1.1.5 的做法：全局回源并发上限（默认 8），超限直接 429。
    我们改成**阻塞等待**而不是 429：图片不是用户主动操作，
    返回 429 只会让前端显示裂图；等一下再出图体验更好。

    闸门只包住真正的网络请求，缓存命中不占名额。
    """
    if not url:
        return None, "", "缺少 url"

    host = _host_of(url)
    # P2-3：完整 URL 校验 —— 域名白名单 + 通用域路径前缀/图片扩展名。
    # 之前只调 _allowed(host) 纯域名，raw.githubusercontent.com 的任意路径
    # （含非图片文件）都能过，通用域路径白名单形同虚设。
    if not is_allowed(url):
        logger.warning(f"图片 URL 不在白名单（域名或路径不合法）：{url[:80]}")
        return None, "", f"URL 不允许：{host or '(空)'}"
    # P2-3 DNS rebinding：域名解析到私网/环回地址时拒绝（字面 IP 跳过）
    if _resolve_rejects(host):
        logger.warning(f"图片域名解析到内网地址，拒绝：{host}")
        return None, "", f"host 解析到内网地址：{host}"

    key = _cache_key(url)
    hit = _cache_get(key)
    if hit:
        return hit[0], hit[1], ""

    # 内存没有 → 查磁盘（重启后靠这层兜住，不用重新回源）
    disk = _disk_get(key, number=number, slot=slot)
    if disk:
        # 回填内存，下次连磁盘都不用读
        _cache_set(key, disk[0], disk[1])
        return disk[0], disk[1], ""

    return _fetch_uncached(url, host, proxy, key, number=number, slot=slot)


def _acquire_upstream_slot(url: str) -> bool:
    acquired = _upstream_sem.acquire(timeout=UPSTREAM_WAIT)
    if not acquired:
        logger.warning(f"图片回源排队超时（{UPSTREAM_WAIT}s），放弃：{url[:80]}")
    return acquired


def _read_image_body(r) -> bytes:
    headers = getattr(r, 'headers', None) or {}
    declared = None
    raw_len = headers.get('Content-Length')
    if raw_len:
        try:
            declared = int(str(raw_len).strip())
        except (TypeError, ValueError):
            declared = None
    if declared is not None and declared > MAX_BYTES:
        raise ValueError("响应过大")
    data = r.read(MAX_BYTES + 1)
    if len(data) >= MAX_BYTES:
        raise ValueError("响应过大")
    encoding = (headers.get('Content-Encoding') or '').strip().lower()
    if declared is not None and not encoding and len(data) != declared:
        raise ValueError("响应不完整")
    return data


def _fetch_uncached(
    url: str, host: str, proxy: str, key: str,
    number: str = "", slot: str = "",
) -> Tuple[Optional[bytes], str, str]:
    """真正的网络取图（已过白名单 + 已持闸门）。"""
    headers = {
        "User-Agent": UA,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    ref = _referer_for(host)
    if ref:
        headers["Referer"] = ref

    # ---------------------------------------------------------------
    # 代理选择
    # ---------------------------------------------------------------
    # 2026-12-12：国内图床必须直连（详见 DIRECT_HOSTS 注释）。
    # 走代理会 8-10 秒只吐十几 KB 然后断流，超时后整页裂图。
    use_proxy = bool(proxy) and not should_direct(host)
    opener = _build_opener(proxy if use_proxy else "")

    # ---------------------------------------------------------------
    # 重试：瞬时网络错误 + 网关状态码分档退避（照原插件 v1.1.8）
    # ---------------------------------------------------------------
    # ⚠️ 2026-12-07：img.m-team.cc 偶发 ConnectionResetError [Errno 104]
    #   （对端直接掐连接），单次失败就返回 502 会让整页出现裂图。
    #   这类重置是瞬时的，隔一下重试基本能成。
    # ⚠️ 2026-12-15：图床 TLS 握手阶段高比例瞬断（原插件 v1.1.8 实测），
    #   加上 502/503/504 网关抖动、429 限流，都要分档退避重试。
    #   否则一次失败就被当「永久失败」，缓存里留下坏图记录。
    #   注意：读超时不重试 —— 图床慢起来没上限，重试只会让图片请求堆住。
    data = b""
    last_err = ""
    for attempt in (1, 2, 3):
        # 限速：拿不到令牌就等（回源是后台行为，等一下比失败好）
        wait = _take_token()
        if wait > 0:
            time.sleep(wait)
        if not _acquire_upstream_slot(url):
            return None, "", "回源拥塞"
        retry_delay = None
        try:
            req = urllib.request.Request(url, headers=headers)
            with _image_open(opener, req, timeout=TIMEOUT) as r:
                # 纵深校验：读 body 前核对最终 URL（域名 + 路径）。
                # 重定向处理器已逐跳校验，这里再兜一层，防处理器被绕过/替换。
                final_url = r.geturl()
                if not is_allowed(final_url):
                    logger.warning(
                        f"取图最终 URL 不在白名单（疑似重定向绕过）：{final_url[:80]}"
                    )
                    return None, "", f"URL 不允许：{_host_of(final_url) or '(空)'}"
                data = _read_image_body(r)
            last_err = ""
        except BudgetBlocked as e:
            return None, "", e.message
        except urllib.error.HTTPError as e:
            # HTTP 错误：按状态码决定退避多久
            last_err = f"HTTP {e.code}"
            delay = _RETRY_STATUS.get(e.code)
            if delay is not None and attempt < 3:
                logger.info(f"取图 {host} 返回 {e.code}，{delay}s 后重试（第 {attempt} 次）")
                retry_delay = delay
            else:
                logger.warning(f"取图失败 {host}: {last_err}（不重试）")
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt < 3 and _retryable(e):
                logger.info(f"取图重试 {host}: {last_err}（第 {attempt} 次）")
                retry_delay = 0.4 * attempt
            else:
                logger.warning(f"取图失败 {host}: {last_err}")
        finally:
            _upstream_sem.release()
        if retry_delay is not None:
            time.sleep(retry_delay)
            continue
        break

    # ---------------------------------------------------------------
    # 2026-12-12：走代理失败时，回落直连再试一次。
    # ---------------------------------------------------------------
    # 代理抖动/节点故障是常态，而多数图床直连其实通。
    # 原来代理一挂就整页裂图，用户完全看不到图。
    # 现在代理失败 → 直连兜底；直连也失败才放弃。
    if not data and use_proxy:
        logger.info(f"代理取图失败，回落直连 {host}")
        try:
            if not _acquire_upstream_slot(url):
                return None, "", "回源拥塞"
            try:
                direct = _build_opener()
                req = urllib.request.Request(url, headers=headers)
                with _image_open(direct, req, timeout=TIMEOUT) as r:
                    final_url = r.geturl()
                    if not is_allowed(final_url):
                        logger.warning(
                            f"直连兜底最终 URL 不在白名单（疑似重定向绕过）：{final_url[:80]}"
                        )
                        return None, "", f"URL 不允许：{_host_of(final_url) or '(空)'}"
                    data = _read_image_body(r)
            finally:
                _upstream_sem.release()
            last_err = ""
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            data = b""

    if not data:
        return None, "", last_err or "空响应"

    # JavDB 图床返回 XOR 包装：首字节是 key，其余逐字节异或后才是图片
    data = unwrap(data)

    ctype = media_type(data)
    if ctype == "application/octet-stream":
        logger.warning(f"响应不是图片 {host}: {data[:16]!r}")
        return None, "", "响应不是图片"

    _cache_set(key, data, ctype)
    _disk_set(key, data, ctype, number=number, slot=slot)
    return data, ctype, ""


#: 已经是完整图片的魔数
PLAIN_MAGIC = (b"\xff\xd8", b"RIFF", b"\x89PNG\r\n\x1a\n", b"GIF8")


def is_plain_image(data: bytes) -> bool:
    """是否已经是完整图片。RIFF 后必须是 WEBP（排除 WAV/AVI）。"""
    if not data:
        return False
    if data[:4] == b"RIFF":
        return data[8:12] == b"WEBP"
    return any(data.startswith(m) for m in PLAIN_MAGIC)


def unwrap(raw: bytes) -> bytes:
    """还原 JavDB 图床的 XOR 包装：首字节为 key，其余异或。"""
    if is_plain_image(raw):
        return raw
    if len(raw) < 3:
        return raw
    key = raw[0]
    return bytes(b ^ key for b in raw[1:])


def media_type(data: bytes) -> str:
    """按魔数给 Content-Type（长图是 WebP，不能一律报 image/jpeg）。"""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    return "application/octet-stream"


def lookup_cached(url: str, number: str = "", slot: str = "") -> Optional[bytes]:
    """
    只查缓存，不联网。命中返回图片字节，否则 None。

    给刮削流程用：`_download_image` 先调这个，命中就不回源。
    和 fetch() 的区别是**绝不发网络请求** —— 刮削是在后台跑，
    不能因为缓存没命中就阻塞等图床。
    """
    if not url:
        return None
    try:
        key = _cache_key(url)
    except Exception:
        return None

    hit = _cache_get(key)
    if hit:
        return hit[0]

    disk = _disk_get(key, number=number, slot=slot)
    if disk:
        _cache_set(key, disk[0], disk[1])
        return disk[0]
    return None


def store(url: str, data: bytes, ctype: str = "",
          number: str = "", slot: str = "") -> None:
    """
    主动把图片写进缓存（给刮削用）。

    刮削自己下载完的图，顺手存一份到缓存 —— 这样下次浏览器打开
    详情页时直接命中，不用再走代理回源。
    """
    if not url or not data:
        return
    try:
        key = _cache_key(url)
        ct = ctype or media_type(data)
        if ct == "application/octet-stream":
            ct = "image/jpeg"
        _cache_set(key, data, ct)
        _disk_set(key, data, ct, number=number, slot=slot)
    except Exception:
        logger.debug("图片写入缓存失败", exc_info=True)


def stats() -> Dict[str, int]:
    """
    缓存状态。disk_items / disk_bytes 是扫目录得来的 ——
    只在设置页打开时调用，不在图片热路径上，不用缓存。
    """
    with _lock:
        out = {"items": len(_cache), "disk_items": 0, "disk_bytes": 0}
    root = cache_root()
    if root is None:
        return out
    n = 0
    total = 0
    try:
        for f in root.rglob("*"):
            if not f.is_file() or f.suffix == ".tmp":
                continue
            try:
                total += f.stat().st_size
                n += 1
            except OSError:
                continue
    except OSError:
        pass
    out["disk_items"] = n
    out["disk_bytes"] = total
    return out


def clean() -> int:
    """
    清空图片缓存（内存 + 磁盘）。返回清掉的内存条目数。

    ⚠️ 磁盘部分只删 data/images/ 下的文件，且只删本模块写入的扩展名
    （.jpg/.png/.webp/.gif/.tmp）—— data/images 是专用目录，没有别的数据，
    但仍按后缀收口，避免误删将来放进去的其它文件。
    """
    with _lock:
        n = len(_cache)
        _cache.clear()

    root = cache_root()
    if root is not None:
        removed = 0
        try:
            for f in root.rglob("*"):
                if not f.is_file():
                    continue
                if f.suffix.lower() not in (".jpg", ".png", ".webp", ".gif", ".tmp"):
                    continue
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    continue
            if removed:
                logger.info("图片磁盘缓存已清理：%d 个文件", removed)
        except OSError:
            logger.warning("清理图片磁盘缓存失败", exc_info=True)

    return n
