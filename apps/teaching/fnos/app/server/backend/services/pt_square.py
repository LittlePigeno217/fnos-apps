"""
PT 广场服务：跨站浏览成人区最新发布，按番号聚合成「一部片一行」。

⚠️ 与原插件对齐的关键点（2026-12-04 修正）：

  之前实现错了 —— 用「搜索 + 默认关键词 SSIS」，所以广场里永远只有 SSIS 相关。
  原插件走的是**浏览**：带 8 个真人 JAV 分类 ID + CREATED_DATE DESC，
  不填关键词就是「最新发布」。

  浏览 → 按番号聚合 → 打分 → 每部片选最优种子。

输出结构（前端契约）：
    {
      "items": [                        # 一部片一行
        {
          "number": "FNS-278",
          "title": "...",
          "cover": "/api/img?url=...",
          "torrents": [ {...}, {...} ],  # 该番号的所有种子，按分数降序
          "best": {...},                 # 最优那个（下载按钮用它）
          "sites": ["馒头", "Rousi"],
          "max_seeders": 42,
          "total_size": 12345678,
        }
      ],
      "sites": [{"name": "馒头", "adapter": "mteam"}],
      "total": 30,
      "page": 1,
      "has_more": true,
      "messages": ["馒头: 最新 100 条", "Rousi: 最新 20 条"],
    }
"""

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..clients import browse as browse_client
from ..clients import sites as site_client
from ..core import recognize, scoring

logger = logging.getLogger(__name__)

#: 单个站点允许的最长等待（秒）。超过就跳过，不让一个站拖死整页。
SLOW_SITE_SECONDS = 25

#: 页面缓存 TTL（秒）—— 与原插件 PAGE_TTL 对齐（原插件 180s = 3 分钟）
TTL = 180

#: 过期后仍然可返回旧数据的宽限期（秒）。
#: 缓存过期时先返回旧数据 + 后台刷新，用户不用等（stale-while-revalidate）。
STALE_TTL = 900
# 按番号搜 PT 的结果缓存时长（秒）。详情页反复开关不该重复扫站。
SEARCH_TTL = 600

_cache: Dict[str, tuple] = {}
_lock = threading.Lock()

#: 正在后台刷新的 key，避免同一个 key 并发触发多次刷新
_refreshing: set = set()


def _cache_key(page, kind, kw, ai_only, free_only, cnsub_only, res4k, sites,
               tag_key: str = "", limit: int = 0) -> str:
    """
    缓存键：所有筛选位都必须在内。

    ⚠️ 漏一个就会串数据 —— 比如只看「免费」却拿到未筛选的缓存，
       用户会看到一堆要计流量的种子标着免费。
    位顺序固定，避免同一组筛选因书写顺序不同而重复回源。
    tag_key（题材规范键）与 limit 也必须在内：前者区分同名不同组/别名，
    后者防止「先截断再写缓存」让不同 limit 的调用互相拿到截断后的结果。
    前缀 pt2: 与旧缓存命名空间隔离，避免新旧键结构碰撞。
    """
    flags = "".join(
        "1" if v else "0"
        for v in (ai_only, free_only, cnsub_only, res4k)
    )
    return (f"pt2:{page}:{kind}:{kw}:{flags}:{','.join(sorted(sites or []))}:"
            f"{tag_key or '-'}:{int(limit or 0)}")


def _cache_get(key: str, allow_stale: bool = False):
    """
    读缓存。

    allow_stale=True 时，过期但在宽限期内（从过期时刻起算 STALE_TTL）也返回。

    ⚠️ 关键：allow_stale=False 且条目已过期时**不能删**条目 ——
    调用方紧接着会用 allow_stale=True 再读一次（fetch 的两段式逻辑），
    删了就拿不到旧数据，只能白等一次回源。过期条目的清理交给 allow_stale
    分支的超宽限期判定。
    """
    with _lock:
        item = _cache.get(key)
        if not item:
            return None
        v, exp, created = item
        now = time.time()
        if now <= exp:
            return v

        # 已过期
        if allow_stale:
            # 宽限期从「过期时刻」算
            if now <= exp + STALE_TTL:
                out = dict(v) if isinstance(v, dict) else v
                if isinstance(out, dict):
                    out["stale"] = True
                    out["age"] = int(now - created)
                return out
            # 超过宽限期，彻底丢弃
            _cache.pop(key, None)
        return None


def _cache_set(key: str, value: Any, ttl: int = TTL):
    with _lock:
        _cache[key] = (value, time.time() + ttl, time.time())


def _refresh_async(key: str, kwargs: Dict[str, Any]) -> None:
    """后台刷新（stale-while-revalidate）。同一 key 同一时刻只跑一次。"""
    with _lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def _work():
        try:
            _do_fetch(**kwargs)
            logger.info(f"PT 广场后台刷新完成：{key}")
        except Exception as e:
            logger.warning(f"PT 广场后台刷新失败 {key}: {e}")
        finally:
            with _lock:
                _refreshing.discard(key)

    threading.Thread(target=_work, daemon=True).start()


def _usable_sites() -> List[Dict[str, Any]]:
    """
    取可用于浏览的站点（馒头 / Rousi）。

    2026-12-12：Bridge 已移除，配置唯一来源是本地库。
    """
    from . import siteconfig

    all_sites, err = siteconfig.sites()
    if err:
        logger.warning(f"读取站点失败：{err}")
        return []

    return [
        s
        for s in all_sites
        if site_client.is_supported(s)
        and s.get("active", True)
    ]


def _pick_cover(raw: Dict[str, Any]) -> str:
    """
    从种子原始数据里取封面。

    来源（按原插件行为）：
      M-Team: raw.imageList[] 里的 url（通常是 DMM 官方封面 awsimgsrc.dmm.co.jp）
      Rousi : raw 无封面字段

    白名单外的野图床要丢弃：/api/img 是匿名端点，白名单是唯一防线。
    """
    from ..services import imgproxy

    imgs = raw.get("imageList")
    if not isinstance(imgs, list):
        return ""

    for item in imgs:
        url = item.get("url") if isinstance(item, dict) else item
        text = str(url or "").strip()
        if text and imgproxy.is_allowed(text):
            return text
    return ""


# ---------------------------------------------------------------- 封面缓存
#
# 为什么需要（照原插件 projection.py::_batch_index 的 num2thumb 思路）：
#   Rousi 列表接口完全不返回图片字段，馒头虽然自带 imageList 但只覆盖一部分。
#   剩下没封面的只能查 javdb —— 而 javdb 限流 2.2s/次且会封禁 8 小时。
#
#   一页 185 条，实时补只能补 24 个（25s 上限），剩下 89 个永远空白。
#   原插件的解法是**持久缓存**：查到过的封面写进 kv，下次广场批量读，
#   零网络请求、零限流消耗。缓存越用越全，冷启动几天后就基本不空了。
#
# 键：num2thumb（dict: 规范化番号 → 图片 URL）

THUMB_KEY = "num2thumb"
#: 补不到的番号单独记失败（24h 内不再重打站点）。不污染「成功封面」缓存，
#: 广场/详情读 num2thumb 时遇到空值自然跳过，不会显示假封面。
THUMB_FAIL_KEY = "num2thumb_fail"
THUMB_FAIL_TTL = 24 * 60 * 60
_THUMBS_LOCK = threading.Lock()


def _norm_for_thumb(s: str) -> str:
    """番号规范化（去横杠、大写），和缓存键保持一致。"""
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def _thumbs_load() -> Dict[str, str]:
    """读封面缓存。失败返回空字典，不影响主流程。"""
    try:
        from ..runtime import db

        raw = db.kv_get(THUMB_KEY, {})
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _thumbs_save(mapping: Dict[str, str]) -> None:
    try:
        from ..runtime import db

        db.kv_set(THUMB_KEY, mapping)
    except Exception:
        logger.debug("封面缓存写入失败", exc_info=True)


def _thumbs_put_many(pairs) -> None:
    """批量写封面缓存：一轮读改写只落盘一次，避免循环里反复全量读写 kv。"""
    incoming: Dict[str, str] = {}
    for number, url in pairs:
        num = _norm_for_thumb(number)
        text = str(url or "").strip()
        if num and text:
            incoming[num] = text
    if not incoming:
        return
    with _THUMBS_LOCK:
        m = _thumbs_load()
        changed = False
        for num, text in incoming.items():
            if m.get(num) != text:
                m[num] = text
                changed = True
        if changed:
            _thumbs_save(m)


def _thumbs_put(number: str, url: str) -> None:
    """写一条封面缓存（详情页 / 补图成功后调用）。"""
    _thumbs_put_many([(number, url)])


def _thumb_fails_load() -> Dict[str, float]:
    """读失败标记；过期的自动丢掉，允许隔天再试。"""
    try:
        from ..runtime import db
        raw = db.kv_get(THUMB_FAIL_KEY, {})
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    valid: Dict[str, float] = {}
    for k, v in raw.items():
        try:
            if now - float(v) < THUMB_FAIL_TTL:
                valid[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return valid


def _thumb_fail_put(norm: str) -> None:
    """记住这个番号补不到，避免每次进订阅页都重新打站点。"""
    try:
        from ..runtime import db
        m = _thumb_fails_load()
        m[str(norm)] = time.time()
        db.kv_set(THUMB_FAIL_KEY, m)
    except Exception:
        logger.debug("封面失败标记写入失败", exc_info=True)


def _apply_thumb_cache(groups: List[Dict[str, Any]]) -> int:
    """
    用缓存补封面。这是**零成本**的，放在补图之前先跑一遍。

    :return: 补上的组数
    """
    cache = _thumbs_load()
    if not cache:
        return 0

    filled = 0
    for g in groups:
        if str(g.get("cover") or "").strip():
            continue
        num = _norm_for_thumb(g.get("number") or "")
        if not num:
            continue
        url = cache.get(num)
        if url:
            g["cover"] = url
            g["cover_from"] = "cache"
            filled += 1
    return filled


# ---------------------------------------------------------------- DMM 兜底
#
# Rousi 没有图片字段，javdb 又会封禁（实测 24 小时）。剩下最后一条路：
# **按番号直接猜 DMM 封面 URL**。
#
# 实测（2026-12-05）：
#   https://pics.dmm.co.jp/mono/movie/adult/<num>/<num>pl.jpg
#   MISM-305 → 200，真图
#   ABP-629  → 302 → /mono/noimage/movie/adult_pl.jpg（占位图，2.7KB）
#
# ⚠️ 所以必须校验**文件大小**：占位图只有 2~3KB，真封面都是几十上百 KB。
#    不校验就会把灰色 noimage 当封面，比空着更难看。

DMM_COVER = "https://pics.dmm.co.jp/mono/movie/adult/{n}/{n}pl.jpg"
_DMM_MIN_BYTES = 12 * 1024  # 小于这个基本是占位图

# 进程内缓存：番号 → (封面 URL, 写入时间)；失败结果带较短 TTL，过期后可重试
_DMM_CACHE: Dict[str, Tuple[str, float]] = {}
_DMM_CACHE_MAX = 4000
_DMM_OK_TTL = 7 * 86400
_DMM_FAIL_TTL = 6 * 3600
_DMM_CACHE_LOCK = threading.Lock()


def _dmm_remember(key: str, url: str) -> None:
    """写 DMM 探测缓存，超上限时清掉最早的一半（简单够用）。"""
    with _DMM_CACHE_LOCK:
        if len(_DMM_CACHE) >= _DMM_CACHE_MAX:
            for k in list(_DMM_CACHE.keys())[: _DMM_CACHE_MAX // 2]:
                _DMM_CACHE.pop(k, None)
        _DMM_CACHE[key] = (url, time.time())


def _dmm_lookup(key: str) -> Optional[str]:
    with _DMM_CACHE_LOCK:
        item = _DMM_CACHE.get(key)
        if item is None:
            return None
        url, ts = item
        ttl = _DMM_OK_TTL if url else _DMM_FAIL_TTL
        if time.time() - ts >= ttl:
            _DMM_CACHE.pop(key, None)
            return None
        return url


def _dmm_cover_probe(number: str, timeout: int = 8) -> str:
    """
    按番号猜 DMM 封面。存在且是真图才返回 URL，否则空串。

    只发一个 HEAD/GET 首字节请求，不下载整图 —— 一页几十个也不会慢。
    """
    import urllib.request

    norm = _norm_for_thumb(number)
    if len(norm) < 5:
        return ""

    # ⚠️ 必须先读缓存。之前只写不读 —— 同一个番号每次补图都要重新发网络探测，
    #    「DMM 没有这张图」的番号（如 SMBD-005）永远在重复探测。
    cache_key = _norm_for_thumb(number)
    cached = _dmm_lookup(cache_key)
    if cached is not None:
        return cached

    url = DMM_COVER.format(n=norm.lower())

    class _Head(urllib.request.Request):
        def get_method(self):
            return "HEAD"

    try:
        req = _Head(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            size = int(r.headers.get("Content-Length") or 0)
            final = r.geturl()
            # 302 到 noimage 的一律丢弃
            if "noimage" in final:
                _dmm_remember(cache_key, "")
                return ""
            if size >= _DMM_MIN_BYTES:
                _dmm_remember(cache_key, url)
                return url
    except Exception:
        pass

    # HEAD 有时不给 Content-Length，退回读首块判断
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if "noimage" in r.geturl():
                return ""
            chunk = r.read(_DMM_MIN_BYTES + 1)
            if len(chunk) > _DMM_MIN_BYTES:
                _dmm_remember(cache_key, url)
                return url
    except Exception:
        pass

    _dmm_remember(cache_key, "")
    return ""


def _fill_by_dmm(groups: List[Dict[str, Any]], limit: int = 40) -> int:
    """
    用 DMM 直连补最后一批封面。

    放在 javdb 之后：javdb 的图更准（带完整封套），
    DMM 只是「javdb 不可用时的兜底」，猜错率更高。

    :return: 补上的组数
    """
    filled = 0
    pending: List[Tuple[str, str]] = []
    for g in groups:
        if filled >= limit:
            break
        if str(g.get("cover") or "").strip():
            continue
        num = g.get("number") or ""
        if not g.get("has_number") or not num:
            continue

        url = _dmm_cover_probe(num)
        if not url:
            continue

        from urllib.parse import quote

        wrapped = f"/api/img?url={quote(url, safe='')}&number={quote(num, safe='')}&slot=poster"
        g["cover"] = wrapped
        g["cover_from"] = "dmm"
        pending.append((num, wrapped))
        filled += 1

    _thumbs_put_many(pending)
    return filled


def _created_at_key(value: Any) -> str:
    """把种子 created_at 规整成可字典序比较的 'YYYY-MM-DD HH:MM:SS'；脏数据返回空串。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    s = str(value).strip()
    if not s:
        return ""
    s = s.replace("T", " ").split(".")[0].split("+")[0].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return ""


def _group_by_number(rows: List[Dict[str, Any]], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    按番号聚合种子。

    没有番号的（合集包 / 无法识别的标题）单独成组，用标题做 key。
    封面从种子行自身的 imageList 取（不查 javdb，省限流额度）。
    """
    groups: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    pending_thumbs: List[Tuple[str, str]] = []

    for it in rows:
        parsed = recognize.enrich_from_site_row(it)
        it["parsed"] = parsed
        score, reasons = scoring.score_torrent(it, parsed, rule)
        it["score"] = score
        it["score_reasons"] = reasons

        # 封面：从种子自带的 imageList 取
        cover_hint = _pick_cover(it.get("raw") or {})
        if cover_hint:
            it["cover_hint"] = cover_hint

        num = (parsed.get("number") or "").strip().upper()
        title = str(it.get("title") or "")

        if num:
            key = num
        else:
            # 无番号：用标题前 40 字聚合（同一次发布的多条种子能归到一起）
            key = "T:" + title[:40]

        g = groups.get(key)
        if g is None:
            g = {
                "number": num or (title[:40] or "合集"),
                "title": title,
                "torrents": [],
                "sites": [],
                "max_seeders": 0,
                "total_size": 0,
                "has_number": bool(num),
                "cover": "",
                "latest_created_at": "",
            }
            groups[key] = g
            order.append(key)

        g["torrents"].append(it)
        ca = _created_at_key(it.get("created_at"))
        if ca > g["latest_created_at"]:
            g["latest_created_at"] = ca

        # 组封面：取组内第一条有 cover_hint 的
        if not g["cover"] and cover_hint:
            from urllib.parse import quote

            wrapped = (f"/api/img?url={quote(cover_hint, safe='')}"
                       + (f"&number={quote(num, safe='')}&slot=poster" if num else ""))
            g["cover"] = wrapped
            # 站点自带的封面也写进 num2thumb。
            # 馒头有 imageList、Rousi 没有 —— 同一部片馒头先出现时，
            # 把图存下来，之后 Rousi 那条同番号的卡就能直接复用，
            # 不必再花 javdb 限流额度。
            if num:
                pending_thumbs.append((num, wrapped))

        # 标题取最长的（信息更全）
        if len(title) > len(g["title"]):
            g["title"] = title

        site_name = str(it.get("site_name") or "")
        if site_name and site_name not in g["sites"]:
            g["sites"].append(site_name)

        g["max_seeders"] = max(g["max_seeders"], int(it.get("seeders") or 0))
        g["total_size"] += int(it.get("size") or 0)

    out = []
    for key in order:
        g = groups[key]
        g["torrents"].sort(key=lambda x: x["score"], reverse=True)
        g["torrent_count"] = len(g["torrents"])

        # ⚠️ 体积控制：raw 是站点原始响应（约 283KB/184 条），前端完全不用，必须剥掉
        #    之前没剥 → 响应 1185KB，手机上要传好几秒
        for t in g["torrents"]:
            t.pop("raw", None)

        # best 只返回「前端要显示/下载」的字段，不复制整个种子对象
        #    之前直接 g["best"] = g["torrents"][0] → best 与 torrents[0] 重复一遍（+543KB）
        if g["torrents"]:
            b = g["torrents"][0]
            g["best"] = {
                "site_id": b.get("site_id"),
                "torrent_id": b.get("torrent_id"),
                "site_name": b.get("site_name"),
                "title": b.get("title") or "",
                "size": b.get("size") or 0,
                "seeders": b.get("seeders") or 0,
                "resolution": (b.get("parsed") or {}).get("resolution") or "",
                "has_sub": bool((b.get("parsed") or {}).get("has_sub")),
                # 卡片徽标要的：AI 破解 / 无码。
                # ⚠️ 2026-12-06：之前 best 只有 12 个字段，够画「中字/4K」但不够画
                #    AI 徽标；前端 g.best.parsed 永远是 undefined，徽标一个都不出。
                #    这里扁平化出来，前端不用再钻 parsed。
                "is_ai": bool((b.get("parsed") or {}).get("is_ai")),
                "is_uncensored": bool((b.get("parsed") or {}).get("is_uncensored")),
                # 副标题（站点 smallDescr，如「LTX模型 AI画质增强破解 4k x265」）
                "description": b.get("description") or "",
                # 卡片封面兜底
                "cover_hint": b.get("cover_hint") or "",
                "score": b.get("score") or 0,
                # 促销：FREE / 50% / 30%，无促销为空串
                "discount_label": b.get("discount_label") or "",
                "free": bool(b.get("free")),
            }
        else:
            g["best"] = None

        g["score"] = g["best"]["score"] if g["best"] else 0
        # 组级促销：优先看代表种子；代表种子没促销时，只要组内有 FREE 也算
        g["discount_label"] = (g["best"] or {}).get("discount_label") or ""
        g["free"] = bool((g["best"] or {}).get("free"))
        if not g["discount_label"]:
            for t in g["torrents"]:
                if t.get("discount_label"):
                    g["discount_label"] = t["discount_label"]
                    g["free"] = bool(t.get("free"))
                    break
        out.append(g)

    # 按最新发布时间倒序，对齐网页 /browse/adult 首页
    out.sort(key=lambda x: x.get("latest_created_at") or "", reverse=True)
    _thumbs_put_many(pending_thumbs)
    return out


def _mark_downloaded(groups: List[Dict[str, Any]]) -> None:
    """
    给卡片补 `downloaded` / `dl_state` 字段（原地改）。

    数据源：本地下载台账（`downloads` 表）。
    按番号匹配；台账里的番号可能带后缀（`RKI-607-UC`），
    所以用归一化后的 key 比对，不做精确字符串匹配。
    """
    if not groups:
        return
    try:
        from ..runtime import db

        rows = db.query(
            "SELECT number, state FROM downloads WHERE number IS NOT NULL AND number != ''"
        )
    except Exception:                                        # noqa: BLE001
        return

    # 同一番号可能有多条记录（下过多次），取「最有用」的那个状态
    # completed 优先于 paused，paused 优先于其它
    rank = {"completed": 3, "paused": 2, "downloading": 1}
    by_num: Dict[str, str] = {}
    for r in rows:
        num = _norm_number(r.get("number") or "")
        if not num:
            continue
        st = str(r.get("state") or "")
        if num not in by_num or rank.get(st, 0) > rank.get(by_num[num], 0):
            by_num[num] = st

    for g in groups:
        num = _norm_number(g.get("number") or "")
        st = by_num.get(num) if num else None

        # 把台账状态原样带给前端，由前端决定怎么显示。
        #
        # ⚠️ 之前只透传 completed / paused，deleted 被抹成空串 ——
        #    结果「下过又删了」和「从来没下过」在界面上完全一样，
        #    用户看不出这部片自己曾经下过。这是信息丢失，不是简化。
        #
        # 四种状态对应用户能感知的四件事（对齐原插件 filmMemory.ts 的 SEEN_LABEL）：
        #   completed  → 已下载（真的下完了，还在做种/在盘里）
        #   paused     → 下过没下完（可能用户暂停了）
        #   deleted    → 下过但删了（qB 里已经没了）← 关键：要能重新下，但要提示
        #   downloading→ 正在下载
        g["dl_state"] = st or ""
        g["downloaded"] = st == "completed"


def _norm_number(s: str) -> str:
    """番号归一化：大写 + 只留字母数字（`RKI-607-UC` → `RKI607UC`）。"""
    import re as _re

    return _re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def fetch(
    page: int = 1,
    kind: str = "all",
    keyword: str = "",
    sites: Optional[List[str]] = None,
    fresh: bool = False,
    ai_only: bool = False,
    free_only: bool = False,
    cnsub_only: bool = False,
    res4k: bool = False,
    # ⚠️ 2026-12-06 改：默认 0，接口里**不再同步补图**。
    #
    #    原插件 PtSquareView 的做法（frontend/src/components/common/common.ts）：
    #      接口只返回列表（带站点自带的 cover），完全不碰 javdb
    #      前端 queueMissingThumbs 串行补，每轮最多 3 个，补到就更新那一项
    #    所以原插件刷新是「亚秒级」，而我们要 11 秒 ——
    #      16 次 javdb 串行（MIN_INTERVAL 2.2s）+ 40 次 DMM 串行探测，
    #      全堆在接口返回之前。
    #
    #    cover_budget 保留给预热脚本（tools/warm_covers.py）显式传值，
    #    普通请求走 0，缺图由前端调 /api/pt-square/cover 单独补。
    cover_budget: int = 0,
    limit: int = 0,
    tag_key: str = "",
) -> Dict[str, Any]:
    """
    跨站浏览最新发布，按番号聚合。

    :param cover_budget: 本次允许消耗的 javdb 补图额度（0 = 完全不补，
                         预热脚本用它做总量控制）
    :param limit: 最多返回几组（0 = 不限制）。
                  搜索场景前端传 40，但聚合后可能是 84 组 ——
                  之前没截断，导致「显示 40 个其实有 84 个」和分页错乱。

    缓存策略（对齐原插件 + 一层 stale-while-revalidate）：
        fresh=1            强制回源
        命中未过期          直接返回（几十 ms）
        过期但在宽限期内    返回旧数据 + 后台刷新（用户不用等）
        完全没缓存          同步回源（首次约 10s）
    """
    kind = str(kind or "all").strip().lower()
    if kind not in ("all", "censored", "uncensored"):
        kind = "all"
    page = max(1, int(page or 1))
    kw = str(keyword or "").strip()
    tag_key = str(tag_key or "").strip()

    # ai_only 必须进缓存键，否则开了筛选会拿到未筛选的缓存
    ck = _cache_key(page, kind, kw, ai_only, free_only, cnsub_only, res4k, sites,
                    tag_key=tag_key, limit=limit)

    if not fresh:
        # 先尝试新鲜缓存
        hit = _cache_get(ck)
        if hit is not None:
            return hit

        # 再尝试过期缓存（先给用户看旧的，后台刷新）
        stale = _cache_get(ck, allow_stale=True)
        if stale is not None:
            _refresh_async(
                ck,
                {"page": page, "kind": kind, "keyword": kw, "sites": sites,
                 "ai_only": ai_only, "free_only": free_only,
                 "cnsub_only": cnsub_only, "res4k": res4k,
                 "limit": limit, "tag_key": tag_key},
            )
            return stale

    return _do_fetch(
        page=page, kind=kind, keyword=kw, sites=sites,
        ai_only=ai_only, free_only=free_only,
        cnsub_only=cnsub_only, res4k=res4k,
        cover_budget=cover_budget, limit=limit, tag_key=tag_key,
        # 只在有筛选时补页：不筛选时一页 100 条本来就用不完，
        # 补页只会白白多打几个站点请求。
        backfill_pages=2 if (free_only or cnsub_only or res4k or ai_only) else 0,
    )


#: 欧美英文站名关键词（标题/描述命中即排除整组）
_WESTERN_SITE_KEYWORDS = (
    "bellesablinddate",
    "bellesa",
    "mommysgirl",
    "metartx",
    "metart",
    "squeeze",
    "karups",
    "blacked",
    "tushy",
    "vixen",
    "realitykings",
    "brazzers",
    "bangbros",
    "naughtyamerica",
    "teamskeet",
    "fakings",
    "onlyfans",
)

#: gay 关键词（单词边界 / 明确中文词，保守过滤避免误杀）
_GAY_RE = re.compile(
    r"(?i)(?:\bgay\b|\bgayman\b|\bgaysex\b|\btwinks?\b|\bbear\b|男同|同志|\bgv\b)"
)

#: 欧美番号形如 英文名-年份（CHAD-2026 / PARKER-2026）
_WESTERN_NUMBER_RE = re.compile(r"^([A-Za-z]+)-(\d{4})$")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")

#: 不属于欧美、但可能撞上 4 位年份形态的 JAV 前缀
_JAV_NUMBER_PREFIXES = {"HEYZO", "FC2", "SIRO", "GANA", "TOKYO", "TOKYOHOT"}


def _is_western_number(num: str) -> bool:
    """判断番号是否为「英文名-年份」形态（仅 2020-2035 且非 JAV 已知前缀）。"""
    m = _WESTERN_NUMBER_RE.match(str(num or "").strip().upper())
    if not m:
        return False
    prefix, year_s = m.group(1), m.group(2)
    year = int(year_s)
    if year < 2020 or year > 2035:
        return False
    known = getattr(recognize, "_KNOWN_PREFIX", set())
    if prefix in known or prefix in _JAV_NUMBER_PREFIXES:
        return False
    return True


def _group_is_western_or_gay(g: Dict[str, Any]) -> bool:
    """组是否属于欧美区或 gay 内容。

    判定依据（满足任一即排除）：
    1. 标题/描述含欧美英文站名关键词；
    2. 标题/描述命中 gay 关键词；
    3. 番号是「英文名-4位年份」且标题完全无 CJK（JAV 英文标题也常无中文，
       所以必须同时看番号形态，且排除 JAV 已知前缀）。
    """
    texts: List[str] = []
    numbers: List[str] = []
    for src in [g] + list(g.get("torrents") or []):
        if not isinstance(src, dict):
            continue
        for key in ("title", "description"):
            val = src.get(key)
            if val:
                texts.append(str(val))
        best = src.get("best")
        if isinstance(best, dict) and best.get("title"):
            texts.append(str(best["title"]))
        if src.get("number"):
            numbers.append(str(src["number"]))
        parsed = src.get("parsed") or {}
        if isinstance(parsed, dict) and parsed.get("number"):
            numbers.append(str(parsed["number"]))

    blob = " ".join(texts)
    low = blob.lower()
    if any(k in low for k in _WESTERN_SITE_KEYWORDS):
        return True
    if _GAY_RE.search(blob):
        return True

    has_cjk = bool(_CJK_RE.search(blob))
    if not has_cjk:
        for n in numbers:
            if _is_western_number(n):
                return True
    return False


def _drop_western_gay(groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """广场内容无条件排除欧美/gay 区。"""
    return [g for g in groups if not _group_is_western_or_gay(g)]


def _filter_groups(
    groups: List[Dict[str, Any]],
    *,
    free_only: bool,
    cnsub_only: bool,
    res4k: bool,
    ai_only: bool,
    kind: str = "all",
) -> List[Dict[str, Any]]:
    """按开关过滤「番号分组」。

    组内任一候选满足条件即保留（一个番号可能有多条种子，
    其中一条带中字就够了），并保留整组 —— 因为用户点进详情页
    想看的是这个番号的全部可下载选项。

    ⚠️ 2026-12-13 加入 kind 过滤（修「点无码筛选没变化」）：
      之前 kind 完全不参与这里，只有支持分类的站点在**请求侧**过滤过，
      不支持分类的站点（肉丝）原样混进来。现在在聚合侧再兜一道：
      kind=uncensored 时只保留确实判为无码的组。

      判定用组内任一候选的 parsed.is_uncensored —— 和卡片上
      「无码」标的判定口径一致（见 pt_square 的 best 字段组装），
      保证「标了无码」和「筛出无码」永远同一套标准。
    """
    from ..core import filters as flt

    out = groups

    # 先按 kind 过滤（分类维度）
    k = str(kind or "all").strip().lower()
    if k == "uncensored":
        kept = []
        for g in out:
            torrents = g.get("torrents") or []
            # 组内任一候选判为无码就保留整组
            if any(bool((t.get("parsed") or {}).get("is_uncensored")) for t in torrents):
                kept.append(g)
        out = kept
    elif k == "censored":
        # 有码：排除明确判为无码的组。判不出来的（parsed 缺字段）保留 ——
        # 有码片占绝大多数，宁可放过也不要误杀。
        kept = []
        for g in out:
            torrents = g.get("torrents") or []
            if not any(bool((t.get("parsed") or {}).get("is_uncensored")) for t in torrents):
                kept.append(g)
        out = kept

    # 欧美 / gay 内容无条件排除（所有分类、所有筛选口径一致）
    out = _drop_western_gay(out)

    # 再按开关过滤（属性维度）
    if not (free_only or cnsub_only or res4k or ai_only):
        return out

    result = []
    for g in out:
        torrents = g.get("torrents") or []
        if not torrents:
            continue
        kept_t = flt.apply(
            torrents,
            free_only=free_only,
            cnsub_only=cnsub_only,
            res4k=res4k,
            ai_only=ai_only,
        )
        if kept_t:
            result.append(g)
    return result


def limit_or_default(limit: int, default: int = 40) -> int:
    """limit=0 表示「不限制」，但补页判断需要一个目标值。"""
    return int(limit) if int(limit or 0) > 0 else default


def _backfill_filtered(
    *,
    page: int,
    kind: str,
    kw: str,
    sites: Optional[List[str]],
    ai_only: bool,
    free_only: bool,
    cnsub_only: bool,
    res4k: bool,
    groups: List[Dict[str, Any]],
    messages: List[str],
    max_extra: int,
    target: int,
    rule: Dict[str, Any],
    seen_sites: List[Dict[str, Any]],
) -> tuple:
    """筛选后结果不够，往后多抓几页补齐。

    为什么需要
    ----------
    免费种子在时间序列里很稀疏：馒头分类 437 的 540 条里，
    第 1 页 100 条只有 1 条 FREE（其余是 50% 折扣和原价）。
    只筛当页 → 开「免费」后永远只有个位数。

    做法
    ----
    从 ``page + 1`` 起往后抓，每页抓完用同样的条件筛，攒够 ``target``
    或抓满 ``max_extra`` 页就停。为避免放大站点压力：

    * 最多 ``max_extra`` 页（调用方给 2，即最多再多抓 2 页）；
    * 任一页无结果就提前停（说明后面也没了）；
    * 已经出现过的番号不重复计。

    :return: ``(合并后的 groups, messages)``
    """
    if not seen_sites or max_extra <= 0:
        return groups, messages

    have = {str(g.get("key") or g.get("number") or "") for g in groups}
    merged = list(groups)
    extra_pages = 0

    for extra in range(1, max_extra + 1):
        if len(merged) >= target:
            break
        p = page + extra
        rows: List[Dict[str, Any]] = []

        with ThreadPoolExecutor(max_workers=min(len(seen_sites), 4)) as pool:
            futures = {
                pool.submit(
                    browse_client.browse_site,
                    s,
                    kind=kind,
                    keyword=kw,
                    page=p,
                    proxy=str(s.get("proxy_url") or ""),
                    ai_only=ai_only,
                    cnsub_only=cnsub_only,
                    res4k=res4k,
                ): s
                for s in seen_sites
            }
            try:
                for fut in as_completed(futures, timeout=25):
                    site = futures[fut]
                    try:
                        r = fut.result(timeout=1)
                    except Exception:
                        continue
                    for it in r.get("rows") or []:
                        it["site_id"] = site.get("id")
                        it["site_name"] = str(site.get("name") or "?")
                        rows.append(it)
            except TimeoutError:
                pass

        if not rows:
            messages.append(f"筛选补页：第 {p} 页无数据，停止")
            break

        extra_pages += 1
        page_groups = _group_by_number(rows, rule)
        _mark_downloaded(page_groups)
        # 与主页相同的完整条件链：kind + 排除欧美/gay + 全套资源 flag
        page_groups = _filter_groups(
            page_groups,
            free_only=free_only,
            cnsub_only=cnsub_only,
            res4k=res4k,
            ai_only=ai_only,
            kind=kind,
        )
        added = 0
        for g in page_groups:
            k = str(g.get("key") or g.get("number") or "")
            if k in have:
                continue
            have.add(k)
            merged.append(g)
            added += 1
        messages.append(f"筛选补页：第 {p} 页补到 {added} 条")

    if extra_pages:
        messages.append(
            f"筛选共补 {extra_pages} 页，累计 {len(merged)} 条"
        )
    return merged, messages


def _do_fetch(
    page: int = 1,
    kind: str = "all",
    keyword: str = "",
    sites: Optional[List[str]] = None,
    ai_only: bool = False,
    free_only: bool = False,
    cnsub_only: bool = False,
    res4k: bool = False,
    cover_budget: int = 0,
    limit: int = 0,
    #: 筛选后结果不够时，允许自动向后多抓几页补齐。
    #: 只在对**单个逻辑页**做筛选时有意义（见 _backfill_filtered）。
    backfill_pages: int = 0,
    tag_key: str = "",
) -> Dict[str, Any]:
    """真正回源抓取（fetch 的同步路径 / 后台刷新都走这里）。"""
    page = max(1, int(page or 1))
    kw = str(keyword or "").strip()
    tag_key = str(tag_key or "").strip()

    # 缓存键：筛选位必须在内，否则开了筛选会命中未筛选的旧缓存
    ck = _cache_key(page, kind, kw, ai_only, free_only, cnsub_only, res4k, sites,
                    tag_key=tag_key, limit=limit)

    usable = _usable_sites()
    if sites:
        wanted = set(sites)
        usable = [s for s in usable if s.get("name") in wanted]

    if not usable:
        return {
            "items": [],
            "sites": [],
            "total": 0,
            "page": page,
            "has_more": False,
            "messages": ["没有可用的 PT 站点（需已启用馒头或 Rousi）"],
        }

    # 并发浏览各站
    rows: List[Dict[str, Any]] = []
    messages: List[str] = []
    has_more_any = False

    with ThreadPoolExecutor(max_workers=min(len(usable), 4)) as pool:
        futures = {}
        for site in usable:
            futures[
                pool.submit(
                    browse_client.browse_site,
                    site,
                    kind=kind,
                    keyword=kw,
                    page=page,
                    # ⚠️ 必须传 proxy：站点的「走代理」开关此前只存在库里，
                    #    没传下来 → 需要代理的站点直连必超时，表现为「没内容」。
                    proxy=str(site.get("proxy_url") or ""),
                    # ⚠️ 2026-12-07 改：标签位**不再交给服务端**。
                    #
                    # 原来馒头传 labelsNew=["中字"]、Rousi 不支持就原样返回，
                    # 结果「中字」开关只对馒头生效，Rousi 的无字幕资源照样混进来。
                    #
                    # 现在统一本地判定（core/filters.py），两家口径一致。
                    # 代价是馒头会多返回些不匹配的行，但一页 100 条本来就
                    # 用不完，多捞几百 ms CPU 比「筛不干净」划算。
                    ai_only=False,
                    cnsub_only=False,
                    res4k=False,
                )
            ] = site

        # ⚠️ 整页等待上限 25s：单个子源自己会先超时（10s×2 或握手即退），
        # 这里只是防止某个 future 卡死把整页拖住。别设太大。
        #
        # ⚠️ as_completed 的 timeout 会**抛 TimeoutError**，不是静默结束。
        # 之前没接住 → 一个站点卡住就让整页 500，明明其它站点都已经成功了。
        # 所以必须捕获，把已完成的站点数据照常返回，未完成的记一条消息。
        try:
            done_iter = as_completed(futures, timeout=SLOW_SITE_SECONDS)
        except Exception:
            done_iter = []
        pending = set(futures)

        def _consume(fut):
            site = futures[fut]
            sname = str(site.get("name") or "?")
            try:
                r = fut.result(timeout=1)
            except Exception as e:
                messages.append(f"{sname}: {type(e).__name__}: {str(e)[:60]}")
                return
            note = str(r.get("note") or "—")
            messages.append(note if note.startswith(sname) else f"{sname}: {note}")
            nonlocal has_more_any
            if r.get("has_more"):
                has_more_any = True
            for it in r.get("rows") or []:
                it["site_id"] = site.get("id")
                it["site_name"] = sname
                rows.append(it)

        try:
            for fut in done_iter:
                pending.discard(fut)
                _consume(fut)
        except TimeoutError:
            # 超时：已完成的结果已经在 rows/messages 里了，继续往下走
            pass

        # 仍未完成的，尽量在极短时间内收一下（避免白等），然后如实记消息
        for fut in pending:
            if fut.done():
                _consume(fut)
            else:
                sname = str(futures[fut].get("name") or "?")
                messages.append(f"{sname}: 这次没赶上更新，先看上次抓到的")

    if not rows:
        out = {
            "items": [],
            "sites": [{"name": s.get("name"), "adapter": site_client.detect_adapter(s)} for s in usable],
            "total": 0,
            "page": page,
            "has_more": False,
            "messages": messages or ["各站都没有返回数据"],
        }
        # ⚠️ 站点暂时打不开（比如馒头偶发 Cloudflare 502）时，绝不能把上一轮
        #    抓到的好数据顶掉：原来这里直接缓存一个 0 条的结果，用户就只能
        #    看到「0 部 / 暂无最新发布」。现在宽限期内有旧数据就继续返回旧
        #    数据（叠加这次的失败消息），等下次刷新成功再换成新的。
        stale = _cache_get(ck, allow_stale=True)
        if isinstance(stale, dict) and (stale.get("items") or []):
            out = dict(stale)
            out["stale"] = True
            out["messages"] = list(messages) + list(stale.get("messages") or [])
            return out
        _cache_set(ck, out, ttl=60)  # 没有旧数据可退回时才缓存 1 分钟
        return out

    # 打分规则
    try:
        from ..runtime import db

        rule = db.get_rule() or {}
    except Exception:
        rule = {}

    groups = _group_by_number(rows, rule)

    # 标记「已下载过」—— 照抄原插件 ptsquare.py:409 的口径：
    #   downloaded = 台账里这条番号的状态是 completed（真的下完了）
    #
    # ⚠️ 为什么必须由后端给：
    #    前端自己记「点过下载」只能管当前会话，刷新就没了；
    #    用户刷新页面后再点同一个种子 → 又下一遍。
    #    而且「点过」≠「下完了」，用户点了但删掉种子，不该显示已下载。
    #
    # 只取 completed / paused 两种：
    #   completed → 已下载（真的下完）
    #   paused    → 下过但没下完，也标记出来让用户知道别重复下
    #   deleted   → **不算**（用户删了种子，说明不要了，应该能重新下）
    _mark_downloaded(groups)

    # 本地二次过滤（服务端筛不了的位）
    #
    # 哪些位需要本地补筛：
    #   free_only  → 两家服务端都没有「只看免费」参数，必须本地筛
    #   cnsub_only → 馒头服务端支持 labels=["中字"]；肉丝不支持，本地补
    #   res4k      → 馒头服务端支持 labels=["4k"]；肉丝不支持，本地补
    #
    # ⚠️ 这些位必须同时进缓存键，否则开了筛选会命中未筛选的旧缓存。
    # ------------------------------------------------------------------
    # 统一本地筛选（2026-12-07 改）
    # ------------------------------------------------------------------
    # 之前：馒头交给服务端 labelsNew 筛，Rousi 不支持就原样混进来 ——
    #       开「中字」看到的是筛过的和没筛的混在一起。
    # 现在：两家的行都走 core.filters 本地判定，口径一致。
    #
    # ⚠️ 浏览路径的 parsed 是现算的（filters._parsed 里调
    #    recognize.enrich_from_site_row），纯本地 CPU，不发请求。
    #
    # ⚠️ 2026-12-13 修：原来这层被 `if free_only or cnsub_only...` 包着，
    #    kind 筛选时根本不进来 —— 于是「无码」只靠站点侧过滤（肉丝不支持，
    #    100 条全量混入）。现在无条件调用，kind 由 _filter_groups 内部处理。
    # 广场无条件排除欧美 / gay 内容（所有 kind 与筛选都生效）
    before_region = len(groups)
    groups = _drop_western_gay(groups)
    dropped_region = before_region - len(groups)
    if dropped_region:
        messages.append(f"已排除欧美/gay {dropped_region} 条")

    before = len(groups)
    groups = _filter_groups(
        groups,
        free_only=free_only,
        cnsub_only=cnsub_only,
        res4k=res4k,
        ai_only=ai_only,
        kind=kind,
    )
    if (free_only or cnsub_only or res4k or ai_only) and before and not groups:
        parts = []
        if free_only:
            parts.append("免费")
        if cnsub_only:
            parts.append("中字")
        if res4k:
            parts.append("4K")
        if ai_only:
            parts.append("AI破解")
        messages.append(f"{'+'.join(parts)}筛选后无结果（原 {before} 条均不符）")
    elif kind in ("censored", "uncensored") and before and not groups:
        label = "无码" if kind == "uncensored" else "有码"
        messages.append(f"{label}分类下暂无结果（原 {before} 条均不符）")

    # ---------------------------------------------------------------
    # 筛选后不够 → 自动往后翻页补齐（2026-12-07 修用户反馈）
    # ---------------------------------------------------------------
    # 问题：免费种子在时间序列里**稀疏分布**。
    #   馒头分类 437 有 540 条共 6 页，第 1 页 100 条里只有 1 条 FREE
    #   （其余是 PERCENT_50 和 NORMAL）。
    #   只筛当页 → 用户开着「免费」点「加载更多」，永远只有 1-2 条。
    #
    # 站点网页上「很多免费」是因为那里可以按促销状态排序/筛选；
    # 馒头 API 的 search 接口没有这个参数，只能翻页捞。
    #
    # 所以：筛完不够就往后再抓（最多 backfill_pages 页），
    # 把稀疏分布里那些免费种子捞出来。抓到的页不单独缓存，
    # 只并进当前这次结果。
    if backfill_pages > 0 and len(groups) < limit_or_default(limit):
        groups, messages = _backfill_filtered(
            page=page, kind=kind, kw=kw, sites=sites,
            ai_only=ai_only, free_only=free_only,
            cnsub_only=cnsub_only, res4k=res4k,
            groups=groups, messages=messages,
            max_extra=backfill_pages,
            target=limit_or_default(limit),
            rule=rule,
            seen_sites=usable,
        )

    # ⚠️ 中字 / 4K **不做本地二次过滤**（2026-12-05 实测踩过）。
    #
    # 原插件 sitesearch.py::browse() 的注释已经写明了：
    #   「这里**不做**打分与标签过滤：标签位由调用方按候选字段统一判定，
    #     否则『服务端按标签筛过一遍、本地又按另一套口径筛一遍』
    #     会把两边口径的差集悄悄吃掉。」
    #
    # 实测证据：馒头传 labelsNew=["中字"] 返回 100 条，服务端已筛好；
    # 但我本地再按 parsed.has_sub 筛一遍 → 100 条全灭（has_sub 是 None，
    # 因为浏览路径没有跑 recognize 的完整解析）。结果「免费+中字」= 0。
    #
    # 所以：馒头服务端筛过的位，本地一律不再碰。
    # 肉丝不支持这两个标签，它的结果里本来就不该被这两个开关影响 ——
    # 与其用不一致的口径误杀，不如保持「开关只对支持它的站点生效」。

    # 补封面：三步走，成本从低到高
    #   ⓪ 本地缓存 num2thumb（零请求，命中率随使用时间上升）
    #   ① 跨站复用（零成本，同番号借别的站的图）
    #   ② javdb 补（有外部请求，限流+封禁，只补前 10 个）
    #
    # ⚠️ 顺序不能反。缓存放最前是因为它免费且量大 ——
    #    一页 185 条里常有上百条已经在缓存里，先补完这些，
    #    后面 javdb 那 10 个额度才留给真正没见过的番号。
    _apply_thumb_cache(groups)
    _reuse_cross_site_covers(groups)
    # 补图数量 24 → 10（2026-12-05）：
    # javdb 每个请求间隔 2.2 秒，24 个就是 53 秒 —— 用户等不起，
    # 而且请求越密集越容易被判异常抓取。10 个只要 22 秒，
    # 首屏前几张卡有图就够了，剩下的滚动到详情页再补。
    # 缓存和跨站复用之后仍缺的，才花 javdb 额度。10 → 16：
    # 因为前面两步已经消化掉大部分，剩下的是真正的新番号，
    # 多补 6 个能把「首次冷启动」的空白期缩短一半。
    # cover_budget=0 时完全跳过 javdb 补图（预热脚本 / 封禁期用）
    #
    # ⚠️ 封禁期间必须跳过。_enrich_covers 内部虽然也判断 is_banned()，
    #    但那是「发请求失败后才知道」；这里先看一眼状态，直接不发。
    #    封禁期间反复试探会延长封禁期，这是 2026-12-05 踩过的坑。
    from ..clients import javdb as _javdb

    if cover_budget > 0 and not _javdb.is_banned():
        _enrich_covers(groups, limit=cover_budget)

    # ③ DMM 直连兜底：javdb 封禁 / 查不到时，按番号猜官方封面。
    #    不消耗任何账号额度，纯 HTTP 探测。实测 Rousi 独有的番号
    #    约一半能在 DMM 命中（老片 mono 路径存在，新片走 awsimgsrc 会 404）。
    #
    # ⚠️ 2026-12-06 改：DMM 也是网络请求（HEAD 探测），40 个串行要 3~5 秒。
    #    和 javdb 补图一样挪出同步路径：cover_budget=0 时完全不补，
    #    缺图由前端调 /api/pt-square/cover 按需补。
    if cover_budget > 0:
        _fill_by_dmm(groups, limit=cover_budget * 2)

    # ④ 组排序 —— 对齐 M-Team /browse/adult 首页：按最新发布时间倒序。
    #
    #    有番号的组排前面（否则欧美无番号合集包会顶到最前，不是首页的 JAV），
    #    组内再按组内最新 created_at 倒序 —— 让 JUR-057 / MIMK-284 这类
    #    最新发布的番号排在最前，和网页首页一致。
    #    两次稳定排序：第一次按时间倒序，第二次按「有番号优先」分组，
    #    组内保持第一次的时间倒序。时间字符串 'YYYY-MM-DD HH:MM:SS' 字典序即时间序。
    groups.sort(
        key=lambda g: str(g.get("latest_created_at") or ""),
        reverse=True,
    )
    groups.sort(key=lambda g: 0 if g.get("has_number") else 1)

    # limit 截断：搜索场景必须生效，否则前端「显示 40 条」是假的
    total_groups = len(groups)
    if limit and limit > 0:
        groups = groups[: int(limit)]

    out = {
        "items": groups,
        "sites": [{"name": s.get("name"), "adapter": site_client.detect_adapter(s)} for s in usable],
        "total": total_groups,           # 聚合后的真实组数（截断前）
        "shown": len(groups),            # 本次返回的组数
        "page": page,
        "has_more": has_more_any or total_groups > len(groups),
        "messages": messages,
        "keyword": kw,
    }
    _cache_set(ck, out)
    return out


def _reuse_cross_site_covers(groups: List[Dict[str, Any]]) -> int:
    """
    跨站封面复用：用同番号在别的站找到的封面，补上本站没有的。

    为什么需要（2026-12-05 实测）：
      Rousi 的列表接口**完全不返回封面字段** —— 实测 raw 里只有
      anonymous/category/created_at/downloads/id/leechers/promotion/
      seeders/size/subtitle/title/uploader/uuid，没有任何图片字段。
      原插件也一样拿不到，它靠 `_cover_of()` 走 javdb 详情缓存补。

      但 javdb 有限流（1.5s/次）且会封禁（实测封了 8 小时），
      封禁期间 Rousi 的卡片就全空 —— 这不是 bug，是数据源缺失。

      而馒头接口自带 `imageList`（DMM 官方封面）。同一部片如果馒头也有，
      直接把馒头的封面拿过来，零成本、零外部请求。

    :return: 补上的组数
    """
    if len(groups) < 2:
        return 0

    # 先建「番号 → 封面」索引，只收已经有封面的组
    by_num: Dict[str, str] = {}
    for g in groups:
        cover = str(g.get("cover") or "").strip()
        if not cover:
            continue
        num = _norm_number(g.get("number") or "")
        if num:
            by_num.setdefault(num, cover)

    if not by_num:
        return 0

    filled = 0
    for g in groups:
        if str(g.get("cover") or "").strip():
            continue
        num = _norm_number(g.get("number") or "")
        cover = by_num.get(num)
        if cover:
            g["cover"] = cover
            g["cover_from"] = "cross-site"
            filled += 1
    return filled


def _enrich_covers(groups: List[Dict[str, Any]], limit: int = 24) -> None:
    """
    给聚合结果补封面：用番号查 javdb。

    ⚠️ javdb 有严格限流（1.5s/次）且会被封禁，所以：
      - 封禁中直接跳过（封面留空，前端用番号占位图）
      - 只补前 limit 个，失败不重试（详情页会再补）
      - 有缓存命中就很快，实际只有首次慢

    站点（馒头/Rousi）的接口本身不返回封面，封面只能来自 javdb。
    """
    from ..clients import javdb

    jc = javdb.get_client()
    if not jc.available():
        return

    # ⚠️ 封禁时**不要直接 return**（2026-12-05 改）。
    #    detail() 内部第一步就是查缓存，封禁期间缓存里的老封面完全可用 ——
    #    直接 return 会把「已经查到过的封面」也一起丢掉，用户看到一片空白。
    #    改成：封禁时只读缓存（由 detail() 自己判断），不再发新请求。
    banned = javdb.is_banned()

    # 整段补图的时间上限。javdb 单次约 0.7s + 间隔 2.2s，10 个理论 29s；
    # 再加网络抖动很容易破 40s，整页就卡住了。
    # 到点就收手，剩下的封面下次刷新或进详情页再补 —— 用户不该为了一张图等半分钟。
    import time as _time

    deadline = _time.monotonic() + 25.0

    filled = 0
    pending_thumbs: List[Tuple[str, str]] = []
    for g in groups:
        if filled >= limit:
            break
        if _time.monotonic() >= deadline:
            break
        if g.get("cover"):
            continue
        num = g.get("number") or ""
        if not g.get("has_number") or not num:
            continue

        try:
            d = jc.detail(num, priority=2)
        except Exception:
            continue

        if not d:
            # 封禁中且缓存未命中 → 后面的也都不会命中，直接停
            if banned:
                break
            # 撞到限流就停手，别继续打
            if javdb.is_banned():
                break
            continue

        cover = d.get("cover_url") or d.get("thumb_url") or ""
        if cover:
            from urllib.parse import quote

            wrapped = (f"/api/img?url={quote(cover, safe='')}"
                       + (f"&number={quote(num, safe='')}&slot=poster" if num else ""))
            g["cover"] = wrapped
            g["title_jp"] = d.get("title") or ""
            # ⚠️ 必须落缓存。否则每次刷新都要重新查 javdb，
            #    185 条一页永远只能补 24 个（限流），剩下的一直空着。
            #    写进 num2thumb 后，下次广场直接命中，零请求。
            pending_thumbs.append((num, wrapped))
            filled += 1

    _thumbs_put_many(pending_thumbs)

def fill_cover_for(number: str) -> str:
    """
    给单个番号补封面，供前端按需调用（原插件 queueThumb 的服务端对应物）。

    顺序（照原插件的补图链路）：
      0. 本地缓存 num2thumb（广场/详情/补图共用的 dict）—— 零请求
      0b. 失败标记 num2thumb_fail（24h）—— 补不到也别每次刷新重打站点
      1. DMM 直连 —— 不耗 javdb 额度，命中同样落缓存
      2. javdb 实时查 —— 只在前面都没有时，且受全局限流约束

    ⚠️ 历史坑：这里曾读 `num2thumb:<norm>` 单键，而广场/详情写的是
       `num2thumb` 字典 —— 两边对不上，订阅页每次都重新取图。读回
       返回给浏览器的地址必须是 `/api/img` 代理地址，不能是 javdb 原图，
       否则浏览器直连图床 403 裂图。

    :return: 封面 URL（相对本服务的 /api/img 代理地址），补不到返回 ""
    """
    from urllib.parse import quote
    from ..core import recognize

    # 整句标题 / 关键词不是番号：recognize 提不出就别拿去猜图床
    num = recognize.extract_number(str(number or "")) or str(number or "").strip()
    if not num:
        return ""
    norm = _norm_for_thumb(num)
    # 正常番号归一化后 6~12 位；过长的必是标题/关键词，别浪费请求
    if not norm or len(norm) > 20:
        return ""

    # 0. 成功缓存（与广场/详情同一个 num2thumb 字典）
    cache = _thumbs_load()
    if norm in cache:
        return str(cache.get(norm) or "").strip()

    # 0b. 24h 内补失败过：直接放弃，下次刷新不再打站点
    if norm in _thumb_fails_load():
        return ""

    def _wrap(url: str) -> str:
        return (f"/api/img?url={quote(url, safe='')}"
                f"&number={quote(num, safe='')}&slot=poster")

    # 1. DMM（自带内存缓存，不耗 javdb 额度）；命中也要落盘
    dmm = _dmm_cover_probe(num)
    if dmm:
        wrapped = _wrap(str(dmm).strip())
        _thumbs_put(num, wrapped)
        return wrapped

    # 2. javdb 实时（封禁期直接跳过，避免延长封禁）
    from ..clients import javdb as _javdb

    if not _javdb.is_banned():
        try:
            jc = _javdb.get_client()
            d = jc.detail(num, with_magnets=False, priority=2)
            cover = ""
            if isinstance(d, dict):
                cover = str(d.get("cover") or d.get("thumb") or "").strip()
            if cover:
                wrapped = _wrap(cover)
                _thumbs_put(num, wrapped)
                return wrapped
        except Exception as e:
            logger.debug(f"fill_cover_for({num}) javdb 失败：{e}")

    # 3. 补不到也记住，避免每次进订阅页都重试同一个番号
    _thumb_fail_put(norm)
    return ""

def find_by_number(number: str, allow_search: bool = True) -> List[Dict[str, Any]]:
    """
    按番号找 PT 种子（详情页用来把 PT 下载链接和磁力放一起）。

    两段式：
      1. 先查广场页面缓存 —— 零成本，广场刷过的番号立刻命中；
      2. 没命中且 allow_search=True 时，向各站点按番号搜一次，
         结果单独缓存 10 分钟（SEARCH_TTL）。

    ⚠️ 2026-12-06 改：原来只查缓存。但演员作品史里的番号
       （几十上百部老片）几乎不会出现在广场最新列表里，
       于是「从演员点进作品详情」永远只有磁力、没有 PT 链接。
       现在补上按需搜索，并用 10 分钟缓存把请求量压住 ——
       同一部片反复开关详情不会重复扫站。

    :return: [{site_id, site_name, torrent_id, title, size, seeders, page_url}]
    """
    raw = str(number or "").strip()
    if not raw:
        return []

    # target 用于**比较**（去空格、大写，规避 "SSIS 334" / "ssis-334" 差异）
    target = raw.upper().replace(" ", "")
    # 但搜站点要用**原样字符串** —— 删了空格馒头搜不到
    # （"COLLECTIONOFMAOXIANSHENGPACK" 命中不了 "Collection of maoxiansheng pack"）
    search_kw = raw

    # 独立缓存：按番号存，10 分钟
    ck = f"ptbynum:{target}"
    hit = _cache_get(ck)
    if hit is not None:
        return hit
    found: List[Dict[str, Any]] = []
    seen = set()

    # 遍历广场页面缓存，找这个番号。
    # 每页最多 40 组，几十个 key 也就毫秒级；持锁时间极短。
    with _lock:
        snapshot = list(_cache.items())

    for _key, entry in snapshot:
        # 缓存条目结构：(value, expire_at, created_at)
        val = entry[0] if isinstance(entry, (tuple, list)) and entry else entry
        if not isinstance(val, dict):
            continue
        groups = val.get("items")
        if not isinstance(groups, list):
            continue
        for g in groups:
            if not isinstance(g, dict):
                continue
            gnum = str(g.get("number") or "").strip().upper().replace(" ", "")
            if gnum != target:
                continue
            for t in g.get("torrents") or []:
                if not isinstance(t, dict):
                    continue
                k = (t.get("site_id"), t.get("torrent_id"))
                if k in seen:
                    continue
                seen.add(k)
                sp = _spec_of(t)
                found.append(
                    {
                        "site_id": t.get("site_id"),
                        "site_name": t.get("site_name") or "",
                        "torrent_id": t.get("torrent_id"),
                        "title": t.get("title") or "",
                        "size": t.get("size") or 0,
                        "seeders": t.get("seeders") or 0,
                        "resolution": sp["resolution"],
                        "has_sub": sp["has_sub"],
                        "is_ai": sp["is_ai"],
                        "is_uncensored": sp["is_uncensored"],
                        "video_codec": sp["video_codec"],
                        "discount_label": t.get("discount_label") or "",
                        "page_url": t.get("page_url") or "",
                    }
                )
    if found:
        _cache_set(ck, found, ttl=SEARCH_TTL)
        return found

    # 缓存没命中 → 按需搜站点（只搜一次，结果缓存 10 分钟）
    if not allow_search:
        return []

    found = _search_sites_by_number(search_kw, target)
    _cache_set(ck, found, ttl=SEARCH_TTL)
    return found


def _spec_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    从一行种子里抽规格标签：分辨率 / 中字 / 无码 / AI破解 / 编码。

    三个来源，优先级从高到低：
      1. row["parsed"]        —— 广场浏览路径已解析好
      2. raw.labelsNew        —— 馒头搜索给的标签数组，如 ['中字','4k','AI破解']
      3. raw.standard/videoCodec —— 馒头数字编码（standard 6=4K，16=H265）

    ⚠️ 2026-12-06：搜索分支的行没有 parsed，raw 里明明有 labelsNew，
       却没解析，导致详情页每颗 PT 种子只有站点名和促销标签，
       「4K / 中字 / 无码」全不显示。
    """
    out = {
        "resolution": "",
        "has_sub": False,
        "is_ai": False,
        "is_uncensored": False,
        "video_codec": "",
    }

    p = row.get("parsed") if isinstance(row.get("parsed"), dict) else None
    if p:
        out["resolution"] = p.get("resolution") or ""
        out["has_sub"] = bool(p.get("has_sub"))
        out["is_ai"] = bool(p.get("is_ai"))
        out["is_uncensored"] = bool(p.get("is_uncensored"))
        out["video_codec"] = p.get("video_codec") or ""

    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}

    # labelsNew（M-Team）: ['中字', '4k', 'AI破解', '无码']
    labels = raw.get("labelsNew") or row.get("labels") or []
    if isinstance(labels, str):
        labels = [x.strip().strip("'\"") for x in labels.strip("[]").split(",")]
    if isinstance(labels, list):
        low = [str(x).strip().lower() for x in labels]
        text = " ".join(low)
        if not out["has_sub"] and ("中字" in text or "字幕" in text):
            out["has_sub"] = True
        if not out["is_ai"] and ("ai" in text):
            out["is_ai"] = True
        if not out["is_uncensored"] and ("无码" in text or "無碼" in text or "破解" in text):
            out["is_uncensored"] = True
        if not out["resolution"]:
            if "4k" in text or "2160" in text:
                out["resolution"] = "4k"
            elif "1080" in text:
                out["resolution"] = "1080p"
            elif "720" in text:
                out["resolution"] = "720p"

    # 中文副标题里也常写规格（"4k高清破解 无水印"）
    if not out["resolution"] or not out["is_uncensored"] or not out["has_sub"]:
        desc = str(raw.get("smallDescr") or row.get("description") or "").lower()
        if not out["resolution"]:
            if "4k" in desc or "2160" in desc:
                out["resolution"] = "4k"
            elif "1080" in desc:
                out["resolution"] = "1080p"
        if not out["is_uncensored"] and ("无码" in desc or "破解" in desc or "无水印" in desc):
            out["is_uncensored"] = True
        if not out["has_sub"] and ("中字" in desc or "中文字幕" in desc or "字幕" in desc):
            out["has_sub"] = True

    # 馒头数字编码兜底：standard 6=4K / 16=H265
    if not out["resolution"]:
        std = str(raw.get("standard") or "")
        if std == "6":
            out["resolution"] = "4k"
    if not out["video_codec"]:
        vc = str(raw.get("videoCodec") or "")
        out["video_codec"] = {"16": "H265", "17": "H265", "1": "H264"}.get(vc, "")

    return out


#: 按番号搜站点的整体预算（秒）。
#:
#: ⚠️ 2026-12-07 为什么必须有这个预算：
#:   详情页同步等这段搜索。原来 `for site in sites` 串行，
#:   馒头 + Rousi 各 15s 超时，最坏 30s+，直接拖穿反代窗口 → 用户看到 502。
#:   实测 Rousi 读超时能卡满 46 秒（_request 默认 40s 那版更糟）。
#:   现在并行 + 总预算 12s：任何一个站卡住，到点就放弃它，
#:   另一个站的结果照常返回。宁可少一个站的种子，也不能让详情页打不开。
SEARCH_BUDGET = 12.0


def _search_sites_by_number(
    keyword: str, target: str = ""
) -> List[Dict[str, Any]]:
    """
    向已启用的站点按关键词搜一次，返回归一化后的种子行。

    :param keyword: 发给站点的**原样**搜索词（保留空格，如 "Collection of maoxiansheng pack"）
    :param target:  用于匹配比较的归一化番号（去空格、大写）；不传则用 keyword 归一化

    只搜「有 API 且已启用」的站（馒头/Rousi），不做全站遍历；
    单站失败不影响其它站。

    ⚠️ 2026-12-07 改并行：原来串行遍历，一个站超时就把整页拖死。
       现在各站并发，整体限时 SEARCH_BUDGET，超时的站直接丢弃。
    """
    target = target or keyword.upper().replace(" ", "")
    out: List[Dict[str, Any]] = []
    seen = set()

    try:
        from ..runtime import db
        from ..clients import sites as site_client

        sites = [
            s
            for s in db.list_sites()
            if s.get("is_active") and site_client.is_supported(s)
        ]
    except Exception as e:
        logger.warning(f"读站点列表失败：{e}")
        return []

    if not sites:
        return []

    logger.info(f"[PT按番号] 开始搜索 {keyword!r}（比对 {target}），启用站点 {len(sites)} 个")

    # ---------------------------------------------------------------
    # 并发搜各站，整体限时 SEARCH_BUDGET
    # ---------------------------------------------------------------
    # as_completed(timeout=) 到点会**抛 TimeoutError**，不是静默结束，
    # 所以必须 try 住，并把已完成的部分结果照常处理。
    results: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
    pool = ThreadPoolExecutor(max_workers=max(1, len(sites)))
    try:
        futures = {
            pool.submit(site_client.search_site, site, keyword): site for site in sites
        }
        try:
            for fut in as_completed(futures, timeout=SEARCH_BUDGET):
                site = futures[fut]
                try:
                    rows, err = fut.result(timeout=1)
                except Exception as e:
                    logger.warning(f"[PT按番号] 搜索 {site.get('name')} 异常：{e}")
                    continue
                logger.info(
                    f"[PT按番号] {site.get('name')}: rows={len(rows or [])} msg={err}"
                )
                if rows:
                    results.append((site, rows))
        except TimeoutError:
            # 到点还没回来的站，直接放弃（它自己的线程会因 timeout 自然结束）
            slow = [s.get("name") for f, s in futures.items() if not f.done()]
            logger.warning(
                f"[PT按番号] {target} 超预算 {SEARCH_BUDGET}s，放弃未完成站点：{slow}"
            )
    finally:
        # 不 join：卡住的线程由 urllib 自己的 timeout 收尾，不能在这里等它
        pool.shutdown(wait=False)

    for site, rows in results:
        for r in rows:
            if not isinstance(r, dict):
                continue

            # -------------------------------------------------------
            # 番号匹配：站点的搜索结果行**没有 number 字段**
            # -------------------------------------------------------
            # ⚠️ 2026-12-06 踩的坑：馒头 search 返回的行里
            #    number=None，番号只在 title 里（"SSIS-334 河北彩花が…"）。
            #    我原来写 `num = r.get("number")` → 恒为 None →
            #    `if num and num != target` 永远不成立 → 全部放行？不对，
            #    是反过来：`num` 为 None 时条件短路，行全被放行，
            #    但后面 `_group_by_number` 又靠 number 分组，最终查不到。
            #    正确做法：用 recognize 从 title 提番号再比对。
            num = str(r.get("number") or "").strip().upper().replace(" ", "")
            if not num:
                got = recognize.extract_number(str(r.get("title") or ""))
                num = str(got or "").strip().upper().replace(" ", "")
            # -------------------------------------------------------
            # 番号匹配
            # -------------------------------------------------------
            # 标准番号（SSIS-334）走精确匹配；
            # 但「合集包 / 非标准标题」根本不是番号格式
            # （例："Collection of maoxiansheng pack"），
            # recognize 提不出来 —— 这类不能直接丢掉，
            # 否则 javdb 查不到、PT 明明有的合集就彻底看不见了。
            if num:
                if num != target:
                    continue
            else:
                # 提不出番号：退化成「搜索词确实出现在标题里」才算命中
                title_low = str(r.get("title") or "").lower()
                probe = str(target or "").lower().replace(" ", "")
                if probe and probe not in title_low.replace(" ", ""):
                    continue

            tid = r.get("torrent_id") or r.get("id")
            k = (site.get("id"), tid)
            if k in seen:
                continue
            seen.add(k)
            spec = _spec_of(r)
            out.append(
                {
                    "site_id": site.get("id"),
                    "site_name": site.get("name") or "",
                    "torrent_id": tid,
                    "title": r.get("title") or "",
                    "size": r.get("size") or 0,
                    "seeders": r.get("seeders") or 0,
                    "resolution": spec["resolution"],
                    "has_sub": spec["has_sub"],
                    "is_ai": spec["is_ai"],
                    "is_uncensored": spec["is_uncensored"],
                    "video_codec": spec["video_codec"],
                    "discount_label": r.get("discount_label") or "",
                    "page_url": r.get("page_url") or "",
                }
            )

    logger.info(f"按番号搜 PT：{target} → {len(out)} 条")
    return out


