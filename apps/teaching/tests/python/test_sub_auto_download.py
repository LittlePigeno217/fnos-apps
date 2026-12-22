"""订阅 trigger=auto 自动选种：首次检查/已有命中/优先级/判重/上限回归测试。"""

from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401  # 把 server 目录加入 sys.path
from backend.core import recognize
from backend.db import conn as db_conn
from backend.services import push_queue, sub_scheduler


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
        self.media_items = {}
        self.fail_touch = False

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def list_auto_subs(self):
        return [dict(s) for s in self.subs.values() if s.get("auto_check")]

    def list_subs(self):
        return [dict(s) for s in self.subs.values()]

    def query(self, sql, params=()):
        s = " ".join(str(sql).split())
        if "FROM downloads" in s:
            return [dict(r) for r in self.downloads.values()]
        if "FROM media_item" in s:
            return [dict(r) for r in self.media_items.values()]
        return []

    def query_one(self, sql, params=()):
        s = " ".join(str(sql).split())
        if "FROM sub WHERE id" in s:
            row = self.subs.get(str(params[0]))
            return dict(row) if row else None
        if "FROM downloads WHERE key" in s:
            row = self.downloads.get(str(params[0]))
            return dict(row) if row else None
        if "FROM media_item WHERE item_key" in s:
            row = self.media_items.get(str(params[0]))
            return dict(row) if row else None
        return None

    def get_sub_payload(self, sub):
        raw = sub.get("payload_json") or ""
        if not raw:
            return {"ids": [], "items": [], "meta": {}}
        try:
            val = json.loads(raw)
        except Exception:
            return {"ids": [], "items": [], "meta": {}}
        if isinstance(val, list):
            return {"ids": val, "items": [], "meta": {}}
        if isinstance(val, dict):
            val.setdefault("ids", [])
            val.setdefault("items", [])
            val.setdefault("meta", {})
            return val
        return {"ids": [], "items": [], "meta": {}}

    def touch_sub(self, sid, *, hits=0, new_count=0, items=None, ids=None, meta=None):
        if self.fail_touch:
            raise RuntimeError("模拟写库失败")
        row = self.subs[str(sid)]
        row["hits"] = int(hits or 0)
        row["new_count"] = int(new_count or 0)
        row["check_count"] = int(row.get("check_count") or 0) + 1
        row["last_check"] = datetime.now(timezone.utc).isoformat()
        old_meta = {}
        if row.get("payload_json"):
            try:
                old = json.loads(row["payload_json"])
                if isinstance(old, dict) and isinstance(old.get("meta"), dict):
                    old_meta = dict(old["meta"])
            except Exception:
                old_meta = {}
        if isinstance(meta, dict):
            old_meta.update(meta)
        payload = {"ids": list(ids or []), "items": list(items or [])}
        if old_meta:
            payload["meta"] = old_meta
        row["payload_json"] = json.dumps(payload, ensure_ascii=False)

    def update_sub_meta(self, sid, updates):
        row = self.subs.get(str(sid))
        if not row:
            return False
        payload = self.get_sub_payload(row)
        meta = dict(payload.get("meta") or {})
        meta.update(updates or {})
        payload["meta"] = meta
        row["payload_json"] = json.dumps(payload, ensure_ascii=False)
        return True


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


class BlockingSearcher(FakeSearcher):
    """搜索指定关键词时阻塞，用来验证锁粒度/singleflight。"""

    def __init__(self, rows, block_kw):
        super().__init__(rows)
        self.block_kw = block_kw
        self.started = threading.Event()
        self.release = threading.Event()

    def search(self, kw, rule=None):
        if kw == self.block_kw:
            self.started.set()
            self.release.wait(5)
        return super().search(kw, rule=rule)


class MappedSearcher:
    """按关键词返回成功/失败/异常，用于失败退避测试。"""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def search(self, kw, rule=None):
        self.calls.append(kw)
        val = self.mapping.get(kw)
        if isinstance(val, Exception):
            raise val
        if callable(val):
            return val()
        return copy.deepcopy(val)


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
        # 新口径：终态订阅默认直接跳过搜索；强制重检时自动选种仍判 already_completed
        res3 = s3.check_sub("3a05dfa50e3b4674")
        self.assertTrue(res3.get("skipped"))
        self.assertEqual(res3.get("reason"), "downloaded")
        self.assertEqual(s3._searcher.calls, [])
        forced3 = s3.check_sub("3a05dfa50e3b4674", force=True)
        self.assertFalse(forced3.get("auto_queued"))
        self.assertEqual(forced3.get("auto_reason"), "already_completed")
        self.assertEqual(q3.enqueued, [])

    def test_completed_download_skips_search_and_keeps_sub(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows)
        db.downloads["START538"] = {
            "key": "START538",
            "number": "START-538",
            "state": "completed",
        }

        stats = s.check_once(force=True)
        self.assertEqual(stats["checked"], 0)
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(s._searcher.calls, [])
        self.assertEqual(len(db.list_auto_subs()), 1)
        self.assertEqual(db.list_auto_subs()[0]["auto_check"], 1)

        res = s.check_sub("3a05dfa50e3b4674")
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "downloaded")
        self.assertEqual(s._searcher.calls, [])

    def test_terminal_skip_does_not_consume_max_per_round(self):
        rows = [_row(2001, number="READY-001", free=True, seeders=788)]
        db = FakeDb(
            [_sub(), _sub(sid="ready", keyword="READY-001")],
            _rule(),
        )
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 1, "interval": 21600}
        db.downloads["START538"] = {
            "key": "START538",
            "number": "START-538",
            "state": "completed",
        }
        searcher = FakeSearcher(rows)
        q = FakeQueue()
        s = sub_scheduler.SubScheduler(db, searcher, q)

        stats = s.check_once()
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(stats["checked"], 1)
        self.assertEqual(searcher.calls, ["READY-001"])

    def test_media_in_library_skips_without_downloads(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows)
        db.media_items["START538"] = {
            "item_key": "START538",
            "normalized_number": "START-538",
            "in_library": 1,
            "provider": "emby",
            "matched_by": "manual",
            "path": "",
        }

        res = s.check_sub("3a05dfa50e3b4674")
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "in_library")
        self.assertEqual(s._searcher.calls, [])

        # 缓存标记已不在库：恢复正常搜索
        db.media_items["START538"]["in_library"] = 0
        res2 = s.check_sub("3a05dfa50e3b4674")
        self.assertFalse(res2.get("skipped"))
        self.assertEqual(s._searcher.calls, ["START-538"])

    def test_active_states_skip_search_and_do_not_auto_enqueue(self):
        rows = [_row(1276476, free=True, seeders=788)]
        for state in ("queued", "pushing", "downloading", "paused"):
            with self.subTest(state=state):
                db, q, s = self._make(rows)
                db.downloads["START538"] = {
                    "key": "START538",
                    "number": "START-538",
                    "state": state,
                }
                res = s.check_sub("3a05dfa50e3b4674")
                self.assertTrue(res.get("skipped"))
                self.assertEqual(res.get("reason"), "active")
                self.assertEqual(s._searcher.calls, [])

                # 强制重检：可搜索但不自动入队，也不报新
                forced = s.check_sub("3a05dfa50e3b4674", force=True)
                self.assertFalse(forced.get("auto_queued"))
                self.assertEqual(forced.get("auto_reason"), "already_active")
                self.assertEqual(q.enqueued, [])

    def test_failed_states_can_retry_after_cooldown(self):
        rows = [_row(1276476, free=True, seeders=788)]
        for state in ("failed", "error", "cancelled", "deleted"):
            with self.subTest(state=state):
                db, q, s = self._make(rows)
                db.downloads["START538"] = {
                    "key": "START538",
                    "number": "START-538",
                    "state": state,
                    "next_try_at": "",
                }
                res = s.check_sub("3a05dfa50e3b4674")
                self.assertEqual(len(q.enqueued), 1)
                self.assertTrue(res.get("auto_queued"))

                # 冷却未到期：不重复入队
                db2, q2, s2 = self._make(rows)
                future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
                db2.downloads["START538"] = {
                    "key": "START538",
                    "number": "START-538",
                    "state": state,
                    "next_try_at": future,
                }
                res2 = s2.check_sub("3a05dfa50e3b4674")
                self.assertFalse(res2.get("auto_queued"))
                self.assertEqual(res2.get("auto_reason"), "retry_cooldown")
                self.assertEqual(q2.enqueued, [])

    def test_failed_retry_respects_max_per_day(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows, rule=_rule(maxPerDay=1))
        db.downloads["START538"] = {
            "key": "START538",
            "number": "START-538",
            "state": "failed",
            "next_try_at": "",
        }
        today = datetime.now().strftime("%Y-%m-%d")
        db.kv_set("sub_auto_state", {"date": today, "count": 1})

        res = s.check_sub("3a05dfa50e3b4674")
        self.assertFalse(res.get("auto_queued"))
        self.assertEqual(res.get("auto_reason"), "maxPerDay")
        self.assertEqual(q.enqueued, [])

    def test_new_hit_on_terminal_sub_is_filtered_but_recorded(self):
        rows = [_row(2002, number="START-538", free=True, seeders=788)]
        db, q, s = self._make(rows)
        sid = "3a05dfa50e3b4674"
        db.subs[sid]["check_count"] = 1
        db.media_items["START538"] = {
            "item_key": "START538",
            "normalized_number": "START-538",
            "in_library": 1,
            "provider": "emby",
            "matched_by": "manual",
            "path": "",
        }

        res = s.check_sub(sid, force=True)
        self.assertFalse(res.get("skipped"))
        self.assertEqual(res.get("new"), [])
        self.assertEqual(res.get("new_ids"), [])
        self.assertEqual(res.get("snapshot"), 1)
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["ids"], ["2:2002"])
        self.assertEqual(payload["items"][0]["torrent_id"], "2002")
        self.assertEqual(db.subs[sid]["new_count"], 0)
        self.assertEqual(q.enqueued, [])

        # 下一轮不再重复判新
        res2 = s.check_sub(sid, force=True)
        self.assertEqual(res2.get("new"), [])

    def test_first_check_still_returns_empty_new_for_terminal(self):
        rows = [_row(2003, number="START-538", free=True, seeders=788)]
        db, q, s = self._make(rows)
        sid = "3a05dfa50e3b4674"
        db.media_items["START538"] = {
            "item_key": "START538",
            "normalized_number": "START-538",
            "in_library": 1,
            "provider": "emby",
            "matched_by": "manual",
            "path": "",
        }

        res = s.check_sub(sid, force=True)
        self.assertTrue(res.get("first"))
        self.assertEqual(res.get("new"), [])
        self.assertEqual(res.get("new_ids"), [])
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["ids"], ["2:2003"])

    def test_remember_auto_queued_keeps_latest_200(self):
        db, q, s = self._make([_row(1, free=True, seeders=10)])
        sid = "sub-limit"
        for i in range(205):
            s._remember_auto_queued(sid, f"tok-{i}")
        vals = db.kv_get("sub_auto_queued")[sid]
        self.assertEqual(len(vals), 200)
        self.assertEqual(vals[0], "tok-5")
        self.assertEqual(vals[-1], "tok-204")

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


    def test_check_once_does_not_block_manual_check_of_other_sub(self):
        rows = [_row(1276476, number="OTHER-001", free=True, seeders=50)]
        db = FakeDb(
            [_sub(sid="slow", keyword="SLOW-001"),
             _sub(sid="fast", keyword="FAST-001")],
            _rule(trigger="notify"),
        )
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 5, "interval": 21600}
        searcher = BlockingSearcher(rows, "SLOW-001")
        s = sub_scheduler.SubScheduler(db, searcher, FakeQueue())

        t1 = threading.Thread(
            target=s.check_once, kwargs={"force": True}, daemon=True
        )
        t1.start()
        self.assertTrue(searcher.started.wait(2))

        result = []
        t2 = threading.Thread(
            target=lambda: result.append(s.check_sub("fast")), daemon=True
        )
        t2.start()
        t2.join(2)
        self.assertFalse(t2.is_alive(), "手动检查被定时轮次的长搜索阻塞了")
        self.assertTrue(result and result[0].get("ok"))
        self.assertIn("FAST-001", searcher.calls)

        searcher.release.set()
        t1.join(3)
        self.assertFalse(t1.is_alive())

    def test_same_sub_concurrent_checks_share_single_search(self):
        rows = [_row(1276476, free=True, seeders=50)]
        db = FakeDb([_sub()], _rule())
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 5, "interval": 21600}
        searcher = BlockingSearcher(rows, "START-538")
        q = FakeQueue()
        s = sub_scheduler.SubScheduler(db, searcher, q)
        sid = "3a05dfa50e3b4674"
        out1, out2 = [], []

        t1 = threading.Thread(
            target=lambda: out1.append(s.check_once(force=True)), daemon=True
        )
        t1.start()
        self.assertTrue(searcher.started.wait(2))

        t2 = threading.Thread(
            target=lambda: out2.append(s.check_sub(sid)), daemon=True
        )
        t2.start()
        time.sleep(0.05)
        t2.join(0.2)
        self.assertTrue(t2.is_alive(), "同一订阅并发调用应等待 singleflight 结果")
        # 此时搜索已开始但被 BlockingSearcher 阻塞，calls 尚未记录；只验证 t2 在等待
        self.assertTrue(searcher.started.is_set())

        searcher.release.set()
        t1.join(3)
        t2.join(3)
        self.assertEqual(searcher.calls, ["START-538"])
        self.assertEqual(len(q.enqueued), 1)
        self.assertTrue(out1 and out2)

    def test_failed_sub_backoff_skips_round_and_gives_turn_to_others(self):
        db = FakeDb(
            [_sub(sid="bad", keyword="BAD-001"),
             _sub(sid="good", keyword="GOOD-001")],
            _rule(minIntervalMin=0, trigger="notify"),
        )
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 1, "interval": 21600}
        ok_payload = {"ok": True, "items": [], "total": 0, "messages": []}
        searcher = MappedSearcher({
            "BAD-001": {
                "ok": False, "error": "站点异常",
                "items": [], "total": 0, "messages": [],
            },
            "GOOD-001": ok_payload,
        })
        s = sub_scheduler.SubScheduler(db, searcher, FakeQueue())

        stats1 = s.check_once()
        self.assertEqual(stats1["errors"], 1)
        self.assertEqual(searcher.calls, ["BAD-001"])
        meta = json.loads(db.subs["bad"]["payload_json"])["meta"]
        self.assertEqual(meta["fail_count"], 1)
        self.assertEqual(meta["last_error"], "站点异常")
        self.assertTrue(meta["last_attempt"])
        delta = (
            datetime.fromisoformat(meta["next_attempt_at"])
            - datetime.now(timezone.utc)
        ).total_seconds()
        self.assertGreater(delta, 500)
        self.assertLessEqual(delta, 610)

        # 退避未到期：跳过失败订阅，不占 max_per_round 名额，轮到后续订阅
        searcher.calls.clear()
        stats2 = s.check_once()
        self.assertEqual(stats2["backoff_skipped"], 1)
        self.assertEqual(stats2["errors"], 0)
        self.assertEqual(stats2["checked"], 1)
        self.assertEqual(searcher.calls, ["GOOD-001"])

        # force 忽略退避，再次失败后退避翻倍（20 分钟）
        searcher.calls.clear()
        stats3 = s.check_once(force=True)
        self.assertIn("BAD-001", searcher.calls)
        self.assertEqual(stats3["errors"], 1)
        meta2 = json.loads(db.subs["bad"]["payload_json"])["meta"]
        self.assertEqual(meta2["fail_count"], 2)
        delta2 = (
            datetime.fromisoformat(meta2["next_attempt_at"])
            - datetime.now(timezone.utc)
        ).total_seconds()
        self.assertGreater(delta2, 1100)
        self.assertLessEqual(delta2, 1210)

    def test_search_exception_records_failure_and_counts_error(self):
        db = FakeDb([_sub()], _rule(minIntervalMin=0, trigger="notify"))
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 5, "interval": 21600}
        searcher = MappedSearcher({"START-538": RuntimeError("boom")})
        s = sub_scheduler.SubScheduler(db, searcher, FakeQueue())

        stats = s.check_once(force=True)
        self.assertEqual(stats["errors"], 1)
        meta = json.loads(db.subs["3a05dfa50e3b4674"]["payload_json"])["meta"]
        self.assertEqual(meta["fail_count"], 1)
        self.assertIn("boom", meta["last_error"])
        self.assertTrue(meta["next_attempt_at"])

    def test_interval_skipped_does_not_consume_max_per_round(self):
        recent = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        sub_recent = _sub(sid="recent", keyword="REC-001")
        sub_recent["last_check"] = recent
        db = FakeDb(
            [sub_recent, _sub(sid="new", keyword="NEW-001")],
            _rule(minIntervalMin=60, trigger="notify"),
        )
        db.kv["sub_conf"] = {"enabled": True, "max_per_round": 1, "interval": 21600}
        ok_payload = {"ok": True, "items": [], "total": 0, "messages": []}
        searcher = MappedSearcher({
            "REC-001": ok_payload,
            "NEW-001": ok_payload,
        })
        s = sub_scheduler.SubScheduler(db, searcher, FakeQueue())

        stats = s.check_once()
        self.assertEqual(stats["interval_skipped"], 1)
        self.assertEqual(stats["checked"], 1)
        self.assertEqual(searcher.calls, ["NEW-001"])

    def test_legacy_bare_ids_migrate_without_reporting_new(self):
        rows = [_row(2002, number="START-538", site_id="2", free=True, seeders=50)]
        for legacy in (["2002"], {"ids": ["2002"], "items": []}):
            with self.subTest(legacy=legacy):
                db, q, s = self._make(rows, rule=_rule(trigger="notify"))
                sid = "3a05dfa50e3b4674"
                db.subs[sid]["check_count"] = 1
                db.subs[sid]["payload_json"] = json.dumps(legacy)

                res = s.check_sub(sid, force=True)
                self.assertEqual(res.get("new"), [])
                self.assertEqual(res.get("new_ids"), [])
                self.assertEqual(db.subs[sid]["new_count"], 0)
                payload = json.loads(db.subs[sid]["payload_json"])
                self.assertEqual(payload["ids"], ["2:2002"])
                self.assertEqual(payload["meta"]["first_check_done"], 1)

    def test_seed_token_includes_site_id(self):
        rows = [
            _row(1, number="START-538", site_id="2", free=True, seeders=50),
            _row(1, number="START-538", site_id="3", free=True, seeders=50),
        ]
        db, q, s = self._make(rows, rule=_rule(trigger="notify"))
        sid = "3a05dfa50e3b4674"
        s.check_sub(sid)
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["ids"], ["2:1", "3:1"])

    def test_ids_baseline_capped_independently_of_snapshot(self):
        rows = [
            _row(i, number="START-538", site_id="2", free=True, seeders=50)
            for i in range(1, 6)
        ]
        db, q, s = self._make(rows, rule=_rule(trigger="notify"))
        sid = "3a05dfa50e3b4674"
        with mock.patch.object(sub_scheduler, "MAX_SNAPSHOT_IDS", 3):
            s.check_sub(sid)
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["ids"], ["2:3", "2:4", "2:5"])
        self.assertEqual(len(payload["items"]), 5)

    def test_first_check_writes_first_check_done(self):
        rows = [_row(2004, number="START-538", free=True, seeders=50)]
        db, q, s = self._make(rows, rule=_rule(trigger="notify"))
        sid = "3a05dfa50e3b4674"

        res = s.check_sub(sid)
        self.assertTrue(res.get("first"))
        self.assertEqual(res.get("new"), [])
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["meta"]["first_check_done"], 1)
        self.assertEqual(db.subs[sid]["check_count"], 1)

    def test_empty_first_round_then_hits_are_not_first(self):
        db, q, s = self._make([], rule=_rule(trigger="notify"))
        sid = "3a05dfa50e3b4674"

        res1 = s.check_sub(sid)
        self.assertTrue(res1.get("first"))
        self.assertEqual(res1.get("new"), [])
        self.assertEqual(db.subs[sid]["check_count"], 1)
        payload = json.loads(db.subs[sid]["payload_json"])
        self.assertEqual(payload["meta"]["first_check_done"], 1)

        s._searcher.rows = [_row(101, number="START-538", free=True, seeders=50)]
        res2 = s.check_sub(sid)
        self.assertFalse(res2.get("first"))
        self.assertEqual(res2.get("new_ids"), ["2:101"])
        self.assertEqual(db.subs[sid]["new_count"], 1)

    def test_touch_sub_failure_returns_error_and_counts_error(self):
        rows = [_row(1276476, free=True, seeders=50)]
        db, q, s = self._make(rows)
        sid = "3a05dfa50e3b4674"
        db.fail_touch = True

        res = s.check_sub(sid)
        self.assertFalse(res.get("ok"))
        self.assertIn("保存订阅结果失败", res.get("error"))
        self.assertEqual(q.enqueued, [])
        self.assertEqual(s.status()["last_result"]["errors"], 1)
        self.assertEqual(db.subs[sid].get("check_count", 0), 0)

        stats = s.check_once(force=True)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["checked"], 0)
        self.assertEqual(q.enqueued, [])

        db.fail_touch = False
        res2 = s.check_sub(sid)
        self.assertTrue(res2.get("ok"))
        self.assertTrue(res2.get("first"))


class FakeQB:
    def __init__(self, items=None, err=""):
        self.items = list(items or [])
        self.err = err
        self.calls = []

    def torrents_info(self, category="", limit=100):
        self.calls.append({"category": category, "limit": limit})
        if isinstance(self.err, Exception):
            raise self.err
        if self.err:
            return [], self.err
        return list(self.items), ""


class FakeDownloader:
    def __init__(self, qb=None, err="", raise_exc=None):
        self.qb = qb
        self.err = err
        self.raise_exc = raise_exc
        self.calls = 0

    def _get_qb(self):
        self.calls += 1
        if self.raise_exc:
            raise self.raise_exc
        if self.err:
            return None, self.err
        return self.qb, ""


class CaptureDb:
    """只记录 execute，用于验证 push_queue 写入的列与参数。"""

    def __init__(self, exist=None):
        self.exist = exist
        self.executed = []

    def query_one(self, sql, params=()):
        return dict(self.exist) if self.exist else None

    def execute(self, sql, params=()):
        self.executed.append((" ".join(str(sql).split()), tuple(params)))
        return 1


class SubChain14And15Tests(unittest.TestCase):
    sid = "3a05dfa50e3b4674"

    def _make_qb(self, items=None, *, err="", get_err="", raise_exc=None, keyword="SSIS-334"):
        db = FakeDb([_sub(sid=self.sid, keyword=keyword)], _rule())
        q = FakeQueue()
        q.downloader = FakeDownloader(
            FakeQB(items, err=err), err=get_err, raise_exc=raise_exc
        )
        s = sub_scheduler.SubScheduler(db, FakeSearcher([]), q)
        return db, q, s

    def _make(self, rows, *, rule=None):
        """第 15 条用：不接 downloader（不触发 qB 手动种子识别）。"""
        db = FakeDb([_sub(sid=self.sid)], rule or _rule())
        q = FakeQueue()
        s = sub_scheduler.SubScheduler(db, FakeSearcher(rows), q)
        return db, q, s

    # ---- 15: sub_id 写入 / 精确匹配 / 兜底 / 兼容 ----

    def test_auto_download_enqueue_writes_sub_id(self):
        rows = [_row(1276476, free=True, seeders=788)]
        db, q, s = self._make(rows)
        res = s.check_once(force=True)
        self.assertEqual(res["auto_queued"], 1)
        self.assertEqual(len(q.enqueued), 1)
        self.assertEqual(q.enqueued[0]["source"], "sub")
        self.assertEqual(q.enqueued[0]["sub_id"], self.sid)

    def test_push_queue_enqueue_inserts_sub_id(self):
        cap = CaptureDb()
        pq = push_queue.PushQueue(cap, None)
        res = pq.enqueue(
            number="START-538", title="START-538", site_id="2",
            torrent_id="1", source="sub", sub_id=self.sid,
        )
        self.assertTrue(res.get("ok"))
        sql, params = cap.executed[-1]
        self.assertIn("sub_id", sql)
        self.assertIn(self.sid, params)

    def test_push_queue_reactivate_writes_sub_id_when_given(self):
        cap = CaptureDb(exist={"key": "START538", "state": "deleted", "attempts": 3})
        pq = push_queue.PushQueue(cap, None)
        res = pq.enqueue(
            number="START-538", title="START-538", site_id="2",
            torrent_id="1", source="sub", sub_id=self.sid,
        )
        self.assertTrue(res.get("reactivated"))
        sql, params = cap.executed[-1]
        self.assertIn("sub_id", sql)
        self.assertIn(self.sid, params)

    def test_push_queue_reactivate_keeps_old_sub_id_when_empty(self):
        cap = CaptureDb(exist={"key": "START538", "state": "error", "attempts": 1})
        pq = push_queue.PushQueue(cap, None)
        pq.enqueue(
            number="START-538", title="START-538", site_id="2",
            torrent_id="1", source="manual", sub_id="",
        )
        sql, params = cap.executed[-1]
        self.assertIn("CASE WHEN ?<>'' THEN ? ELSE sub_id END", sql)
        self.assertIn("", params)

    def test_matching_sub_id_done_skips_subscription(self):
        rows = [_row(101, number="START-538", free=True, seeders=50)]
        db, q, s = self._make(rows)
        db.downloads["START538"] = {
            "key": "START538", "number": "START-538",
            "state": "completed", "sub_id": self.sid,
        }
        terminal = s._terminal_numbers()
        self.assertIn("START538", terminal["sub_done"][self.sid])
        res = s.check_sub(self.sid)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "downloaded")
        self.assertEqual(q.enqueued, [])

    def test_legacy_empty_sub_id_falls_back_to_number(self):
        rows = [_row(101, number="START-538", free=True, seeders=50)]
        db, q, s = self._make(rows)
        db.downloads["START538"] = {
            "key": "START538", "number": "START-538",
            "state": "completed", "sub_id": "",
        }
        terminal = s._terminal_numbers()
        self.assertNotIn(self.sid, terminal["sub_done"])
        res = s.check_sub(self.sid)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "downloaded")
        self.assertEqual(q.enqueued, [])

    def test_other_sub_id_still_falls_back_to_number(self):
        rows = [_row(101, number="START-538", free=True, seeders=50)]
        db, q, s = self._make(rows)
        db.downloads["START538"] = {
            "key": "START538", "number": "START-538",
            "state": "completed", "sub_id": "another-sub",
        }
        terminal = s._terminal_numbers()
        self.assertIn("START538", terminal["sub_done"]["another-sub"])
        self.assertNotIn(self.sid, terminal["sub_done"])
        res = s.check_sub(self.sid)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "downloaded")
        self.assertEqual(q.enqueued, [])

    def test_matching_sub_id_active_is_active(self):
        rows = [_row(101, number="START-538", free=True, seeders=50)]
        db, q, s = self._make(rows)
        db.downloads["START538"] = {
            "key": "START538", "number": "START-538",
            "state": "downloading", "sub_id": self.sid,
        }
        terminal = s._terminal_numbers()
        self.assertIn("START538", terminal["sub_active"][self.sid])
        res = s.check_sub(self.sid)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "active")

    def test_sub_id_add_column_migration_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            raw = sqlite3.connect(str(path))
            raw.row_factory = sqlite3.Row  # 生产连接也用 Row，_migrate 按 r["name"] 访问
            raw.execute(
                "CREATE TABLE downloads (key TEXT PRIMARY KEY, number TEXT, "
                "title TEXT, state TEXT, source TEXT)"
            )
            raw.execute(
                "INSERT INTO downloads (key, number, title, state, source) "
                "VALUES ('START538','START-538','START-538','completed','sub')"
            )
            raw.commit()
            db_conn.Database._migrate(raw)
            db_conn.Database._migrate(raw)  # 第二次执行应幂等无异常
            cols = {r[1] for r in raw.execute("PRAGMA table_info(downloads)").fetchall()}
            self.assertIn("sub_id", cols)
            row = raw.execute("SELECT sub_id FROM downloads WHERE key='START538'").fetchone()
            self.assertEqual(row[0], "")
            raw.close()

    # ---- 14: qB 手动种子识别 ----

    def test_qb_manual_clear_number_counts_as_downloaded(self):
        items = [
            {"name": "SSIS-334 [1080p] 中文字幕.mkv", "state": "uploading"},
        ]
        db, q, s = self._make_qb(items)
        terminal = s._terminal_numbers()
        self.assertIn("SSIS334", terminal["done"])
        self.assertEqual(terminal["reason"]["SSIS334"], "downloaded")
        res = s.check_sub(self.sid)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "downloaded")

    def test_qb_manual_downloading_state_counts_as_done_signal(self):
        items = [{"name": "SSIS-334.mp4", "state": "downloading"}]
        db, q, s = self._make_qb(items)
        terminal = s._terminal_numbers()
        self.assertIn("SSIS334", terminal["done"])
        self.assertNotEqual(terminal["reason"].get("SSIS334"), "in_library")

    def test_qb_ambiguous_or_generic_titles_skipped(self):
        items = [
            {"name": "xxx-2026.mp4", "state": "uploading"},
            {"name": "Some Movie 1080p.mkv", "state": "uploading"},
            {"name": "112626-001.mp4", "state": "uploading"},
            {"name": "", "state": "uploading"},
        ]
        db, q, s = self._make_qb(items)
        terminal = s._terminal_numbers()
        self.assertEqual(terminal["done"], set())
        self.assertEqual(terminal["active"], set())

    def test_qb_unsafe_states_skipped(self):
        items = [
            {"name": "SSIS-334.mp4", "state": "pausedUP"},
            {"name": "IPX-580.mp4", "state": "stoppedUP"},
            {"name": "ABP-123.mp4", "state": "error"},
            {"name": "ABW-123.mp4", "state": "missingFiles"},
            {"name": "MIDE-123.mp4", "state": "unknown_state"},
        ]
        db, q, s = self._make_qb(items)
        terminal = s._terminal_numbers()
        self.assertEqual(terminal["done"], set())

    def test_qb_unavailable_degrades_silently(self):
        cases = [
            {"get_err": "没有配置 qBittorrent"},
            {"err": "timeout"},
            {"raise_exc": RuntimeError("network down")},
        ]
        for kwargs in cases:
            with self.subTest(**kwargs):
                db, q, s = self._make_qb([{"name": "SSIS-334.mp4", "state": "uploading"}], **kwargs)
                terminal = s._terminal_numbers()
                self.assertEqual(terminal["done"], set())
                self.assertEqual(terminal["active"], set())
        # torrents_info 本身抛异常时也不冒泡
        db = FakeDb([_sub(sid=self.sid, keyword="SSIS-334")], _rule())
        q = FakeQueue()
        q.downloader = FakeDownloader(FakeQB(err=RuntimeError("boom")))
        s = sub_scheduler.SubScheduler(db, FakeSearcher([]), q)
        self.assertEqual(s._terminal_numbers()["done"], set())

    def test_no_push_queue_or_downloader_skips_qb(self):
        db = FakeDb([_sub(sid=self.sid, keyword="SSIS-334")], _rule())
        s_none = sub_scheduler.SubScheduler(db, FakeSearcher([]), None)
        self.assertEqual(s_none._terminal_numbers()["done"], set())
        s_plain = sub_scheduler.SubScheduler(db, FakeSearcher([]), FakeQueue())
        self.assertEqual(s_plain._terminal_numbers()["done"], set())

    def test_qb_manual_done_is_not_in_library(self):
        items = [{"name": "START-538.mkv", "state": "stalledUP"}]
        db, q, s = self._make_qb(items, keyword="START-538")
        terminal = s._terminal_numbers()
        self.assertEqual(terminal["reason"].get("START538"), "downloaded")
        self.assertEqual(s._terminal_reason("START-538", terminal), "downloaded")


if __name__ == "__main__":
    unittest.main()
