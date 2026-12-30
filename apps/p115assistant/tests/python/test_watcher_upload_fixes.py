"""监听静默失效修复与上传链路加固的回归测试。"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "fnos", "app", "server"))

import client as client_mod
import server_misc as misc_mod
import server_watchers as watchers_mod
import store as store_mod
import upload_incremental as inc_mod


class MappingErrorVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p115-watch-")
        self.addCleanup(self.tmp.cleanup)
        self.server = mock.MagicMock()
        self.server.store._dir = self.tmp.name
        self.server.store.getConfig.return_value = {
            "upload_mappings": [{"id": "m1", "name": "媒体库", "source": "/vol1/1000/媒体库/link", "target_cid": "123"}]
        }
        self.watcher = watchers_mod.FileWatcher(self.server)

    def test_authorized_path_rejection_is_logged_and_exposed(self):
        self.server._authorizedLocalPath.return_value = (None, "目录不在白名单")
        mapping = {"id": "m1", "name": "媒体库", "source": "/vol1/1000/媒体库/link", "target_cid": "123"}
        with mock.patch.object(self.watcher, "_scheduleNext"):
            import asyncio
            asyncio.run(self.watcher._scanMapping(mapping, {}))
        status = self.watcher.status()
        self.assertEqual(status["mapping_errors"][0]["error"], "目录不在白名单")
        self.assertTrue(status["last_error"])
        self.server.recordLog.assert_called()
        self.assertIn("无法监听", self.server.recordLog.call_args[0][0])

    def test_error_clears_after_successful_scan(self):
        mapping = {"id": "m1", "name": "媒体库", "source": self.tmp.name, "target_cid": "123"}
        self.server._authorizedLocalPath.return_value = (None, "目录不在白名单")
        with mock.patch.object(self.watcher, "_scheduleNext"):
            import asyncio
            asyncio.run(self.watcher._scanMapping(mapping, {}))
        self.assertTrue(self.watcher.status()["mapping_errors"])
        self.server._authorizedLocalPath.return_value = (self.tmp.name, "")
        with mock.patch.object(self.watcher, "_scheduleNext"):
            import asyncio
            asyncio.run(self.watcher._scanMapping(mapping, {}))
        self.assertEqual(self.watcher.status()["mapping_errors"], [])
        self.assertTrue(self.watcher.status()["mappings"][0]["baseline_only"])

    def test_confirm_baseline_clears_hint(self):
        self.watcher._state["m1"] = {"active": True, "baseline_only": True, "baseline_count": 5}
        self.watcher.confirmBaseline(["m1"])
        self.assertFalse(self.watcher._state["m1"]["baseline_only"])


class UploadWorkerDedupTests(unittest.TestCase):
    def test_duplicate_scope_not_enqueued(self):
        calls = []
        worker = watchers_mod.UploadWorker(lambda scope: calls.append(scope))
        with mock.patch.object(worker, "_schedule_drain"):
            self.assertTrue(worker.submit("m1"))
            self.assertFalse(worker.submit("m1"))
            self.assertEqual(len(worker._queue), 1)
            self.assertEqual(calls, [])

    def test_different_scopes_both_enqueued(self):
        worker = watchers_mod.UploadWorker(lambda scope: None)
        with mock.patch.object(worker, "_schedule_drain"):
            self.assertTrue(worker.submit("m1"))
            self.assertTrue(worker.submit("m2"))
            self.assertEqual(len(worker._queue), 2)


class UploadDirtyPruneTests(unittest.TestCase):
    def test_missing_orphans_removed(self):
        with tempfile.TemporaryDirectory(prefix="p115-dirty-") as d:
            alive = os.path.join(d, "alive.mp4")
            dead = os.path.join(d, "dead.mp4")
            open(alive, "wb").close()
            dirty = inc_mod.UploadDirty({"dataDir": d})
            dirty.add(alive, {"mappingId": "m1", "reason": "watch"})
            dirty.add(dead, {"mappingId": "m1", "reason": "watch"})
            removed = dirty.prune_missing()
            self.assertEqual(removed, [dead])
            self.assertEqual(list(dirty._load()["files"].keys()), [alive])


class StoreUnknownKeysTests(unittest.TestCase):
    def test_save_config_preserves_unknown_keys_and_drop_works(self):
        with tempfile.TemporaryDirectory(prefix="p115-store-") as d:
            s = store_mod.Store(d)
            s.save_config({"enabled": True, "legacy_watch_key": {"keep": 1}})
            s.drop_config_keys(["legacy_watch_key"])
            raw = s._read_json(store_mod.CONFIG_KEY)
            self.assertNotIn("legacy_watch_key", raw)
            self.assertTrue(raw.get("enabled"))


class UploadTimeoutTests(unittest.TestCase):
    def test_upload_timeout_and_retryable_errors(self):
        c = client_mod.U115Client.__new__(client_mod.U115Client)
        c.upload_request_timeout = 120.0
        c.upload_part_retry_delay = 1.0
        self.assertEqual(c._upload_timeout_ms(), 120000)
        self.assertTrue(c._is_upload_retryable_error(client_mod.RequestTimeoutError("timeout")))
        err = Exception("429")
        err.status = 429
        self.assertTrue(c._is_upload_retryable_error(err))
        self.assertFalse(c._is_upload_retryable_error(client_mod.U115AccessLimitError("limit")))


class UploadOnceRequiredParamsTests(unittest.TestCase):
    def setUp(self):
        self.srv = mock.MagicMock()
        self.srv.store.getConfig.return_value = {"enabled": True}
        self.srv._authorizedLocalPath.return_value = ("/vol1/1000/媒体库/link", "")

    def test_empty_payload_rejected_without_default_source(self):
        res = misc_mod.MiscMixin.uploadOnce(self.srv, {})
        self.assertFalse(res["success"])
        self.assertIn("source", res["message"])
        self.srv._authorizedLocalPath.assert_not_called()
        self.srv._uploadWorker.submit.assert_not_called()

    def test_missing_target_cid_rejected(self):
        res = misc_mod.MiscMixin.uploadOnce(self.srv, {"source": "/vol1/1000/媒体库/link"})
        self.assertFalse(res["success"])
        self.assertIn("target_cid", res["message"])
        self.srv._uploadWorker.submit.assert_not_called()

    def test_explicit_source_and_cid_queued(self):
        res = misc_mod.MiscMixin.uploadOnce(
            self.srv, {"source": "/vol1/1000/媒体库/link", "target_cid": "0"}
        )
        self.assertTrue(res["success"])
        self.assertEqual(self.srv._uploadWorker.submit.call_args[0][0]["mapping"]["target_cid"], "0")


if __name__ == "__main__":
    unittest.main()
