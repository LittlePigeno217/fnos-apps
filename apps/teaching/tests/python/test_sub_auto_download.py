"""订阅 trigger=auto 自动选种：首次检查/已有命中/优先级/判重/上限回归测试。"""

from __future__ import annotations

import copy
import json
import threading
import unittest
from datetime import datetime, timezone

import _helpers  # noqa: F401  # 把 server 目录加入 sys.path
from backend.core import recognize
from backend.services import sub_scheduler


def _rule(**overrides):
    rule = {
        "rule_schema": 2,
        "priority": {"rules": ["FREE & SEED", "FREE", "ANY"]},
        "res": "1080p",
        "mustCnsub": False,
        "onlyFree": False,
        "preferUncensored": True,
        "preferAiUncensored": True,
        "minSeeders": 3,
        "sites": [],
        "prefSites": ["馒头", "Rousi"],
        "btMode": "fallback",
        "preferPtOverBt": True,
        "trigger": "auto",
        "maxPerDay": 6,
        "minIntervalMin": 60,
    }
    rule.update(overrides)
    return rule


def _row(
    tid,
    number="START-538",
    *,
    seeders=788,
    free=True,
    resolution="1080p",
    site="馒头",
    site_id="2",
    has_sub=False,
    size=4 * 1024 ** 3,
    title=None,
):
    title = title or f"{number} {resolution} テスト"
    if has_sub:
        title += " 中字"
    parsed = recognize.parse_title(title)
    parsed["resolution"] = resolution
    parsed["has_sub"] = has_sub
    return {
        "torrent_id": str(tid),
        "title": title,
        "site": site,
        "site_id": site_id,
        "site_name": site,
        "size": size,
        "seeders": seeders,
        "leechers": 0,
        "free": free,
        "parsed": parsed,
    }


class FakeDb:
    def __init__(self, subs, rule):
        self.kv = {"rule": copy.deepcopy(rule)}
        self.subs = {str(s["id"]): dict(s) for s in subs}
        self.downloads = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def list_auto_subs(self):
        return [dict(s) for s in self.subs.values() if s.get("auto_check")]

    def list_subs(self):
        return [dict(s) for s in self.subs.values()]

    def query_one(self, sql, params=()):
        s = " ".join(str(sql).split())
        if "FROM sub WHERE id" in s:
            row = self.subs.get(str(params[0]))
            return dict(row) if row else None
        if "FROM downloads WHERE key" in s:
            row = self.downloads.get(str(params[0]))
            return dict(row) if row else None
        return None

    def get_sub_payload(self, sub):
        raw = sub.get("payload_json") or ""
        if not raw:
            return {}
        try:
            val = json.loads(raw)
        except Exception:
            return {}
        if isinstance(val, list):
            return {"ids": val, "items": []}
        return val if isinstance(val, dict) else {}

    def touch_sub(self, sid, *, hits=0, new_count=0, items=None, ids=None):
        row = self.subs[str(sid)]
        row["hits"] = int(hits or 0)
        row["new_count"] = int(new_count or 0)
        row["check_count"] = int(row.get("check_count") or 0) + 1
        row["last_check"] = datetime.now(timezone.utc).isoformat()
        row["payload_json"] = json.dumps(
            {"ids": list(ids or []), "items": list(items or [])},
            ensure_ascii=False,
        )


class FakeSearcher:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def search(self, kw, rule=None):
        self.calls.append(kw)
        return {
            "ok": True,
            "items": copy.deepcopy(self.rows),
            "total": len(self.rows),
            "messages": [],
        }


class FakeQueue:
    def __init__(self):
        self.enqueued = []
        self.pushed = []
        self._pushed_event = threading.Event()

    def enqueue(self, **kwargs):
        self.enqueued.append(kwargs)
        key = recognize.normalize_key(kwargs.get("number") or "")
        return {"ok": True, "key": key}

    def push_now(self, key):
        self.pushed.append(key)
        self._pushed_event.set()
        return {"ok": True}


def _sub(sid="3a05dfa50e3b4674", keyword="START-538", auto_check=1):
    return {
        "id": sid,
        "keyword": keyword,
        "auto_check": auto_check,
        "hits": 0,
        "check_count": 0,
        "new_count": 0,
        "payload_json": "",
    }


class SubAutoDownloadTests(unittest.TestCase):
    def _make(self, rows, *, rule=None):
        db = FakeDb([_sub()], rule or _rule())
        q = FakeQueue()
        s = sub_scheduler.SubScheduler(db, FakeSearcher(rows), q)
        return db, q, s

    def test_first_check_auto_downloads_best_free_seed(self):
        rows = [
            _row(1276476, seeders=788, free=True, resolution="1080p", site="馒头"),
            _row(1155162, seeders=61, free=False, resolution="1080p", site="馒头"),
        ]
        db, q, s = self._make(rows)

        stats = s.check_once(force=True)

        self.assertEqual(stats["checked"], 1)
        self.assertEqual(stats["auto_queued"], 1)
        self.assertEqual(len(q.enqueued), 1)
        self.assertEqual(q.enqueued[0]["torrent_id"], "1276476")
        self.assertEqual(q.enqueued[0]["number"], "START-538")
        self.assertEqual(str(q.enqueued[0]["site_id"]), "2")
        self.assertEqual(q.enqueued[0]["source"], "sub")
        self.assertTrue(q._pushed_event.wait(2))
        self.assertEqual(q.pushed, ["START538"])
        self.assertEqual(s.status()["last_result"]["auto_queued"], 1)

    def test_first_check_via_check_sub_also_auto_downloads(self):
        rows = [_row(1276476, free=True, seeders=50)]
        db, q, s = self._make(rows)

        res = s.check_sub("3a05dfa50e3b4674")

        self.assertTrue(res.get("auto_queued"))
        self.assertEqual(res.get("auto_number"), "START-538")
        self.assertEqual(q.enqueued[0]["torrent_id"], "1276476")
        self.assertEqual(s.status()["last_result"]["auto_queued"], 1)

    def test_filters_res_min_seeders_sites_and_prioritizes_rule(self):
        rows = [
            # 免费 & 做种高但 720p：res=1080p 不能选到
            _row(999, free=True, seeders=900, resolution="720p"),
            # 付费且做种低于 minSeeders=3：过滤
            _row(998, free=False, seeders=1, resolution="1080p"),
            # 免费 1080p 但不在规则 sites 内：过滤
            _row(997, free=True, seeders=900, resolution="1080p", site="其他站", site_id="9"),
            # 本条只命中 ANY（非免费），排在 FREE & SEED 之后
            _row(1155162, free=False, seeders=61, resolution="1080p"),
            # 目标：FREE & SEED
            _row(1276476, free=True, seeders=788, resolution="1080p"),
        ]
        db, q, s = self._make(rows, rule=_rule(sites=["馒头"]))

        s.check_once(force=True)

        self.assertEqual(len(q.enqueued), 1)
        self.assertEqual(q.enqueued[0]["torrent_id"], "1276476")

    def test_only_free_and_must_cnsub_filters(self):
        rows = [
            _row(1, free=False, seeders=500, resolution="1080p", has_sub=True),
            _row(2, free=True, seeders=500, resolution="1080p", has_sub=False),
            _row(3, free=True, seeders=20, resolution="1080p", has_sub=True),
        ]
        db, q, s = self._make(rows, rule=_rule(onlyFree=True, mustCnsub=True))

        s.check_once(force=True)

        self.assertEqual([x["torrent_id"] for x in q.enqueued], ["3"])

    def test_pref_sites_scoring_breaks_tie(self):
        rows = [
            _row(101, free=True, seeders=20, resolution="1080p", site="Rousi", site_id="3"),
            _row(102, free=True, seeders=20, resolution="1080p", site="馒头", site_id="2"),
        ]
        db, q, s = self._make(rows, rule=_rule(sites=["馒头", "Rousi"]))

        s.check_once(force=True)

        self.assertEqual(q.enqueued[0]["torrent_id"], "102")

    def test_already_queued_not_repeated(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows)

        first = s.check_sub("3a05dfa50e3b4674")
        self.assertTrue(first.get("auto_queued"))
        self.assertEqual(len(q.enqueued), 1)

        second = s.check_sub("3a05dfa50e3b4674")
        self.assertFalse(second.get("auto_queued"))
        self.assertEqual(len(q.enqueued), 1)

        # downloads 表已有记录（例如手动下过）也不会重复入队
        db3 = FakeDb([_sub()], _rule())
        db3.downloads["START538"] = {"key": "START538", "state": "completed"}
        q3 = FakeQueue()
        s3 = sub_scheduler.SubScheduler(db3, FakeSearcher(rows), q3)
        res3 = s3.check_sub("3a05dfa50e3b4674")
        self.assertFalse(res3.get("auto_queued"))
        self.assertEqual(res3.get("auto_reason"), "already_completed")
        self.assertEqual(q3.enqueued, [])

    def test_notify_does_not_auto_download_then_switch_to_auto_backfills(self):
        rows = [
            _row(1276476, free=True, seeders=788),
            _row(1155162, free=False, seeders=61),
        ]
        db, q, s = self._make(rows, rule=_rule(trigger="notify"))

        res1 = s.check_sub("3a05dfa50e3b4674")
        self.assertFalse(res1.get("auto_queued"))
        self.assertEqual(q.enqueued, [])

        # 把 trigger 从 notify 改成 auto：已有命中即使不是「新种子」也要补下
        db.kv_set("rule", _rule(trigger="auto"))
        res2 = s.check_sub("3a05dfa50e3b4674")

        self.assertTrue(res2.get("auto_queued"))
        self.assertEqual(len(q.enqueued), 1)
        self.assertEqual(q.enqueued[0]["torrent_id"], "1276476")

    def test_max_per_day_blocks_further_auto_downloads(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows, rule=_rule(maxPerDay=1))

        first = s.check_sub("3a05dfa50e3b4674")
        self.assertTrue(first.get("auto_queued"))
        self.assertEqual(len(q.enqueued), 1)

        # 模拟另一个可下载订阅，当天额度已用完应被拦截
        db.subs["other"] = _sub(sid="other", keyword="START-538")
        db.kv_set("sub_auto_queued", {})
        db.downloads.clear()
        res2 = s.check_sub("other")
        self.assertFalse(res2.get("auto_queued"))
        self.assertEqual(res2.get("auto_reason"), "maxPerDay")
        self.assertEqual(len(q.enqueued), 1)


if __name__ == "__main__":
    unittest.main()
