"""
长缩略图（剧情长条图）解析。

2026-12-08
------------------------------------------------------------
只解析 URL，**不下载图片** —— 图片由浏览器直连加载，后端不占带宽。
这样即使长图有 3MB，也不经过我们的反代。

两个源（按命中率排序）：
  1) projectjav.com  搜索页卡片自带 a[data-featherlight="image"]
                     实测 1224×5817，与详情页是同一张
  2) javfree.me      详情页 p > img，优先 -1080p，其次 -demosaic，再次 _1
                     实测 1200×6858，不校验 Referer

⚠️ 防盗链（实测结论，必须遵守）
images.projectjav.com 会校验 Referer：
  · 空 Referer                        → 放行
  · projectjav 自己域名               → 放行
  · 带 javdb.com 页面地址              → **403**
所以前端 <img> 必须带 referrerpolicy="no-referrer"，否则一定加载失败。

⚠️ 卡片级作用域是硬要求
列表页整页第一个 featherlight 很可能属于别的影片。
必须按 video-item 切分卡片，在命中番号的那张卡片里取图。
原插件为此专门写了 _card_chunks()，这里照抄。
"""

import html
import logging
import re
import urllib.parse
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

PJ_HOST = "https://projectjav.com"
PJ_SEARCH = PJ_HOST + "/?searchTerm=%s"
JF_HOST = "https://javfree.me"
JF_SEARCH = JF_HOST + "/search/%s"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

_MOVIE_LINK_RE = re.compile(r'<a[^>]+href=["\'](/movie/[^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")

# 属性顺序与引号风格都可能变，两种顺序各配一套
_FEATHER_RE = re.compile(
    r'<a[^>]+href=["\']([^"\']+)["\'][^>]*data-featherlight=["\']image["\']'
)
_FEATHER_RE2 = re.compile(
    r'<a[^>]+data-featherlight=["\']image["\'][^>]*href=["\']([^"\']+)["\']'
)

# 列表页结果卡片边界：长图链接必须按卡片取，不能跨卡片拿
_CARD_SPLIT_RE = re.compile(r'<div[^>]+class=["\'][^"\']*\bvideo-item\b[^"\']*["\']', re.I)

# javfree（WordPress）：搜索结果标题链 + 详情页正文图
_JF_LINK_RE = re.compile(
    r'<h[1-6][^>]*class=["\'][^"\']*entry-title[^"\']*["\'][^>]*>\s*'
    r'<a[^>]+href=["\']([^"\']+)["\']',
    re.I,
)
_JF_IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)

# 油猴脚本的优先级：1080p 长图 → 去马赛克版 → 单张预览
_JF_PREFER = ("-1080p.", "-demosaic.", "_1.")


def norm_number(text: str) -> str:
    """番号归一化：只保留字母数字并转小写，用于宽松匹配。"""
    return re.sub(r"[^A-Za-z0-9]", "", str(text or "")).lower()


def _long_url_in(fragment: str) -> Optional[str]:
    """取一段 HTML 里第一个 featherlight 图片链接。"""
    match = _FEATHER_RE.search(fragment) or _FEATHER_RE2.search(fragment)
    return html.unescape(match.group(1)) if match else None


def _card_chunks(page: str) -> List[str]:
    """按结果卡片切分列表页；没有卡片结构时返回空（调用方走回退）。"""
    parts = _CARD_SPLIT_RE.split(page)
    return parts[1:] if len(parts) > 1 else []


def _code_in(card: str, want: str) -> bool:
    """
    这张卡片是否就是 want 这部片。

    ⚠️ 2026-12-09 为什么要精确匹配，不能子串匹配
    ------------------------------------------------------------
    原来用 `want in norm_number(text)`，实测有严重误命中：
        want = "ssis3"  →  命中 ssis305 / ssis337 / ssis328 … 共 8 个
    结果就是「番号识别稍微不准，就静默返回别的影片的长图」——
    用户看到的就是「长图对不上」，而且没有任何报错。

    精确判据（两条命中任一即可）：
      1. 卡片里的 /movie/ 链接形如 `/movie/{番号}-{id}`
         —— projectjav 的 URL 把番号和长图 id 绑定，最可靠
      2. 链接文字**以番号开头**（如 "ssis-334 the finest..."）
         —— 不能用 in，必须用前缀，否则 ssis3 会命中 ssis305
    """
    if not want:
        return False

    for href, text in _MOVIE_LINK_RE.findall(card):
        # 判据 1：URL 里的 {番号}-{id}
        m = re.search(r"/movie/([a-z0-9\-]+?)-(\d+)(?:[/?#]|$)", href, re.I)
        if m and norm_number(m.group(1)) == want:
            return True

        # 判据 2：文字以番号开头（不是 contains）
        clean = norm_number(_TAG_RE.sub("", text))
        if clean.startswith(want):
            # 防 "ssis334" 命中 "ssis3340"：番号后面必须是非数字，或正好结束
            rest = clean[len(want):]
            if not rest or not rest[0].isdigit():
                return True

    return False


def _long_from_cards(page: str, want: str) -> Optional[str]:
    """
    在列表页的结果卡片里定位该番号的长图链接。

    卡片级作用域是硬要求：整页第一个 featherlight 很可能属于别的影片。
    命中判据见 `_code_in`（精确匹配，不是子串）。
    """
    for card in _card_chunks(page):
        if not _code_in(card, want):
            continue
        url = _long_url_in(card)
        if url:
            return url
    return None


def _detail_hrefs(page: str, want: str) -> List[str]:
    """
    列表页里命中该番号的详情页链接（去重、保序）。

    ⚠️ 用 _code_in 精确匹配，不能用子串 —— 否则 SSIS-3 会拿到 SSIS-305 的详情页。
    """
    hrefs: List[str] = []
    for card in _card_chunks(page):
        if not _code_in(card, want):
            continue
        for href, _text in _MOVIE_LINK_RE.findall(card):
            hrefs.append(href)
    return list(dict.fromkeys(hrefs))


def from_projectjav(number: str, fetcher: Callable[[str, str], Optional[str]]) -> Optional[str]:
    """projectjav：列表卡片 → 详情页（同款选择器）。"""
    search_url = PJ_SEARCH % urllib.parse.quote(str(number))
    page = fetcher(search_url, PJ_HOST + "/")
    if not page:
        return None
    want = norm_number(number)
    found = _long_from_cards(page, want)
    if found:
        return found
    for href in _detail_hrefs(page, want)[:2]:
        detail = fetcher(PJ_HOST + href, search_url)
        if not detail:
            continue
        found = _long_url_in(detail)
        if found:
            return found
    return None


def from_javfree(number: str, fetcher: Callable[[str, str], Optional[str]]) -> Optional[str]:
    """javfree：搜索页 → 番号命中的详情页 → 正文图里按优先级挑长图。"""
    want = norm_number(number)
    if not want:
        return None
    search_url = JF_SEARCH % urllib.parse.quote(str(number))
    page = fetcher(search_url, JF_HOST + "/")
    if not page:
        return None
    # javfree 的搜索页链接形如 /eyan-096-...，番号在最前面。
    # 必须用前缀匹配，不能子串（否则 eyan-09 会命中 eyan-096）。
    def _jf_match(href: str) -> bool:
        h = norm_number(href)
        if not h.startswith(want):
            return False
        rest = h[len(want):]
        return not rest or not rest[0].isdigit()

    link = next((href for href in _JF_LINK_RE.findall(page) if _jf_match(href)), None)
    if not link:
        return None
    if link.startswith("//"):
        link = "https:" + link
    detail = fetcher(link, search_url)
    if not detail:
        return None

    # 只认 URL 里含该番号的图（同样用前缀判定，避免 -1080p 之类后缀干扰）
    def _img_match(u: str) -> bool:
        name = norm_number(u.rsplit("/", 1)[-1])
        if not name.startswith(want):
            return False
        rest = name[len(want):]
        return not rest or not rest[0].isdigit()

    urls = [html.unescape(u) for u in _JF_IMG_RE.findall(detail) if _img_match(u)]
    for key in _JF_PREFER:
        hit = next((u for u in urls if key in u.lower()), None)
        if hit:
            return hit
    return None


def resolve_long(number: str, fetcher: Callable[[str, str], Optional[str]]) -> Optional[str]:
    """
    按原插件的源顺序解析一个番号的长图 URL。

    :param number: 番号，如 IPZZ-961
    :param fetcher: (url, referer) -> 页面 HTML 或 None；由调用方注入带代理的抓取实现
    :return: 长图 URL；所有源都没找到或异常时返回 None
    """
    if not number:
        return None
    want = norm_number(number)
    if not want:
        return None
    for source in (from_projectjav, from_javfree):
        try:
            url = source(number, fetcher)
        except Exception:
            # 外部站点改版属于常态，单源失败不影响下一个源
            logger.debug(f"长图源 {source.__name__} 解析 {number} 失败", exc_info=True)
            url = None
        if url:
            return url
    return None
