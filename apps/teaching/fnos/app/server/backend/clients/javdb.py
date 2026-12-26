"""
JavDB CLI 客户端。

元数据全部来自 javdb-cli（Go 二进制），本模块用 subprocess 调用它，
解析 JSON 输出。

⚠️ 这是性能关键：javdb-cli 约 760ms 出榜单，而走 PT 站点搜索要 50+ 秒。
所有视图的「发现」「演员」「详情」都必须走这里，不能走站点搜索。

二进制位置：镜像内 /app/bin/javdb（由 JAVDB_BIN 指定）
登录态目录：/app/javdb-home（由 JAVDB_CONFIG_DIR 指定）
"""

import json
import inspect
import weakref
from contextlib import contextmanager
from functools import wraps
from ..core import offline_cache
from ..core.site_budget import (Priority, BudgetBlocked, acquire_javdb, report_javdb,
    get_budget, parse_unlock_at, is_ban_text, current_priority, record_denial)
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 缓存 TTL（秒）—— 与原插件一致
TTL_RANK = 600          # 榜单 10 分钟
TTL_ACTOR = 1800        # 演员 30 分钟
TTL_DETAIL = 3600       # 详情 1 小时
TTL_SEARCH = 300        # 搜索 5 分钟
TTL_TAGS = 1800         # 类别标签清单 30 分钟
TTL_TAG_SEARCH = 600    # 按标签搜影片 5 分钟
TTL_COMMENTS = 300      # 影片评论 5 分钟
TTL_ENTITY = 600        # 番号前缀/系列/片商/导演影片列表 10 分钟
TTL_COLLECTIONS = 1800  # 实体索引（collections）30 分钟
TTL_PERSONAL = 300      # 个人片单（想看/看过/最近/清单）5 分钟
TTL_ASSETS = 1800       # 影片素材清单 30 分钟
TTL_MODEL = 1800        # OCR 模型清单 30 分钟
TTL_UPDATE = 600        # CLI 更新检查 10 分钟

ENTITY_KINDS = ("code", "series", "maker", "director", "list")
COLLECTION_KINDS = ("actors", "series", "codes", "makers", "directors")
PERSONAL_KINDS = ("want", "watched", "recent")
LIST_SORTS = ("created", "name", "movies_count", "views_count", "updated", "default")
ASSET_TYPES = ("", "image", "video")
# 模型标识：id 段可含斜杠（如 ddddocr/common-old），revision 为字母数字
MODEL_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]*@[A-Za-z0-9][A-Za-z0-9_.-]*$")

# 搜索筛选合法取值（以 javdb-cli v0.9.1 `search --help` 实测为准）
SEARCH_TYPES = ("movie", "code", "series", "actor", "maker", "director", "list")
SEARCH_ZONES = ("censored", "uncensored", "western", "fc2", "all")
SEARCH_SORTS = ("relevance", "release", "score", "update", "hit")
SEARCH_MIN_SIZE_RE = re.compile(r"^\d+(?:\.\d+)?(?:[kmgt]?b)?$", re.IGNORECASE)

# 分类 browse 筛选合法取值（以 javdb-cli v0.9.1 `browse --help` 实测为准）
BROWSE_SORTS = ("hit", "release", "score", "update", "want_watch_count", "watched_count")
BROWSE_MAINS = ("p", "z", "k", "m", "c", "s", "i", "v")
BROWSE_ORDERS = ("asc", "desc")
BROWSE_TAG_MAX_LEN = 64
BROWSE_YEAR_RE = re.compile(r"^\d{4}$")


def _norm_multi_values(value: Any, *, lower: bool = False) -> List[str]:
    """把可重复筛选参数归一化成去重列表（字符串按逗号拆，非法空值丢弃）。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = [value]
    out: List[str] = []
    for item in items:
        v = str(item or "").strip()
        if lower:
            v = v.lower()
        if v and v not in out:
            out.append(v)
    return out


def _norm_discover_filters(
    year: str = "",
    month: Any = 0,
    has_magnets: bool = False,
    sort: str = "",
    main: Any = None,
    order: str = "",
    tags: Any = None,
) -> Dict[str, Any]:
    """规范化发现页分类筛选：非法年份/月份/排序/主分类/方向/标签一律丢弃，不透传给 CLI。"""
    y = str(year or "").strip()
    try:
        m = int(month or 0)
    except (TypeError, ValueError):
        m = 0
    s = str(sort or "").strip().lower()
    mains = sorted(v for v in _norm_multi_values(main, lower=True) if v in BROWSE_MAINS)
    o = str(order or "").strip().lower()
    tag_list = sorted(
        v for v in _norm_multi_values(tags)
        if len(v) <= BROWSE_TAG_MAX_LEN
    )
    return {
        "year": y if BROWSE_YEAR_RE.match(y) else "",
        "month": m if 1 <= m <= 12 else 0,
        "has_magnets": bool(has_magnets),
        "sort": s if s in BROWSE_SORTS else "",
        "main": mains,
        "order": o if o in BROWSE_ORDERS else "",
        "tags": tag_list,
    }


#: 固定快照的分组 → 官网页签参数名（c1..c7 / c9）
_WEB_TAG_GROUP = {
    "subject": "c1",
    "role": "c2",
    "cloth": "c3",
    "body": "c4",
    "behavior": "c5",
    "play_method": "c6",
    "category": "c7",
    "duration": "c9",
}
_WEB_TAG_RE = re.compile(r"^c(?:[1-9]|1[0-2]):[A-Za-z0-9_-]{1,32}$")


def web_tag_lookup() -> Dict[str, str]:
    """裸标签 id → 官网页签参数「cN:id」；快照不可用时返回空表。"""
    try:
        from ..core import catalog

        snap = catalog.account_catalog()
    except Exception:
        return {}
    out: Dict[str, str] = {}
    for t in snap.get("tags") or []:
        cn = _WEB_TAG_GROUP.get(str(t.get("category_id") or ""))
        tid = str(t.get("id") or "").strip()
        if cn and tid:
            out.setdefault(tid, f"{cn}:{tid}")
    return out


def to_web_tag(raw: Any, lookup: Optional[Dict[str, str]] = None) -> str:
    """把裸 id / 中文名 / 已带 cN:id 的标签转成官网可用的 cN:值；无法解析返回空串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if _WEB_TAG_RE.fullmatch(s):
        return s
    if lookup is None:
        lookup = web_tag_lookup()
    if s in lookup:
        return lookup[s]
    return ""


def _norm_search_filters(
    type: str = "",
    zone: str = "",
    cnsub: bool = False,
    hd: bool = False,
    min_size: str = "",
    sort: str = "",
) -> Dict[str, Any]:
    """规范化搜索筛选参数：非法枚举/格式一律丢弃，不透传给 CLI。"""
    t = str(type or "").strip().lower()
    z = str(zone or "").strip().lower()
    s = str(sort or "").strip().lower()
    ms = re.sub(r"\s+", "", str(min_size or "").strip())
    return {
        "type": t if t in SEARCH_TYPES else "",
        "zone": z if z in SEARCH_ZONES else "",
        "cnsub": bool(cnsub),
        "hd": bool(hd),
        "min_size": ms if (ms and SEARCH_MIN_SIZE_RE.match(ms)) else "",
        "sort": s if s in SEARCH_SORTS else "",
    }

# ---------------------------------------------------------------------------
# JavDB 全局限流
#
# 2026-12-04 实测：连续请求约 40 次（并发/快速）后账号被封 24 小时：
#   BannedUser: Your account has been temporarily suspended:
#   it was browsing far faster than a normal user,
#   which was identified as abnormal data scraping.
#
# 所以所有 javdb 调用必须：串行 + 间隔。原插件也是这个节奏。
# ---------------------------------------------------------------------------

# 旧入口保留为代理；所有计数、封禁与等待均由 site_budget 管理。
MIN_INTERVAL = 4.0
BAN_COOLDOWN = 1800


def _parse_ban_seconds(text: str) -> int:
    return max(0, int(parse_unlock_at(text) + 300 - time.time()))


def site_slot(priority=None, **kw):
    return acquire_javdb(priority=priority, **kw)


_READS = weakref.WeakKeyDictionary()
_READS_LOCK = threading.Lock()


@contextmanager
def _single_read(client, key):
    """冷缓存同键只执行一次；等待者拿锁后重新读缓存。"""
    with _READS_LOCK:
        pool = _READS.setdefault(client, {})
        item = pool.setdefault(key, [threading.RLock(), 0])
        item[1] += 1
    try:
        with item[0]:
            yield
    finally:
        with _READS_LOCK:
            item[1] -= 1
            if not item[1]:
                pool.pop(key, None)


def _with_priority(fn):
    @wraps(fn)
    def call(*args, priority=None, **kwargs):
        token = current_priority.set(int(priority)) if priority is not None else None
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        key = fn.__name__ + json.dumps({k: v for k, v in bound.arguments.items() if k != 'self'}, sort_keys=True, default=str)
        def read():
            with _single_read(args[0], key):
                return fn(*args, **kwargs)
        cb = offline_cache.refresh_callback.set(read)
        status = offline_cache.response_status.set(None)
        try:
            return read()
        finally:
            offline_cache.response_status.reset(status)
            offline_cache.refresh_callback.reset(cb)
            if token is not None:
                current_priority.reset(token)
    return call


def _background_priority(priority):
    def decorate(fn):
        if inspect.iscoroutinefunction(fn):
            @wraps(fn)
            async def async_call(*args, **kw):
                token = current_priority.set(priority)
                try:
                    return await fn(*args, **kw)
                finally:
                    current_priority.reset(token)
            return async_call
        @wraps(fn)
        def call(*args, **kw):
            token = current_priority.set(priority)
            try:
                return fn(*args, **kw)
            finally:
                current_priority.reset(token)
        return call
    return decorate


class _Cache:
    """线程安全的内存/磁盘快照；quick 读取不会创建回源任务。"""

    def __init__(self, persistent=False):
        self._data = {}
        self._negative = {}
        self._lock = threading.RLock()
        self.persistent = persistent

    def _disk_enabled(self, key):
        # 个人数据尚未按账号分键，登录切换后不得复用旧账号的磁盘快照。
        return self.persistent and not key.startswith(('personal:', 'lists:', 'list_show:', 'lists_search:', 'lists_related:'))

    def _entry(self, key):
        item = self._data.get(key)
        if item is None and self._disk_enabled(key):
            row = offline_cache.load(key)
            if row and 'value' in row:
                item = (row['value'], row['expire_at'])
                self._data[key] = item
        return item

    def get(self, key):
        with self._lock:
            item = self._entry(key)
            if not item:
                return self.get_negative(key)
            value, expire_at = item
            if time.time() <= expire_at:
                return value
            if offline_cache.skip_stale.get():
                return None
            if time.time() - expire_at > offline_cache.stale_ttl(key):
                return None
            refresh = offline_cache.revalidate(key) if key != 'tag_list' else False
            if isinstance(value, dict):
                value = dict(value, stale=True, stale_since=expire_at, refresh_deferred=not refresh)
            get_budget()._event('stale_served', key_type=key.split(':')[0])
            return value

    def get_stale(self, key):
        with self._lock:
            item = self._entry(key)
            if item and time.time() - item[1] <= offline_cache.stale_ttl(key):
                return item[0]
            return None

    def set(self, key, value, ttl):
        if value is None:
            return
        # 仅明确空结果写短负缓存；429/403/网络异常从不调用本方法覆盖旧值。
        if isinstance(value, dict) and value.get('movies') == [] and not value.get('actors'):
            self.set_negative(key, value, ttl=1800, reason='empty')
            return
        with self._lock:
            expiry = time.time() + ttl
            self._data[key] = (value, expiry)
            self._negative.pop(key, None)
            if len(self._data) > 600:
                self._data.pop(next(iter(self._data)))
            if self._disk_enabled(key):
                offline_cache.save(key, dict(value=value, expire_at=expiry))

    def set_negative(self, key, value=None, ttl=21600, reason='http_404'):
        with self._lock:
            row = dict(value=value or {'movies': [], 'negative': True, 'reason': reason},
                       expire_at=time.time() + ttl, negative=True)
            self._negative[key] = row
            if self._disk_enabled(key):
                offline_cache.save('neg:' + key, row)

    def get_negative(self, key):
        row = self._negative.get(key)
        if row is None and self._disk_enabled(key):
            row = offline_cache.load('neg:' + key)
        return row['value'] if row and time.time() < row['expire_at'] else None

    def clean(self):
        with self._lock:
            dead = [k for k, (_, exp) in self._data.items()
                    if time.time() - exp > offline_cache.stale_ttl(k)]
            for k in dead:
                self._data.pop(k, None)
            return len(dead)

    def size(self):
        with self._lock:
            return len(self._data)

    def delete_prefix(self, prefix):
        with self._lock:
            keys = [k for k in self._data if k.startswith(prefix)]
            for key in keys:
                self._data.pop(key, None)
            return len(keys)


def _proxy_from_config() -> str:
    """
    JavDB 是否走代理，由设置项决定（「系统 → JavDB 与运行」里的开关）。

    为什么不复用站点的代理逻辑：JavDB 不是 PT 站点，
    它经常需要梯子而 PT 站往往直连更快，所以单独给一个开关。
    """
    try:
        from ..runtime import db

        cfg = db.get_setting("javdb") or {}
        if isinstance(cfg, dict) and cfg.get("proxy"):
            from ..services import siteconfig

            return str(siteconfig.global_proxy().get("url") or "")
    except Exception:
        pass
    return ""


def _friendly_auth_message(raw: str) -> str:
    """把 javdb-cli 的原始报错压成一句可展示的中文，不泄露命令行细节。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    # 去掉 [时间] [模块] [ERROR] [文件:行]: 这类日志前缀，只留正文第一行
    text = re.sub(r"^\[[^\]]+\]\s*", "", text)
    text = re.sub(r"\[[^\]]+\]\s*:\s*", "", text)
    text = text.lstrip(":").strip()
    first = (text.splitlines() or [""])[0].strip()
    low = first.lower()
    if "account not found" in low or "no accounts" in low or "need to sign in" in low:
        return "未登录：请到「设置 → JavDB 登录」用账号密码+验证码登录，无需命令行登录"
    if any(
        k in low
        for k in (
            "not logged in",
            "login required",
            "please login",
            "please log in",
            "please sign in",
            "need login",
            "unauthorized",
        )
    ):
        return "未登录：请到「设置 → JavDB 登录」登录后再试"
    if "upgraderequired" in low or "upgrade required" in low:
        return "JavDB 接口要求升级，请使用网页登录通道"
    if "banneduser" in low or "suspended" in low:
        return "账号被临时封禁，等解封后再试；期间不要反复重试"
    return first[:200]


def _adapt_cli_tags(data: Any) -> List[Dict[str, Any]]:
    """
    把 `javdb tags --json` 的分组结构摊平成前端契约的扁平标签列表。

    输入：{"categories":[{"id":"main","name_en":"Main","name_zh":"基本",
            "tags":[{"id":"p","name_en":"Playable","name_zh":"可播放"}]}]}
    输出：[{"id":"p","name":"可播放","group":"基本","hot":False}]
    分组名优先 name_zh，标签名优先 name_zh（无则 name_en），空 id/空 name 过滤，
    保持 CLI 返回顺序（官网分组顺序）。
    """
    cats: Any = []
    if isinstance(data, dict):
        cats = data.get("categories")
    elif isinstance(data, list):
        cats = data
    if not isinstance(cats, list):
        return []

    out: List[Dict[str, Any]] = []
    seen = set()
    for cat in cats:
        if not isinstance(cat, dict) or cat.get("id") == "month":
            continue
        group = str(cat.get("name_zh") or cat.get("name_en") or "").strip()
        tags = cat.get("tags")
        if not isinstance(tags, list):
            continue
        for t in tags:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id") or "").strip()
            name = str(t.get("name_zh") or t.get("name_en") or "").strip()
            if not tid or not name or tid in seen:
                continue
            seen.add(tid)
            out.append({"id": tid, "name": name, "group": group, "hot": False})
    return out


class JavDBClient:
    """javdb-cli 的封装。"""

    def __init__(
        self,
        binary: str = "",
        proxy: str = "",
        config_dir: str = "",
        timeout: int = 45,
    ):
        self.binary = binary or os.environ.get("JAVDB_BIN", "") or shutil.which("javdb") or ""
        self.proxy = proxy or _proxy_from_config() or os.environ.get("JAVDB_PROXY", "")
        self.config_dir = config_dir or os.environ.get("JAVDB_CONFIG_DIR", "")
        self.timeout = timeout
        self.cache = _Cache(persistent=True)
        #: 详情页分段读取用的「加工后首屏结果」缓存（与原始 cache 分开，
        #: 避免原始 javdb 字段未映射就返回给前端，也避免重新包一层缓存）。
        self.detail_quick_cache = _Cache(persistent=False)
        self._last_error = ""
        #: cli 报 UpgradeRequired 的时间戳（0 表示没遇到过）。
        #: 用于「cli 暂时失效 → 顶网页通道」的自动降级，见 _upgrade_active()。
        self._upgrade_required_at = 0.0
        # 调用间隔可被环境变量覆盖（测试时可设 0）
        try:
            self._min_interval = float(os.environ.get("JAVDB_MIN_INTERVAL", MIN_INTERVAL))
        except ValueError:
            self._min_interval = MIN_INTERVAL

    # ---------------------------------------------------------------- 基础设施

    def cli_available(self) -> bool:
        """javdb-cli 二进制是否可用。"""
        binary = getattr(self, "binary", "") or ""
        return bool(binary) and Path(binary).is_file()

    def _cli_env(self, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """构造 javdb-cli 子进程环境（代理 + 独立登录态目录）。"""
        env = dict(base if base is not None else os.environ)
        proxy = getattr(self, "proxy", "")
        if proxy:
            env["HTTPS_PROXY"] = proxy
            env["HTTP_PROXY"] = proxy
            env["ALL_PROXY"] = proxy
        config_dir = getattr(self, "config_dir", "")
        if config_dir:
            # javdb 用 XDG 风格目录存登录态
            env["XDG_CONFIG_HOME"] = config_dir
            env["HOME"] = config_dir
        return env

    def _budget_auth_check(self, *args, **kw):
        ticket = acquire_javdb()
        status, text, error = None, '', ''
        try:
            r = subprocess.run(*args, **kw)
            status = 200 if r.returncode == 0 else None
            text = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
            return r
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            report_javdb(ticket, status=status, text=text, error=error, source='cli')

    def cli_logged_in(self) -> bool:
        """CLI 备用通道是否已登录（本地 auth 状态有效，60 秒缓存）。"""
        if not self.cli_available() or self._ban_blocked():
            return False
        now = time.time()
        cached = getattr(self, "_cli_auth_checked", None)
        if cached and now - cached[0] < 60:
            return bool(cached[1])
        ok = False
        try:
            r = self._budget_auth_check(
                [self.binary, "auth", "check"],
                capture_output=True,
                timeout=12,
                env=self._cli_env(),
            )
            out = (r.stdout or b"").decode("utf-8", "replace").strip()
            ok = r.returncode == 0 and out.startswith("ok")
        except Exception as e:
            logger.debug("JavDB CLI 登录态检查失败：%s", type(e).__name__)
        self._cli_auth_checked = (now, ok)
        return ok

    def _cli_can_fallback(self) -> bool:
        """网页通道失败时能否回落到 CLI：二进制可用且已登录。"""
        return self.cli_available() and self.cli_logged_in()

    def available(self) -> bool:
        """能否工作：命令行二进制或网页通道任一可用即可。"""
        return self.cli_available() or self.web_available()

    def web_available(self) -> bool:
        """网页通道是否可用（不依赖 javdb-cli 二进制）。"""
        try:
            from . import javdb_web  # noqa: F401
            return True
        except Exception:
            return False

    @property
    def web_mode(self) -> bool:
        """
        是否处于「网页优先」模式（网页失败不再回落 CLI）。

        默认（未设置 JAVDB_WEB_MODE）：CLI 主线，CLI 失败/封禁时才用网页兜底。
        环境变量：
            JAVDB_WEB_MODE=only   强制只用网页（cli 出问题时的应急开关）
            JAVDB_WEB_MODE=1/true/yes/on   网页优先（网页失败明确报错，不回落 CLI）
            JAVDB_WEB_MODE=0/未设置         CLI 主线 + 网页兜底
        """
        flag = os.environ.get("JAVDB_WEB_MODE", "").strip().lower()
        if flag == "only":
            return self.web_available()
        if flag in ("1", "true", "yes", "on"):
            return self.web_available()
        return False

    @property
    def last_error(self) -> str:
        return self._last_error

    #: UpgradeRequired 自动降级的有效期：cli 报错后这么多秒内直接走网页。
    #: 之后会再试一次 cli（万一 cli 升级了或上游恢复了）。
    UPGRADE_HOLD = 1800

    def _upgrade_active(self) -> bool:
        """cli 是否处于 UpgradeRequired 降级窗口内。"""
        at = getattr(self, "_upgrade_required_at", 0.0)
        if not at:
            return False
        if time.time() - at > self.UPGRADE_HOLD:
            self._upgrade_required_at = 0.0   # 窗口过了，重新试 cli
            return False
        return True

    def _ban_blocked(self) -> bool:
        """封禁冷却期：命令行与网页读取通道都暂停（登录/验证码除外）。"""
        snap = get_budget().snapshot()
        if not snap["blocked"]:
            return False
        self._last_error = snap["reason_text"]
        record_denial(BudgetBlocked(snap['reason'], snap['left_sec']))
        return True

    def _try_web(self) -> bool:
        """
        这次读请求该不该先走网页通道。

        策略：
          · 封禁冷却期一律不发起任何读取（返回 False，随后 _web_mode_failed 会
            给出统一封禁提示，不会继续打 CLI 或网页）；
          · 网页优先模式（JAVDB_WEB_MODE=only/1）→ 走网页；
          · 默认 CLI 主线 + UpgradeRequired 降级窗口内 → 先试网页兜底。
        """
        if self._ban_blocked():
            return False
        if self.web_mode:
            return True
        return self._upgrade_active() and self.web_available()

    def _web_mode_failed(self, label: str, allow_cli: bool = True) -> bool:
        """
        网页优先/降级通道失败时：按需回落 CLI，或给出明确错误。

        · 网页优先模式下，若 CLI 可用且已登录（allow_cli=True）则返回 False，
          调用方继续走 CLI 兜底；
        · CLI 不可用/未登录、或调用方明确不支持 CLI 兜底（如分页演员库、
          按源站 id 查演员）时，写入错误并返回 True，调用方直接返回 None。
        """
        if self._ban_blocked():
            return True
        if not (self.web_mode or self._upgrade_active()):
            return False
        if self.web_mode and not self._upgrade_active() and allow_cli and self._cli_can_fallback():
            logger.debug("JavDB 网页通道失败，回落 CLI：%s", label)
            return False
        if self.web_mode and not self._upgrade_active():
            hint = "备用命令行通道未就绪" if allow_cli else "当前功能不支持命令行兜底"
            self._last_error = (
                f"{label}暂时不可用：网页通道和命令行通道都失败（{hint}），请稍后重试"
            )
        else:
            self._last_error = (
                f"{label}暂时不可用：命令行通道要求升级，网页通道也访问失败，"
                "请稍后重试（期间不反复重试，避免触发风控）"
            )
        logger.debug("JavDB 网页通道失败，不回落 CLI：%s", label)
        return True

    def _run_fallback(self, args: List[str], timeout: int, label: str) -> Optional[Any]:
        """网页失败后调用 CLI；若 CLI 也失败，错误信息明确说明两通道都失败。"""
        data = self._run(args, timeout=timeout)
        if data is None:
            cli_err = self._last_error or "命令行通道调用失败"
            self._last_error = (
                f"{label}暂时不可用：网页通道和命令行通道都失败（{cli_err}）"
            )
        return data

    def _cli_failed_use_web(self, label: str) -> bool:
        """
        CLI 主线下 CLI 调用失败时：判断是否可以回落网页通道。

        返回 True = 调用方应立即用网页兜底一次（自己调 javdb_web 对应函数）；
        返回 False = 不兜底（封禁/仅网页模式/网页不可用），保留 CLI 的 last_error。

        ⚠️ 只做判定与日志，不发起请求；网页调用与结果归一化由调用方内联完成，
        且调用方必须保证网页通道此前没失败过（web_failed=False），避免重复打站点。
        """
        if self._ban_blocked():
            return False
        if self.web_mode:
            # 网页优先/仅网页模式：网页刚失败过，不二次兜底
            return False
        if not self.web_available():
            return False
        try:
            from . import javdb_web  # noqa: F401
        except Exception:
            return False
        logger.debug("JavDB CLI 失败，回落网页：%s", label)
        return True

    def _run(self, args: List[str], timeout: int = 0, *, priority=None) -> Optional[Any]:
        """
        执行 javdb 命令，返回解析后的 JSON。

        失败返回 None，原因写入 self._last_error。

        ⚠️ 全局限流（2026-12-04 加）：
        JavDB 把过快的访问判定为「abnormal data scraping」并封号。
        实测封禁 24 小时，报错 BannedUser。所以这里必须：
          1. 全局串行（避免并发打爆）
          2. 两次调用之间至少间隔 MIN_INTERVAL 秒
        """
        if not self.cli_available():
            self._last_error = f"javdb 二进制不可用：{self.binary or '(未配置)'}"
            return None

        login = args[:2] == ["auth", "login"]
        # 熔断：检测到封禁后直接拒绝，不再打服务器（CLI 与网页读取都暂停）
        if not login and self._ban_blocked():
            return None

        ticket = None
        try:
            ticket = site_slot(priority=Priority.USER if login else priority,
                               count_quota=not login, allow_during_ban=login)
            self._risk_result = (None, '', '')
            return self._run_locked(args, timeout)
        except BudgetBlocked as e:
            record_denial(e)
            self._last_error = e.message
            return None
        finally:
            if ticket:
                status, text, error = self._risk_result
                report_javdb(ticket, status=status, text=text, error=error, source='login' if login else 'cli')

    def _run_locked(self, args: List[str], timeout: int = 0) -> Optional[Any]:
        """真正执行（调用方必须已获得统一预算票据）。"""
        cmd = [self.binary] + args
        env = self._cli_env()
        config_dir = getattr(self, "config_dir", "")
        if config_dir:
            try:
                Path(config_dir).mkdir(parents=True, exist_ok=True)
            except Exception:
                logger.debug("创建 JavDB 配置目录失败：%s", config_dir)

        t0 = time.time()
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout or self.timeout,
                env=env,
            )
        except subprocess.TimeoutExpired:
            self._risk_result = (None, '', 'timeout')
            self._last_error = f"javdb 超时（{timeout or self.timeout}s）：{' '.join(args[:3])}"
            logger.warning(self._last_error)
            return None
        except Exception as e:
            self._last_error = f"javdb 执行失败：{type(e).__name__}: {e}"
            logger.warning(self._last_error)
            return None

        elapsed = time.time() - t0
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        err_text = (r.stderr or b"").decode("utf-8", "replace").strip()

        # 账号被封：立刻熔断，避免继续请求把封禁时间延长
        combined = out + " " + err_text
        self._risk_result = (200 if r.returncode == 0 else None, combined, "" if r.returncode == 0 else "cli_error")
        if is_ban_text(combined):
            # 从错误里解析解封时间，拿不到就用默认冷却
            self._last_error = (
                "JavDB 账号已被临时封禁（访问过于频繁，被判为异常抓取）。"
                "已停止所有请求以避免加重封禁。"
                "解封后会自动恢复；也可在「设置」页查看状态。"
            )
            logger.error("JavDB BANNED：所有读取通道已暂停")
            return None

        # ⚠️ 2026-12-15：上游协议变动时 cli 会报 UpgradeRequired
        #    （登录端点要求 App 版本/验证码）。这不是封禁，但 cli 这条腿暂时废了。
        #    标记一下，让读接口自动切网页通道顶上，避免整个功能瘫掉。
        if "UpgradeRequired" in combined:
            self._upgrade_required_at = time.time()
            self._last_error = (
                "JavDB App 接口已升级，命令行通道暂不可用；"
                "网页通道也失败时请稍后重试，不要反复点。"
            )
            logger.debug("JavDB UpgradeRequired，回落网页通道：%s", combined[:200])
            return None

        if r.returncode != 0 and not out:
            # 保留完整 stderr：真正原因常在最后一行，截断会误导排查
            tail = err_text.strip().splitlines()[-3:] if err_text else []
            self._last_error = f"javdb 退出码 {r.returncode}：{' | '.join(tail)}"
            logger.warning(self._last_error)
            return None

        if not out:
            self._last_error = "javdb 无输出"
            return None

        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            # 有时前面有日志行，取第一个 { 到最后一个 }
            start = out.find("{")
            end = out.rfind("}")
            if start >= 0 and end > start:
                try:
                    data = json.loads(out[start : end + 1])
                except Exception:
                    self._last_error = f"javdb 输出不是 JSON：{out[:150]}"
                    return None
            else:
                self._last_error = f"javdb 输出不是 JSON：{out[:150]}"
                return None

        self._last_error = ""
        self._upgrade_required_at = 0.0
        logger.debug(f"javdb {' '.join(args[:2])} → {elapsed:.2f}s")
        return data

    # ---------------------------------------------------------------- 榜单

    @_with_priority
    def rankings(self, period: str = "week", kind: str = "censored") -> Optional[Dict]:
        """
        榜单。period=day/week/month，kind=censored/uncensored/western/fc2

        ⚠️ 2026-12-15：App API 全端点返回 UpgradeRequired，网页优先。
        """
        key = f"rank:{period}:{kind}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        # ---- 网页通道（当前唯一可用）----
        web_failed = False
        if self._try_web():
            try:
                from . import javdb_web

                data = javdb_web.rankings(period, kind)
                if isinstance(data, dict) and isinstance(data.get("movies"), list):
                    self.cache.set(key, data, TTL_RANK)
                    return data
            except Exception:
                logger.debug("网页榜单失败", exc_info=True)
            if self._web_mode_failed("榜单"):
                return None
            web_failed = True

        args = ["rankings", "movies", "--period", period, "--type", kind, "--json"]
        data = (
            self._run_fallback(args, 30, "榜单")
            if web_failed
            else self._run(args, timeout=30)
        )
        # CLI 主线下 CLI 失败 → 网页兜底一次（网页此前未失败过才兜）
        if data is None and not web_failed and self._cli_failed_use_web("榜单"):
            try:
                from . import javdb_web

                wdata = javdb_web.rankings(period, kind)
                if isinstance(wdata, dict) and isinstance(wdata.get("movies"), list):
                    wdata.setdefault("source", "web")
                    self.cache.set(key, wdata, TTL_RANK)
                    return wdata
            except Exception:
                logger.debug("网页榜单兜底失败", exc_info=True)
        if data:
            self.cache.set(key, data, TTL_RANK)
        return data

    def tag_list(self, refresh=False) -> Dict:
        """
        类别标签清单（CLI 优先）：
        CLI `tags --zone censored --json` → 网页 `/tags` 兜底 → 内置热门清单兜底。
        """
        if not refresh:
            # 本地读取只有一个入口，不用内存/裸 JSON 绕过完整性校验。
            from ..core import catalog
            return catalog.account_catalog()

        key = "tag_list"

        # 网页优先/仅网页模式：保持现有优先级，CLI 不抢
        if self._try_web():
            try:
                from . import javdb_web

                data = javdb_web.tag_list()
                if data and data.get("tags"):
                    self.cache.set(key, data, TTL_TAGS)
                    return data
            except Exception:
                logger.debug("网页标签清单失败", exc_info=True)
        elif not self._ban_blocked():
            # CLI 主线：封禁期不发起任何 CLI/网页读取，直接走内置兜底
            data = self._run(["tags", "--zone", "censored", "--json"], timeout=40)
            tags = _adapt_cli_tags(data)
            if tags:
                out = {"tags": tags, "source": "cli"}
                self.cache.set(key, out, TTL_TAGS)
                return out
            # CLI 失败/未登录 → 网页兜底一次
            if self._cli_failed_use_web("标签清单"):
                try:
                    from . import javdb_web

                    wdata = javdb_web.tag_list()
                    if wdata and wdata.get("tags"):
                        self.cache.set(key, wdata, TTL_TAGS)
                        return wdata
                except Exception:
                    logger.debug("网页标签清单兜底失败", exc_info=True)
        # 兜底：直接取内置清单（即使网页/CLI 都不可用也有热门标签可用）
        try:
            from . import javdb_web

            fallback = {"tags": [dict(t) for t in javdb_web._HOT_TAGS], "source": "builtin"}
            return fallback
        except Exception:
            return {"tags": [], "source": "builtin"}

    @_with_priority
    def _web_ready(self, javdb_web: Any) -> bool:
        """网页通道是否可优先用于发现页列表/标签搜索。

        · JAVDB_WEB_MODE 优先/降级窗口（_try_web 为真）→ 走网页；
        · 默认 CLI 主线但本机已有官网登录会话（javdb-web.json）→ 官网页面是
          分区/分类/子分类一一对应基准，优先走网页，避免与 CLI 结果错位。
        """
        if self._try_web():
            return True
        if self._ban_blocked():
            return False
        if not self.web_available():
            return False
        try:
            return bool(javdb_web.has_session())
        except Exception:
            return False

    def tag_search(self, tag_id: str, page: int = 1, kind: str = "censored") -> Optional[Dict]:
        """按类别标签搜影片。

        tag_id 支持「cN:值」、裸数字 id、中文名/英文名：
        · 网页通道需要 cN:值，裸 id 先用固定快照反查分组补齐（subject→c1 …
          duration→c9），拿不到 cN:值或网页失败时回退 CLI；
        · CLI 只接受裸 id / 中文名 / 英文名，不接受 cN:id，回退时取冒号后的值。
        """
        from . import javdb_web

        raw_tag = str(tag_id or "").strip()
        if not raw_tag:
            return None
        k = javdb_web._normalize_kind(kind)
        parsed = javdb_web._parse_tag_id(raw_tag)
        if _WEB_TAG_RE.fullmatch(raw_tag):
            cli_tag = raw_tag.split(":", 1)[1]
            web_tag = raw_tag
        else:
            cli_tag = parsed[1] if parsed else raw_tag
            web_tag = to_web_tag(raw_tag)
        key = f"tagsearch:{raw_tag}:{web_tag}:{page}:{k}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        web_failed = False
        if web_tag and self._web_ready(javdb_web):
            try:
                data = javdb_web.tag_search(web_tag, page, k)
                if isinstance(data, dict) and isinstance(data.get("movies"), list):
                    self.cache.set(key, data, TTL_TAG_SEARCH)
                    return data
            except Exception:
                logger.debug("网页标签搜索失败", exc_info=True)
            if self._web_mode_failed("标签搜索"):
                return None
            if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
                self._last_error = "标签搜索暂时不可用：网页通道失败（当前为仅网页模式）"
                return None
            web_failed = True

        try:
            pg = max(1, int(page))
        except (TypeError, ValueError):
            pg = 1
        args = [
            "browse",
            "--zone",
            k,
            "--tag",
            cli_tag,
            "--page",
            str(pg),
            "--limit",
            "40",
            "--json",
        ]
        data = (
            self._run_fallback(args, 40, "标签搜索")
            if web_failed
            else self._run(args, timeout=40)
        )
        # CLI 主线下 CLI 失败 → 网页兜底一次（网页此前未失败过，且能补齐 cN:值才兜）
        if data is None and not web_failed and web_tag and self._cli_failed_use_web("标签搜索"):
            try:
                wdata = javdb_web.tag_search(web_tag, page, k)
                if isinstance(wdata, dict) and isinstance(wdata.get("movies"), list):
                    wdata.setdefault("source", "web")
                    self.cache.set(key, wdata, TTL_TAG_SEARCH)
                    return wdata
            except Exception:
                logger.debug("网页标签搜索兜底失败", exc_info=True)
        if data:
            self.cache.set(key, data, TTL_TAG_SEARCH)
        return data

    @_with_priority
    def category_latest(
        self,
        kind: str = "censored",
        page: int = 1,
        year: str = "",
        month: int = 0,
        has_magnets: bool = False,
        sort: str = "",
        main: Any = None,
        order: str = "",
        tags: Any = None,
    ) -> Optional[Dict]:
        """分类最新列表（可分页；官网 /tags 分类页每页约 40 部）。

        筛选参数全部可选：不传时行为与旧版兼容。官网 /tags 页是分区/分类/子分类
        一一对应基准，网页会话可用时优先走网页并把 year/main/tags/has_magnets 翻译为
        官网参数（c11 / c10 / cN / c10 含 1）；官网无月份筛选、/tags 固定按发行时间
        倒序（sort_type 无效），带 month/sort/order 或标签无法映射到 cN:值时才走 CLI。
        网页失败或仅 CLI 通道时回退命令行；CLI 也用不了时给出明确提示，不拿未筛选
        结果冒充筛选结果。
        """
        from . import javdb_web

        k = str(kind or "censored").strip().lower()
        try:
            pg = max(1, int(page))
        except (TypeError, ValueError):
            pg = 1
        f = _norm_discover_filters(
            year=year, month=month, has_magnets=has_magnets, sort=sort,
            main=main, order=order, tags=tags,
        )
        has_filters = bool(
            f["year"] or f["month"] or f["has_magnets"] or f["sort"]
            or f["main"] or f["order"] or f["tags"]
        )
        web_tags: List[str] = []
        web_tags_ok = True
        lookup: Optional[Dict[str, str]] = None
        for tv in f["tags"]:
            if lookup is None:
                lookup = web_tag_lookup()
            w = to_web_tag(tv, lookup)
            if w:
                web_tags.append(w)
            else:
                web_tags_ok = False
                logger.debug("标签 %s 无法映射为官网 cN:值，回退命令行通道", tv)
        # 官网 /tags 不支持月份/排序参数（sort_type 实测被忽略），这些筛选只能用 CLI
        web_supported = web_tags_ok and not f["month"] and not f["sort"] and not f["order"]
        key = (
            f"catlatest:{k}:{pg}:{f['year']}:{f['month']}:{int(f['has_magnets'])}:{f['sort']}"
            f":{','.join(f['main'])}:{f['order']}:{','.join(f['tags'])}"
            if has_filters
            else f"catlatest:{k}:{pg}"
        )
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        web_failed = False
        if web_supported and self._web_ready(javdb_web):
            # ---- 官网 /tags 通道：分区/分类/子分类与源站页面一一对应 ----
            try:
                data = javdb_web.category_latest(
                    k, pg, year=f["year"], main=f["main"], tags=web_tags,
                    has_magnets=f["has_magnets"],
                )
                if isinstance(data, dict) and isinstance(data.get("movies"), list):
                    data.setdefault("page", pg)
                    data.setdefault("kind", k)
                    data.setdefault("source", "web")
                    self.cache.set(key, data, (600 if has_filters else 1800))
                    return data
            except Exception:
                logger.debug("网页分类列表失败", exc_info=True)
            if self._web_mode_failed("分类列表"):
                return None
            if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
                self._last_error = "分类列表暂时不可用：网页通道失败（当前为仅网页模式）"
                return None
            web_failed = True

        if has_filters:
            # ---- 带筛选且网页通道不可用/不支持该筛选：命令行通道 ----
            if self._ban_blocked():
                return None
            if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
                self._last_error = "筛选分类当前无法由官网 /tags 承载，当前为仅网页模式，暂不可用"
                return None
            if not self.cli_available():
                self._last_error = "筛选分类需要命令行通道或官网登录会话，当前都不可用"
                return None

            args = [
                "browse",
                "--zone",
                k,
                "--page",
                str(pg),
                "--limit",
                "40",
            ]
            if f["year"]:
                args += ["--year", f["year"]]
            # --month 实测无效（--year 2020 --month 1 等同仅 --year 2020），不再透传
            if f["month"]:
                logger.debug("忽略 CLI 不支持的月份筛选 month=%s", f["month"])
            if f["has_magnets"]:
                args += ["--has-magnets"]
            if f["sort"]:
                args += ["--sort", f["sort"]]
            for mv in f["main"]:
                args += ["--main", mv]
            # --order 实测仅 --sort release 生效，其它排序下不透传，避免误导
            if f["order"] and f["sort"] == "release":
                args += ["--order", f["order"]]
            elif f["order"]:
                logger.debug("忽略无效排序方向组合 sort=%s order=%s", f["sort"], f["order"])
            for tv in f["tags"]:
                # CLI --tag 不接受 cN:id（实测 unknown tag），回落时取冒号后的值
                cli_tv = tv.split(":", 1)[1] if _WEB_TAG_RE.fullmatch(tv) else tv
                args += ["--tag", cli_tv]
            args += ["--json"]
            data = self._run(args, timeout=40)
            if data is None:
                detail = _friendly_auth_message(self._last_error or "")
                self._last_error = (
                    f"筛选分类的命令行通道失败：{detail}" if detail
                    else "筛选分类的命令行通道失败，请稍后重试或检查 JavDB 登录"
                )
                return None
        else:
            # CLI 通道：browse 按 zone 分类取列表（网页不可用/失败时走这里）
            args = [
                "browse",
                "--zone",
                k,
                "--page",
                str(pg),
                "--limit",
                "40",
                "--json",
            ]
            data = (
                self._run_fallback(args, 40, "分类列表")
                if web_failed
                else self._run(args, timeout=40)
            )
            # CLI 主线下 CLI 失败 → 网页兜底一次（网页此前未失败过才兜）
            if data is None and not web_failed and self._cli_failed_use_web("分类列表"):
                try:
                    wdata = javdb_web.category_latest(k, pg)
                    if isinstance(wdata, dict) and isinstance(wdata.get("movies"), list):
                        wdata.setdefault("source", "web")
                        self.cache.set(key, wdata, (600 if has_filters else 1800))
                        return wdata
                except Exception:
                    logger.debug("网页分类列表兜底失败", exc_info=True)

        if isinstance(data, dict):
            movies = data.get("movies")
            if movies is None and isinstance(data.get("data"), dict):
                movies = data["data"].get("movies")
            if isinstance(movies, list):
                out = dict(data)
                out["movies"] = movies
                out.setdefault("page", pg)
                out.setdefault("kind", k)
                out.setdefault("source", "cli")
                if "has_more" not in out:
                    out["has_more"] = len(movies) >= 40
                if "total_pages" not in out:
                    out["total_pages"] = pg + (1 if out["has_more"] else 0)
                data = out
        if data:
            self.cache.set(key, data, (600 if has_filters else 1800))
        return data

    def actors_rank(self) -> Optional[Dict]:
        """演员榜。"""
        key = "actors_rank"
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        web_failed = False
        if self._try_web():
            try:
                from . import javdb_web

                data = javdb_web.actors_rank()
                if data and data.get("actors"):
                    self.cache.set(key, data, TTL_ACTOR)
                    return data
            except Exception:
                logger.debug("网页演员榜失败", exc_info=True)
            if self._web_mode_failed("演员榜"):
                return None
            web_failed = True

        data = (
            self._run_fallback(["rankings", "actors", "--json"], 40, "演员榜")
            if web_failed
            else self._run(["rankings", "actors", "--json"], timeout=40)
        )
        # CLI 主线下 CLI 失败 → 网页兜底一次（网页此前未失败过才兜）
        if data is None and not web_failed and self._cli_failed_use_web("演员榜"):
            try:
                from . import javdb_web

                wdata = javdb_web.actors_rank()
                if wdata and wdata.get("actors"):
                    wdata.setdefault("source", "web")
                    self.cache.set(key, wdata, TTL_ACTOR)
                    return wdata
            except Exception:
                logger.debug("网页演员榜兜底失败", exc_info=True)
        if data:
            self.cache.set(key, data, TTL_ACTOR)
        return data

    def actors_library(self, page: int = 1, kind: str = "censored") -> Optional[Dict]:
        """演员库分页榜（/actors/<kind>?page=N），供挑选弹窗翻页。

        缓存按 page+kind 分键。网页模式为主（CLI 无分页演员库命令），
        web 失败时明确返回 None，不拿月榜冒充分页榜。
        """
        try:
            page = max(1, int(page))
        except (TypeError, ValueError):
            page = 1
        kind = str(kind or "censored").strip().lower()
        if kind not in ("censored", "uncensored", "western"):
            kind = "censored"
        key = "actors_library:%s:p%d" % (kind, page)
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        if self._try_web():
            try:
                from . import javdb_web

                data = javdb_web.actors_library(page, kind)
                if data and data.get("actors"):
                    self.cache.set(key, data, TTL_ACTOR)
                    return data
            except Exception:
                logger.debug("网页演员库榜失败", exc_info=True)
            if self._web_mode_failed("演员库榜", allow_cli=False):
                return None
            self._last_error = ""
        return None

    # ---------------------------------------------------------------- 演员 / 搜索 / 详情

    @_with_priority
    def actor(
        self, name: str, page: int = 1, limit: int = 30, tag: str = "", jid: str = ""
    ) -> Optional[Dict]:
        """演员档案 + 作品史。tag 为题材筛选码，jid 为源站演员 id。"""
        tag = str(tag or "").strip()
        jid = str(jid or "").strip()
        key = f"actor:{name}:p{page}:l{limit}:t{tag}:j{jid}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        self._last_error = ""

        # 有源站 ID 时只能走网页通道按 ID 取；命令行只认名字，回落会串人。
        web_failed = False
        web_try = self._try_web() or (
            jid and self.web_available() and not self._ban_blocked()
        )
        if web_try:
            try:
                from . import javdb_web

                data = javdb_web.actor(name, page, limit, tag, jid)
                if data and data.get("error"):
                    self._last_error = str(data.get("error"))
                    return None
                if data:
                    self.cache.set(key, data, TTL_ACTOR)
                    return data
            except Exception:
                logger.debug("网页演员作品失败", exc_info=True)
                self._last_error = "演员网页数据抓取失败，请检查网页登录状态后重试"
            if self._web_mode_failed("演员作品", allow_cli=not jid):
                return None
            if jid:
                if not self._last_error:
                    self._last_error = "演员网页数据抓取失败，请检查网页登录状态后重试"
                return None
            web_failed = True

        args = ["actor", name, "--page", str(page), "--limit", str(limit), "--json"]
        data = (
            self._run_fallback(args, 40, "演员作品")
            if web_failed
            else self._run(args, timeout=40)
        )
        # CLI 主线下 CLI 失败 → 网页兜底一次（按 jid 查除外：网页已失败且 jid 路径无 CLI 对应）
        if (
            data is None
            and not web_failed
            and not jid
            and self._cli_failed_use_web("演员作品")
        ):
            try:
                from . import javdb_web

                wdata = javdb_web.actor(name, page, limit, tag, "")
                if wdata and not wdata.get("error") and wdata.get("movies"):
                    wdata.setdefault("source", "web")
                    self.cache.set(key, wdata, TTL_ACTOR)
                    return wdata
            except Exception:
                logger.debug("网页演员作品兜底失败", exc_info=True)
        if data:
            self.cache.set(key, data, TTL_ACTOR)
        return data

    @_with_priority
    def search(
        self,
        keyword: str,
        type: str = "",
        zone: str = "",
        cnsub: bool = False,
        hd: bool = False,
        min_size: str = "",
        sort: str = "",
        page: int = 1,
    ) -> Optional[Dict]:
        """
        番号搜索。

        筛选参数全部可选：不传时行为与旧版完全一致（网页优先/CLI 兜底不变）。
        网页通道只支持关键词搜索，因此带筛选或翻页时仅走 CLI；
        CLI 不可用/封禁/仅网页模式时给出明确提示，不返回未筛选结果冒充筛选结果。
        """
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        f = _norm_search_filters(
            type=type,
            zone=zone,
            cnsub=cnsub,
            hd=hd,
            min_size=min_size,
            sort=sort,
        )
        has_filters = bool(
            f["type"]
            or f["zone"]
            or f["cnsub"]
            or f["hd"]
            or f["min_size"]
            or f["sort"]
            or page > 1
        )
        key = (
            f"search:{keyword}:{f['type']}:{f['zone']}:{int(f['cnsub'])}:{int(f['hd'])}:"
            f"{f['min_size']}:{f['sort']}:{page}"
            if has_filters
            else f"search:{keyword}"
        )
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        # ---- 带筛选/翻页：仅命令行通道（网页通道无对应实现）----
        if has_filters:
            if self._ban_blocked():
                return None
            if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
                self._last_error = "筛选搜索仅支持命令行通道，当前为仅网页模式，暂不可用"
                return None
            if not self.cli_available():
                self._last_error = "筛选搜索仅支持命令行通道，当前命令行通道不可用"
                return None

            args = ["search", keyword]
            if page > 1:
                args += ["--page", str(page)]
            if f["type"]:
                args += ["--type", f["type"]]
            if f["zone"]:
                args += ["--zone", f["zone"]]
            if f["sort"]:
                args += ["--sort", f["sort"]]
            if f["cnsub"] or f["hd"] or f["min_size"]:
                # --cnsub / --hd / --min-size 均要求 --magnets；0=取全部磁力用于筛选
                args += ["--magnets", "0"]
                if f["cnsub"]:
                    args += ["--cnsub"]
                if f["hd"]:
                    args += ["--hd"]
                if f["min_size"]:
                    args += ["--min-size", f["min_size"]]
            args += ["--json"]

            data = self._run(args, timeout=35)
            if data is None:
                # 筛选仅走 CLI：失败时说清是命令行通道的问题，别只抛底层退出码
                detail = _friendly_auth_message(self._last_error or "")
                self._last_error = (
                    f"筛选搜索的命令行通道失败：{detail}" if detail
                    else "筛选搜索的命令行通道失败，请稍后重试或检查 JavDB 登录"
                )
                return None
            if data:
                self.cache.set(key, data, TTL_SEARCH)
            return data

        # ---- 默认行为（无筛选，保持原链路不变）----
        web_failed = False
        if self._try_web():
            try:
                from . import javdb_web

                data = javdb_web.search(keyword)
                if isinstance(data, dict) and ("movies" in data or "actors" in data):
                    self.cache.set(key, data, TTL_SEARCH)
                    return data
            except Exception:
                logger.debug("网页搜索失败", exc_info=True)
            if self._web_mode_failed("搜索"):
                return None
            web_failed = True

        args = ["search", keyword, "--json"]
        data = (
            self._run_fallback(args, 35, "搜索")
            if web_failed
            else self._run(args, timeout=35)
        )
        # CLI 主线下 CLI 失败 → 网页兜底一次（网页此前未失败过才兜）
        if data is None and not web_failed and self._cli_failed_use_web("搜索"):
            try:
                from . import javdb_web

                wdata = javdb_web.search(keyword)
                if isinstance(wdata, dict) and ("movies" in wdata or "actors" in wdata):
                    wdata.setdefault("source", "web")
                    self.cache.set(key, wdata, TTL_SEARCH)
                    return wdata
            except Exception:
                logger.debug("网页搜索兜底失败", exc_info=True)
        if data:
            self.cache.set(key, data, TTL_SEARCH)
        return data

    def comments(
        self,
        number: str,
        page: int = 1,
        limit: int = 20,
        use_id: bool = False,
    ) -> Optional[Dict]:
        """
        影片评论（仅命令行通道）。默认折叠页按需调用，复用全局锁/限速/短缓存。

        返回统一形状 {comments: [...], page, limit, ...}；失败返回 None 并写入
        last_error（未登录/封禁/升级等给出明确中文提示，不抛异常）。
        """
        target = str(number or "").strip()
        if not target:
            self._last_error = "缺少番号或影片 id"
            return None
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = int(limit or 20)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 50))

        key = f"comments:{target}:{int(bool(use_id))}:{page}:{limit}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        if self._ban_blocked():
            return None
        if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
            self._last_error = "评论仅支持命令行通道，当前为仅网页模式，暂不可用"
            return None
        if not self.cli_available():
            self._last_error = "评论仅支持命令行通道，当前命令行通道不可用"
            return None

        args = ["comments", target]
        if use_id:
            args += ["--id"]
        args += ["--page", str(page), "--limit", str(limit), "--json"]
        data = self._run(args, timeout=35)
        if data is None:
            if self._last_error:
                self._last_error = _friendly_auth_message(self._last_error)
            return None

        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("error") or data.get("message") or "评论读取失败"
            self._last_error = _friendly_auth_message(str(msg))
            return None
        if isinstance(data, list):
            data = {"comments": data}
        elif isinstance(data, dict):
            if not isinstance(data.get("comments"), list):
                for alt in ("items", "list", "reviews"):
                    if isinstance(data.get(alt), list):
                        data = {**data, "comments": data[alt]}
                        break
                else:
                    data = {**data, "comments": []}
        else:
            self._last_error = "评论数据格式异常"
            return None

        data.setdefault("page", page)
        data.setdefault("limit", limit)
        self.cache.set(key, data, TTL_COMMENTS)
        return data

    # ------------------------------------------------------------------
    # v0.9.1 新增能力（全部复用全局锁/限速/熔断/缓存框架）
    # ------------------------------------------------------------------

    def _cli_only_block_reason(self, label: str, require_login: bool = False) -> str:
        """命令行独有能力的统一前置检查；返回非空字符串表示直接拒绝。"""
        if self._ban_blocked():
            return "账号处于封禁冷却中，请稍后再试"
        if os.environ.get("JAVDB_WEB_MODE", "").strip().lower() == "only":
            return f"{label}仅支持命令行通道，当前为仅网页模式，暂不可用"
        if not self.cli_available():
            return f"{label}仅支持命令行通道，当前命令行通道不可用"
        return ""

    def _map_cli_failure(self, label: str, require_login: bool = False) -> None:
        raw = self._last_error or ""
        if raw:
            msg = _friendly_auth_message(raw)
            if require_login and ("登录" not in msg):
                msg = f"{msg}；该功能需登录「设置 → JavDB 登录」"
            self._last_error = msg
        elif require_login:
            self._last_error = f"{label}读取失败，请确认已登录「设置 → JavDB 登录」"
        else:
            self._last_error = f"{label}读取失败"

    @staticmethod
    def _payload_movies(data: Any, label: str) -> Optional[List[Dict[str, Any]]]:
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        if isinstance(data, dict):
            for alt in ("movies", "items", "results"):
                if isinstance(data.get(alt), list):
                    return [m for m in data[alt] if isinstance(m, dict)]
            return []
        return None

    @_with_priority
    def _entity_movies(
        self,
        kind: str,
        ref: str,
        page: int = 1,
        limit: int = 30,
        zone: str = "",
        sort: str = "",
        order: str = "",
        has_magnets: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """code/series/maker/director/list 维度影片列表（CLI 独有）。"""
        kind = str(kind or "").strip().lower()
        ref = str(ref or "").strip()
        label_map = {
            "code": "番号前缀", "series": "系列", "maker": "片商",
            "director": "导演", "list": "清单",
        }
        label = label_map.get(kind, "维度")
        if kind not in ENTITY_KINDS:
            self._last_error = f"不支持的维度类型：{kind}"
            return None
        if not ref:
            self._last_error = f"缺少{label}名称"
            return None
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(int(limit or 30), 100))
        except (TypeError, ValueError):
            limit = 30
        zone = str(zone or "").strip().lower()
        if zone and zone not in SEARCH_ZONES:
            zone = ""
        sort = str(sort or "").strip().lower()
        if sort and sort not in ("hit", "release", "score", "update", "want_watch_count", "watched_count"):
            sort = ""
        order = str(order or "").strip().lower()
        if order not in BROWSE_ORDERS:
            order = ""

        key = f"entity:{kind}:{ref}:{page}:{limit}:{zone}:{sort}:{order}:{int(bool(has_magnets))}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=(kind == "list"))
        if reason:
            self._last_error = reason
            return None

        args = [kind, ref, "--page", str(page), "--limit", str(limit)]
        if zone:
            args += ["--zone", zone]
        if sort:
            args += ["--sort", sort]
        if order:
            args += ["--order", order]
        if has_magnets:
            args += ["--has-magnets"]
        args += ["--json"]
        data = self._run(args, timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=(kind == "list"))
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or f"{label}读取失败"))
            return None
        movies = self._payload_movies(data, label)
        if movies is None:
            self._last_error = f"{label}数据格式异常"
            return None
        out = {
            "kind": kind,
            "entity": (data.get("entity") if isinstance(data, dict) else None) or ref,
            "entity_id": (data.get("entity_id") if isinstance(data, dict) else "") or "",
            "movies": movies,
            "page": page,
            "limit": limit,
            "has_more": len(movies) >= limit,
        }
        self.cache.set(key, out, TTL_ENTITY)
        return out

    def code(self, ref: str, page: int = 1, limit: int = 30, **kw) -> Optional[Dict[str, Any]]:
        return self._entity_movies("code", ref, page=page, limit=limit, **kw)

    def series(self, name: str, page: int = 1, limit: int = 30, **kw) -> Optional[Dict[str, Any]]:
        return self._entity_movies("series", name, page=page, limit=limit, **kw)

    def maker(self, name: str, page: int = 1, limit: int = 30, **kw) -> Optional[Dict[str, Any]]:
        return self._entity_movies("maker", name, page=page, limit=limit, **kw)

    def director(self, name: str, page: int = 1, limit: int = 30, **kw) -> Optional[Dict[str, Any]]:
        return self._entity_movies("director", name, page=page, limit=limit, **kw)

    def list_movies(self, ref: str, page: int = 1, limit: int = 30, **kw) -> Optional[Dict[str, Any]]:
        return self._entity_movies("list", ref, page=page, limit=limit, **kw)

    def collections(self, kind: str) -> Optional[Dict[str, Any]]:
        """实体索引（actors|series|codes|makers|directors，需要登录）。"""
        kind = str(kind or "").strip().lower()
        if kind not in COLLECTION_KINDS:
            self._last_error = f"不支持的索引类型：{kind}"
            return None
        label = "实体索引"
        key = f"collections:{kind}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["collections", kind, "--json"], timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "实体索引读取失败"))
            return None
        items: Any = data.get("items") if isinstance(data, dict) else data
        if items is None and isinstance(data, dict):
            for alt in ("list", "collections", "results"):
                if isinstance(data.get(alt), list):
                    items = data[alt]
                    break
        # CLI 对空收藏返回 {"items": null}：这是正常空态（账号无该类收藏），不是格式异常
        if items is None and isinstance(data, dict):
            items = []
        if not isinstance(items, list):
            self._last_error = "实体索引数据格式异常"
            return None
        out = {"kind": kind, "items": items}
        self.cache.set(key, out, TTL_COLLECTIONS)
        return out

    @_with_priority
    def top250(
        self,
        page: int = 1,
        limit: int = 40,
        zone: str = "",
        year: str = "",
        start_from: int = 1,
        ignore_watched: bool = False,
        has_magnets: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """TOP250 榜单（需要登录）。"""
        label = "TOP250"
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(int(limit or 40), 100))
        except (TypeError, ValueError):
            limit = 40
        try:
            start_from = max(1, int(start_from or 1))
        except (TypeError, ValueError):
            start_from = 1
        zone = str(zone or "").strip().lower()
        if zone and zone not in SEARCH_ZONES:
            zone = ""
        year_s = str(year or "").strip()
        if not (year_s.isdigit() and len(year_s) == 4):
            year_s = ""
        key = f"top250:{page}:{limit}:{zone}:{year_s}:{start_from}:{int(bool(ignore_watched))}:{int(bool(has_magnets))}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        args = ["top250", "--page", str(page), "--limit", str(limit), "--from", str(start_from)]
        if zone:
            args += ["--zone", zone]
        if year_s:
            args += ["--year", year_s]
        if ignore_watched:
            args += ["--ignore-watched"]
        if has_magnets:
            args += ["--has-magnets"]
        args += ["--json"]
        data = self._run(args, timeout=45)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "TOP250 读取失败"))
            return None
        movies = self._payload_movies(data, label)
        if movies is None:
            self._last_error = "TOP250 数据格式异常"
            return None
        out = {"movies": movies, "page": page, "limit": limit, "has_more": len(movies) >= limit}
        self.cache.set(key, out, TTL_RANK)
        return out

    @_with_priority
    def personal_list(self, kind: str, has_magnets: bool = False) -> Optional[Dict[str, Any]]:
        """个人片单只读：want / watched / recent（需要登录）。"""
        kind = str(kind or "").strip().lower()
        label_map = {"want": "想看", "watched": "看过", "recent": "最近浏览"}
        if kind not in PERSONAL_KINDS:
            self._last_error = f"不支持的片单类型：{kind}"
            return None
        label = label_map[kind]
        key = f"personal:{kind}:{int(bool(has_magnets))}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        args = [kind, "--json"]
        if has_magnets:
            args = [kind, "--has-magnets", "--json"]
        data = self._run(args, timeout=45)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or f"{label}读取失败"))
            return None
        movies = self._payload_movies(data, label)
        if movies is None:
            self._last_error = f"{label}数据格式异常"
            return None
        out = {"kind": kind, "movies": movies}
        self.cache.set(key, out, TTL_PERSONAL)
        return out

    @_with_priority
    def lists(self, page: int = 1, limit: int = 20, sort_by: str = "") -> Optional[Dict[str, Any]]:
        """用户清单列表（只读，需要登录）。"""
        label = "用户清单"
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError):
            limit = 20
        sort_by = str(sort_by or "").strip().lower()
        if sort_by not in LIST_SORTS:
            sort_by = ""
        key = f"lists:{page}:{limit}:{sort_by}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        args = ["lists", "--page", str(page), "--limit", str(limit)]
        if sort_by:
            args += ["--sort-by", sort_by]
        args += ["--json"]
        data = self._run(args, timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "用户清单读取失败"))
            return None
        items = data.get("lists") if isinstance(data, dict) else data
        if not isinstance(items, list):
            self._last_error = "用户清单数据格式异常"
            return None
        out = {
            "lists": items,
            "page": page,
            "limit": limit,
            "current_page": (data.get("current_page") if isinstance(data, dict) else page) or page,
            "has_more": len(items) >= limit,
        }
        self.cache.set(key, out, TTL_PERSONAL)
        return out

    @_with_priority
    def list_show(self, ref: str) -> Optional[Dict[str, Any]]:
        """清单详情（只读，需要登录）。"""
        ref = str(ref or "").strip()
        if not ref:
            self._last_error = "缺少清单标识"
            return None
        label = "清单详情"
        key = f"list_show:{ref}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["lists", "show", ref, "--json"], timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "清单详情读取失败"))
            return None
        if not isinstance(data, dict):
            self._last_error = "清单详情数据格式异常"
            return None
        out = {"ref": ref, **data}
        self.cache.set(key, out, TTL_PERSONAL)
        return out

    @_with_priority
    def lists_search(self, keyword: str, page: int = 1, limit: int = 20, zone: str = "all") -> Optional[Dict[str, Any]]:
        """搜索用户清单（只读，需要登录）。"""
        keyword = str(keyword or "").strip()
        if not keyword:
            self._last_error = "请输入清单关键词"
            return None
        label = "搜索清单"
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError):
            limit = 20
        zone = str(zone or "all").strip().lower()
        if zone not in SEARCH_ZONES:
            zone = "all"
        key = f"lists_search:{keyword}:{page}:{limit}:{zone}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["lists", "search", keyword, "--zone", zone, "--page", str(page), "--limit", str(limit), "--json"], timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "搜索清单失败"))
            return None
        items = data.get("lists") if isinstance(data, dict) else data
        if not isinstance(items, list):
            self._last_error = "清单搜索数据格式异常"
            return None
        out = {"lists": items, "keyword": keyword, "page": page, "limit": limit, "has_more": len(items) >= limit}
        self.cache.set(key, out, TTL_PERSONAL)
        return out

    @_with_priority
    def lists_related(self, number: str, page: int = 1, limit: int = 20, use_id: bool = False) -> Optional[Dict[str, Any]]:
        """相关清单（只读，需要登录）。"""
        number = str(number or "").strip()
        if not number:
            self._last_error = "缺少番号或影片 id"
            return None
        label = "相关清单"
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError):
            limit = 20
        key = f"lists_related:{number}:{int(bool(use_id))}:{page}:{limit}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label, require_login=True)
        if reason:
            self._last_error = reason
            return None
        args = ["lists", "related", number]
        if use_id:
            args += ["--id"]
        args += ["--page", str(page), "--limit", str(limit), "--json"]
        data = self._run(args, timeout=40)
        if data is None:
            self._map_cli_failure(label, require_login=True)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "相关清单读取失败"))
            return None
        items = data.get("lists") if isinstance(data, dict) else data
        if not isinstance(items, list):
            self._last_error = "相关清单数据格式异常"
            return None
        out = {"lists": items, "number": number, "page": page, "limit": limit, "has_more": len(items) >= limit}
        self.cache.set(key, out, TTL_PERSONAL)
        return out

    @_with_priority
    def assets(self, number: str, asset_type: str = "", selector: str = "") -> Optional[Dict[str, Any]]:
        """影片素材 URL 清单（assets list）。"""
        number = str(number or "").strip()
        if not number:
            self._last_error = "缺少番号或影片 id"
            return None
        asset_type = str(asset_type or "").strip().lower()
        if asset_type not in ASSET_TYPES:
            self._last_error = f"不支持的素材类型：{asset_type}"
            return None
        selector = str(selector or "").strip()
        label = "素材"
        key = f"assets:{number}:{asset_type}:{selector}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        args = ["assets", "list", number]
        if selector:
            args.append(selector)
        if asset_type:
            args += ["--type", asset_type]
        args += ["--json"]
        data = self._run(args, timeout=40)
        if data is None:
            self._map_cli_failure(label)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            self._last_error = _friendly_auth_message(str(data.get("error") or data.get("message") or "素材读取失败"))
            return None
        items = data if isinstance(data, list) else (data.get("assets") if isinstance(data, dict) else None)
        if items is None and isinstance(data, dict):
            for alt in ("items", "results"):
                if isinstance(data.get(alt), list):
                    items = data[alt]
                    break
        if not isinstance(items, list):
            self._last_error = "素材数据格式异常"
            return None
        clean = []
        for it in items:
            if not isinstance(it, dict):
                continue
            url = str(it.get("url") or "").strip()
            if not url:
                continue
            row = {"type": str(it.get("type") or ""), "url": url}
            for k in ("width", "height", "duration", "label", "name"):
                if it.get(k) not in (None, ""):
                    row[k] = it.get(k)
            clean.append(row)
        out = {"number": number, "type": asset_type, "assets": clean}
        self.cache.set(key, out, TTL_ASSETS)
        return out
    def _run_text(self, args, timeout: int = 12):
        """执行纯文本输出的 CLI 命令（仅 auth list），复用全局锁与限速。"""
        if not self.cli_available():
            self._last_error = f"javdb 二进制不可用：{self.binary or '(未配置)'}"
            return None
        if self._ban_blocked():
            return None
        ticket = None
        status, text, error = None, '', ''
        try:
            ticket = site_slot(count_quota=False)
            r = subprocess.run([self.binary] + args, capture_output=True,
                               timeout=timeout or self.timeout, env=self._cli_env())
            status = 200 if r.returncode == 0 else None
            text = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        except (BudgetBlocked, subprocess.TimeoutExpired) as e:
            self._last_error = str(e)
            error = type(e).__name__
            return None
        except Exception as e:
            self._last_error = 'javdb 执行失败：' + type(e).__name__
            error = type(e).__name__
            return None
        finally:
            if ticket:
                report_javdb(ticket, status=status, text=text, error=error, source='cli')
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        return r.returncode, out, err

    def auth_accounts(self):
        """只读列出 CLI 已登录账号（不返回任何 token）。"""
        label = "账号列表"
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        res = self._run_text(["auth", "list"])
        if res is None:
            self._map_cli_failure(label)
            return None
        code, out, err = res
        if code != 0 and not out:
            self._last_error = _friendly_auth_message(err or "未读取到已登录账号")
            return None
        accounts = []
        for line in out.splitlines():
            raw = line.rstrip()
            if not raw.strip():
                continue
            current = raw.lstrip().startswith("*")
            parts = [x.strip() for x in raw.strip().lstrip("*").strip().split("\t") if x.strip()]
            if len(parts) < 2:
                continue
            has_token = True
            if parts[-1].startswith("has_token="):
                has_token = parts[-1].split("=", 1)[1].lower() in ("true", "1", "yes")
                parts = parts[:-1]
            accounts.append({
                "user_id": parts[0] if len(parts) > 0 else "",
                "username": parts[1] if len(parts) > 1 else "",
                "current": current,
                "has_token": has_token,
            })
        current_row = next((a for a in accounts if a.get("current")), None)
        return {
            "accounts": accounts,
            "current": current_row,
            "logged_in": bool(accounts and current_row),
        }

    def models_list(self):
        """OCR 模型清单（只读）。"""
        label = "OCR 模型"
        key = "models:list"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["model", "list", "--json"], timeout=35)
        if data is None:
            self._map_cli_failure(label)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("error") or data.get("message") or "模型清单读取失败"
            self._last_error = _friendly_auth_message(str(msg))
            return None
        items = data if isinstance(data, list) else (data.get("models") if isinstance(data, dict) else None)
        if not isinstance(items, list):
            self._last_error = "模型清单数据格式异常"
            return None
        out = {"models": items}
        self.cache.set(key, out, TTL_MODEL)
        return out

    def model_install(self, ref: str):
        """安装 OCR 模型（格式 MODEL@REVISION）。"""
        ref = str(ref or "").strip()
        if not ref:
            self._last_error = "缺少模型标识（格式 MODEL@REVISION）"
            return None
        if not MODEL_REF_RE.match(ref):
            self._last_error = "模型标识格式不正确，应为 MODEL@REVISION"
            return None
        label = "安装 OCR 模型"
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["model", "install", ref, "--json"], timeout=180)
        if data is None:
            self._map_cli_failure(label)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("error") or data.get("message") or "模型安装失败"
            self._last_error = _friendly_auth_message(str(msg))
            return None
        self.cache.delete_prefix("models:")
        return data if isinstance(data, dict) else {"model": ref, "result": data}

    def cli_update_check(self):
        """只检查 CLI 是否有新版本，不自动安装。"""
        label = "CLI 更新检查"
        key = "cli_update:check"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["update", "--check", "--json"], timeout=35)
        if data is None:
            self._map_cli_failure(label)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("error") or data.get("message") or "检查更新失败"
            self._last_error = _friendly_auth_message(str(msg))
            return None
        if not isinstance(data, dict):
            self._last_error = "更新检查数据格式异常"
            return None
        out = {
            "source": data.get("source") or "",
            "current_version": data.get("current_version") or "",
            "latest_version": data.get("latest_version") or "",
            "update_available": bool(data.get("update_available")),
        }
        self.cache.set(key, out, TTL_UPDATE)
        return out

    def image_search(self, image_path: str):
        """以图搜片（CLI 会把图片上传到第三方反搜服务）。"""
        image_path = str(image_path or "").strip()
        if not image_path:
            self._last_error = "缺少图片"
            return None
        label = "以图搜片"
        reason = self._cli_only_block_reason(label)
        if reason:
            self._last_error = reason
            return None
        data = self._run(["search", "--image", image_path, "--json"], timeout=60)
        if data is None:
            self._map_cli_failure(label)
            return None
        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("error") or data.get("message") or "以图搜片失败"
            self._last_error = _friendly_auth_message(str(msg))
            return None
        if not isinstance(data, dict):
            self._last_error = "以图搜片返回格式异常"
            return None
        matches = data.get("matches")
        if not isinstance(matches, list):
            matches = []
        movies = []
        clean_matches = []
        for m in matches:
            if not isinstance(m, dict):
                continue
            clean_matches.append(m)
            movie = m.get("movie")
            if isinstance(movie, dict) and (movie.get("number") or movie.get("id")):
                movies.append(movie)
            elif m.get("movie_id") or m.get("candidate"):
                movies.append({
                    "id": m.get("movie_id") or "",
                    "number": m.get("candidate") or "",
                    "title": m.get("title") or "",
                })
        rs = data.get("reverse_search")
        return {
            "reverse_search": rs if isinstance(rs, dict) else {},
            "matches": clean_matches,
            "movies": movies,
        }



    @_with_priority
    def detail(self, number: str, mid: str = "", with_magnets: bool = False) -> Optional[Dict]:
        """
        番号详情，可选带磁力。

        参数语义（javdb-cli 的约定）：
          - number: 番号（如 SSIS-001）或内部 id（如 0ex2dE）
          - mid:    非空时表示 number 其实是内部 id，加 --id 切换查询方式

        2026-12-04 修：原代码 `if mid: args += ["--id"]` 把 mid 的值丢弃了，
        且没有把「用 id 查」的信息传给 CLI，导致前端传 id 时 404。
        """
        key = f"detail:{number}:{mid}:{int(with_magnets)}"
        hit = self.cache.get(key)
        if hit is not None:
            if isinstance(hit, dict) and hit.get("negative"):
                self._last_error = "JavDB 无此条目，本地记录暂不重复查询"
                return None
            return hit

        # mid 非空 → 按内部 id 查；否则按番号查
        target = mid or number
        by_id = bool(mid)

        # ---- 网页通道（当前唯一可用）----
        # 2026-12-15：App API 全端点 UpgradeRequired，cli detail 必失败。
        # 网页通道同时支持「按 id」和「按番号」两种查法。
        web_failed = False
        if self._try_web():
            try:
                from . import javdb_web

                if by_id:
                    w = javdb_web.detail_by_id(target, with_magnets=with_magnets)
                    # id 失效/传错时回落到按番号查，避免整页只剩降级提示
                    if not (w and w.get("number")) and number and number != target:
                        try:
                            w = javdb_web.detail_by_number(number, with_magnets=with_magnets)
                        except Exception:
                            logger.debug("网页详情按 id 失败后回落番号也失败", exc_info=True)
                else:
                    w = javdb_web.detail_by_number(target, with_magnets=with_magnets)
                if w and w.get("number"):
                    data = self._normalize_web_detail(w, with_magnets=with_magnets)
                    self.cache.set(key, data, TTL_DETAIL)
                    return data
            except Exception:
                logger.debug("网页详情失败", exc_info=True)
            if self._web_mode_failed("详情"):
                return None
            web_failed = True

        args = ["detail", target]
        if by_id:
            args += ["--id"]
        if with_magnets:
            args += ["--magnets"]
        args += ["--json"]

        # 封禁期间不走 cli —— _run 会直接返回 None，更不回落网页（避免延长封禁）。
        self._ban_blocked()
        if is_banned():
            data = None
        elif web_failed:
            data = self._run_fallback(args, 40, "详情")
        else:
            data = self._run(args, timeout=40)

        # 按 id 查失败时回落按番号查（前端偶尔把 id 传到 number 上）
        if data is None and by_id and number and number != target and not is_banned():
            args2 = ["detail", number]
            if with_magnets:
                args2 += ["--magnets"]
            args2 += ["--json"]
            data = (
                self._run_fallback(args2, 40, "详情")
                if web_failed
                else self._run(args2, timeout=40)
            )

        if data:
            self.cache.set(key, data, TTL_DETAIL)
            return data

        # ---- 网页兜底 ----
        # 默认（CLI 主线）下 CLI 拿不到时用网页兜底一次；封禁期、网页已失败时不兜底。
        if not web_failed and not is_banned() and not by_id and number:
            data = self._web_detail(number, with_magnets=with_magnets)
            if data:
                self.cache.set(key, data, TTL_DETAIL)
        if data is None and offline_cache.response_status.get() == 404:
            self.cache.set_negative(key)
        return data

    def _normalize_web_detail(self, w: Dict, with_magnets: bool = False) -> Dict[str, Any]:
        """
        把 javdb_web 的详情结构转成 cli 的契约字段（上层无感）。

        ⚠️ javdb_web 重写后 actors 是 [{name,id,avatar_url}]，旧版是纯字符串列表。
        这里两种都接住，避免上层拿到 {"name": {"name":..., "id":...}} 这种畸形结构。

        ⚠️ 2026-12-16 修「演员头像获取不到」：原来这里只透传 name/jp/id，
           **把 avatar_url 丢掉了**。上层 _proxy_images 读 a.get("avatar_url")
           拿不到，于是详情页演员芯片全空 —— 这正是用户看到的现象。
           现在原样带上 avatar_url。
        """
        out: Dict[str, Any] = {
            "source": "web",
            "number": w.get("number") or "",
            "title": w.get("title") or "",
            "cover_url": w.get("cover_url") or "",
            "actors": [
                {
                    "name": (a.get("name") if isinstance(a, dict) else str(a)),
                    "jp": "",
                    "id": (a.get("id") if isinstance(a, dict) else ""),
                    "avatar_url": (a.get("avatar_url") if isinstance(a, dict) else "") or "",
                }
                for a in (w.get("actors") or [])
                if (a.get("name") if isinstance(a, dict) else a)
            ],
            "release_date": w.get("release_date") or "",
            "duration": w.get("duration") or 0,
            "maker_name": w.get("maker_name") or "",
            "score": w.get("score") or "",
            "preview_images": w.get("preview_images") or [],
            "tags": [
                {"id": str(t.get("id") or ""), "name": str(t.get("name") or "")}
                for t in (w.get("tags") or [])
                if isinstance(t, dict) and t.get("name")
            ] or [str(t).strip() for t in (w.get("tags") or []) if str(t).strip()],
        }
        if with_magnets:
            ms = w.get("magnets") or []
            out["magnets"] = ms
            out["magnets_count"] = len(ms)
            out["has_cnsub"] = any(m.get("cnsub") for m in ms)
        return out

    def _web_detail(self, number: str, with_magnets: bool = False) -> Optional[Dict]:
        """
        网页兜底取详情。返回的字典字段名对齐 cli 的输出，上层无感。

        失败返回 None —— 宁可没数据，不要返回半成品。
        """
        if self._ban_blocked():
            return None
        try:
            from . import javdb_web
        except Exception:
            return None

        try:
            w = javdb_web.detail_by_number(number, with_magnets=with_magnets)
        except Exception:
            logger.debug(f"网页兜底取 {number} 失败", exc_info=True)
            return None

        if not w:
            return None

        out = self._normalize_web_detail(w, with_magnets=with_magnets)

        logger.info(f"网页兜底成功：{number}（{out.get('magnets_count', 0)} 条磁力）")
        return out

    @_with_priority
    def magnets(self, number: str, cnsub: bool = True) -> Optional[Dict]:
        """磁力列表。"""
        key = f"magnets:{number}:{int(cnsub)}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit

        # ---- 网页通道（当前唯一可用）----
        web_failed = False
        if self._try_web():
            try:
                from . import javdb_web

                w = javdb_web.detail_by_number(number, with_magnets=True)
                if w and w.get("magnets"):
                    ms = w["magnets"]
                    if cnsub:
                        # cnsub=True 时优先中字，但没有也不强求（原插件也是这个语义）
                        ms = sorted(ms, key=lambda x: (not x.get("cnsub"), not x.get("hd")))
                    data = {"magnets": ms, "magnets_count": len(ms), "source": "web"}
                    self.cache.set(key, data, TTL_DETAIL)
                    return data
            except Exception:
                logger.debug("网页磁力失败", exc_info=True)
            if self._web_mode_failed("磁力"):
                return None
            web_failed = True

        args = ["magnets", number, "--json"]
        if cnsub:
            args += ["--cnsub"]
        # 封禁期间跳过 cli，也不回落网页（读取通道统一暂停）
        self._ban_blocked()
        if is_banned():
            data = None
        elif web_failed:
            data = self._run_fallback(args, 40, "磁力")
        else:
            data = self._run(args, timeout=40)
        if data:
            self.cache.set(key, data, TTL_DETAIL)
            return data

        # ---- 网页兜底 ----
        # 只取网页的磁力列表，结构对齐 cli 的 magnets 输出；网页已失败时不重复打网页。
        if web_failed or self._ban_blocked():
            return None
        try:
            from . import javdb_web

            w = javdb_web.detail_by_number(number)
            if w and w.get("magnets"):
                ms = w["magnets"]
                if cnsub:
                    # cnsub=True 时优先中字，但没有也不强求（原插件也是这个语义）
                    ms = sorted(ms, key=lambda x: (not x.get("cnsub"), not x.get("hd")))
                data = {"magnets": ms, "magnets_count": len(ms), "source": "web"}
                self.cache.set(key, data, TTL_DETAIL)
                logger.info(f"网页兜底磁力：{number} → {len(ms)} 条")
                return data
        except Exception:
            logger.debug(f"网页兜底磁力 {number} 失败", exc_info=True)

        return data

    # ---------------------------------------------------------------- 认证

    def web_captcha(self) -> Dict[str, Any]:
        """
        取一张网页登录验证码。

        App API 已封（UpgradeRequired），登录必须走官网 Web 会话 + 图形验证码。
        返回 {ok, captchaKey, image(dataURL), expiresIn}。
        """
        try:
            from . import javdb_web

            return javdb_web.captcha()
        except Exception as e:
            logger.warning("取 JavDB 网页验证码失败：%s", e)
            return {"ok": False, "message": "取验证码失败：%s" % type(e).__name__}

    def web_login(self, username: str, password: str, captcha_key: str, code: str) -> Dict[str, Any]:
        """
        用验证码完成网页登录。

        ⚠️ 密码只在内存里传给 javdb_web.login，绝不写日志 / 落盘 / 回传。
        """
        try:
            from . import javdb_web

            res = javdb_web.login(username, password, captcha_key, code)
        except Exception as e:
            logger.warning("JavDB 网页登录异常：%s", type(e).__name__)
            return {"ok": False, "logged_in": False, "message": "登录异常：%s" % type(e).__name__}

        if res.get("ok"):
            # 登录成功仍保留站点冷却；会话可用不代表读取风控已解除
            # 清缓存：旧缓存可能来自失效会话
            self.cache = _Cache(persistent=True)
            self.detail_quick_cache = _Cache(persistent=False)
            logger.info("JavDB 网页登录成功，已有冷却与预算保持不变")
        else:
            logger.warning("JavDB 网页登录失败：%s", res.get("message") or res.get("reason"))
        return res

    def auth_login(self, username: str, password: str, timeout: int = 40) -> Dict[str, Any]:
        """
        登录 —— 两阶段验证码流程（javdb-cli v0.8.6+ 的 App captcha）。

        ⚠️ 2026-12-15 二次修正：
        之前我以为 App API 被封、改走网页。实际是 **登录端点新增了图形验证码**，
        不带验证码就报 UpgradeRequired。javdb-cli v0.8.6+ 已支持，v0.9.0 还支持
        本地 OCR 自动填码（不需要人看图）。

        流程（照 cli 的契约）：
            阶段 1  javdb auth login -u U -p P --json
                    → {image_path, challenge_id, expires_at, ...}
                    这里把 image_path 读成 base64 返回给前端显示
            阶段 2  javdb auth login --challenge ID --captcha CODE --json
                    → 登录成功，写 auth.json

        本方法只做阶段 1（返回验证码图）。阶段 2 见 auth_login_captcha()。

        ⚠️ 密码只通过 --credentials-file 传给子进程（临时 0600 文件，用完即删），
           不走命令行参数 —— 避免出现在 ps / 进程列表里。
        """
        user = str(username or "").strip()
        pwd = str(password or "")
        if not user or not pwd:
            return {"ok": False, "logged_in": False, "message": "请填写账号和密码"}
        if not self.cli_available():
            return {"ok": False, "logged_in": False,
                    "message": f"javdb 二进制不可用：{self.binary or '(未配置)'}"}

        cred_file = self._write_cred_file(user, pwd)
        if not cred_file:
            return {"ok": False, "logged_in": False, "message": "无法创建临时凭据文件"}

        try:
            data = self._run(
                ["auth", "login", "--credentials-file", cred_file, "--json"],
                timeout=timeout,
            )
        finally:
            # 无论成败立刻删掉含密码的临时文件
            try:
                os.unlink(cred_file)
            except OSError:
                pass

        if not isinstance(data, dict):
            return {"ok": False, "logged_in": False,
                    "message": self._last_error or "登录请求失败（未返回可解析结果）"}

        # 情况 A：一步到位成功（需要 OCR 已装好，或服务端这次没要验证码）
        if data.get("ok") or data.get("status") == "ok" or data.get("logged_in"):
            return {"ok": True, "logged_in": True,
                    "message": f"登录成功（{data.get('account') or user}）",
                    "source": "cli"}

        # 情况 B：要验证码 —— 返回图片给前端
        img_path = str(data.get("image_path") or data.get("imagePath") or "")
        challenge = str(data.get("challenge_id") or data.get("challengeId") or "")
        if img_path and challenge:
            b64 = self._read_image_b64(img_path)
            if not b64:
                return {"ok": False, "logged_in": False,
                        "message": "拿到验证码但读取图片失败", "reason": "protocol"}
            return {
                "ok": False,
                "need_captcha": True,
                "reason": "need_captcha",
                "message": "请输入验证码",
                "challenge": challenge,
                "expiresAt": data.get("expires_at") or data.get("expiresAt") or "",
                "image": b64,
                "source": "cli",
            }

        msg = str(data.get("message") or data.get("error") or self._last_error or "").strip()
        return {"ok": False, "logged_in": False,
                "message": (msg[:300] or "登录失败，请检查账号密码")}

    def auth_login_captcha(self, challenge: str, code: str,
                           username: str = "", password: str = "",
                           timeout: int = 60) -> Dict[str, Any]:
        """
        登录阶段 2：提交验证码。

        ⚠️ 2026-12-15 实测踩坑：
        阶段 2 是**独立的 cli 进程**，cli 不会保留阶段 1 的密码。只传
        `--challenge` + `--captcha` 会报：

            Supply account credentials when completing the challenge;
            'auth login --json' first retrieves the captcha.

        所以阶段 2 必须**再给一次账号密码**（仍走临时 0600 文件，不走命令行）。

        :param challenge: 阶段 1 返回的 challenge_id
        :param code:      用户填的验证码
        :param username:  账号（阶段 1 用过的同一个）
        :param password:  密码（阶段 1 用过的同一个）
        """
        ch = str(challenge or "").strip()
        cd = str(code or "").strip()
        user = str(username or "").strip()
        pwd = str(password or "")
        if not ch or not cd:
            return {"ok": False, "logged_in": False,
                    "reason": "invalid_input", "message": "验证码或挑战 ID 为空"}
        if not self.cli_available():
            return {"ok": False, "logged_in": False,
                    "message": f"javdb 二进制不可用：{self.binary or '(未配置)'}"}

        args = ["auth", "login", "--challenge", ch, "--captcha", cd, "--json"]
        cred_file = ""
        if user and pwd:
            cred_file = self._write_cred_file(user, pwd)
            if not cred_file:
                return {"ok": False, "logged_in": False,
                        "message": "无法创建临时凭据文件"}
            args = ["auth", "login", "--credentials-file", cred_file,
                    "--challenge", ch, "--captcha", cd, "--json"]

        try:
            data = self._run(args, timeout=timeout)
        finally:
            if cred_file:
                try:
                    os.unlink(cred_file)
                except OSError:
                    pass
        if not isinstance(data, dict):
            return {"ok": False, "logged_in": False,
                    "reason": "invalid_captcha",
                    "message": self._last_error or "验证码无效或已过期，请重新获取"}

        ok = bool(data.get("ok") or data.get("status") == "ok" or data.get("logged_in"))
        if not ok:
            msg = str(data.get("message") or data.get("error") or "").strip()
            return {"ok": False, "logged_in": False,
                    "reason": "invalid_captcha",
                    "message": msg[:200] or "验证码错误或已过期，请重新获取"}

        # 登录成功只重建内存缓存，保留预算、冷却与磁盘快照
        self.cache = _Cache(persistent=True)
        self.detail_quick_cache = _Cache(persistent=False)
        self._last_error = ""
        self._cli_auth_checked = (time.time(), True)
        logger.info("JavDB 登录成功（cli 验证码流程）")
        return {"ok": True, "logged_in": True, "source": "cli",
                "message": f"登录成功（{data.get('account') or ''}）".strip("（）") or "登录成功"}

    def auth_login_ocr(self, username: str, password: str, timeout: int = 120) -> Dict[str, Any]:
        """
        一步登录：cli 本地 OCR 自动识别验证码。

        需要先装好 OCR 模型（javdb model install ddddocr/common-old@r1）。
        失败时返回 reason=need_captcha，调用方退回两阶段流程让用户手填。
        """
        user = str(username or "").strip()
        pwd = str(password or "")
        if not user or not pwd:
            return {"ok": False, "logged_in": False, "message": "请填写账号和密码"}
        if not self.cli_available():
            return {"ok": False, "logged_in": False,
                    "message": f"javdb 二进制不可用：{self.binary or '(未配置)'}"}

        cred_file = self._write_cred_file(user, pwd)
        if not cred_file:
            return {"ok": False, "logged_in": False, "message": "无法创建临时凭据文件"}
        try:
            data = self._run(
                ["auth", "login", "--credentials-file", cred_file, "--ocr", "--json"],
                timeout=timeout,
            )
        finally:
            try:
                os.unlink(cred_file)
            except OSError:
                pass

        if isinstance(data, dict) and (data.get("ok") or data.get("status") == "ok"
                                       or data.get("logged_in")):
            self.cache = _Cache(persistent=True)
            self.detail_quick_cache = _Cache(persistent=False)
            self._cli_auth_checked = (time.time(), True)
            return {"ok": True, "logged_in": True, "source": "cli",
                    "message": f"登录成功（{data.get('account') or user}）"}

        msg = ""
        if isinstance(data, dict):
            msg = str(data.get("message") or data.get("error") or "")
        return {"ok": False, "logged_in": False, "reason": "need_captcha",
                "message": (msg[:240] or "自动识别验证码失败，请手动输入")}

    # ---------------------------------------------------------------- 内部工具

    def _write_cred_file(self, user: str, pwd: str) -> str:
        """
        把账号密码写成临时 0600 JSON，交给 cli 的 --credentials-file。

        ⚠️ 绝不走命令行参数：`-p` 会出现在 ps/进程列表里，同机其他用户可见。
        """
        try:
            import json
            import tempfile

            fd, path = tempfile.mkstemp(prefix=".jvcred-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"username": user, "password": pwd}, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(path, 0o600)
            return path
        except Exception as e:
            logger.warning("创建临时凭据文件失败：%s", type(e).__name__)
            return ""

    def _read_image_b64(self, path: str) -> str:
        """读验证码图片转 dataURL。cli 给的是本地临时文件路径。"""
        try:
            import base64 as _b64

            p = Path(path)
            if not p.is_file():
                return ""
            raw = p.read_bytes()
            if len(raw) < 100 or len(raw) > 2 * 1024 * 1024:
                return ""
            # 按魔数判断类型
            if raw.startswith(b"GIF8"):
                mime = "image/gif"
            elif raw.startswith(b"\x89PNG"):
                mime = "image/png"
            elif raw.startswith(b"\xff\xd8"):
                mime = "image/jpeg"
            else:
                mime = "image/png"
            return "data:%s;base64,%s" % (mime, _b64.b64encode(raw).decode("ascii"))
        except Exception as e:
            logger.debug("读取验证码图片失败：%s", e)
            return ""

    def auth_check(self) -> Dict[str, Any]:
        """
        检查登录态。返回 {ok, account, message, source}。

        兜底策略：
          · 网页优先模式（JAVDB_WEB_MODE=only/1）：始终以网页会话状态为主返回，
            无会话或检查失败都明确报错，**不回落 CLI**；
          · 默认 CLI 主线：走 CLI `auth check`；
          · 封禁冷却期：两通道读取均暂停，直接返回封禁提示。
        """
        if self._ban_blocked():
            return {
                "ok": False,
                "account": "",
                "message": self._last_error,
                "source": "web" if self.web_mode else "cli",
            }

        if self.web_mode:
            try:
                from . import javdb_web
            except Exception:
                return {
                    "ok": False,
                    "account": "",
                    "message": "JavDB 网页通道不可用（缺少依赖）",
                    "source": "web",
                }
            try:
                if not javdb_web.has_session():
                    return {
                        "ok": False,
                        "account": "",
                        "message": "未登录：请到「设置 → JavDB 登录」用账号密码+验证码登录"
                        "（当前网页优先，不回落命令行）",
                        "source": "web",
                    }
                r = javdb_web.check()
                if r.get("logged_in"):
                    return {
                        "ok": True,
                        "account": r.get("username") or "",
                        "message": "",
                        "source": "web",
                    }
                return {
                    "ok": False,
                    "account": r.get("username") or "",
                    "message": r.get("message") or "网页会话已失效，请重新登录",
                    "source": "web",
                }
            except Exception as e:
                logger.debug("网页登录态检查失败：%s", e)
                return {
                    "ok": False,
                    "account": "",
                    "message": "网页登录态检查失败：%s" % type(e).__name__,
                    "source": "web",
                }

        if not self.cli_available():
            return {
                "ok": False,
                "account": "",
                "message": "javdb 二进制不可用",
                "source": "cli",
            }

        env = self._cli_env()

        # 先用 `auth list` 判断有没有保存账号。
        # 直接跑 `auth check` 在没有账号时会往 stderr 打一整行英文 ERROR，
        # 前端会把这行原样展示，用户误以为程序坏了。
        try:
            listed = subprocess.run(
                [self.binary, "auth", "list"],
                capture_output=True,
                timeout=10,
                env=env,
            )
            list_text = ((listed.stdout or b"") + (listed.stderr or b"")).decode(
                "utf-8", "replace"
            ).strip()
            if listed.returncode == 0 and "no accounts" in list_text.lower():
                return {
                    "ok": False,
                    "account": "",
                    "message": "未登录：请到「设置 → JavDB 登录」用账号密码+验证码登录",
                    "source": "cli",
                }
        except Exception:
            # list 探测失败不阻断，继续走 check 并友好化报错
            pass

        try:
            r = self._budget_auth_check(
                [self.binary, "auth", "check"],
                capture_output=True,
                timeout=20,
                env=env,
            )
            out = (r.stdout or b"").decode("utf-8", "replace").strip()
            ok = r.returncode == 0 and out.startswith("ok")
            raw = ((r.stderr or b"").decode("utf-8", "replace") + " " + out).strip()
            return {
                "ok": ok,
                "account": out.replace("ok", "").strip() if ok else "",
                "message": "" if ok else _friendly_auth_message(raw),
                "source": "cli",
            }
        except Exception as e:
            return {
                "ok": False,
                "account": "",
                "message": "登录态检测失败：%s" % type(e).__name__,
                "source": "cli",
            }





# 单例
_client: Optional[JavDBClient] = None
_lock = threading.Lock()


def get_client() -> JavDBClient:
    """取全局客户端（懒初始化）。"""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = JavDBClient()
    return _client


def reset_client() -> None:
    """
    丢弃缓存的客户端，下次 get_client() 重新读配置。

    必须在改代理开关 / 登录态后调用 —— 否则单例还拿着旧的 proxy，
    用户改了设置看起来没反应。
    """
    global _client
    with _lock:
        _client = None


def is_banned() -> bool:
    return get_budget().snapshot()['reason'] == 'banned'


def ban_seconds_left() -> int:
    return get_budget().cooldown_left()


def ban_until_text() -> str:
    return get_budget().snapshot()['until_text']


def clear_ban() -> None:
    get_budget().reset()


def ban_reason_code() -> str:
    return get_budget().snapshot()['reason'] or 'ok'
