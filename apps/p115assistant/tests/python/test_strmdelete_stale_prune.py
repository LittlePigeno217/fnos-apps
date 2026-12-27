"""联动删网盘：人工已处理完的过期待处理墓碑自动清退。"""
import asyncio
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "fnos", "app", "server"))

import server_strmdelete  # noqa: E402


class FakeClient:
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    async def getDownloadUrl(self, pickcode):
        self.calls.append(pickcode)
        behavior = self.behavior
        if isinstance(behavior, Exception):
            raise behavior
        return behavior


class FakeServer:
    def __init__(self, client, ledger=None):
        self._client = client
        self._ledger = ledger
        self._strmDeleteStatusCache = None
        self.logs = []

    def _intents(self):
        return self._ledger

    def _getClient(self):
        return self._client

    def recordLog(self, msg, level="INFO", tag=""):
        self.logs.append((msg, level, tag))

    def _getStrmRecords(self):
        return {}


class FakeLedger:
    def __init__(self, pending=None):
        self.pending = list(pending or [])
        self.marked = []

    def list(self, filter=None):
        return list(self.pending)

    def mark(self, key, state, extra=None):
        self.marked.append((key, state))
        return True


class StubWatcher(server_strmdelete.StrmDeleteWatcher):
    def __init__(self, server, tombstones, ledger=None):
        self._server = server
        self._tombstones = tombstones
        self._snapshot = {}
        self.removed_entries = []
        self.removed_records = []
        if ledger is not None:
            self._server._ledger = ledger

    def _intents(self):
        return self._server._ledger

    def _tombstonePath(self):
        return ""

    def _saveTombstones(self):
        pass

    def _ensureSnapshot(self):
        return self._snapshot

    def _saveSnapshot(self):
        pass

    def _removeEntry(self, filePath):
        self.removed_entries.append(filePath)

    def _removeRecordByPath(self, filePath):
        self.removed_records.append(filePath)


class StalePendingConfirmPruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.missing = os.path.join(self.tmp.name, "missing.strm")
        self.existing = os.path.join(self.tmp.name, "exists.strm")
        with open(self.existing, "w", encoding="utf-8") as fh:
            fh.write("url")

    def tearDown(self):
        self.tmp.cleanup()

    def _tombstone(self, key, pickcode="pc1"):
        return {
            "path": key,
            "pickcode": pickcode,
            "state": "pending_confirm",
            "origin": "watch",
            "reason": "30s 内同目录失效数超过 50（熔断）",
        }

    def test_prunes_when_local_and_cloud_both_absent(self):
        client = FakeClient(RuntimeError("取链失败：文件不存在或已删除。"))
        server = FakeServer(client)
        tombstones = {self.missing: self._tombstone(self.missing)}
        watcher = StubWatcher(server, tombstones)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 1)
        self.assertEqual(tombstones, {})
        self.assertEqual(watcher.removed_entries, [self.missing])
        self.assertEqual(watcher.removed_records, [self.missing])
        self.assertTrue(server.logs)

    def test_keeps_on_network_error(self):
        client = FakeClient(RuntimeError("连接超时"))
        server = FakeServer(client)
        tombstones = {self.missing: self._tombstone(self.missing)}
        watcher = StubWatcher(server, tombstones)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 0)
        self.assertIn(self.missing, tombstones)
        self.assertEqual(watcher.removed_entries, [])

    def test_keeps_when_cloud_still_exists(self):
        client = FakeClient("https://example.invalid/play.m3u8")
        server = FakeServer(client)
        tombstones = {self.missing: self._tombstone(self.missing)}
        watcher = StubWatcher(server, tombstones)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 0)
        self.assertIn(self.missing, tombstones)

    def test_keeps_when_local_restored(self):
        client = FakeClient(RuntimeError("文件不存在或已删除"))
        server = FakeServer(client)
        tombstones = {self.existing: self._tombstone(self.existing)}
        watcher = StubWatcher(server, tombstones)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 0)
        self.assertIn(self.existing, tombstones)
        self.assertEqual(client.calls, [])


    def test_prunes_pending_ledger_intents_when_both_absent(self):
        client = FakeClient(RuntimeError("取链失败：文件不存在或已删除。"))
        ledger = FakeLedger([{"path": self.missing, "pickcode": "pc-ledger", "state": "pending"}])
        server = FakeServer(client, ledger)
        watcher = StubWatcher(server, {}, ledger)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 1)
        self.assertEqual(ledger.marked, [(self.missing, "absent")])

    def test_keeps_pending_ledger_on_network_error(self):
        client = FakeClient(RuntimeError("连接超时"))
        ledger = FakeLedger([{"path": self.missing, "pickcode": "pc-ledger", "state": "pending"}])
        server = FakeServer(client, ledger)
        watcher = StubWatcher(server, {}, ledger)
        n = asyncio.run(watcher._pruneStalePendingConfirm())
        self.assertEqual(n, 0)
        self.assertEqual(ledger.marked, [])

    def test_throttled_within_60s(self):
        client = FakeClient(RuntimeError("文件不存在或已删除"))
        server = FakeServer(client)
        tombstones = {
            self.missing: self._tombstone(self.missing, "pc1"),
            self.missing + ".2": self._tombstone(self.missing + ".2", "pc2"),
        }
        watcher = StubWatcher(server, tombstones)
        self.assertEqual(asyncio.run(watcher._pruneStalePendingConfirm()), 2)
        self.assertEqual(asyncio.run(watcher._pruneStalePendingConfirm()), 0)
        self.assertEqual(client.calls, ["pc1", "pc2"])


if __name__ == "__main__":
    unittest.main()
