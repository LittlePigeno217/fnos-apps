"""
订阅调度器 —— 定期检查订阅是否有新资源，命中则记入待确认。

设计（2026-12-14）
==================
**半自动**：只检查 + 通知，不自动下载。
用户要在前端「订阅」页看到命中结果，自己决定点不点下载。

为什么不自动下载
----------------
AV 站的番号搜索常返回大量同番号不同版本（不同压制组/分辨率/字幕），
自动下单极易下错版本、IQ 重复下同一个资源。没有「已下载过」的强判重，
自动下载就是灾难。半自动让用户看一眼再决定，成本低、风险小。

数据流
------
  定时器（默认 6 小时）
    → 遍历 sub 表里 auto_check=1 的订阅
      → 调 search 服务搜索该关键词
        → 命中数 > 0 且与上次不同 → touch_sub 记录
          → 有「新」资源（本次 torrent_id 集合 ⊃ 上次）→ 写入通知

如何判定「新」
--------------
sub 表没有存历史种子 ID 列表。为了不引入新表，用 payload_json 存
上一次命中的 torrent_id 集合（JSON 数组）。每次检查对比差集。

配置（存 kv 表 `sub_conf`）
--------------------------
{
  "enabled": true,        // 总开关
  "interval": 21600,      // 检查间隔秒，默认 6 小时
  "max_per_round": 5      // 每轮最多检查几个订阅，防一次性打满站点
}
"""

import json
import logging
import re
from urllib.parse import quote
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: kv 表里存订阅调度配置的键
CONF_KEY = "sub_conf"

DEFAULT_CONF: Dict[str, Any] = {
    "enabled": False,        # 默认关闭：用户主动开启才跑，避免无感消耗站点额度
    "interval": 21600,       # 6 小时
    "max_per_round": 5,
}

MIN_INTERVAL = 1800          # 最短 30 分钟，防手滑设成 1 秒
MAX_INTERVAL = 86400 * 7     # 最长 7 天

#: 每个订阅最多存多少条影片快照（卡片渲染用）
#: 50 条 ≈ 12KB/订阅；20 个订阅约 240KB，SQLite 单行上限 1GB 完全够
MAX_SNAPSHOT = 50


def get_conf(db: Any) -> Dict[str, Any]:
    """读调度配置，缺字段用默认值补齐并夹到合法区间。"""
    raw = db.kv_get(CONF_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    conf = {**DEFAULT_CONF, **raw}

    try:
        interval = int(conf.get("interval") or DEFAULT_CONF["interval"])
    except (TypeError, ValueError):
        interval = DEFAULT_CONF["interval"]
    conf["interval"] = max(MIN_INTERVAL, min(MAX_INTERVAL, interval))

    try:
        conf["max_per_round"] = max(1, min(20, int(conf.get("max_per_round") or 5)))
    except (TypeError, ValueError):
        conf["max_per_round"] = 5

    conf["enabled"] = bool(conf.get("enabled"))
    return conf


def set_conf(db: Any, patch: Dict[str, Any]) -> Dict[str, Any]:
    """增量改配置，落库前归一。"""
    cur = get_conf(db)
    if isinstance(patch, dict):
        for k in DEFAULT_CONF:
            if k in patch:
                cur[k] = patch[k]
    out = get_conf(_FakeKv(cur))
    db.kv_set(CONF_KEY, out)
    return out


class _FakeKv:
    """给 get_conf 复用归一逻辑用的小适配器。"""

    def __init__(self, data: Dict[str, Any]):
        self._data = data

    def kv_get(self, key: str, default: Any = None) -> Any:
        return self._data if key == CONF_KEY else default


_PROXIED_RE = re.compile(r"^(?:[a-z]+://[^/]+)?(?:/app/teaching)?/api/img\?url=", re.I)


def proxy_cover_url(url: str, number: str = "") -> str:
    """订阅快照封面必须走本地 /api/img：裸图床地址浏览器直连 403。"""
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith("/api/img?url=") or _PROXIED_RE.match(text):
        return text
    out = "/api/img?url=" + quote(text, safe="")
    if number:
        out += "&number=" + quote(str(number), safe="")
    return out + "&slot=poster"


class SubScheduler:
    """订阅定时检查线程。"""

    def __init__(self, db: Any, searcher: Any):
        self._db = db
        self._searcher = searcher
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_run: str = ""
        self._last_result: Dict[str, Any] = {}

    # ------------------------------------------------------------------ 单轮

    def check_once(self, force: bool = False) -> Dict[str, Any]:
        """
        跑一轮检查。返回 {checked, hit, new, skipped, errors}。

        force=True 时忽略 enabled 开关（用户点「立即检查全部」走这条路）。
        """
        conf = get_conf(self._db)
        if not conf.get("enabled") and not force:
            return {"checked": 0, "hit": 0, "new": 0, "skipped": 0, "errors": 0,
                    "reason": "订阅检查未启用"}

        subs = self._db.list_auto_subs()
        if not subs:
            return {"checked": 0, "hit": 0, "new": 0, "skipped": 0, "errors": 0,
                    "reason": "没有开启检查的订阅"}

        limit = int(conf.get("max_per_round") or 5)
        todo = subs[:limit]

        stats = {"checked": 0, "hit": 0, "new": 0, "skipped": 0, "errors": 0}

        for sub in todo:
            sid = str(sub.get("id") or "")
            kw = str(sub.get("keyword") or "").strip()
            if not sid or not kw:
                stats["skipped"] += 1
                continue

            try:
                result = self._check_one(sub)
            except Exception as e:
                logger.warning("[订阅] 检查 %s 异常（跳过）：%s", kw, e)
                stats["errors"] += 1
                continue

            stats["checked"] += 1
            if result.get("total"):
                stats["hit"] += 1
            if result.get("new"):
                stats["new"] += 1
                logger.info(
                    "[订阅] %s 发现 %d 条新资源", kw, len(result.get("new_ids") or [])
                )

        import datetime

        self._last_run = datetime.datetime.now().isoformat(timespec="seconds")
        self._last_result = {**stats, "at": self._last_run}
        return stats

    def _check_one(self, sub: Dict[str, Any]) -> Dict[str, Any]:
        """
        检查单个订阅。

        返回 {total, new, new_ids}。new 为本轮相比上次新增的 torrent_id 列表。
        """
        sid = str(sub.get("id"))
        kw = str(sub.get("keyword") or "").strip()

        # 调搜索服务（与前端搜索走同一条路，保证结果一致）
        # 2026-12-18：规则面板已改名「订阅规则」，订阅检查必须带上保存的规则，
        # 否则「只要免费种子」这类开关对订阅不生效。
        from ..core import rule_defaults

        rule = rule_defaults.normalize_rule(self._db.kv_get("rule"))
        data = self._searcher.search(kw, rule=rule)
        rows: List[Dict[str, Any]] = list(data.get("items") or [])
        total = int(data.get("total") or len(rows) or 0)

        # 本轮的种子 ID 集合
        cur_ids: List[str] = []
        for r in rows:
            tid = str(r.get("torrent_id") or "").strip()
            if tid and tid not in cur_ids:
                cur_ids.append(tid)

        # 上次的集合（payload_json 兼容老格式纯数组 / 新格式 {ids, items}）
        payload = self._db.get_sub_payload(sub)
        prev_ids = payload.get("ids") or []
        prev_set = set(prev_ids)
        new_ids = [t for t in cur_ids if t not in prev_set]

        # 首次检查（prev 为空）不算「新」—— 否则一加订阅就报全是新的
        is_first = not prev_ids

        # 保存快照（卡片渲染要番号/标题/封面，光存 ID 画不出来）
        snapshot = self._snapshot(rows)

        self._db.touch_sub(
            sid,
            hits=total,
            new_count=(0 if is_first else len(new_ids)),
            items=snapshot,
            ids=cur_ids,
        )

        return {
            "total": total,
            "new": (new_ids if not is_first else []),
            "new_ids": (new_ids if not is_first else []),
            "first": is_first,
            "snapshot": len(snapshot),
        }

    @staticmethod
    def _snapshot(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        把搜索结果压成卡片需要的快照。

        ⚠️ 只留渲染用得上的字段，不存整条 raw：
           M-Team 的 raw 有 40+ 字段（体积翻 5 倍，还含站点内部标识）。

        ⚠️ 搜索结果**没有顶层 number 字段**（那是广场接口才有的分组结果）。
           这里每条是一个种子，番号要从 title 提取（recognize.extract_number）。
           提不出番号的（如合集/无番号种子）直接跳过，卡片没法命名。

        最多 MAX_SNAPSHOT 条（够翻两三屏，20 个订阅约 240KB）。
        """
        from ..core import recognize

        out: List[Dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue

            parsed = r.get("parsed") or {}
            title = str(r.get("title") or "")

            # 番号：顶层优先（广场口径），否则从标题提取（搜索口径）
            number = str(r.get("number") or "").strip()
            if not number:
                number = recognize.extract_number(title) or ""
            if not number:
                continue

            cov = proxy_cover_url(
                r.get("cover")
                or r.get("cover_hint")
                or parsed.get("cover")
                or parsed.get("cover_hint")
                or "",
                number,
            )
            res = str(r.get("resolution") or parsed.get("resolution") or "")

            out.append(
                {
                    "number": number,
                    "torrent_id": str(r.get("torrent_id") or ""),
                    "site": str(r.get("site") or ""),
                    "site_id": str(r.get("site_id") or ""),
                    "title": title[:200],
                    "size": int(r.get("size") or 0),
                    "seeders": int(r.get("seeders") or 0),
                    "leechers": int(r.get("leechers") or 0),
                    "resolution": res,
                    "has_sub": bool(
                        r.get("has_sub")
                        or r.get("cnsub")
                        or parsed.get("has_sub")
                    ),
                    "is_uncensored": bool(
                        r.get("is_uncensored")
                        or parsed.get("is_uncensored")
                    ),
                    "is_free": bool(r.get("is_free") or r.get("free")),
                    "cover": str(cov),
                }
            )
            if len(out) >= MAX_SNAPSHOT:
                break
        return out

    @staticmethod
    def _load_ids(sub: Dict[str, Any]) -> List[str]:
        """兼容老格式：纯 ID 数组 / 新格式 {ids, items}。"""
        raw = sub.get("payload_json") or ""
        if not raw:
            return []
        try:
            val = json.loads(raw)
        except Exception:
            return []
        if isinstance(val, list):
            return [str(x) for x in val if str(x).strip()]
        if isinstance(val, dict):
            ids = val.get("ids")
            if isinstance(ids, list):
                return [str(x) for x in ids if str(x).strip()]
        return []

    # ------------------------------------------------------------------ 线程

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="sub-scheduler", daemon=True
        )
        self._thread.start()
        logger.info("[订阅] 调度线程已启动")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        # 启动后先等一轮，别和首屏请求抢资源
        self._stop.wait(60)
        while not self._stop.is_set():
            try:
                conf = get_conf(self._db)
                if conf.get("enabled"):
                    res = self.check_once()
                    if res.get("checked"):
                        logger.info("[订阅] 本轮 %s", res)
                interval = conf.get("interval") or DEFAULT_CONF["interval"]
            except Exception as e:
                # 任何异常都不能让线程退出，否则订阅静默失效
                logger.warning("[订阅] 调度异常（忽略）：%s", e)
                interval = DEFAULT_CONF["interval"]
            self._stop.wait(max(MIN_INTERVAL, int(interval)))

    def status(self) -> Dict[str, Any]:
        conf = get_conf(self._db)
        subs = self._db.list_subs()
        auto = [s for s in subs if s.get("auto_check")]
        return {
            "conf": conf,
            "running": bool(self._thread and self._thread.is_alive()),
            "total": len(subs),
            "auto": len(auto),
            "last_run": self._last_run,
            "last_result": self._last_result,
        }
