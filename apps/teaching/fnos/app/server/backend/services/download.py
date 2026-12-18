"""
下载服务：取下载地址 → 下载种子 → 推送 qB/TR → 写台账。
"""

import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..clients import qbittorrent, sites as site_client
from ..db.conn import Database
from ..core import recognize, scoring

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _qb_tags(raw: Any) -> str:
    """把下载配置里的标签文本规整成 qB 的 tags 参数（逗号分隔、去重保序）。

    支持中英文逗号/分号分隔；qB 的 torrents/add 只收一个逗号分隔字符串。
    """
    if isinstance(raw, (list, tuple, set)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[,，;；]+", str(raw or ""))
    out: List[str] = []
    for part in parts:
        t = part.strip()
        if t and t not in out:
            out.append(t)
    return ",".join(out)


def _infohash_from_bytes(torrent_bytes: bytes) -> str:
    """P2-9：从 .torrent 内容算 infohash（bencode 的 info 段 SHA1）。

    比「推完 qB 再轮询 torrents/info」可靠得多 —— qB 的 add 接口
    不返回 hash，原 _find_hash 靠 1.5s×6 轮轮询猜，慢且会漏。
    解析失败返回空串，调用方回退到 _find_hash。
    """
    return _infohash_raw_slice(torrent_bytes)


def _infohash_raw_slice(data: bytes) -> str:
    """从顶层 bencode dict 中定位 info 键对应的原始字节切片并 SHA1。"""
    import hashlib

    def skip(pos: int) -> int:
        c = data[pos : pos + 1]
        if c == b"i":
            return data.index(b"e", pos) + 1
        if c in (b"l", b"d"):
            pos += 1
            while data[pos : pos + 1] != b"e":
                pos = skip(pos)
            return pos + 1
        colon = data.index(b":", pos)
        return colon + 1 + int(data[pos:colon])

    try:
        if data[0:1] != b"d":
            return ""
        pos = 1
        while data[pos : pos + 1] != b"e":
            k_end = data.index(b":", pos)
            k_len = int(data[pos:k_end])
            key = data[k_end + 1 : k_end + 1 + k_len]
            val_start = k_end + 1 + k_len
            val_end = skip(val_start)
            if key == b"info":
                return hashlib.sha1(data[val_start:val_end]).hexdigest()
            pos = val_end
    except Exception:
        return ""
    return ""


class DownloadService:
    """下载服务。"""

    def __init__(self, db: Database):
        self.db = db
        #: sync_states 进程内互斥：HTTP /downloads 与刮削监控可能同时触发同步
        self._sync_lock = threading.Lock()
        #: 最近一轮 sync_states 从 qB torrents/info 拿到的实时速度（字节/秒）：
        #: key -> (下载速度, 上传速度)。不落库，qB 不可达时保持上一轮快照不动。
        self._speed_cache: Dict[str, Tuple[float, float]] = {}

    # ------------------------------------------------------------------

    def _site_by_id(self, site_id: int) -> Optional[Dict[str, Any]]:
        """按 id 找站点配置。"""
        from . import siteconfig

        sites, err = siteconfig.sites()
        if err:
            return None
        for s in sites:
            if s.get("id") == site_id:
                return s
        return None

    def _get_qb(self) -> Tuple[Optional[qbittorrent.QBClient], str]:
        """构造 qB 客户端。"""
        from . import siteconfig

        cfg, err = siteconfig.qb_config()
        if err:
            return None, err
        if not cfg:
            return None, "没有配置 qBittorrent"

        client = qbittorrent.QBClient(
            host=cfg.get("host") or "",
            username=cfg.get("username") or "",
            password=cfg.get("password") or "",
        )
        ok, msg = client.login()
        if not ok:
            return None, msg
        return client, ""

    def _rule(self) -> Dict[str, Any]:
        """读下载规则（存 kv）。"""
        saved = self.db.kv_get("rule") or {}
        return {**scoring.DEFAULT_RULE, **saved}

    def _site_proxy(self, site: Dict[str, Any]) -> str:
        """
        取种子文件（dlv2 CDN）该走的代理。

        ⚠️ 2026-12-08 为什么取种要单独判代理（SDMM-231 推送失败实战）
        ------------------------------------------------------------
        M-Team 的**搜索/换票**走 `api.m-team.cc/api/...`，直连 0.85~1.4s，完全正常。
        但**取种子**走 `api.m-team.cc/api/rss/dlv2`，会 302 到 CDN 拉真文件，
        这一段直连被丢包卡死。同一条 URL 实测：

            直连 #1: 51.31s  TimeoutError   ❌
            直连 #2:  4.44s  OK
            代理 #1:  0.82s  OK             ✅
            代理 #2:  1.19s  OK             ✅
            代理 5 连测: 0.79 / 1.10 / 1.13 / 1.16 / 1.16s，5/5 成功

        这解释了为什么问题藏很久：详情页、PT 列表、搜索全部正常，
        **只有点「下载」才炸**，而且报错文案是「取种超时」，看着像站点问题。

        设计边界（不改 siteconfig 的既有约定）
        --------------------------------------
        `_proxy_url_for` 的约定是「站点 proxy=0 就直连」，那是为了不让内网站点
        被塞进代理。这个约定对**搜索**是对的，对**取种**不成立 ——
        所以这里不复用 siteconfig 的判断，只在取种这一个环节兜底：
          1. 站点显式配了 proxy_url → 用它
          2. 否则用全局代理（settings.proxy，若启用）
          3. 全局也没配 → 返回空串 = 直连（保持旧行为）
        """
        own = str(site.get("proxy_url") or "").strip()
        if own:
            return own
        return self._global_proxy()

    def _global_proxy(self) -> str:
        """读全局代理配置，返回可用代理 URL。

        与 siteconfig.global_proxy() 统一口径：全局只提供地址，走不走由调用方决定，
        不再要求额外的 enabled 字段（设置面板保存的也只有 url/no_proxy）。
        """
        try:
            # ⚠️ 用 get_setting，不是 kv_get ——
            #    代理配置在 settings 表（key='proxy'），kv_get 读的是 kv 表，读不到。
            cfg = self.db.get_setting("proxy") or {}
            if not isinstance(cfg, dict):
                return ""
            return str(cfg.get("url") or "").strip()
        except Exception:
            logger.debug("读全局代理配置失败", exc_info=True)
            return ""

    # ------------------------------------------------------------------

    def download(
        self,
        site_id: Any,
        torrent_id: str,
        title: str = "",
        number: str = "",
        size: int = 0,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
    ) -> Dict[str, Any]:
        """
        下载指定种子并推送 qB。

        ``site_id`` 有两种形态（都是字符串化后比较，调用方不用关心类型）：

        * **数字站点 id**：PT 站（馒头 / Rousi 等），走换票 → 取种子字节 → 推 qB；
        * **``bt:<源id>``**：外部 BT / 资源库源，没有换票流程，
          ``torrent_id`` 本身就是磁力链或 HTTP 种子地址，直接交给 qB 拉。

        外部源之所以能这么做：qB 自己能取磁力和直链，不需要我们代取种子字节；
        而 PT 站有 referer/换票保护，必须本服务取回再喂给 qB。

        :return: {ok, hash, name, error}
        """
        rule = self._rule()
        save_path = save_path or rule.get("savePath") or ""
        category = category or rule.get("category") or ""
        tags = _qb_tags(rule.get("downloadTags") or "")

        # 0) 外部 BT 源：直推磁力/直链
        raw_site = str(site_id or "").strip()
        if raw_site.startswith("bt:"):
            return self._download_external(
                raw_site[3:],
                torrent_id,
                title=title,
                save_path=save_path,
                category=category,
                tags=tags,
                paused=paused,
            )

        # 1) 找站点
        site = self._site_by_id(site_id)
        if not site:
            return {"ok": False, "error": f"站点 {site_id} 不存在"}

        adapter = site_client.detect_adapter(site)
        if not site_client.is_supported(site):
            return {"ok": False, "error": f"{site.get('name')} 暂不支持直接下载"}

        # 2) 取下载地址（换票）
        #    ⚠️ 换票和取种都必须走同一个代理。实测馒头搜索/换票直连正常，
        #    但 dlv2 取种直连能卡 51 秒、走代理 1 秒（见 _site_proxy 注释）。
        proxy = self._site_proxy(site)
        url, err = site_client.get_download_url(site, torrent_id, proxy=proxy)
        if err:
            logger.warning(f"取下载地址失败 {site.get('name')}/{torrent_id}: {err}")
            return {"ok": False, "error": f"取下载地址失败：{err}"}

        # 3) 取回种子字节
        #
        # M-Team 的 dlv2 必须带 `Accept: application/x-bittorrent,...` 才返回真种子，
        # 否则 302 到 google.com。交给 qB 拉链接不可行——qB 不带这个头。
        #
        # ⚠️ 超时策略（2026-12-07 重新定标，用户实测反馈 502）
        #
        # 原配置：35s 单次 + 超时重试 1 次 = 最坏 70s，加上换票和推 qB
        # 一共能跑到 85s。这个时长会撞穿反向代理的空闲超时，
        # 用户看到「响应异常 (HTTP 502)」，但后端其实还在跑、种子也进 qB 了 ——
        # 最难受的组合：报错了，实际成功了，用户不知道到底成没成。
        #
        # 现在：20s 单次，超时**不重试**（直接失败并明确告知）。
        # 20s 的依据是实测分布 —— M-Team 4.7~17.5s、Rousi 13.7s，
        # 20s 覆盖绝大多数成功case；跑不到的说明站点侧有问题，
        # 重试只会让用户多等 20s 再拿到同一个错误，还多消耗一次站点额度。
        #
        # ⚠️ 2026-12-08 补充：上面这段定标是在**直连**前提下做的，那个分布本身就是
        #    被丢包拖出来的假象。走代理后实测 0.79~1.19s（5/5 成功），
        #    20s 现在有 20 倍余量，非常安全。
        #
        # ⚠️ 2026-12-08 缓存：fetch_torrent_file 内部按 md5(url) 缓存 10 分钟。
        #    重试/连点场景直接命中缓存，不再重复消耗站点额度
        #    （M-Team 同种子每天限 10 次 —— SDMM-231 就是被重试烧掉的）。
        torrent_bytes, err = qbittorrent.fetch_torrent_file(
            url, timeout=20, proxy=proxy, use_cache=True
        )
        if err:
            logger.warning(f"取种子失败 {title[:40]}: {err}")

            # 短时凭证链接（带 sign/t/token）失败后重试无意义：
            # 签名绑定，重试只会再烧一次额度。这里明确标注，让队列别再重试。
            expiring = qbittorrent.is_expiring_url(url)
            hint = ""
            if "timed out" in err.lower() or "timeout" in err.lower():
                hint = "（站点取种超时，种子可能已进 qB；稍后到下载器确认，或换个种子）"
            if expiring:
                hint += "［短时凭证链接，不会自动重试以免消耗站点额度］"
            return {"ok": False, "error": f"取种子失败：{err}{hint}"}

        # 4) 推 qB
        qb, err = self._get_qb()
        if err:
            return {"ok": False, "error": err}

        if category:
            qb.create_category(category, save_path)

        ok, err = qb.add_torrent(
            torrent_bytes,
            save_path=save_path,
            category=category,
            paused=paused,
            tags=tags,
        )
        if not ok:
            logger.warning(f"推送 qB 失败 {title[:40]}: {err}")
            return {"ok": False, "error": f"推送 qB 失败：{err}"}

        # 5) 找 hash 并写台账
        # P2-9：优先从刚下载的 .torrent 字节算 infohash（本地、即时、可靠），
        # 拿不到再回退到 _find_hash 轮询 qB。
        torrent_hash = _infohash_from_bytes(torrent_bytes) or self._find_hash(qb, title, number)

        # ⚠️ 2026-12-10 key 规则已统一为 normalize_key(番号)
        # ------------------------------------------------------------
        # push_queue.enqueue 和这里现在用同一套规则，同番号只有一条记录。
        # 仍保留兜底：万一历史数据里有带 | 的旧 key，按 hash 找到就复用。
        new_key = recognize.normalize_key(number) or torch_key(title)
        key = new_key
        try:
            exist = self.db.query_one(
                "SELECT key FROM downloads WHERE key = ? LIMIT 1", (new_key,)
            )
            if not exist and torrent_hash:
                exist = self.db.query_one(
                    "SELECT key FROM downloads WHERE hash = ? LIMIT 1", (torrent_hash,)
                )
            if exist:
                key = str(exist["key"])
        except Exception as e:
            logger.debug(f"[下载] 查重失败（继续用新 key）：{e}")

        self.db.execute(
            """
            INSERT INTO downloads
                (key, number, title, actor, thumb, size, hash, hash_history, path, downloader,
                 state, source, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET
                -- P2-9：换种子重复下载时旧 hash 并入 history，别让 qB 里的旧种子成孤儿。
                hash = excluded.hash,
                hash_history = CASE
                    WHEN excluded.hash != '' AND downloads.hash != ''
                         AND downloads.hash != excluded.hash
                    THEN TRIM(
                        downloads.hash ||
                        REPLACE(
                            REPLACE(',' || COALESCE(downloads.hash_history,'') || ',',
                                    ',' || excluded.hash || ',', ','),
                            ',' || downloads.hash || ',', ','),
                        ',')
                    ELSE COALESCE(downloads.hash_history, '')
                END,
                state=excluded.state,
                miss=0,
                last_progress=0,
                updated_at=excluded.updated_at
            """,
            (
                key,
                number,
                title,
                "",
                "",
                size,
                torrent_hash,
                "",
                save_path,
                site.get("name") or "",
                "downloading" if not paused else "paused",
                adapter,
                _now(),
                _now(),
            ),
        )

        logger.info(f"已推送 {title[:40]} → qB（{torrent_hash[:12]}）")
        return {
            "ok": True,
            "hash": torrent_hash,
            "name": title,
            "save_path": save_path,
            "category": category,
            "tags": tags,
            "paused": paused,
        }

    def _download_external(
        self,
        source_id: str,
        target: str,
        *,
        title: str = "",
        save_path: str = "",
        category: str = "",
        tags: str = "",
        paused: bool = False,
    ) -> Dict[str, Any]:
        """
        把外部 BT 源的种子直接交给 qB。

        ``target`` 可能是两种东西：

        * ``magnet:?xt=urn:btih:...`` —— 直接 ``torrents/add`` 的 url 参数；
        * ``http(s)://.../x.torrent`` —— 同样交给 qB 自己拉
          （公开站一般没有 referer 校验，不需要我们代取字节）。

        和 PT 站的区别就在这：PT 站必须本服务取回种子字节再喂 qB，
        因为它的下载地址要换票、还校验 referer/UA。
        """
        target = str(target or "").strip()
        if not target:
            return {"ok": False, "error": "外部源种子地址为空"}
        if not (target.startswith("magnet:") or target.startswith("http://") or target.startswith("https://")):
            return {"ok": False, "error": "外部源种子地址格式不支持（需 magnet 或 http(s)）"}

        qb, err = self._get_qb()
        if err:
            return {"ok": False, "error": err}

        if category:
            try:
                qb.create_category(category, save_path)
            except Exception:
                pass

        ok, err = qb.add_torrent_url(
            target,
            save_path=save_path,
            category=category,
            paused=paused,
            tags=tags,
        )
        if not ok:
            logger.warning(f"外部源推送 qB 失败 {source_id}/{title[:40]}: {err}")
            return {"ok": False, "error": f"推送 qB 失败：{err}"}

        # 磁力里能直接拿到 hash；HTTP 直链要等 qB 自己解析，这里不阻塞等待
        digest = ""
        found = re.search(r"urn:btih:([0-9a-fA-F]{40})", target, re.I)
        if found:
            digest = found.group(1).lower()

        return {
            "ok": True,
            "hash": digest,
            "name": title,
            "save_path": save_path,
            "category": category,
            "tags": tags,
            "source": f"bt:{source_id}",
        }

    def _recover_hash(self, by_hash: Dict[str, Any], title: str, number: str) -> str:
        """
        台账缺 hash 时，按标题/番号从**已有的 qB 列表**里回补。

        与 `_find_hash` 用同一套归一化口径（qB 会把空格换成点号，
        直接比字符串永远匹配不上）。

        :param by_hash: 本轮已取到的 {hash: torrent}，不额外请求 qB
        :return: 命中的 hash，没命中返回空串
        """
        import re as _re

        def canon(s: str) -> str:
            return _re.sub(r"[^a-z0-9]", "", (s or "").lower())

        nk = recognize.normalize_key(number) if number else ""
        nk_canon = canon(nk)
        title_canon = canon(title)[:40]
        if not nk_canon and not title_canon:
            return ""

        for h, t in by_hash.items():
            name = t.get("name") or ""
            nc = canon(name)
            if nk_canon and nk_canon in nc:
                return h
            if title_canon and title_canon in nc:
                return h
        return ""

    def _find_hash(self, qb: qbittorrent.QBClient, title: str, number: str) -> str:
        """
        从 qB 列表里找刚添加的种子 hash。

        qB 添加种子后不是立刻出现在 torrents/info 里（实测约需 1-2 秒），
        所以要重试几次。

        ⚠️ 匹配要点（2026-12-04 踩坑）：
        qB 会把种子名里的空格/特殊字符规范化 —— 原种子名
        `MNGS-058 2025 1080p DMM WEB-DL ...` 在 qB 里变成
        `MNGS-058.2025.1080p.DMM.WEB-DL....`（空格 → 点号）。
        所以匹配前必须把两边的分隔符统一（点/下划线/空格都去掉），
        否则明明推送成功也永远找不到 hash，前端显示失败。
        """
        import re as _re
        import time

        def canon(s: str) -> str:
            """归一化：小写 + 去掉所有非字母数字。"""
            return _re.sub(r"[^a-z0-9]", "", (s or "").lower())

        nk = recognize.normalize_key(number) if number else ""
        nk_canon = canon(nk)
        title_canon = canon(title)[:40]

        for attempt in range(6):
            try:
                items, _ = qb.torrents_info(limit=self.QB_LIST_LIMIT)
            except Exception:
                items = []

            # 1) 按番号匹配（最强信号）
            if nk_canon:
                for t in items:
                    name = t.get("name") or ""
                    if nk_canon and nk_canon in canon(name):
                        return t.get("hash") or ""

            # 2) 按归一化标题前缀匹配
            if title_canon:
                for t in items:
                    if canon(t.get("name") or "").startswith(title_canon):
                        return t.get("hash") or ""

            time.sleep(1.5)

        return ""

    # ------------------------------------------------------------------

    def download_best(
        self, keyword: str, rule: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        搜索并自动下载最优种子。

        用于订阅自动下载。
        """
        from .search import SearchService

        searcher = SearchService()
        # 规则里的「限定站点」按名字存，search() 按 id 过滤，这里做一次映射。
        # 不选 = 搜全部，与界面提示「不选 = 搜索全部已配置站点」一致。
        site_names = [str(x) for x in ((rule or {}).get("sites") or [])]
        site_ids = None
        if site_names:
            from . import siteconfig

            all_sites, _ = siteconfig.sites()
            site_ids = {
                s.get("id")
                for s in all_sites
                if str(s.get("name")) in site_names
            } or None

        res = searcher.search(keyword, site_ids=site_ids, rule=rule)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error")}
        if not res.get("items"):
            return {
                "ok": False,
                "error": "没有符合条件的种子",
                "messages": res.get("messages") or [],
            }

        best = res["items"][0]
        result = self.download(
            site_id=best["site_id"],
            torrent_id=best["torrent_id"],
            title=best.get("title") or "",
            number=best.get("parsed", {}).get("number") or res.get("number") or "",
            size=int(best.get("size") or 0),
        )
        result["picked"] = {
            "title": best.get("title"),
            "site": best.get("site_name"),
            "score": best.get("score"),
            "reasons": best.get("reasons"),
        }
        return result

    # ------------------------------------------------------------------

    def list_downloads(
        self, limit: int = 100, state: str = ""
    ) -> List[Dict[str, Any]]:
        """列出台账。"""
        if state:
            return self.db.query(
                "SELECT * FROM downloads WHERE state=? ORDER BY created_at DESC LIMIT ?",
                (state, limit),
            )
        return self.db.query(
            "SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?", (limit,)
        )

    #: 「这个 hash 在下载器里查不到了」要连续这么多轮才认账。
    #: 照抄原插件 tasks.py:85 QUEUE_MISS_LIMIT —— 查询偶尔会抽风（下载器重启、
    #: 接口把错误吞成空列表），凭一次失败就删掉一条正在下载的记录，
    #: 比多留十几秒的假记录糟得多。中途又查到就立刻清零。
    MISS_LIMIT = 2

    #: P2-9：_find_hash 轮询和 sync_states 同步用同一个 qB 列表上限。
    #: 原来一个 500 一个 1000，种子多时 _find_hash 找不到刚加的那个，
    #: 误以为推送失败。统一到 1000。
    QB_LIST_LIMIT = 1000

    # ------------------------------------------------------------------
    # 任务操作：暂停 / 继续 / 删除
    # ------------------------------------------------------------------

    def _row_hash(self, key: str) -> Tuple[str, str, Dict[str, Any]]:
        """按台账 key 取 (hash, 错误, 行)。"""
        row = self.db.query_one("SELECT * FROM downloads WHERE key = ?", (key,))
        if not row:
            return "", "记录不存在", {}
        h = str(row.get("hash") or "").strip()
        if not h:
            return "", "这条记录还没有种子 hash（可能还没推送成功）", row
        return h, "", row

    def pause_task(self, key: str) -> Dict[str, Any]:
        """
        暂停任务。

        ⚠️ 2026-12-10 新增（用户要求下载页可暂停/继续）
        ------------------------------------------------------------
        同时操作 qB 和台账：
          · qB：torrents/pause
          · 台账：state='paused'（不依赖下一轮 sync，用户立刻看到变化）
        qB 侧失败不写台账，避免「显示暂停但实际还在下」。
        """
        h, err, row = self._row_hash(key)
        if err:
            return {"ok": False, "error": err}

        qb, qerr = self._get_qb()
        if qerr:
            return {"ok": False, "error": qerr}

        ok, perr = qb.pause_torrents(h)
        if not ok:
            return {"ok": False, "error": f"qB 暂停失败：{perr}"}

        self.db.execute(
            "UPDATE downloads SET state='paused', updated_at=? WHERE key=?",
            (_now(), key),
        )
        logger.info(f"[下载] 暂停 {row.get('number') or key}")
        return {"ok": True, "state": "paused", "message": "已暂停"}

    def resume_task(self, key: str) -> Dict[str, Any]:
        """继续任务。qB torrents/resume + 台账改 downloading。"""
        h, err, row = self._row_hash(key)
        if err:
            return {"ok": False, "error": err}

        qb, qerr = self._get_qb()
        if qerr:
            return {"ok": False, "error": qerr}

        ok, perr = qb.resume_torrents(h)
        if not ok:
            return {"ok": False, "error": f"qB 继续失败：{perr}"}

        self.db.execute(
            "UPDATE downloads SET state='downloading', updated_at=? WHERE key=?",
            (_now(), key),
        )
        logger.info(f"[下载] 继续 {row.get('number') or key}")
        return {"ok": True, "state": "downloading", "message": "已开始"}

    def remove_task(self, key: str, delete_files: bool = False) -> Dict[str, Any]:
        """
        删除任务。

        ⚠️ 2026-12-10 新增。两种删除语义必须分清：
          · delete_files=False → 只从 qB 移除种子，**文件保留**（默认）
          · delete_files=True  → 让 qB 连文件一起删

        ☠️☠️ 2026-12-10 重大事故记录（务必保留这段注释）☠️☠️
        ------------------------------------------------------------
        我曾在这里加过一段「补删残留文件」逻辑，试图解决「qB 删了文件还在」
        （硬链接导致 nlink 从 2→1，文件继续占空间）。

        代码用 `row["path"]` 当作任务文件路径，但这个字段存的是
        **下载目录本身**（/媒体库/小电影），不是具体文件。结果 rglob 把
        整个下载目录扫了一遍，**误删 2248 个文件、约 234GB**。

        恢复情况：归档里还有硬链接副本的能救回来，没归档的直接丢失。

        **教训（永久生效）**：
          1. 删除操作绝不能「扫目录后批量 unlink」。只能删「精确已知的单个路径」。
          2. 台账 path 字段语义不明时，不要拿它做 rglob 的根。
          3. 用户说「删任务」= 删下载器里的任务，**不是删归档**。
             归档是用户整理好的媒体库，删任务不该动它（用户原话：
             「不用删硬链接那一份呀」）。
          4. 破坏性操作先问，不要自作聪明补刀。

        现在的行为：
          · delete_files=True → qB 自己删它保存路径下的文件（不碰归档）
          · 归档目录永远不动（用户明确要求）
          · 不做任何「补删」「清理残留」动作
        """
        h, err, row = self._row_hash(key)
        if err:
            if not row:
                # 记录本来就不存在：幂等返回成功
                return {"ok": True, "message": "已删除记录（无种子）"}
            state = str(row.get("state") or "")
            # 在途行（排队/推送中/下载中/暂停）即使还没 hash，也不能直接删台账行：
            # 标成 deleted 终态，PushQueue 的 _push_row 状态前提会拒绝继续推送，
            # 避免已启动的推送线程把种子推进 qB 变成孤儿任务。
            if state in ("queued", "pushing", "downloading", "paused"):
                self.db.execute(
                    "UPDATE downloads SET state='deleted', hash='', last_progress=0, "
                    "miss=0, updated_at=? WHERE key=?",
                    (_now(), key),
                )
                logger.info(
                    f"[下载] 删除 {row.get('number') or key}"
                    f"（无 hash 在途任务 → 标记 deleted）"
                )
                return {
                    "ok": True,
                    "state": "deleted",
                    "message": "已删除记录（无种子，已取消后续推送）",
                }
            # 终态记录（failed/deleted/error 等）直接清掉台账行即可
            self.db.execute("DELETE FROM downloads WHERE key = ?", (key,))
            return {"ok": True, "message": "已删除记录（无种子）"}

        qb, qerr = self._get_qb()
        if qerr:
            return {"ok": False, "error": qerr}

        ok, perr = qb.delete_torrent(h, delete_files=delete_files)
        if not ok:
            return {"ok": False, "error": f"qB 删除失败：{perr}"}

        # 台账保留记录，状态标 deleted —— 用户能看到「曾经下过」，
        # 也避免重复推送同番号时被当成新任务。
        # min 2026-12-18：hash 清空时同时清零 last_progress/miss，
        # 避免残留的 1.0 进度在后续同步里把已删除行推导成 completed。
        self.db.execute(
            "UPDATE downloads SET state='deleted', hash='', last_progress=0, miss=0, "
            "updated_at=? WHERE key=?",
            (_now(), key),
        )
        logger.info(
            f"[下载] 删除 {row.get('number') or key}"
            f"（{'含文件' if delete_files else '保留文件'}；归档不动）"
        )
        return {
            "ok": True,
            "state": "deleted",
            "message": (
                "已删除（文件保留）"
                if not delete_files
                else "已删除（qB 内文件已删，归档保留）"
            ),
        }

    def clear_deleted(self) -> Dict[str, Any]:
        """
        清空台账里所有「已删除」记录。

        只删台账行，不动 qB、不动任何文件（已删除的任务 qB 早删掉了，
        hash 也已清空）。给「下载」页的已删除分页做「清空已删除」用。
        """
        row = self.db.query_one("SELECT COUNT(*) AS c FROM downloads WHERE state='deleted'")
        n = int((row or {}).get("c") or 0)
        if n:
            self.db.execute("DELETE FROM downloads WHERE state='deleted'")
            logger.info(f"[下载] 清空已删除记录 {n} 条")
        return {
            "ok": True,
            "cleared": n,
            "message": f"已清空 {n} 条已删除记录" if n else "没有已删除记录",
        }

    #: 消失前最后一次读到的进度 >= 这个值，就当「下完了才清理种子」按 completed 记。
    #: 照抄原插件 GONE_DONE_PROGRESS：下完立刻删种删文件，赶不上十分钟一轮的轮询，
    #: 没有这条就会漏记。
    GONE_DONE_PROGRESS = 0.995

    #: 只有这些活跃状态才需要与 qB 比对并同步。
    #: queued/pushing 由 PushQueue 负责（推送生效前 qB 里本来就可能没有）；
    #: failed/error/cancelled/deleted/completed 都是终态，sync_states 不改写：
    #:   · deleted 不能被复活成 completed（否则会误触发自动退订）；
    #:   · completed 不被反复 UPDATE（避免写放大，也避免被推导回 deleted）。
    SYNC_ACTIVE_STATES = ("downloading", "paused")

    def sync_states(self) -> Dict[str, int]:
        """从 qB 同步下载状态到台账（进程内互斥，避免并发同步互相覆盖）。"""
        with self._sync_lock:
            return self._sync_states_locked()

    def speeds(self) -> Dict[str, Tuple[float, float]]:
        """实时上下行速度快照（字节/秒）：key -> (dl_speed, up_speed)。"""
        with self._sync_lock:
            return dict(self._speed_cache)

    def _sync_states_locked(self) -> Dict[str, int]:
        """
        从 qB 同步下载状态到台账。

        只处理活跃状态（downloading / paused）：
          · queued / pushing 归 PushQueue 管，推送成功前不参与 qB 比对；
          · failed / error / cancelled / deleted / completed 是终态，直接跳过。

        三种「qB 里找不到」的情况必须区分：
          1. 台账有 hash，qB 里没有 → 连续 MISS_LIMIT 轮后判 deleted/completed
          2. 台账 hash 为空（如外部 BT 磁力未解析出 hash）→ 只尝试按番号/标题
             回补 hash；回补不到保持原状态，不做「查不到 → 删」推导
          3. qB 整体取不到 → 直接返回 error，绝不能把所有记录刷成 deleted

        qB 状态映射（实测 qB 4.6 的状态名）：
          uploading/stalledUP/queuedUP    prog>=1   → completed
          pausedDL/pausedUP/stoppedDL/…             → paused
          error/missingFiles                        → error
          其余                                      → downloading
        """
        qb, err = self._get_qb()
        if err:
            # qB 不可达时保持台账不动，避免误判为「全部已删除」
            return {"error": 1, "message": f"qB 不可用：{err}"}

        items, list_err = qb.torrents_info(limit=self.QB_LIST_LIMIT)
        if list_err:
            return {"error": 1, "message": f"取 qB 列表失败：{list_err}"}

        by_hash = {(t.get("hash") or "").lower(): t for t in items if t.get("hash")}

        placeholders = ",".join("?" for _ in self.SYNC_ACTIVE_STATES)
        rows = self.db.query(
            "SELECT key, hash, hash_history, state, miss, last_progress, number, title "
            f"FROM downloads WHERE state IN ({placeholders})",
            self.SYNC_ACTIVE_STATES,
        )
        updated = 0
        deleted = 0
        counts: Dict[str, int] = {}
        # 本轮刷新速度缓存：只保留本轮在 qB 匹配到的活跃行，旧条目不再延续
        new_speeds: Dict[str, Tuple[float, float]] = {}
        # 本轮新完成的番号（old_state != completed → new_state == completed，
        # 且必须是本轮 qB 中明确在种、progress=1 的转换）。
        newly_completed: List[str] = []

        for row in rows:
            h = (row.get("hash") or "").lower()
            old_state = row.get("state") or ""
            miss = int(row.get("miss") or 0)
            last_prog = float(row.get("last_progress") or 0)

            # P2-9：当前 hash 找不到时，按 hash_history 里的旧 hash 再认一次。
            # 换种子重复下载会把旧 hash 挪进 history，但 qB 里两个种子可能
            # 都在 —— 只认当前 hash 会把旧种子误判成「已删除」。
            matched_h = h if (h and h in by_hash) else ""
            if not matched_h:
                for old_h in str(row.get("hash_history") or "").split(","):
                    old_h = old_h.strip().lower()
                    if old_h and old_h in by_hash:
                        matched_h = old_h
                        break
            # history 命中但当前 hash 列还是旧的 → 把当前 hash 纠正为命中的，
            # 下一轮起就能直接匹配，history 也不会一直背着这个 hash。
            if matched_h and matched_h != h:
                self.db.execute(
                    "UPDATE downloads SET hash=?, updated_at=? WHERE key=?",
                    (matched_h, _now(), row["key"]),
                )
                h = matched_h

            if not h:
                # 没有 hash（典型：外部 BT 磁力没解析出 40 位 hash）。
                # 只尝试按标题/番号从本轮 qB 列表回补；回补不到就保持原状态，
                # 不能像有 hash 的行那样累加 miss 推导 deleted —— 否则下载中的
                # 磁力行两轮后会被误标 deleted。
                recovered = self._recover_hash(
                    by_hash, row.get("title") or "", row.get("number") or ""
                )
                if not recovered:
                    counts[old_state] = counts.get(old_state, 0) + 1
                    continue

                self.db.execute(
                    "UPDATE downloads SET hash=?, miss=0, updated_at=? WHERE key=?",
                    (recovered, _now(), row["key"]),
                )
                h = recovered
                t = by_hash.get(recovered)
                if t is None:
                    counts[old_state] = counts.get(old_state, 0) + 1
                    continue
                new_speeds[row["key"]] = _torrent_speeds(t)

                progress = float(t.get("progress") or 0)
                qb_state = str(t.get("state") or "")
                if qb_state in ("error", "missingFiles"):
                    new_state = "error"
                elif progress >= 1.0:
                    new_state = "completed"
                elif qb_state in ("pausedDL", "stoppedDL"):
                    new_state = "paused"
                else:
                    new_state = "downloading"
                counts[new_state] = counts.get(new_state, 0) + 1
                prog_changed = abs(progress - float(row.get("last_progress") or 0)) >= 0.001
                if new_state != old_state or prog_changed:
                    self.db.execute(
                        """UPDATE downloads
                           SET state=?, last_progress=?, updated_at=?,
                               completed_at=CASE WHEN ?='completed' AND completed_at IS NULL
                                                 THEN ? ELSE completed_at END
                           WHERE key=?""",
                        (new_state, progress, _now(),
                         new_state, _now(), row["key"]),
                    )
                    if new_state != old_state:
                        updated += 1
                        if new_state == "completed" and old_state != "completed" and progress >= 1.0:
                            num = str(row.get("number") or "").strip()
                            if num:
                                newly_completed.append(num)
                continue

            t = by_hash.get(h)

            if t is None:
                # qB 里查不到。**不能立刻判删** —— 连续 MISS_LIMIT 轮才认账。
                # 下载器重启/接口抽风都会让一整轮返回空，凭一次就删记录是最糟的。
                miss += 1
                if miss < self.MISS_LIMIT:
                    self.db.execute(
                        "UPDATE downloads SET miss=?, updated_at=? WHERE key=?",
                        (miss, _now(), row["key"]),
                    )
                    counts[old_state] = counts.get(old_state, 0) + 1
                    continue

                # 确认没了。分两种情况（原插件 _flush_gone 的口径）：
                #   消失前进度已经跑满 → 是「下完才清理种子」，按 completed 记
                #   否则                → 没下成 / 用户中途取消，按 deleted 记
                new_state = "completed" if last_prog >= self.GONE_DONE_PROGRESS else "deleted"
                counts[new_state] = counts.get(new_state, 0) + 1
                self.db.execute(
                    """UPDATE downloads
                       SET state=?, miss=?, updated_at=?,
                           completed_at=CASE WHEN ?='completed' AND completed_at IS NULL
                                             THEN ? ELSE completed_at END
                       WHERE key=?""",
                    (new_state, miss, _now(),
                     new_state, _now(), row["key"]),
                )
                updated += 1
                if new_state == "deleted":
                    deleted += 1
                # 注意：这是「种子已不在 qB」的推导完成，不是本轮 qB 明确在种，
                # 不触发自动退订，避免误退订。
                continue

            new_speeds[row["key"]] = _torrent_speeds(t)
            miss = 0
            progress = float(t.get("progress") or 0)
            qb_state = str(t.get("state") or "")
            last_prog = progress

            if qb_state in ("error", "missingFiles"):
                new_state = "error"
            elif progress >= 1.0:
                # ⚠️ 顺序要紧：先判完成再判暂停。
                # qB 里「下完且暂停做种」是 pausedUP/stalledUP，
                # 如果先判暂停会把它错记成 paused。
                new_state = "completed"
            elif qb_state in ("pausedDL", "stoppedDL"):
                new_state = "paused"
            elif qb_state in ("pausedUP", "stoppedUP", "queuedUP", "uploading",
                              "stalledUP", "forcedUP"):
                new_state = "completed"
            else:
                new_state = "downloading"

            counts[new_state] = counts.get(new_state, 0) + 1

            # ⚠️ 2026-12-10 修 bug：进度不更新
            # ------------------------------------------------------------
            # 原来条件是 `new_state != old_state or miss != 原 miss` ——
            # 只有状态变化才写库。下载中的任务状态一直是 downloading，
            # 于是 last_progress 永远停在 0，前端进度条一直显示 0%。
            # 实测：qB 里 67.4%，台账 last_progress=0.0。
            #
            # 现在只要进度有变化就写（用 0.1% 阈值避免每轮都写库）。
            prog_changed = abs(last_prog - float(row.get("last_progress") or 0)) >= 0.001
            if new_state != old_state or miss != int(row.get("miss") or 0) or prog_changed:
                self.db.execute(
                    """UPDATE downloads
                       SET state=?, miss=?, last_progress=?, updated_at=?,
                           completed_at=CASE WHEN ?='completed' AND completed_at IS NULL
                                             THEN ? ELSE completed_at END
                       WHERE key=?""",
                    (new_state, miss, last_prog, _now(),
                     new_state, _now(), row["key"]),
                )
                if new_state != old_state:
                    updated += 1
                    if new_state == "deleted":
                        deleted += 1
                    elif new_state == "completed" and old_state != "completed":
                        # 自动退订只在「本轮由 qB 明确在种且 progress=1」的转换上触发
                        if progress >= 1.0:
                            num = str(row.get("number") or "").strip()
                            if num:
                                newly_completed.append(num)

        # ---------------------------------------------------------------
        # 下载完成后保留订阅（2026-12-19 用户改）
        # ---------------------------------------------------------------
        # 以前完成即自动退订并把记录删掉，结果订阅页的「已订阅」
        # 分组永远看不到这部片。现在订阅记录留着，GET /api/subs 用
        # pt_square._mark_downloaded 按下载台账打 downloaded/dl_state，
        # 前端据此把完成的作品归到「已订阅」。
        unsubscribed: List[str] = []

        self._speed_cache = new_speeds

        return {
            "updated": updated,
            "deleted": deleted,
            "total": len(rows),
            "counts": counts,
            "unsubscribed": unsubscribed,
        }


def _speed_num(v: Any) -> float:
    """速度字段归一：缺失/非数字/负数一律当 0（字节/秒）。"""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.0
    if n != n or n < 0:  # NaN
        return 0.0
    return n


def _torrent_speeds(t: Dict[str, Any]) -> Tuple[float, float]:
    """从 qB torrents/info 条目取 (下载速度, 上传速度)，兼容备用字段名。"""
    dl = t.get("dl_speed")
    if dl is None:
        dl = t.get("dlspeed")
    if dl is None:
        dl = t.get("download_speed")
    up = t.get("up_speed")
    if up is None:
        up = t.get("upspeed")
    if up is None:
        up = t.get("upload_speed")
    return _speed_num(dl), _speed_num(up)


def torch_key(title: str) -> str:
    """没有番号时用标题生成 key。"""
    import hashlib

    return "t:" + hashlib.md5((title or "").encode()).hexdigest()[:16]
