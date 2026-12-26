"""演员榜本地日更缓存测试（services/actor_rank.py）。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / ".." / ".." / "fnos" / "app" / "server"))

from backend.services import actor_rank  # noqa: E402


class _FakeDB:
    def __init__(self):
        self.store = {}

    def kv_get(self, key, default=None):
        return self.store.get(key, default)

    def kv_set(self, key, value, expires_at=""):
        self.store[key] = value

    def kv_del(self, key):
        self.store.pop(key, None)


class ActorRankTests(unittest.TestCase):
    def setUp(self):
        actor_rank._mirror.clear()
        actor_rank._refresh_dates.clear()
        self.db = _FakeDB()
        patcher = mock.patch.object(actor_rank, "_db", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_merge_actors_dedupes(self):
        base = [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}]
        incoming = [{"id": "2", "name": "B"}, {"id": "3", "name": "C"}]
        out = actor_rank._merge_actors(base, incoming)
        self.assertEqual([a["id"] for a in out], ["1", "2", "3"])

    def test_get_local_page_slices(self):
        actor_rank._save_kind("censored", {
            "actors": [{"id": str(i), "name": f"N{i}"} for i in range(60)],
            "per_page": 50,
            "kind": "censored",
        })
        p1 = actor_rank.get_local_page("censored", 1)
        self.assertEqual(len(p1["actors"]), 50)
        self.assertTrue(p1["has_more"])
        p2 = actor_rank.get_local_page("censored", 2)
        self.assertEqual(len(p2["actors"]), 10)
        self.assertFalse(p2["has_more"])
        self.assertIsNone(actor_rank.get_local_page("censored", 3))
        self.assertTrue(p1.get("from_local"))

    def test_fresh_check_same_day(self):
        actor_rank._save_kind("censored", {"actors": [{"id": "1", "name": "A"}], "per_page": 50})
        self.assertTrue(actor_rank.is_fresh("censored"))
        actor_rank._mirror[actor_rank._kv_key("censored")]["fetched_date"] = "2000-01-01"
        self.assertFalse(actor_rank.is_fresh("censored"))

    def test_refresh_all_fetches_and_merges(self):
        def fake_fetch(kind, page):
            if page <= 2:
                return {"actors": [{"id": f"{kind}-{page}-{i}", "name": f"{kind}{page}{i}"} for i in range(50)],
                        "page": page, "kind": kind, "has_more": page < 2, "total_pages": 2}
            return None

        with mock.patch.object(actor_rank, "_fetch_kind", side_effect=fake_fetch), \
             mock.patch.object(actor_rank.time, "sleep"):
            summary = actor_rank.refresh_all()
        self.assertFalse(summary.get("skipped"))
        stored = self.db.store[actor_rank._kv_key("censored")]
        self.assertEqual(len(stored["actors"]), 100)
        self.assertEqual(stored["fetched_date"], actor_rank._today())
        # 当天第二次调用跳过
        with mock.patch.object(actor_rank, "_fetch_kind", side_effect=fake_fetch):
            summary2 = actor_rank.refresh_all()
        self.assertTrue(summary2.get("skipped"))

    def test_get_local_page_uses_cached_avatar_fields(self):
        actor_rank._save_kind("censored", {
            "actors": [{"id": "1", "name": "A", "zh": "中文名", "avatar_url": "/x.png"}],
            "per_page": 50,
        })
        p1 = actor_rank.get_local_page("censored", 1)
        self.assertEqual(p1["actors"][0]["zh"], "中文名")


if __name__ == "__main__":
    unittest.main()
