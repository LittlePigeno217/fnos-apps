"""
qBittorrent WebUI API 客户端。

标准 WebUI API，无外部依赖。
"""

import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# 下载种子文件时的请求头。
#
# 2026-12-04 真机实测：
# M-Team 的 dlv2 会按 Accept 头判断客户端类型。只带 `Accept: */*` 或
# 带 Referer 都会 302 到 google.com；必须声明接受 torrent 类型才返回真文件。
# 原插件用的就是下面这两个头，实测 3.6s 拿到 96330 字节真种子。
TORRENT_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/x-bittorrent, application/octet-stream, */*",
}


# ---------------------------------------------------------------------------
# 种子文件校验
# ---------------------------------------------------------------------------


def parse_bencode(data: bytes, _depth: int = 0):
    """
    极简 bencode 解析器（只解析够校验 torrent 的部分）。

    ⚠️ 2026-12-08 为什么不装 bencode 库：
      只需要「确认这是一份结构合法的 torrent」，不需要完整读写。
      为这个装依赖不值得（多一个包、多一处升级风险）。
      这里解析到能取出 announce / info 就够了，遇错抛异常。

    参考 MP 的做法：它用 get_fileinfo_from_torrent_content 完整解析，
    解析失败就拒绝，绝不把 HTML 当种子推给下载器。
    """
    if _depth > 32:
        raise ValueError("bencode 嵌套过深")

    if not data:
        raise ValueError("空数据")

    ch = data[0:1]

    # 整数 i123e
    if ch == b"i":
        end = data.find(b"e")
        if end < 0:
            raise ValueError("整数未闭合")
        int(data[1:end])  # 非法整数会抛 ValueError
        return int(data[1:end]), data[end + 1 :]

    # 列表 l...e
    if ch == b"l":
        out = []
        rest = data[1:]
        while True:
            if not rest:
                raise ValueError("列表未闭合")
            if rest[0:1] == b"e":
                return out, rest[1:]
            item, rest = parse_bencode(rest, _depth + 1)
            out.append(item)

    # 字典 d...e
    if ch == b"d":
        out = {}
        rest = data[1:]
        while True:
            if not rest:
                raise ValueError("字典未闭合")
            if rest[0:1] == b"e":
                return out, rest[1:]
            key, rest = parse_bencode(rest, _depth + 1)
            val, rest = parse_bencode(rest, _depth + 1)
            if isinstance(key, bytes):
                out[key] = val

    # 字节串 <len>:<data>
    if ch.isdigit():
        colon = data.find(b":")
        if colon < 0:
            raise ValueError("字符串长度未闭合")
        length = int(data[:colon])
        start = colon + 1
        end = start + length
        if len(data) < end:
            raise ValueError("字符串长度超出数据")
        return data[start:end], data[end:]

    raise ValueError(f"非法 bencode 起始字节 {ch!r}")


def validate_torrent(data: bytes) -> Tuple[bool, str]:
    """
    校验字节内容是不是一份可用的 .torrent。

    返回 (是否合法, 错误说明)。

    ⚠️ 2026-12-08 为什么必须校验（对照 MP 的做法）：
      原来只判断 `data.startswith(b"d")` —— 只要首字节是 d 就当真种子。
      但站点的错误页、反爬 HTML、限流 JSON 都可能以 d 开头
      （如 "<!DOCTYPE html>" 不会，但 "download failed" 这类文本会）。
      更常见的是：站点返回 200 + HTML 确认页，首字节是 "<"，
      被 `startswith(b"d")` 挡掉了，但报错文案是「不是 torrent 文件」，
      用户完全不知道发生了什么。

      正确做法（MP 同款）：解析 bencode 结构，确认有 announce 和 info，
      解析失败就明确拒绝。绝不把垃圾数据推给 qB —— 推过去 qB 会静默失败，
      用户以为下载成功了，实际任务列表里啥都没有。
    """
    if not data:
        return False, "种子内容为空"

    # 快速排除：HTML / JSON 错误页
    head = data[:200].lstrip()
    if head[:1] in (b"<", b"{", b"["):
        text = data[:300].decode("utf-8", "replace").strip()
        if head[:1] == b"<":
            return False, f"站点返回 HTML 页面（可能是确认页或错误页）：{text[:120]}"
        return False, f"站点返回 JSON 错误：{text[:200]}"

    try:
        obj, rest = parse_bencode(data)
    except Exception as e:
        return False, f"bencode 解析失败（不是合法种子）：{e}"

    if not isinstance(obj, dict):
        return False, "种子顶层不是字典"

    # info 是必须的，announce 允许缺失（磁力兼容种子可能没有）
    info = obj.get(b"info")
    if not isinstance(info, dict):
        return False, "种子缺少 info 段"

    # info 里至少要有 name 和 pieces 之一，否则大概率是残缺文件
    if not (info.get(b"name") or info.get(b"pieces")):
        return False, "种子 info 段缺少 name/pieces"

    return True, ""


#: 带短时凭证的下载链接特征。
#:
#: ⚠️ 2026-12-08 为什么判断这个（MP 的 is_expiring_download_url 同款思路）：
#:   M-Team 的 dlv2 链接带 sign + t（过期时间戳）+ tid。
#:   这种链接**重试没有任何意义** —— 签名是绑定的，重试只会：
#:     ① 多消耗一次站点额度（M-Team 同种子每天限 10 次）
#:     ② 让用户多等一轮超时
#:   而普通直链（无签名参数）重试是合理的（可能只是网络抖动）。
_EXPIRING_URL_HINTS = (
    "sign=",
    "&t=",
    "?t=",
    "token=",
    "expire",
    "expires=",
    "auth_key=",
    "download.php?id=",  # NexusPHP 系站的短时链接
)


def is_expiring_url(url: str) -> bool:
    """判断下载链接是否带短时凭证（重试无意义）。"""
    low = str(url or "").lower()
    return any(h in low for h in _EXPIRING_URL_HINTS)


# ---------------------------------------------------------------------------
# 种子字节缓存
# ---------------------------------------------------------------------------

#: torrent 缓存：md5(url) -> (bytes, 过期时间戳)
#:
#: ⚠️ 2026-12-08 为什么加（MP 同款）：
#:   同一颗种子在短时间内可能被请求多次：
#:     · 推送队列自动重试
#:     · 用户连点两下「下载」
#:     · 多个下载器并发
#:   每次都重新换票 + 取种，会白白消耗站点额度（M-Team 同种子每天 10 次）。
#:   缓存后这些场景只消耗 1 次额度。
#:
#: 注意：dlv2 链接每次换票都会变（sign 不同），所以换票后的缓存命中率不高。
#: 真正命中的是「同一 URL 被重复请求」的场景 —— 这恰好就是重试和连点。
_TORRENT_CACHE: Dict[str, Tuple[bytes, float]] = {}
_TORRENT_CACHE_LOCK = threading.Lock()
_TORRENT_CACHE_TTL = 600  # 10 分钟
_TORRENT_CACHE_MAX = 64


def _cache_key_of(url: str) -> str:
    return hashlib.md5(str(url).encode("utf-8")).hexdigest()


def _cache_get(url: str) -> Optional[bytes]:
    key = _cache_key_of(url)
    with _TORRENT_CACHE_LOCK:
        hit = _TORRENT_CACHE.get(key)
        if not hit:
            return None
        data, expire_at = hit
        if time.time() > expire_at:
            _TORRENT_CACHE.pop(key, None)
            return None
        return data


def _cache_set(url: str, data: bytes) -> None:
    key = _cache_key_of(url)
    with _TORRENT_CACHE_LOCK:
        if len(_TORRENT_CACHE) >= _TORRENT_CACHE_MAX:
            # 简单淘汰：清掉最早过期的一批
            now = time.time()
            dead = [k for k, (_, exp) in _TORRENT_CACHE.items() if exp < now]
            for k in dead:
                _TORRENT_CACHE.pop(k, None)
            # 还是满就丢一半（按插入顺序，dict 保序）
            if len(_TORRENT_CACHE) >= _TORRENT_CACHE_MAX:
                for k in list(_TORRENT_CACHE)[: _TORRENT_CACHE_MAX // 2]:
                    _TORRENT_CACHE.pop(k, None)
        _TORRENT_CACHE[key] = (data, time.time() + _TORRENT_CACHE_TTL)


class QBClient:
    """qBittorrent WebUI API 客户端。"""

    def __init__(
        self,
        host: str,
        username: str = "",
        password: str = "",
        timeout: int = 30,
    ):
        self.host = host.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self._cookie = ""
        self._opener = urllib.request.build_opener()

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.host}/api/v2/{path.lstrip('/')}"

    def _req(
        self,
        path: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        data: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        raw: bool = False,
    ) -> Tuple[Any, str]:
        """发请求。返回 (响应, error)。"""
        url = self._url(path)
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        h = {
            "User-Agent": UA,
            "Referer": self.host,
        }
        if self._cookie:
            h["Cookie"] = self._cookie
        if headers:
            h.update(headers)

        req = urllib.request.Request(url, data=data, headers=h, method=method)

        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                # 抓 Set-Cookie
                sc = resp.headers.get("Set-Cookie")
                if sc:
                    self._cookie = sc.split(";")[0]
                body = resp.read()
                if raw:
                    return body, ""
                text = body.decode("utf-8", "replace")
                if not text.strip():
                    return {}, ""
                try:
                    return json.loads(text), ""
                except json.JSONDecodeError:
                    return text, ""
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            return None, f"HTTP {e.code} {detail}".strip()
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    def login(self) -> Tuple[bool, str]:
        """登录，成功后 cookie 保存在实例里。"""
        if not self.username:
            return True, "无账号，跳过登录"
        data = urllib.parse.urlencode(
            {"username": self.username, "password": self.password}
        ).encode()
        res, err = self._req(
            "auth/login",
            method="POST",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if err:
            return False, f"登录失败：{err}"
        if isinstance(res, str) and "Fails" in res:
            return False, "登录失败：账号或密码错误"
        return True, "登录成功"

    # ------------------------------------------------------------------
    # 业务接口
    # ------------------------------------------------------------------

    def version(self) -> Tuple[str, str]:
        """取版本，用于连通性测试。"""
        res, err = self._req("app/version")
        if err:
            return "", err
        return str(res).strip().strip('"'), ""

    def categories(self) -> Tuple[Dict[str, Any], str]:
        """取分类列表。"""
        res, err = self._req("torrents/categories")
        if err:
            return {}, err
        return res or {}, ""

    def create_category(self, name: str, save_path: str = "") -> Tuple[bool, str]:
        """创建分类（不存在时）。"""
        params = {"category": name}
        if save_path:
            params["savePath"] = save_path
        res, err = self._req(
            "torrents/createCategory", method="POST", params=params
        )
        if err:
            # 409 = 已存在，视为成功
            if "409" in err:
                return True, "分类已存在"
            return False, err
        return True, ""

    def add_torrent(
        self,
        torrent_bytes: bytes,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
        tags: str = "",
    ) -> Tuple[bool, str]:
        """
        添加种子。torrent_bytes 是 .torrent 文件内容。

        返回 (ok, error)。
        """
        boundary = "----HermesBoundary7MA4YWxkTrZu0gW"
        parts: List[bytes] = []

        def field(name: str, value: str):
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )

        if save_path:
            field("savepath", save_path)
        if category:
            field("category", category)
        if tags:
            field("tags", tags)
        field("paused", "true" if paused else "false")

        # 文件部分
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="torrents"; '
                f'filename="upload.torrent"\r\n'
                f"Content-Type: application/x-bittorrent\r\n\r\n"
            ).encode()
            + torrent_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)

        res, err = self._req(
            "torrents/add",
            method="POST",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        if err:
            return False, err
        # qB 成功返回 "Ok."，重复种子返回 "Fails."
        text = str(res)
        if "Fails" in text:
            return False, "qB 拒绝：种子可能已存在或格式错误"
        return True, ""

    def add_torrent_url(
        self,
        url: str,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
        tags: str = "",
    ) -> Tuple[bool, str]:
        """用 URL 添加种子（qB 自己下载）。"""
        fields: Dict[str, Any] = {"urls": url}
        if save_path:
            fields["savepath"] = save_path
        if category:
            fields["category"] = category
        if tags:
            fields["tags"] = tags
        if paused:
            fields["paused"] = "true"

        # ⚠️ 必须走 POST body（form-encoded），不能用 query string。
        #    qB 的 torrents/add 只从 body 读参数，拼在 URL 上会返回 "Fails."
        #    —— 表现为「磁力明明有效却推送失败」，很容易误判成种子重复。
        body = urllib.parse.urlencode(fields).encode()
        res, err = self._req(
            "torrents/add",
            method="POST",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if err:
            return False, err
        if "Fails" in str(res):
            return False, "qB 拒绝：种子可能已存在"
        return True, ""

    def torrents_info(
        self, category: str = "", limit: int = 100
    ) -> Tuple[List[Dict[str, Any]], str]:
        """取种子列表。"""
        params: Dict[str, Any] = {"limit": limit}
        if category:
            params["category"] = category
        res, err = self._req("torrents/info", params=params)
        if err:
            return [], err
        return res or [], ""

    def delete_torrent(
        self, hashes: str, delete_files: bool = False
    ) -> Tuple[bool, str]:
        """
        删除种子。

        实测（qB 4.6.7）：必须用 form body 传参，用 query string 会返回 400。
        """
        body = urllib.parse.urlencode(
            {
                "hashes": hashes,
                "deleteFiles": "true" if delete_files else "false",
            }
        ).encode()
        res, err = self._req(
            "torrents/delete",
            method="POST",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if err:
            return False, err
        return True, ""

    def pause_torrents(self, hashes: str) -> Tuple[bool, str]:
        """
        暂停种子。

        ⚠️ 2026-12-10 为什么需要
        ------------------------------------------------------------
        用户要求下载页能暂停/开始任务。qB 4.6 的接口是
        `torrents/pause`，和 delete 一样必须用 form body
        （query string 会返回 400，实测）。
        """
        body = urllib.parse.urlencode({"hashes": hashes}).encode()
        res, err = self._req(
            "torrents/pause",
            method="POST",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if err:
            return False, err
        return True, ""

    def resume_torrents(self, hashes: str) -> Tuple[bool, str]:
        """恢复种子。接口是 `torrents/resume`，同样用 form body。"""
        body = urllib.parse.urlencode({"hashes": hashes}).encode()
        res, err = self._req(
            "torrents/resume",
            method="POST",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if err:
            return False, err
        return True, ""

    def transfer_info(self) -> Tuple[Dict[str, Any], str]:
        """取传输状态。"""
        res, err = self._req("transfer/info")
        if err:
            return {}, err
        return res or {}, ""


def fetch_torrent_file(
    url: str, timeout: int = 40, proxy: str = "", use_cache: bool = True
) -> Tuple[bytes, str]:
    """
    从 URL 下载 .torrent 文件内容。

    注意：M-Team 的 dlv2 接口返回 302 重定向到实际文件。
    urllib 默认不跟随重定向，必须显式处理，否则会挂起到超时。

    :param use_cache: 是否用种子字节缓存（默认开）。
        ⚠️ 2026-12-08：缓存按 md5(url) 存 10 分钟。重试/连点场景直接命中，
        不再重复消耗站点额度（M-Team 同种子每天限 10 次）。
    """
    # ① 缓存命中直接返回（省一次站点请求，也省一次额度）
    if use_cache:
        hit = _cache_get(url)
        if hit is not None:
            return hit, ""

    handler_chain = []
    if proxy:
        handler_chain.append(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    # 关键：跟随 30x 重定向
    handler_chain.append(urllib.request.HTTPRedirectHandler())

    opener = urllib.request.build_opener(*handler_chain)

    def _get(target: str, hops: int = 0) -> Tuple[bytes, str]:
        if hops > 5:
            return b"", "重定向次数过多"

        req = urllib.request.Request(target, headers=dict(TORRENT_HEADERS))
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read()

                # -------------------------------------------------------
                # ⚠️ 2026-12-08 改成完整 bencode 校验（原来只判首字节 d）
                # -------------------------------------------------------
                # 原来 `data.startswith(b"d")` 有两个问题：
                #   ① 站点返回的某些错误文本也以 d 开头 → 被当成种子推给 qB
                #   ② HTML 确认页（首字节 <）报错含糊，用户不知道发生了什么
                # 现在解析 bencode 结构，确认有 info 段；失败就明确说明原因。
                # 对照 MP：它的 _cache_valid_torrent_content 也是完整解析后才放行。
                ok, why = validate_torrent(data)
                if ok:
                    if use_cache:
                        _cache_set(url, data)
                    return data, ""

                # 校验失败：区分「站点错误响应」和「内容不对」
                text = data[:500].decode("utf-8", "replace").strip()
                if text.startswith("{"):
                    import json as _json

                    try:
                        obj = _json.loads(text)
                    except Exception:
                        obj = None

                    if isinstance(obj, dict):
                        msg = (
                            obj.get("message")
                            or obj.get("error")
                            or obj.get("msg")
                            or ""
                        )
                        code = obj.get("code")
                        if msg:
                            # 常见错误翻译成可操作的提示
                            tips = {
                                "相同種子當天最多下載10次": (
                                    "M-Team 限制：同一种子每天最多下载 10 次，今天额度已用完，"
                                    "请换其他种子或明天再试"
                                ),
                                "參數錯誤": "M-Team 参数错误（可能 torrent_id 不对）",
                            }
                            hint = tips.get(str(msg).strip(), "")
                            detail = f"{msg}"
                            if hint:
                                detail = f"{hint}（原始：{msg}）"
                            return b"", f"站点返回错误 code={code}：{detail}"

                return b"", why
        except urllib.error.HTTPError as e:
            # 手动处理 302（部分场景 opener 不跟随）
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location") or ""
                if loc:
                    return _get(urllib.parse.urljoin(target, loc), hops + 1)
            return b"", f"HTTP {e.code}"
        except Exception as e:
            return b"", f"{type(e).__name__}: {e}"

    return _get(url)
