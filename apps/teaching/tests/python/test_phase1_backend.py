"""Phase 1 回归：翻译缓存正确性、single-flight、配额、订阅事务与配置并发。"""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from _helpers import TempDirMixin
from test_title_translate_once import (
    _TranslateTestBase,
    _Resp,
    _chat_body,
    _mymemory_body,
)


class TranslatePhase1Tests(_TranslateTestBase):
    def test_tr01_cross_model_reuse_preserves_content_hash_and_marks_stale(self):
        llm_a = {"provider": "llm", "base_url": "http://127.0.0.1:3065/v1", "model": "model-a"}
        llm_b = {"provider": "llm", "base_url": "http://127.0.0.1:3065/v1", "model": "model-b"}

        def fake(req, timeout, proxy=""):
            return _Resp(_chat_body("模型A译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with self._patch_cfg(**llm_a):
                r1 = self.m.translate_title("SSIS-334 テスト一", number="SSIS-334")
            with self._patch_cfg(reuse_across_models=True, **llm_b):
                r2 = self.m.translate_title("SSIS-334 テスト二", number="SSIS-334")
                r3 = self.m.translate_title("SSIS-334 テスト二", number="SSIS-334")

        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertTrue(r2.get("stale"))
        self.assertTrue(r3["cached"])
        self.assertTrue(r3.get("stale"))
        fp1 = self.m.source_fingerprint(self.m.clean_source_for_translate("SSIS-334 テスト一"))
        fp2 = self.m.source_fingerprint(self.m.clean_source_for_translate("SSIS-334 テスト二"))
        self.assertNotEqual(fp1, fp2)
        row = self.db.query(
            "SELECT content_hash FROM translate WHERE cache_key = ?",
            (f"num|SSIS334|title|{self.m.PROMPT_VER}|model-b",),
        )
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["content_hash"], fp1)

    def test_tr02_batch_memo_ident_includes_source_fingerprint(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body(f"译{len(calls)}"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self.m.translate_batch([
                {"text": "SSIS-334 テスト一", "number": "SSIS-334", "field": "title", "use_cache": False},
                {"text": "SSIS-334 テスト二", "number": "SSIS-334", "field": "title", "use_cache": False},
            ])
        self.assertEqual(len(calls), 2)
        self.assertEqual([r["zh"] for r in results], ["译1", "译2"])

    def test_tr03_single_flight_key_includes_force(self):
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(req.full_url)
            time.sleep(0.15)
            return _Resp(_mymemory_body("并发译文"))

        barrier = threading.Barrier(2)

        def worker(force):
            barrier.wait()
            return self.m.translate_title(
                "SSIS-334 テスト題名", number="SSIS-334", force=force
            )

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with ThreadPoolExecutor(max_workers=2) as ex:
                results = list(ex.map(worker, [True, False]))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(r["ok"] for r in results))

    def test_tr03_follower_wait_timeout_returns_degraded(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []
        leader_out = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            entered.set()
            release.wait(5)
            return _Resp(_mymemory_body("慢译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake), \
                self._patch_cfg(timeout=1):
            t = threading.Thread(
                target=lambda: leader_out.append(
                    self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
                )
            )
            t.start()
            self.assertTrue(entered.wait(3))
            started = time.time()
            follower = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            elapsed = time.time() - started
            release.set()
            t.join(5)
        self.assertFalse(follower["ok"])
        self.assertIn("超时", follower["error"])
        self.assertLess(elapsed, 3.0)
        self.assertEqual(len(calls), 1)
        self.assertTrue(leader_out[0]["ok"])

    def test_tr04_reserve_rejects_insufficient_remaining_quota(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        today = self.m._usage_day()
        self.db.set_setting(
            "translate_usage",
            {"day": today, "chars": 4998, "buckets": {"": {"used": 4998, "exhausted": False}}},
        )
        cfg = self.m.get_config()
        email, reserved = self.m._pick_and_reserve(cfg, 10)
        self.assertIsNone(email)
        self.assertEqual(reserved, 0)
        self.assertEqual(self.db.get_setting("translate_usage")["buckets"][""]["used"], 4998)
        self.assertIn("额度", self.m.budget_precheck(cfg, 10))
        calls = []
        with mock.patch.object(self.m, "_open_url", side_effect=lambda *a, **k: calls.append(1)):
            res = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(res["ok"])
        self.assertIn("额度", res["error"])
        self.assertEqual(calls, [])
class DbTransactionPhase1Tests(TempDirMixin):
    def setUp(self):
        super().setUp()
        from backend.db.conn import Database

        self.db = Database(os.path.join(self.tmp, "teaching.db"))

    def test_add_update_sub_single_transaction_and_category(self):
        sub = self.db.add_sub("CAT-1", category="学习")
        self.assertIs(sub["existed"], False)
        self.assertEqual(sub["category"], "学习")
        self.assertIn("学习", self.db.get_categories())

        dup = self.db.add_sub("CAT-1", category="收藏")
        self.assertTrue(dup["existed"])
        self.assertEqual(dup["category"], "学习")

        updated = self.db.update_sub(sub["id"], note="备注", category="收藏")
        self.assertIsNotNone(updated)
        self.assertEqual(updated["note"], "备注")
        self.assertEqual(updated["category"], "收藏")
        self.assertIn("收藏", self.db.get_categories())
        self.assertIsNone(self.db.update_sub("missing-id", note="x"))

    def test_concurrent_touch_sub_does_not_lose_updates(self):
        sub = self.db.add_sub("CONC-1")
        barrier = threading.Barrier(8)
        errors = []

        def worker(i):
            try:
                barrier.wait(5)
                self.db.touch_sub(sub["id"], hits=1, meta={f"k{i}": i})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        row = self.db.query_one("SELECT hits, check_count, payload_json FROM sub WHERE id = ?", (sub["id"],))
        self.assertEqual(row["hits"], 8)
        self.assertEqual(row["check_count"], 8)
        payload = json.loads(row["payload_json"])
        self.assertEqual(set(payload["meta"]), {f"k{i}" for i in range(8)})


class ConfigStorePhase1Tests(TempDirMixin):
    def test_concurrent_update_is_serialized(self):
        import config_store

        store = config_store.ConfigStore(self.tmp)
        store.load()
        real_write = config_store.atomic_write_json
        state = {"active": 0, "peak": 0}
        mu = threading.Lock()

        def slow_write(path, data):
            with mu:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.02)
            try:
                real_write(path, data)
            finally:
                with mu:
                    state["active"] -= 1

        barrier = threading.Barrier(8)
        errors = []

        def worker():
            try:
                barrier.wait(5)
                store.update({})
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(config_store, "atomic_write_json", side_effect=slow_write):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(state["peak"], 1)
        with open(os.path.join(self.tmp, "config.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], 1)

    def test_put_config_runs_store_update_off_event_loop(self):
        import asyncio

        from fastapi.testclient import TestClient
        import config_store
        import main

        app = main.create_app(self.tmp, self.tmp)
        client = TestClient(app)
        with open(os.path.join(self.tmp, "auth_token"), encoding="utf-8") as fh:
            headers = {"Authorization": f"Bearer {fh.read().strip()}"}
        in_loop = []
        orig = config_store.ConfigStore.update

        def spy(self, patch):
            try:
                asyncio.get_running_loop()
                in_loop.append(True)
            except RuntimeError:
                in_loop.append(False)
            return orig(self, patch)

        with mock.patch.object(config_store.ConfigStore, "update", spy):
            resp = client.put("/api/config", headers=headers, json={})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(in_loop, [False])

