"""
SQLite 数据库层。

20 张表，结构对齐原 AVHelper（便于未来可选迁移），但全新创建。
使用 WAL 模式，支持并发读写。
"""

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from ..core.rule_defaults import DEFAULT_RULE, normalize_rule

logger = logging.getLogger(__name__)


def now_iso() -> str:
    """统一时间戳：带时区的 UTC ISO8601（秒级，如 2026-12-18T12:00:00+00:00）。

    全库新写入的时间列都走这里，避免同一张表混入本地 naive / UTC naive /
    带时区三种格式导致排序错乱和重试间隔算偏。
    """
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _now() -> str:
    """统一时间戳入口（等价 now_iso，保留旧名兼容内部调用）。"""
    return now_iso()


def canonical_ts(value: Any) -> str:
    """把历史混合格式时间归一成 UTC ISO（带 +00:00）。

    兼容：带时区 ISO（+00:00 / Z）、UTC/本地 naive ISO（T 分隔）、
    空格分隔的 `YYYY-MM-DD HH:MM:SS`。无法解析或空串原样返回空串。
    naive 值按 UTC 解释（下载台账历史写入方 push_queue/download 均按 UTC）。
    """
    from datetime import datetime, timezone

    s = str(value or "").strip()
    if not s:
        return ""
    t = s
    if " " in t and "T" not in t:
        t = t.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- 订阅分类

SUB_CATEGORY_KEY = "sub_categories"
SUB_CATEGORY_MAX_LEN = 20


def clean_sub_category(name: Any) -> str:
    """
    统一分类名清洗：去首尾空白，长度 1–20，禁止换行/控制字符。

    空串表示未分类（不登记进分类清单）。非法时抛 ValueError。
    """
    s = str(name or "").strip()
    if not s:
        return ""
    if len(s) > SUB_CATEGORY_MAX_LEN:
        raise ValueError(f"分类名过长（最多 {SUB_CATEGORY_MAX_LEN} 个字符）")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        raise ValueError("分类名不能包含换行或控制字符")
    return s


SCHEMA_SQL = """
-- ========== 核心业务表 ==========

-- 影片元数据（26 列）
CREATE TABLE IF NOT EXISTS meta (
    key             TEXT PRIMARY KEY,
    display_number  TEXT,
    javdb_id        TEXT,
    title_jp        TEXT,
    title_zh        TEXT,
    plot_jp         TEXT,
    plot_zh         TEXT,
    translation_status TEXT,
    actors_json     TEXT,
    tags_json       TEXT,
    studio          TEXT,
    series          TEXT,
    director        TEXT,
    release_date    TEXT,
    runtime_min     INTEGER,
    rating          REAL,
    cover_raw_url   TEXT,
    samples_json    TEXT,
    trailer_url     TEXT,
    raw_json        TEXT,
    completeness    INTEGER DEFAULT 0,
    retry_count     INTEGER DEFAULT 0,
    next_retry_at   TEXT,
    last_scraped_at TEXT,
    updated_at      TEXT,
    field_sources_json TEXT
);

-- 下载台账（18 列）
CREATE TABLE IF NOT EXISTS downloads (
    key             TEXT PRIMARY KEY,
    number          TEXT,
    title           TEXT,
    actor           TEXT,
    thumb           TEXT,
    size            INTEGER,
    hash            TEXT,
    -- P2-9：同一番号重复下载（换了种子）时保留旧 hash，避免旧种子成孤儿。
    -- 逗号分隔，sync_states 按「当前 hash 或 history 中任一」认种子。
    hash_history    TEXT DEFAULT '',
    path            TEXT,
    downloader      TEXT,
    state           TEXT,
    source          TEXT,
    created_at      TEXT,
    completed_at    TEXT,
    updated_at      TEXT,
    hidden          INTEGER DEFAULT 0,
    version_tags    TEXT,
    emby_id         TEXT,
    failed_reason   TEXT,
    -- 连续「在下载器里查不到」的轮数。够 sync_states.MISS_LIMIT 才判 deleted。
    -- 查询偶尔抽风（下载器重启、接口把错误吞成空列表），凭一次失败就删记录
    -- 比多留十几秒的假记录糟得多。查到就清零。照抄原插件 tasks.py:85。
    miss            INTEGER DEFAULT 0,
    -- 最后一次读到的进度（0-1）。种子被删后靠它判断「是下完了才清理」还是「没下成」。
    last_progress   REAL DEFAULT 0
);

-- 影片记忆（14 列）
CREATE TABLE IF NOT EXISTS film_memory (
    key             TEXT PRIMARY KEY,
    number          TEXT,
    title           TEXT,
    actor           TEXT,
    thumb           TEXT,
    status          TEXT,
    sources_json    TEXT,
    last_version    TEXT,
    note            TEXT,
    first_seen_at   TEXT,
    last_seen_at    TEXT,
    deleted_at      TEXT,
    hidden          INTEGER DEFAULT 0,
    updated_at      TEXT
);

-- ========== 演员 ==========

CREATE TABLE IF NOT EXISTS actor (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    person          TEXT,
    name            TEXT,
    gender          TEXT,
    aliases_json    TEXT,
    javdb_actor_id  TEXT,
    images_json     TEXT,
    field_sources_json TEXT,
    locked_fields_json TEXT,
    last_scraped_at TEXT,
    retry_count     INTEGER DEFAULT 0,
    next_retry      TEXT,
    updated_at      TEXT
);

-- 收藏演员。照原插件 store.py::fav_add 的表结构：
--   zh / avatar 必须存下来，否则「我的演员」只能显示日文名、没有头像。
--   原插件在 _enriched_favs() 里用内存映射表回填 zh，这里同样保留回填逻辑。
CREATE TABLE IF NOT EXISTS actor_fav (
    name            TEXT PRIMARY KEY,
    zh              TEXT,
    avatar          TEXT,
    jid             TEXT DEFAULT '',
    works_total     INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT
);

CREATE TABLE IF NOT EXISTS actor_alias (
    name            TEXT PRIMARY KEY,
    alias_of        TEXT,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS actor_queue (
    actor_id        INTEGER,
    person          TEXT,
    state           TEXT,
    created_at      TEXT,
    taken_at        TEXT,
    PRIMARY KEY (actor_id, person)
);

-- ========== 订阅与任务 ==========

CREATE TABLE IF NOT EXISTS sub (
    id              TEXT PRIMARY KEY,
    type            TEXT,
    hits            INTEGER DEFAULT 0,
    payload_json    TEXT,
    created_at      TEXT,
    updated_at      TEXT,
    -- 2026-12-14 新增：订阅从 localStorage 空壳改为真实持久化
    keyword         TEXT NOT NULL DEFAULT '',   -- 订阅的关键词/番号
    auto_check      INTEGER DEFAULT 1,          -- 是否参与定时检查
    last_check      TEXT,                       -- 上次检查时间
    last_hit        INTEGER DEFAULT 0,          -- 上次检查命中数
    check_count     INTEGER DEFAULT 0,          -- 累计检查次数
    new_count       INTEGER DEFAULT 0,          -- 上次检查发现的新资源数（卡片角标用）
    note            TEXT DEFAULT '',            -- 备注
    category        TEXT NOT NULL DEFAULT ''    -- 所属分类（空串=未分类）
);

CREATE TABLE IF NOT EXISTS task (
    id              TEXT PRIMARY KEY,
    number          TEXT,
    cands           TEXT,
    thumb           TEXT,
    source          TEXT,
    pending         INTEGER DEFAULT 0,
    state           TEXT,
    created_at      TEXT,
    updated_at      TEXT
);

-- ========== 媒体库 ==========

CREATE TABLE IF NOT EXISTS media_item (
    item_key        TEXT PRIMARY KEY,
    key             TEXT,
    display_number  TEXT,
    emby_id         TEXT,
    file_path       TEXT,
    version_tags_json TEXT,
    crop_anchor     TEXT,
    download_state  TEXT,
    library_state   TEXT,
    scrape_state    TEXT,
    emby_backup_json TEXT,
    last_synced_at  TEXT,
    -- 媒体库关联（library_link 服务写入；旧字段全部保留）
    normalized_number TEXT DEFAULT '',
    provider        TEXT DEFAULT '',
    external_id     TEXT DEFAULT '',
    poster_tag      TEXT DEFAULT '',
    matched_by      TEXT DEFAULT '',
    updated_at      TEXT DEFAULT '',
    title           TEXT DEFAULT '',
    path            TEXT DEFAULT '',
    in_library      INTEGER DEFAULT 0,
    -- 1 = 手动关联/取消关联的覆盖标记，自动刷新不得覆盖
    manual          INTEGER DEFAULT 0
);

-- ========== 名称映射与翻译 ==========

CREATE TABLE IF NOT EXISTS name_map (
    canonical_id    TEXT PRIMARY KEY,
    entity_type     TEXT,
    zh_cn           TEXT,
    zh_tw           TEXT,
    jp              TEXT,
    keywords_norm   TEXT,
    javdb_actor_id  TEXT,
    emby_person_id  TEXT,
    avatar_url      TEXT,
    is_delete_rule  INTEGER DEFAULT 0,
    source          TEXT,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS translate (
    cache_key       TEXT PRIMARY KEY,
    source_text     TEXT,
    translated_text TEXT,
    model_name      TEXT,
    quality_tier    TEXT,
    created_at      TEXT,
    key_kind        TEXT DEFAULT 'src',
    number_norm     TEXT DEFAULT '',
    field           TEXT DEFAULT '',
    version         TEXT DEFAULT '',
    content_hash    TEXT DEFAULT '',
    src_chars       INTEGER DEFAULT 0,
    hits            INTEGER DEFAULT 0,
    last_hit_at     TEXT DEFAULT ''
);

-- ========== 日志与缓存 ==========

CREATE TABLE IF NOT EXISTS scrape_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_name     TEXT,
    key             TEXT,
    status          TEXT,
    latency_ms      INTEGER,
    error_summary   TEXT,
    created_at      TEXT,
    reason          TEXT,
    http_status     INTEGER,
    run_id          TEXT
);

CREATE TABLE IF NOT EXISTS site_snapshot (
    key             TEXT PRIMARY KEY,
    site            TEXT,
    fetched_at      TEXT,
    status          TEXT,
    run_id          TEXT,
    payload_json    TEXT
);

CREATE TABLE IF NOT EXISTS cache_idx (
    key             TEXT PRIMARY KEY,
    size            INTEGER,
    created_at      TEXT,
    expires_at      TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key             TEXT PRIMARY KEY,
    val             TEXT,
    expires_at      TEXT
);

CREATE TABLE IF NOT EXISTS notice (
    id              TEXT PRIMARY KEY,
    body            TEXT,
    kind            TEXT,
    created_at      TEXT,
    seen            INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS schema_meta (
    key             TEXT PRIMARY KEY,
    val             TEXT
);

-- ========== 独立服务新增 ==========

-- 认证 token
CREATE TABLE IF NOT EXISTS auth_token (
    token           TEXT PRIMARY KEY,
    name            TEXT,
    created_at      TEXT,
    last_used_at    TEXT
);

-- 操作审计
CREATE TABLE IF NOT EXISTS op_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    action          TEXT,
    payload_json    TEXT,
    result          TEXT,
    created_at      TEXT
);

-- 站点配置
--
-- 设计要点：
--   1. 只存配置，不存运行时状态（状态在 site_snapshot）
--   2. 凭证字段（cookie/apikey/token）由上层加密后写入，库里是密文
--   3. adapter 决定用哪个客户端：mteam / rousi / nexusphp
--   4. 保留 mp_id，方便从 MP 迁移时对齐（迁移完可忽略）
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sites (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    domain          TEXT NOT NULL DEFAULT '',
    adapter         TEXT NOT NULL DEFAULT '',
    cookie          TEXT NOT NULL DEFAULT '',
    apikey          TEXT NOT NULL DEFAULT '',
    token           TEXT NOT NULL DEFAULT '',
    ua              TEXT NOT NULL DEFAULT '',
    proxy           INTEGER NOT NULL DEFAULT 0,
    proxy_url       TEXT NOT NULL DEFAULT '',
    timeout         INTEGER NOT NULL DEFAULT 15,
    is_active       INTEGER NOT NULL DEFAULT 1,
    pri             INTEGER NOT NULL DEFAULT 0,
    mp_id           INTEGER,
    note            TEXT NOT NULL DEFAULT '',
    -- 站点设置的字段定义
    url             TEXT NOT NULL DEFAULT '',   -- 完整访问地址（domain 只是域名）
    rss             TEXT NOT NULL DEFAULT '',   -- RSS 订阅地址
    render          INTEGER NOT NULL DEFAULT 0, -- 是否用浏览器渲染（JS 站点）
    public          INTEGER NOT NULL DEFAULT 0, -- 公开站（无需登录）
    filter          TEXT NOT NULL DEFAULT '',   -- 过滤规则
    limit_interval  INTEGER NOT NULL DEFAULT 0, -- 请求间隔（秒）
    limit_count     INTEGER NOT NULL DEFAULT 0, -- 时间窗内最大请求数
    limit_seconds   INTEGER NOT NULL DEFAULT 0, -- 时间窗长度（秒）
    downloader      TEXT NOT NULL DEFAULT '',   -- 绑定的下载器名
    created_at      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT ''
);

-- 下载器配置
CREATE TABLE IF NOT EXISTS downloaders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    type            TEXT NOT NULL DEFAULT 'qbittorrent',
    host            TEXT NOT NULL DEFAULT '',
    username        TEXT NOT NULL DEFAULT '',
    password        TEXT NOT NULL DEFAULT '',
    is_default      INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT ''
);

-- ========== 索引 ==========

CREATE INDEX IF NOT EXISTS idx_downloads_number ON downloads(number);
CREATE INDEX IF NOT EXISTS idx_downloads_state ON downloads(state);
CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_film_memory_number ON film_memory(number);
CREATE INDEX IF NOT EXISTS idx_film_memory_status ON film_memory(status);
CREATE INDEX IF NOT EXISTS idx_task_state ON task(state);
CREATE INDEX IF NOT EXISTS idx_meta_number ON meta(display_number);
CREATE INDEX IF NOT EXISTS idx_actor_name ON actor(name);
CREATE INDEX IF NOT EXISTS idx_op_log_created ON op_log(created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sites_name ON sites(name);
CREATE INDEX IF NOT EXISTS idx_sites_active ON sites(is_active);
"""


class Database:
    """SQLite 连接管理，线程安全。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=30,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_schema(self):
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
                self._migrate(conn)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """
        增量补列。

        `CREATE TABLE IF NOT EXISTS` 对已存在的表不会加新列，
        老库升级上来会缺字段 → 查询直接报 "no such column"。
        这里按「缺什么补什么」处理，可重复执行。

        ⚠️ 只加列，不删不改 —— SQLite 的 DROP COLUMN 在旧版本不支持，
           而且删列会丢数据。真要删列得走「建新表 + 搬数据」。
        """
        additions = {
            "downloads": {
                "miss": "INTEGER DEFAULT 0",
                "last_progress": "REAL DEFAULT 0",
                # P2-9：重复下载保留的旧 hash（逗号分隔）
                "hash_history": "TEXT DEFAULT ''",
                # ---- 推送重试队列（见 services/push_queue.py）----
                # 用户点下载 → 记账本站为 queued → 后台推 qB →
                # 5 分钟没在 qB 里查到就重推，最多 3 次。
                "torrent_id": "TEXT DEFAULT ''",
                "site_id": "TEXT DEFAULT ''",
                "attempts": "INTEGER DEFAULT 0",
                "last_try_at": "TEXT DEFAULT ''",
                "next_try_at": "TEXT DEFAULT ''",
                "need_magnet": "INTEGER DEFAULT 0",
                # 订阅自动选种归属：source='sub' 入队时写订阅 id，空串=手动/其它来源
                "sub_id": "TEXT DEFAULT ''",
            },
            "sites": {
                "url": "TEXT NOT NULL DEFAULT ''",
                "rss": "TEXT NOT NULL DEFAULT ''",
                "render": "INTEGER NOT NULL DEFAULT 0",
                "public": "INTEGER NOT NULL DEFAULT 0",
                "filter": "TEXT NOT NULL DEFAULT ''",
                "limit_interval": "INTEGER NOT NULL DEFAULT 0",
                "limit_count": "INTEGER NOT NULL DEFAULT 0",
                "limit_seconds": "INTEGER NOT NULL DEFAULT 0",
                "downloader": "TEXT NOT NULL DEFAULT ''",
                "proxy_url": "TEXT NOT NULL DEFAULT ''",
            },
            "sub": {
                # 2026-12-14 订阅持久化：从 localStorage 空壳搬到数据库
                "keyword": "TEXT NOT NULL DEFAULT ''",
                "auto_check": "INTEGER DEFAULT 1",
                "last_check": "TEXT",
                "last_hit": "INTEGER DEFAULT 0",
                "check_count": "INTEGER DEFAULT 0",
                # 2026-12-14 卡片化：新资源数独立成列，别再塞 note 字符串
                "new_count": "INTEGER DEFAULT 0",
                "note": "TEXT DEFAULT ''",
                # 2026-12-18 分类管理：分类名单独存列，空串=未分类
                "category": "TEXT NOT NULL DEFAULT ''",
            },
            "actor_fav": {
                # 老库只有 name/created_at，补上中文名和头像
                "zh": "TEXT",
                "avatar": "TEXT",
                # 源站演员 id：同名/别名演员必须按 id 定位，不能只靠名字搜
                "jid": "TEXT DEFAULT ''",
                # 作品总数：打开作品史无筛选第 1 页时回填，0 表示未知
                "works_total": "INTEGER NOT NULL DEFAULT 0",
            },
            "translate": {
                # 2026-12-24 番号内容只翻译一次：只加列，旧行视为 key_kind='src'
                "key_kind": "TEXT DEFAULT 'src'",
                "number_norm": "TEXT DEFAULT ''",
                "field": "TEXT DEFAULT ''",
                "version": "TEXT DEFAULT ''",
                "content_hash": "TEXT DEFAULT ''",
                "src_chars": "INTEGER DEFAULT 0",
                "hits": "INTEGER DEFAULT 0",
                "last_hit_at": "TEXT DEFAULT ''",
            },
            "media_item": {
                # 2026-12-19 媒体库关联：补列，兼容旧库（只加列不删表）
                "normalized_number": "TEXT DEFAULT ''",
                "provider": "TEXT DEFAULT ''",
                "external_id": "TEXT DEFAULT ''",
                "poster_tag": "TEXT DEFAULT ''",
                "matched_by": "TEXT DEFAULT ''",
                "updated_at": "TEXT DEFAULT ''",
                "title": "TEXT DEFAULT ''",
                "path": "TEXT DEFAULT ''",
                "in_library": "INTEGER DEFAULT 0",
                "manual": "INTEGER DEFAULT 0",
            },
        }
        for table, cols in additions.items():
            try:
                existing = {
                    r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
            except sqlite3.Error:
                continue
            if not existing:
                continue
            for col, decl in cols.items():
                if col in existing:
                    continue
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                except sqlite3.Error:
                    pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_media_item_number "
                "ON media_item(normalized_number)"
            )
        except sqlite3.Error:
            pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_translate_num "
                "ON translate(number_norm, field, version)"
            )
        except sqlite3.Error:
            pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_translate_kind_last "
                "ON translate(key_kind, last_hit_at, created_at)"
            )
        except sqlite3.Error:
            pass
        # 统一 downloads 历史时间戳为 UTC ISO（带 +00:00，秒级）。
        # 幂等：已是规范格式的行不会再写；空串保持空串（如未完成/未重试）。
        try:
            info = {r["name"] for r in conn.execute("PRAGMA table_info(downloads)").fetchall()}
            cols = [c for c in ("created_at", "updated_at", "completed_at",
                                "last_try_at", "next_try_at") if c in info]
            if cols:
                rows = conn.execute(
                    f"SELECT rowid, {', '.join(cols)} FROM downloads"
                ).fetchall()
                for row in rows:
                    changes = {}
                    for c in cols:
                        old = row[c]
                        if old in (None, ""):
                            continue
                        new = canonical_ts(old)
                        if new and new != old:
                            changes[c] = new
                    if changes:
                        sets = ", ".join(f"{c}=?" for c in changes)
                        conn.execute(
                            f"UPDATE downloads SET {sets} WHERE rowid=?",
                            (*changes.values(), row["rowid"]),
                        )
        except sqlite3.Error:
            pass

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        """获取连接（自动提交/回滚/关闭）。"""
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # 通用查询
    # ------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        """查询多行。"""
        with self.conn() as c:
            rows = c.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def query_one(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        """查询单行。"""
        with self.conn() as c:
            row = c.execute(sql, params).fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: tuple = ()) -> int:
        """执行写操作，返回 lastrowid。"""
        with self.conn() as c:
            cur = c.execute(sql, params)
            return cur.lastrowid or 0

    def execute_many(self, sql: str, seq: List[tuple]) -> int:
        """批量执行，返回影响行数。"""
        with self.conn() as c:
            cur = c.executemany(sql, seq)
            return cur.rowcount

    # ------------------------------------------------------------------
    # kv 便捷方法
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 收藏演员（照原插件 store.py::fav_list / fav_add / fav_del）
    # ------------------------------------------------------------------

    def fav_list(self) -> List[Dict[str, Any]]:
        """全部收藏演员，按收藏时间升序。"""
        rows = self.query("SELECT name, zh, avatar, jid, works_total FROM actor_fav ORDER BY created_at") or []
        out = []
        for r in rows:
            try:
                works_total = int(r["works_total"] or 0)
            except (KeyError, TypeError, ValueError):
                works_total = 0
            out.append({
                "name": r["name"],
                "zh": r["zh"] or "",
                "avatar": r["avatar"] or "",
                "jid": r["jid"] or "",
                "works_total": works_total if works_total > 0 else 0,
            })
        return out

    def fav_add(self, name: str, zh: str = "", avatar: str = "", jid: str = "") -> None:
        """
        收藏演员。已存在则更新 zh/avatar。

        ⚠️ 照原插件的坑：冲突更新时 zh=excluded.zh，
           传空串会把已存的中文名清掉。调用方必须先兜底再落库。
        """
        key = str(name or "").strip()
        if not key:
            return
        old_jid = ""
        try:
            for f in self.fav_list():
                if f["name"] == key:
                    old_jid = f.get("jid") or ""
                    break
        except Exception:
            pass
        self.execute(
            "INSERT INTO actor_fav(name, zh, avatar, jid, created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET zh=excluded.zh, avatar=excluded.avatar, "
            "jid=CASE WHEN excluded.jid='' THEN actor_fav.jid ELSE excluded.jid END",
            (key, str(zh or ""), str(avatar or ""), str(jid or "") or old_jid, now_iso()),
        )

    def fav_set_works_total(self, name: str, total: Any) -> None:
        """回填收藏演员的作品总数：只写正整数，失败静默。"""
        key = str(name or "").strip()
        if not key:
            return
        try:
            n = int(total)
        except (TypeError, ValueError):
            return
        if n <= 0:
            return
        try:
            self.execute("UPDATE actor_fav SET works_total=? WHERE name=?", (n, key))
        except Exception:
            pass

    def fav_del(self, name: str) -> None:
        """取消收藏。"""
        key = str(name or "").strip()
        if not key:
            return
        self.execute("DELETE FROM actor_fav WHERE name=?", (key,))

    def fav_has(self, name: str) -> bool:
        key = str(name or "").strip()
        if not key:
            return False
        row = self.query_one("SELECT 1 FROM actor_fav WHERE name=?", (key,))
        return bool(row)

    def kv_get(self, key: str, default: Any = None) -> Any:
        """
        读键值。**过期的当作不存在，顺手删掉。**

        ⚠️ 2026-12-09 修复：原来只 SELECT val，完全没看 expires_at。
        ------------------------------------------------------------
        后果：kv_set(key, val, expires_at=...) 写的 TTL 全是摆设，
        过期数据永远被返回。项目里所有依赖 kv TTL 的地方都受影响。

        照原插件 store.py::kv_get 的语义：
          · 没有 expires_at（空串）→ 永久有效
          · expires_at < 现在      → 删掉这一行，返回 default
        """
        import json
        import time

        row = self.query_one("SELECT val, expires_at FROM kv WHERE key=?", (key,))
        if not row:
            return default

        exp = (row["expires_at"] or "").strip()
        if exp and exp < time.strftime("%Y-%m-%d %H:%M:%S"):
            # 过期就删，免得每次都读出来再判一次
            try:
                self.execute("DELETE FROM kv WHERE key=?", (key,))
            except Exception:
                pass
            return default

        try:
            return json.loads(row["val"])
        except Exception:
            return row["val"]

    def kv_set(self, key: str, value: Any, expires_at: str = ""):
        import json

        val = json.dumps(value, ensure_ascii=False)
        self.execute(
            "INSERT INTO kv(key, val, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET val=excluded.val, expires_at=excluded.expires_at",
            (key, val, expires_at),
        )

    def kv_del(self, key: str):
        self.execute("DELETE FROM kv WHERE key=?", (key,))

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, int]:
        """各表记录数，用于首屏。"""
        out = {}
        for table in (
            "downloads", "film_memory", "task", "sub",
            "actor", "actor_fav", "media_item", "meta",
        ):
            try:
                row = self.query_one(f"SELECT COUNT(*) AS n FROM {table}")
                out[table] = int(row["n"]) if row else 0
            except Exception:
                out[table] = 0
        return out

    # ------------------------------------------------------------------
    # 业务方法（供 compat 层调用）
    # ------------------------------------------------------------------

    def get_rule(self) -> Dict[str, Any]:
        """
        读取下载规则（kv 表 rule 键），缺的字段用默认值补齐。

        默认值照抄原插件 `tasks.DEFAULT_RULE`（2026-12-04 核对），见 core/rule_defaults.py。
        必须补全：前端设置页要显示 17 个字段，缺键会渲染空白/NaN。
        """
        return normalize_rule(self.kv_get("rule", {}))

    def patch_rule(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """增量合并规则（写入后立即归一，防脏数据落库）。

        schema=2 的 priority 子树整块替换（数组不做深合并，否则删不掉规则）；
        priority 非法时 normalize_rule 抛 RuleValidationError，整次不写库。
        """
        raw = self.kv_get("rule", {})
        cur = normalize_rule(raw)
        patch = dict(patch or {})

        # 只有请求带 priority 才升级为 v2，老客户端只发扁平字段时保持 legacy
        if "priority" in patch:
            cur["rule_schema"] = 2
            cur["priority"] = patch["priority"]
            patch.pop("rule_schema", None)
        elif isinstance(raw, dict) and raw.get("rule_schema") == 2:
            # 已是 v2：仅更新下载/打分字段，忽略会破坏新语义的旧过滤键
            cur["rule_schema"] = 2
            for legacy_key in ("mustCnsub", "onlyFree"):
                patch.pop(legacy_key, None)

        cur.update(patch)
        out = normalize_rule(cur)

        # 回写兼容镜像，供旧版本回滚读取（不影响 v2 求值）
        if out.get("rule_schema") == 2:
            rules = out.get("priority", {}).get("rules", [])
            out["onlyFree"] = bool(rules) and all("FREE" in r and "!FREE" not in r for r in rules)
            out["mustCnsub"] = bool(rules) and all("CNSUB" in r and "!CNSUB" not in r for r in rules)

        self.kv_set("rule", out)
        return out

    def count_downloads(self) -> int:
        r = self.query_one("SELECT COUNT(*) AS n FROM downloads")
        return int(r["n"]) if r else 0

    def count_tasks(self) -> int:
        try:
            r = self.query_one("SELECT COUNT(*) AS n FROM task")
            return int(r["n"]) if r else 0
        except Exception:
            return 0

    def list_downloads(self, limit: int = 100, state: str = "") -> List[Dict[str, Any]]:
        if state:
            return self.query(
                "SELECT * FROM downloads WHERE state=? ORDER BY created_at DESC LIMIT ?",
                (state, limit),
            )
        return self.query(
            "SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?", (limit,)
        )

    def list_tasks(self, limit: int = 100) -> List[Dict[str, Any]]:
        try:
            return self.query(
                "SELECT * FROM task ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        except Exception:
            return []

    def list_subs(self) -> List[Dict[str, Any]]:
        try:
            return self.query(
                "SELECT * FROM sub ORDER BY created_at DESC LIMIT 200"
            )
        except Exception:
            return []

    # ------------------------------------------------------------------
    # 订阅增删改查（2026-12-14 新增：持久化到数据库）
    # ------------------------------------------------------------------

    def add_sub(self, keyword: str, note: str = "", category: str = "") -> Dict[str, Any]:
        """
        新增订阅。

        ⚠️ 同一个关键词只允许一条，重复添加返回已存在的那条。
        用 keyword 做去重依据（id 是 uuid，无法天然去重）。
        category 为空串表示未分类；重复添加不覆盖原备注/分类。
        返回值带 existed 标记是否为已存在记录。
        """
        import uuid

        kw = str(keyword or "").strip()
        if not kw:
            return {}

        cat = clean_sub_category(category)

        now = _now()
        sid = uuid.uuid4().hex[:16]
        with self.conn() as c:
            exist = c.execute(
                "SELECT * FROM sub WHERE keyword = ?", (kw,)
            ).fetchone()
            if exist:
                out = dict(exist)
                out["existed"] = True
                return out
            c.execute(
                "INSERT INTO sub (id, type, keyword, hits, last_hit, check_count, "
                "auto_check, note, category, payload_json, created_at, updated_at) "
                "VALUES (?, 'keyword', ?, 0, 0, 0, 1, ?, ?, '', ?, ?)",
                (sid, kw, note or "", cat, now, now),
            )
            if cat:
                self._add_category_conn(c, cat)
            row = c.execute("SELECT * FROM sub WHERE id = ?", (sid,)).fetchone()
        out = dict(row) if row else {}
        out["existed"] = False
        return out

    def update_sub(
        self,
        sub_id: str,
        note: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """更新订阅的备注/分类（至少给一项）；返回更新后的行，找不到返回 None。"""
        sid = str(sub_id or "").strip()
        if not sid:
            return None
        if note is None and category is None:
            raise ValueError("至少提供 note 或 category 之一")

        sets: List[str] = []
        params: List[Any] = []
        cat_value = ""
        if note is not None:
            sets.append("note = ?")
            params.append(str(note or ""))
        if category is not None:
            cat_value = clean_sub_category(category)
            sets.append("category = ?")
            params.append(cat_value)
        sets.append("updated_at = ?")
        params.append(_now())
        params.append(sid)

        with self.conn() as c:
            exist = c.execute(
                "SELECT * FROM sub WHERE id = ?", (sid,)
            ).fetchone()
            if not exist:
                return None
            c.execute(
                f"UPDATE sub SET {', '.join(sets)} WHERE id = ?", tuple(params)
            )
            if cat_value:
                self._add_category_conn(c, cat_value)
            row = c.execute("SELECT * FROM sub WHERE id = ?", (sid,)).fetchone()
        return dict(row) if row else None

    def batch_sub(
        self,
        ids: List[str],
        action: str,
        category: str = "",
        auto: Optional[bool] = None,
    ) -> Dict[str, int]:
        """
        批量改订阅：action ∈ category / auto / delete。

        逐条处理，单条失败不整体回滚；返回 {"affected": n, "failed": m}。
        """
        act = str(action or "").strip()
        if act not in ("category", "auto", "delete"):
            raise ValueError("不支持的批量操作")
        if act == "auto" and auto is None:
            raise ValueError("缺少 auto")

        id_list = [str(x).strip() for x in (ids or []) if str(x or "").strip()]
        affected = 0
        failed = 0

        if act == "category":
            cat = clean_sub_category(category)
            if cat:
                self.add_category(cat)
            for sid in id_list:
                try:
                    with self.conn() as c:
                        cur = c.execute(
                            "UPDATE sub SET category = ?, updated_at = ? WHERE id = ?",
                            (cat, _now(), sid),
                        )
                        n = cur.rowcount
                    if n:
                        affected += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
            return {"affected": affected, "failed": failed}

        if act == "auto":
            flag = 1 if auto else 0
            for sid in id_list:
                try:
                    with self.conn() as c:
                        cur = c.execute(
                            "UPDATE sub SET auto_check = ?, updated_at = ? WHERE id = ?",
                            (flag, _now(), sid),
                        )
                        n = cur.rowcount
                    if n:
                        affected += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
            return {"affected": affected, "failed": failed}

        deleted_ids: List[str] = []
        for sid in id_list:
            try:
                with self.conn() as c:
                    cur = c.execute("DELETE FROM sub WHERE id = ?", (sid,))
                    n = cur.rowcount
                if n:
                    affected += 1
                    deleted_ids.append(sid)
                else:
                    failed += 1
            except Exception:
                failed += 1
        if deleted_ids:
            self._drop_sub_auto_queued(deleted_ids)
        return {"affected": affected, "failed": failed}

    def _drop_sub_auto_queued(self, sids: List[str]) -> None:
        """删除订阅后清掉自动入队去重记录（kv: sub_auto_queued[sid]）。"""
        ids = {str(x) for x in (sids or []) if str(x or "").strip()}
        if not ids:
            return
        try:
            data = self.kv_get("sub_auto_queued") or {}
            if not isinstance(data, dict):
                return
            changed = False
            for sid in ids:
                if sid in data:
                    data.pop(sid, None)
                    changed = True
            if changed:
                self.kv_set("sub_auto_queued", data)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 订阅分类清单（kv: sub_categories = 有序分类名 JSON 数组）
    # ------------------------------------------------------------------

    def _save_categories(self, names: List[str]) -> None:
        """写回分类清单（kv）。"""
        with self.conn() as c:
            self._save_categories_conn(c, names)

    def _save_categories_conn(self, c: sqlite3.Connection, names: List[str]) -> None:
        import json

        val = json.dumps(names, ensure_ascii=False)
        c.execute(
            "INSERT INTO kv(key, val, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET val=excluded.val, expires_at=excluded.expires_at",
            (SUB_CATEGORY_KEY, val, ""),
        )

    def _add_category_conn(self, c: sqlite3.Connection, name: str) -> None:
        """在当前事务连接内补充分类清单，避免跨连接读写。"""
        import json

        cat = clean_sub_category(name)
        if not cat:
            return
        row = c.execute(
            "SELECT val FROM kv WHERE key = ?", (SUB_CATEGORY_KEY,)
        ).fetchone()
        names: List[str] = []
        if row:
            try:
                val = json.loads(row["val"] or "[]")
            except Exception:
                val = []
            if isinstance(val, list):
                for item in val:
                    s = str(item or "").strip()
                    if s and s not in names:
                        names.append(s)
        rows = c.execute(
            "SELECT DISTINCT category FROM sub "
            "WHERE category IS NOT NULL AND category != '' ORDER BY category"
        ).fetchall()
        for r in rows:
            s = str(r["category"] or "").strip()
            if s and s not in names:
                names.append(s)
        if cat not in names:
            names.append(cat)
            self._save_categories_conn(c, names)

    def get_categories(self) -> List[str]:
        """分类清单（有序）。自愈：sub 表里出现但清单缺失的分类按序补回。"""
        raw = self.kv_get(SUB_CATEGORY_KEY, [])
        names: List[str] = []
        if isinstance(raw, list):
            for item in raw:
                s = str(item or "").strip()
                if s and s not in names:
                    names.append(s)

        # 自愈：把 sub 表里出现但清单里没有的分类补进去
        try:
            rows = self.query(
                "SELECT DISTINCT category FROM sub "
                "WHERE category IS NOT NULL AND category != '' ORDER BY category"
            )
        except Exception:
            rows = []
        changed = False
        for r in rows:
            cat = str(r.get("category") or "").strip()
            if cat and cat not in names:
                names.append(cat)
                changed = True
        if changed:
            try:
                self._save_categories(names)
            except Exception:
                pass
        return names

    def add_category(self, name: str) -> List[str]:
        """新增分类（空名抛 ValueError，已存在不重复）。返回最新清单。"""
        cat = clean_sub_category(name)
        if not cat:
            raise ValueError("分类名不能为空")
        names = self.get_categories()
        if cat not in names:
            names.append(cat)
            self._save_categories(names)
        return names

    def rename_category(self, old: str, new: str) -> List[str]:
        """重命名分类：同事务更新清单与 sub.category；重名/空名抛 ValueError。"""
        old_name = clean_sub_category(old)
        new_name = clean_sub_category(new)
        if not old_name:
            raise ValueError("原分类名不能为空")
        if not new_name:
            raise ValueError("新分类名不能为空")
        if old_name == new_name:
            return self.get_categories()

        names = self.get_categories()
        if old_name not in names:
            raise ValueError("分类不存在")
        if new_name in names:
            raise ValueError("分类已存在")

        updated = [new_name if n == old_name else n for n in names]
        with self.conn() as c:
            self._save_categories_conn(c, updated)
            c.execute(
                "UPDATE sub SET category = ?, updated_at = ? WHERE category = ?",
                (new_name, _now(), old_name),
            )
        return updated

    def delete_category(self, name: str) -> List[str]:
        """删除分类：同事务从清单移除，并把该分类订阅的 category 置空（订阅保留）。"""
        cat = clean_sub_category(name)
        if not cat:
            raise ValueError("分类名不能为空")

        names = [n for n in self.get_categories() if n != cat]
        with self.conn() as c:
            self._save_categories_conn(c, names)
            c.execute(
                "UPDATE sub SET category = '', updated_at = ? WHERE category = ?",
                (_now(), cat),
            )
        return names

    def del_sub(self, sub_id: str) -> bool:
        """删除订阅。按 id 删，不按 keyword（避免误删同名）。"""
        try:
            self.execute("DELETE FROM sub WHERE id = ?", (str(sub_id),))
            self._drop_sub_auto_queued([str(sub_id)])
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 下完自动退订（2026-12-15）
    # ------------------------------------------------------------------

    def del_sub_by_number(self, number: str) -> List[str]:
        """
        按番号删订阅 —— 下载完成后自动退订用。

        返回被删掉的 keyword 列表（空 = 没有匹配的订阅）。

        ⚠️ 为什么要归一化比对，不能直接 `WHERE keyword = ?`
        ------------------------------------------------
        订阅关键词是用户手输的，实际库里长这样：
          `SSIS-001`、`ssis-001`、`SSIS 001`、`SSIS_001`
        下载台账里的番号又是另一套写法，可能带后缀：
          `SSIS-001-UC`、`SSIS-001-C`

        直接字符串比对十有八九对不上，就会出现「下完了但订阅还在，
        下次检查又报『有新资源』」的假象。所以两边的番号都归一化
        （只留大写字母数字）后比 prefix。

        用 prefix 而不是全等，是为了让 `SSIS001` 能匹配到 `SSIS001UC`。
        但纯 prefix 太松，会误删：
            台账 ABC-1   vs  订阅 ABC-123   两 边 prefix 关系成立，差 2 位
        而 ABC-1 和 ABC-123 是两部完全不同的片。

        所以收紧规则：**多出来的部分必须全是字母**。
        番号结构是「字母前缀 + 数字序号 + 可选字母后缀」，
        所以 `SSIS001UC`（多 UC，全字母）算同一个番号的变体，
        `ABC123`（多 123，含数字）就是另一个番号。
        """
        import re

        def norm(s: str) -> str:
            return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())

        def same(a: str, b: str) -> bool:
            """a、b 是否指向同一个番号（允许字母后缀差异）。"""
            if a == b:
                return True
            if not a or not b:
                return False
            short, long_ = (a, b) if len(a) < len(b) else (b, a)
            if not long_.startswith(short):
                return False
            tail = long_[len(short):]
            # 多出来的必须全是字母（UC / C / UNCENSORED 这类后缀）
            return len(tail) <= 6 and tail.isalpha()

        target = norm(number)
        if not target:
            return []

        removed: List[str] = []
        removed_ids: List[str] = []
        try:
            rows = self.query("SELECT id, keyword FROM sub")
        except Exception:
            return []

        for r in rows:
            kw = str(r.get("keyword") or "")
            k = norm(kw)
            if not k:
                continue

            if same(k, target):
                sid = str(r.get("id"))
                try:
                    self.execute("DELETE FROM sub WHERE id = ?", (sid,))
                    removed.append(kw)
                    removed_ids.append(sid)
                except Exception:
                    pass

        if removed_ids:
            self._drop_sub_auto_queued(removed_ids)
        return removed

    def completed_numbers(self) -> List[str]:
        """台账里所有已下载完成的番号（去重）。自动退订的驱动数据。"""
        try:
            rows = self.query(
                "SELECT DISTINCT number FROM downloads "
                "WHERE state = 'completed' AND number IS NOT NULL AND number != ''"
            )
        except Exception:
            return []
        return [str(r.get("number")) for r in rows if r.get("number")]

    def set_sub_auto(self, sub_id: str, auto: bool) -> bool:
        """开关单个订阅的「参与定时检查」。"""
        try:
            self.execute(
                "UPDATE sub SET auto_check = ?, updated_at = ? WHERE id = ?",
                (1 if auto else 0, _now(), str(sub_id)),
            )
            return True
        except Exception:
            return False

    def mark_sub_read(self, sub_id: str) -> bool:
        """新命中已读：只把 new_count 清零，不推进检查计数/快照/时间。

        只影响展示，不改 payload/ids，下一轮检查仍按差集正常算新命中。
        订阅不存在返回 False。
        """
        sid = str(sub_id or "").strip()
        if not sid:
            return False
        exist = self.query_one("SELECT id FROM sub WHERE id = ?", (sid,))
        if not exist:
            return False
        self.execute("UPDATE sub SET new_count = 0 WHERE id = ?", (sid,))
        return True

    def touch_sub(
        self,
        sub_id: str,
        hits: int = 0,
        new_count: int = 0,
        items: Optional[List[Dict[str, Any]]] = None,
        ids: Optional[List[str]] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        记录一次检查结果 + 快照。

        2026-12-14 卡片化：
          - new_count 独立成列（原来塞 note="新资源 3 条"，字符串解析太脆）
          - items 存命中影片快照，供订阅页画卡片（没有番号/封面画不出来）
          - payload_json 存 {ids, items, meta}；ids 用于下轮算差集，
            meta 存 first_check_done / last_attempt / last_error / fail_count /
            next_attempt_at（失败退避与首轮语义，避免加列迁移）

        :param hits: 本次命中总数
        :param new_count: 本次新增数（首次检查传 0）
        :param items: 影片快照（最多 50 条）
        :param ids: 本次命中的种子标识列表（site_id:torrent_id）
        :param meta: 合并进 payload_json.meta 的元数据
        :raises RuntimeError: 写库失败（调用方据此计入 errors，不误报成功）
        """
        import json

        try:
            updates = [
                "last_check = ?",
                "last_hit = ?",
                "check_count = COALESCE(check_count, 0) + 1",
                "hits = COALESCE(hits, 0) + ?",
                "new_count = ?",
                "updated_at = ?",
            ]
            params: List[Any] = [
                _now(), int(hits), int(hits), int(new_count), _now()
            ]

            with self.conn() as c:
                payload: Dict[str, Any] = {"ids": [], "items": []}
                row = c.execute(
                    "SELECT payload_json FROM sub WHERE id = ?", (str(sub_id),)
                ).fetchone()
                raw = (row["payload_json"] if row else "") or ""
                if raw:
                    try:
                        val = json.loads(raw)
                    except Exception:
                        val = {}
                    if isinstance(val, list):
                        payload["ids"] = [str(x) for x in val if str(x).strip()]
                    elif isinstance(val, dict):
                        old_ids = val.get("ids")
                        if isinstance(old_ids, list):
                            payload["ids"] = [str(x) for x in old_ids if str(x).strip()]
                        old_items = val.get("items")
                        if isinstance(old_items, list):
                            payload["items"] = [
                                x for x in old_items if isinstance(x, dict)
                            ]
                        old_meta = val.get("meta")
                        if isinstance(old_meta, dict):
                            payload["meta"] = dict(old_meta)
                if ids is not None:
                    payload["ids"] = [str(x) for x in ids]
                if items is not None:
                    payload["items"] = items or []
                if meta is not None:
                    merged = payload.get("meta")
                    merged = dict(merged) if isinstance(merged, dict) else {}
                    merged.update(meta)
                    payload["meta"] = merged
                if ids is not None or items is not None or meta is not None:
                    updates.append("payload_json = ?")
                    params.append(json.dumps(payload, ensure_ascii=False))

                params.append(str(sub_id))
                c.execute(
                    "UPDATE sub SET " + ", ".join(updates) + " WHERE id = ?",
                    tuple(params),
                )
        except Exception as exc:
            logger.warning("[订阅] touch_sub 写库失败 %s：%s", sub_id, exc)
            raise RuntimeError(f"touch_sub 写入失败：{exc}") from exc

    def update_sub_meta(self, sub_id: str, updates: Optional[Dict[str, Any]]) -> bool:
        """合并更新 payload_json.meta（保留 ids/items），不推进 check_count。

        用于记录失败检查的 last_attempt / last_error / fail_count /
        next_attempt_at；订阅不存在返回 False。
        """
        import json

        sid = str(sub_id or "").strip()
        if not sid or not isinstance(updates, dict) or not updates:
            return False
        with self.conn() as c:
            row = c.execute(
                "SELECT payload_json FROM sub WHERE id = ?", (sid,)
            ).fetchone()
            if not row:
                return False
            raw = (row["payload_json"] if row else "") or ""
            payload: Dict[str, Any] = {"ids": [], "items": []}
            if raw:
                try:
                    val = json.loads(raw)
                except Exception:
                    val = {}
                if isinstance(val, list):
                    payload["ids"] = [str(x) for x in val if str(x).strip()]
                elif isinstance(val, dict):
                    old_ids = val.get("ids")
                    if isinstance(old_ids, list):
                        payload["ids"] = [
                            str(x) for x in old_ids if str(x).strip()
                        ]
                    old_items = val.get("items")
                    if isinstance(old_items, list):
                        payload["items"] = [
                            x for x in old_items if isinstance(x, dict)
                        ]
                    old_meta = val.get("meta")
                    if isinstance(old_meta, dict):
                        payload["meta"] = dict(old_meta)
            meta = payload.get("meta")
            meta = dict(meta) if isinstance(meta, dict) else {}
            meta.update(updates)
            payload["meta"] = meta
            c.execute(
                "UPDATE sub SET payload_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), sid),
            )
        return True

    def get_sub_payload(self, row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """
        解析 payload_json，兼容两种历史格式。

        旧：["467487", "466691"]            （纯 ID 数组）
        新：{"ids": [...], "items": [...], "meta": {...}}

        返回统一结构 {"ids": [...], "items": [...], "meta": {...}}，脏数据落空结构。
        """
        import json

        raw = (row or {}).get("payload_json") or ""
        out: Dict[str, Any] = {"ids": [], "items": [], "meta": {}}
        if not raw:
            return out
        try:
            val = json.loads(raw)
        except Exception:
            return out

        if isinstance(val, list):
            out["ids"] = [str(x) for x in val if str(x).strip()]
        elif isinstance(val, dict):
            ids = val.get("ids")
            if isinstance(ids, list):
                out["ids"] = [str(x) for x in ids if str(x).strip()]
            items = val.get("items")
            if isinstance(items, list):
                out["items"] = [x for x in items if isinstance(x, dict)]
            meta = val.get("meta")
            if isinstance(meta, dict):
                out["meta"] = meta
        return out

    def list_auto_subs(self) -> List[Dict[str, Any]]:
        """
        取所有开启了定时检查、且有非空关键词的订阅。

        ⚠️ 2026-12-15 修：排序必须按「最久没检查的优先」，不能按创建时间。
        ------------------------------------------------------------------
        原来是 `ORDER BY created_at ASC`，而 check_once 取 `subs[:limit]`。
        结果：订阅 10 个、每轮 5 个时，永远只检查最早创建的那 5 个，
        后 5 个一次都轮不到 —— 用户反馈的正是这个。

        现在按 last_check 升序（从未检查过的排最前，因为 '' 最小），
        每轮取前 N 个，检查完 touch_sub 会刷新 last_check，
        下一轮这 N 个自然沉到队尾，剩下没检查过的浮上来。
        这样 N 个订阅 / 每轮 M 个 → 大约 ceil(N/M) 轮转完一遍，然后循环。

        用 last_check 而不是「上次检查序号」，是因为：
          · 用户可能中途新增订阅（last_check 为空 → 自动排最前，立刻被检查）
          · 用户可能手动点单个「检查」（也刷 last_check，自动沉底）
          · 不需要额外的轮转游标字段，无状态
        """
        try:
            return self.query(
                "SELECT * FROM sub WHERE auto_check = 1 AND keyword != '' "
                "ORDER BY COALESCE(last_check, '') ASC, created_at ASC"
            )
        except Exception:
            return []

    def list_favs(self) -> List[Dict[str, Any]]:
        try:
            return self.query("SELECT * FROM actor_fav ORDER BY created_at DESC LIMIT 200")
        except Exception:
            return []

    def list_memory(self) -> List[Dict[str, Any]]:
        try:
            return self.query(
                "SELECT * FROM film_memory ORDER BY updated_at DESC LIMIT 200"
            )
        except Exception:
            return []

    # ⚠️ 2026-12-08：list_library() 已删除
    #
    # 它查的是「已完成下载」（downloads 表 state='completed'），
    # 名字叫 library 但实际不是媒体库 —— 只被已移除的 /api/library 用。
    # 需要「已完成下载」列表请用 list_downloads()。

    # ---------------- 站点配置 ----------------
    #
    # 凭证字段（cookie/apikey/token）在库里是密文，读出时解密。
    # 注意：**内部方法返回明文**（要拿去发请求），API 层必须再脱敏。

    _SITE_SECRET_FIELDS = ("cookie", "apikey", "token")

    # ---------------- 通用设置 ----------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        """读一条设置。值按 JSON 解析，失败则原样返回字符串。"""
        import json

        try:
            rows = self.query("SELECT value FROM settings WHERE key=?", (key,))
        except Exception:
            return default
        if not rows:
            return default
        raw = rows[0].get("value")
        if raw is None or raw == "":
            return default
        try:
            return json.loads(raw)
        except Exception:
            return raw

    def set_setting(self, key: str, value: Any) -> None:
        """写一条设置（覆盖）。非字符串值自动 JSON 序列化。"""
        import json

        payload = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        self.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, payload),
        )

    def list_sites(self, active_only: bool = False) -> List[Dict[str, Any]]:
        """站点列表（凭证已解密）。"""
        from ..core import secretbox

        sql = "SELECT * FROM sites"
        if active_only:
            # ⚠️ is_active 可能是 NULL（导入脚本没写这个字段）。
            #    `is_active=1` 会把 NULL 排除，表现为「配了 Key 却没有任何站点」。
            #    约定：NULL 视为启用，只有显式 0 才停用。
            sql += " WHERE is_active IS NULL OR is_active=1"
        sql += " ORDER BY pri DESC, id ASC"
        try:
            rows = self.query(sql)
        except Exception:
            return []
        for r in rows:
            for f in self._SITE_SECRET_FIELDS:
                r[f] = secretbox.decrypt(r.get(f) or "")
        return rows

    def get_site(self, site_id: int) -> Optional[Dict[str, Any]]:
        from ..core import secretbox

        try:
            r = self.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
        except Exception:
            return None
        if r:
            for f in self._SITE_SECRET_FIELDS:
                r[f] = secretbox.decrypt(r.get(f) or "")
        return r

    def upsert_site(self, data: Dict[str, Any]) -> int:
        """
        新增或更新站点。

        凭证字段语义（重要，避免误清空）：
          - 字段**不存在** → 保持原值不动（前端没提交就不改）
          - 字段存在但为空串 → 显式清空
          - 字段存在有值 → 加密后写入

        这样前端编辑表单时可以只提交改过的字段，
        不用为了保留 cookie 而把明文回传一次。
        """
        from ..core import secretbox

        now = now_iso()
        sid = data.get("id")

        editable = (
            "name", "domain", "adapter", "ua", "proxy", "proxy_url",
            "timeout", "is_active", "pri", "mp_id", "note",
            # 对齐 MP 的字段
            "url", "rss", "render", "public", "filter",
            "limit_interval", "limit_count", "limit_seconds", "downloader",
        )
        secret = self._SITE_SECRET_FIELDS

        if sid:
            sets, params = [], []
            for f in editable:
                if f in data:
                    sets.append(f"{f}=?")
                    params.append(data[f])
            for f in secret:
                if f in data:
                    sets.append(f"{f}=?")
                    params.append(secretbox.encrypt(str(data[f] or "")))
            if not sets:
                return int(sid)
            sets.append("updated_at=?")
            params.append(now)
            params.append(sid)
            self.execute(f"UPDATE sites SET {', '.join(sets)} WHERE id=?", tuple(params))
            return int(sid)

        cols = ["name", "created_at", "updated_at"]
        vals = [data.get("name") or "", now, now]
        for f in editable:
            if f == "name":
                continue
            if f in data:
                cols.append(f)
                vals.append(data[f])
        for f in secret:
            if f in data:
                cols.append(f)
                vals.append(secretbox.encrypt(str(data[f] or "")))
        ph = ", ".join("?" for _ in cols)
        return self.execute(
            f"INSERT INTO sites ({', '.join(cols)}) VALUES ({ph})", tuple(vals)
        )

    def delete_site(self, site_id: int) -> bool:
        try:
            self.execute("DELETE FROM sites WHERE id=?", (site_id,))
            return True
        except Exception:
            return False

    # ---------------- 下载器配置 ----------------

    def list_downloaders(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        from ..core import secretbox

        sql = "SELECT * FROM downloaders"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY is_default DESC, id ASC"
        try:
            rows = self.query(sql)
        except Exception:
            return []
        for r in rows:
            r["password"] = secretbox.decrypt(r.get("password") or "")
        return rows

    def default_downloader(self) -> Optional[Dict[str, Any]]:
        for d in self.list_downloaders(enabled_only=True):
            if d.get("is_default"):
                return d
        dls = self.list_downloaders(enabled_only=True)
        return dls[0] if dls else None

    def upsert_downloader(self, data: Dict[str, Any]) -> int:
        """
        新增或更新下载器。

        password 更新语义：字段缺省或为空串 = **不修改**原密码；
        只有提交非空新密码才覆盖（显式清空请走删除/重新创建）。
        避免前端编辑名称/地址时误带空 password 把已存密码清空。
        """
        from ..core import secretbox

        now = now_iso()
        did = data.get("id")
        editable = ("name", "type", "host", "username", "is_default", "enabled")

        if did:
            sets, params = [], []
            for f in editable:
                if f in data:
                    sets.append(f"{f}=?")
                    params.append(data[f])
            pw = data.get("password")
            if isinstance(pw, str) and pw != "":
                sets.append("password=?")
                params.append(secretbox.encrypt(pw))
            if not sets:
                return int(did)
            sets.append("updated_at=?")
            params.append(now)
            params.append(did)
            self.execute(
                f"UPDATE downloaders SET {', '.join(sets)} WHERE id=?",
                tuple(params),
            )
            return int(did)

        cols = ["name", "type", "host", "created_at", "updated_at"]
        vals = [
            data.get("name") or "",
            data.get("type") or "qbittorrent",
            data.get("host") or "",
            now,
            now,
        ]
        for f in ("username", "is_default", "enabled"):
            if f in data:
                cols.append(f)
                vals.append(data[f])
        if "password" in data:
            cols.append("password")
            vals.append(secretbox.encrypt(str(data["password"] or "")))
        ph = ", ".join("?" for _ in cols)
        return self.execute(
            f"INSERT INTO downloaders ({', '.join(cols)}) VALUES ({ph})", tuple(vals)
        )

    def delete_downloader(self, did: int) -> bool:
        try:
            self.execute("DELETE FROM downloaders WHERE id=?", (did,))
            return True
        except Exception:
            return False
