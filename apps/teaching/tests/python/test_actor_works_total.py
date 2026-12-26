"""收藏演员作品总数契约：迁移、回填、/api/favs 透出、筛选/翻页不回填（全程离线）。"""

import asyncio
import sqlite3
import tempfile
import os
import unittest
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.db.conn import Database
from backend.api import compat
from backend import runtime as legacy_runtime


def _make_old_db(path):
    """模拟旧库：actor_fav 没有 works_total 列。"""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE actor_fav (
            name TEXT PRIMARY KEY,
            zh TEXT,
            avatar TEXT,
            jid TEXT DEFAULT '',
            created_at TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO actor_fav(name, zh, avatar, jid, created_at) VALUES(?,?,?,?,?)",
        ("旧演员", "旧演员中文名", "", "", "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()


class _TempDBMixin(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-favs-")
        self.tmp = self._tmp.name
        self.db_path = os.path.join(self.tmp, "teaching.db")
        super().setUp()

    def tearDown(self):
        self._tmp.cleanup()
        super().tearDown()

    def _open_db(self):
        db = Database(self.db_path)
        patcher = mock.patch.object(legacy_runtime, "db", db)
        patcher.start()
        self.addCleanup(patcher.stop)
        return db


class ActorFavMigrationTests(_TempDBMixin):
    def test_old_db_migrates_works_total_column(self):
        _make_old_db(self.db_path)
        db = self._open_db()
        cols = {r["name"] for r in db.query("PRAGMA table_info(actor_fav)")}
        self.assertIn("works_total", cols)
        rows = db.fav_list()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["works_total"], 0)

    def test_migration_is_idempotent(self):
        db = self._open_db()
        # 再跑一次 _migrate 不应报错
        with db._lock if hasattr(db, "_lock") else mock.MagicMock():
            conn = db._connect()
            try:
                db._migrate(conn)
                conn.commit()
            finally:
                conn.close()
        cols = [r["name"] for r in db.query("PRAGMA table_info(actor_fav)")]
        self.assertEqual(cols.count("works_total"), 1)

    def test_new_db_has_works_total_default_zero(self):
        db = self._open_db()
        db.fav_add("新演员", "中文名", "", "")
        row = db.fav_list()[0]
        self.assertEqual(row["works_total"], 0)


class ActorFavSetWorksTotalTests(_TempDBMixin):
    def test_writes_positive_int_and_preserves_on_re_add(self):
        db = self._open_db()
        db.fav_add("演员甲", "甲中文", "", "jid1")
        db.fav_set_works_total("演员甲", 128)
        self.assertEqual(db.fav_list()[0]["works_total"], 128)
        # 再次收藏（更新 zh/avatar）不能把总数清掉
        db.fav_add("演员甲", "甲新中文", "", "jid1")
        self.assertEqual(db.fav_list()[0]["works_total"], 128)
        self.assertEqual(db.fav_list()[0]["zh"], "甲新中文")

    def test_non_positive_or_invalid_is_ignored(self):
        db = self._open_db()
        db.fav_add("演员乙", "乙中文", "", "")
        db.fav_set_works_total("演员乙", 66)
        for bad in (0, -5, "", None, "abc", "0", -1.5):
            db.fav_set_works_total("演员乙", bad)
        self.assertEqual(db.fav_list()[0]["works_total"], 66)

    def test_missing_name_is_silent(self):
        db = self._open_db()
        db.fav_set_works_total("不存在", 10)
        db.fav_set_works_total("", 10)
        self.assertEqual(db.fav_list(), [])


class EnrichedFavsWorksTotalTests(_TempDBMixin):
    def test_enriched_favs_exposes_works_total_without_new_requests(self):
        db = self._open_db()
        db.fav_add("演员丙", "丙中文", "", "")
        db.fav_set_works_total("演员丙", 42)
        db.fav_add("演员丁", "丁中文", "", "")

        def _boom(*_a, **_kw):
            raise AssertionError("/api/favs 不应发起源站请求")

        with mock.patch.object(compat.javdb, "get_client", _boom):
            favs = compat._enriched_favs()
        by_name = {f["name"]: f for f in favs}
        self.assertEqual(by_name["演员丙"]["works_total"], 42)
        self.assertEqual(by_name["演员丁"]["works_total"], 0)
        self.assertIsInstance(by_name["演员丁"]["works_total"], int)


class _FakeActorClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def actor(self, name, page=1, limit=30, tag="", jid=""):
        self.calls.append({"name": name, "page": page, "limit": limit, "tag": tag, "jid": jid})
        return dict(self.payload)


class ApiActorBackfillTests(_TempDBMixin):
    def setUp(self):
        super().setUp()
        self.db = self._open_db()
        self.db.fav_add("演员戊", "戊中文", "", "")

    def _call_actor(self, payload, **kwargs):
        client = _FakeActorClient(payload)
        with mock.patch.object(compat.javdb, "get_client", lambda: client), \
                mock.patch.object(compat.pt_square, "_thumbs_load", lambda: {}), \
                mock.patch.object(compat.pt_square, "_thumbs_put_many", lambda *_a, **_kw: None):
            res = asyncio.run(compat.api_actor(**kwargs))
        return res

    def _works_total(self, name="演员戊"):
        for f in self.db.fav_list():
            if f["name"] == name:
                return f["works_total"]
        return None

    def test_page1_unfiltered_backfills_from_total(self):
        payload = {
            "entity": {"name": "演员戊", "avatar_url": ""},
            "movies": [],
            "total": 128,
            "has_more": False,
        }
        res = self._call_actor(payload, name="演员戊", page=1, limit=30, tag="", jid="")
        self.assertEqual(res["data"].get("total"), 128)
        self.assertEqual(self._works_total(), 128)

    def test_backfills_from_total_works_and_entity_name(self):
        payload = {
            "entity": {"name": "源站名", "avatar_url": ""},
            "movies": [],
            "total_works": 77,
            "has_more": False,
        }
        remapped = {"演员戊": "源站名"}
        # 让入参名与 entity.name 不同：收藏主键是 entity.name
        self.db.fav_add("源站名", "源中文", "", "")
        res = self._call_actor(payload, name="演员戊", page=1, limit=30, tag="", jid="")
        self.assertEqual(res["data"].get("total"), 77)
        self.assertEqual(self._works_total("源站名"), 77)
        self.assertEqual(self._works_total("演员戊"), 0)
        self.assertEqual(remapped["演员戊"], "源站名")

    def test_filtered_request_does_not_backfill(self):
        payload = {
            "entity": {"name": "演员戊", "avatar_url": ""},
            "movies": [],
            "total": 99,
            "has_more": False,
        }
        self._call_actor(payload, name="演员戊", page=1, limit=30, tag="剧情", jid="")
        self.assertEqual(self._works_total(), 0)

    def test_second_page_does_not_backfill(self):
        payload = {
            "entity": {"name": "演员戊", "avatar_url": ""},
            "movies": [],
            "total": 99,
            "has_more": False,
        }
        self._call_actor(payload, name="演员戊", page=2, limit=30, tag="", jid="")
        self.assertEqual(self._works_total(), 0)

    def test_missing_or_zero_total_does_not_backfill(self):
        for payload in (
            {"entity": {"name": "演员戊", "avatar_url": ""}, "movies": [], "has_more": False},
            {"entity": {"name": "演员戊", "avatar_url": ""}, "movies": [], "total": 0, "has_more": False},
            {"entity": {"name": "演员戊", "avatar_url": ""}, "movies": [], "total": -3, "has_more": False},
        ):
            self.db.fav_set_works_total("演员戊", 0)
            self._call_actor(payload, name="演员戊", page=1, limit=30, tag="", jid="")
            self.assertEqual(self._works_total(), 0)


if __name__ == "__main__":
    unittest.main()
