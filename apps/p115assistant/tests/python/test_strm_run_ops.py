"""STRM 同步/查账/反向删除/影子账本集成回归（重点断言迁移）。"""

import asyncio
import copy
import json
import os
import shutil
import tempfile
import time
import unittest

import _helpers  # noqa: F401
from server import Server
from store import Store
from records import IncrementalRecordStore
import shadow


def _tree_client(tree):
    class C:
        async def getDirList(self, cid):
            return copy.deepcopy(tree.get(str(cid), []))
        async def downloadFile(self, *a, **k):
            return True
        async def getItem(self, *a, **k):
            return None
    return C()


class StrmRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_incremental_and_full_generate_same_files(self):
        tree = {
            "root": [{"fid": "d1", "fc": "0", "fn": "电视剧", "uet": 100},
                     {"fid": "d2", "fc": "0", "fn": "电影", "uet": 200}],
            "d1": [{"fid": "d11", "fc": "0", "fn": "某剧", "uet": 100},
                   {"fid": "f1", "fc": "1", "fn": "某剧 - S01E01.mkv", "pc": "pc-f1", "size": 100, "uet": 110}],
            "d11": [{"fid": "f2", "fc": "1", "fn": "某剧 - S01E02.mkv", "pc": "pc-f2", "size": 200, "uet": 120}],
            "d2": [{"fid": "f3", "fc": "1", "fn": "电影A.mkv", "pc": "pc-f3", "size": 300, "uet": 210}],
        }

        async def run(mode):
            root = tempfile.mkdtemp(prefix="p115-p2-")
            out = os.path.join(root, "out")
            os.makedirs(out)
            store = Store(root)
            store.updateConfig({"upload_media_extensions": ".mkv", "strm_copy_sidecar": False})
            srv = Server(store)
            srv.recordLog = lambda *a, **k: None
            mapping = {"id": "m1", "name": "t", "source_cid": "root", "source_path": "/媒体库", "target_dir": out}
            await srv._runStrmMapping(_tree_client(tree), mapping, "root", out,
                                      "http://127.0.0.1:3667", False, {".mkv"}, None, {"mode": mode})
            files = []
            for dp, _, fs in os.walk(out):
                for f in fs:
                    if f.endswith(".strm"):
                        files.append(os.path.relpath(os.path.join(dp, f), out))
            return sorted(files), srv, store, out

        full, srv1, store1, out1 = await run("full")
        inc, srv2, store2, out2 = await run("incremental")
        self.assertEqual(full, inc)
        self.assertEqual(len(full), 3)
        self.assertIn("电视剧/某剧 - S01E01.strm", full)
        self.assertIn("电视剧/某剧/某剧 - S01E02.strm", full)
        self.assertIn("电影/电影A.strm", full)
        # 生成文件内容含签名 URL 与 pickcode
        sample = open(os.path.join(out1, "电影/电影A.strm"), encoding="utf-8").read()
        self.assertIn("/api/v1/plugin/P115LiteAssistant/redirect?", sample)
        self.assertIn("pickcode=pc-f3", sample)
        self.assertIn("expires=", sample)
        self.assertIn("sign=", sample)
        records = store1.getStrmRecords()
        self.assertEqual(len(records), 3)

    async def test_cleanup_guard_blocks_large_cleanup(self):
        root = tempfile.mkdtemp(prefix="p115-guardB-")
        out = os.path.join(root, "out")
        os.makedirs(out)
        store = Store(root)
        mapping = {"id": "m1", "name": "m1", "enabled": True, "source_cid": "1",
                   "source_name": "/Media", "target_dir": out}
        store.updateConfig({
            "strm_reverse_delete": False, "strm_mappings": [mapping],
            "strm_copy_sidecar": False, "upload_media_extensions": ".mkv,.mp4",
            "strm_base_url": "http://127.0.0.1:3667",
        })
        srv = Server(store)
        srv.recordLog = lambda *a, **k: None
        srv._getClient = lambda: _tree_client({"1": []})
        for i in range(20):
            f = os.path.join(out, f"s/{i}.strm")
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, "w").write("x")
            t = time.time() - 3600
            os.utime(f, (t, t))
        counts = await srv._runStrmMapping(srv._getClient(), mapping, "1", out,
                                           "http://127.0.0.1:3667", True, {".mkv"}, None, {})
        self.assertEqual(counts["removed"], 0)
        self.assertEqual(len(os.listdir(os.path.join(out, "s"))), 20)
        held = srv._cleanupGuardStatus()["mappings"]["m1"]["held"]
        self.assertEqual(held["count"], 20)
        self.assertEqual(held["reason"], "ratio")

    def test_sync_strm_identity(self):
        root = tempfile.mkdtemp()
        media = os.path.join(root, "media")
        os.makedirs(media)
        s = Store(root)
        srv = Server(s)
        srv.recordLog = lambda *a, **k: None
        strm = os.path.join(media, "剧集", "a.mkv.strm")

        def mk(mid, rel, p, name, pc):
            return {"mapping_id": mid, "mapping_name": "Strm通道", "rel": rel, "path": p,
                    "name": name, "size": 1000, "mtime": 0,
                    "cloud_path": "/媒体库/剧集/" + name, "cloud_dir": "/媒体库/剧集",
                    "source_cid": "100", "target_dir": "/tmp/media", "synced_at": 1,
                    "verify_state": "", "verify_at": 0, "pickcode": pc}

        s.saveStrmRecords({
            "m1:剧集/a.mkv.strm": mk("m1", "剧集/a.mkv.strm", strm, "a.mkv", "OLD"),
            "m2:剧集/a.mkv.strm": mk("m2", "剧集/a.mkv.strm", strm, "a.mkv", "OLD"),
            "m3:剧集/other.strm": mk("m3", "剧集/other.strm", strm.replace("a.mkv.strm", "other.strm"), "other.mkv", "KEEP"),
        })
        res = srv._syncStrmIdentityForPath(strm, {
            "pickcode": "NEW", "name": "a.mkv", "size": 2222,
            "cloud_dir": "/媒体库/剧集", "cloud_path": "/媒体库/剧集/a.mkv", "source_cid": "100",
        })
        self.assertEqual(res["updated"], 2)
        after = s.getStrmRecords()
        self.assertEqual(after["m1:剧集/a.mkv.strm"]["pickcode"], "NEW")
        self.assertEqual(after["m2:剧集/a.mkv.strm"]["pickcode"], "NEW")
        self.assertEqual(after["m3:剧集/other.strm"]["pickcode"], "KEEP")
        self.assertEqual(after["m1:剧集/a.mkv.strm"]["size"], 2222)
        self.assertEqual(srv._syncStrmIdentityForPath(strm, {"pickcode": ""}),
                         {"updated": 0, "reason": "no_pickcode"})
        srv._saveStrmRecords = lambda r: (_ for _ in ()).throw(RuntimeError("disk full"))
        res4 = srv._syncStrmIdentityForPath(strm, {"pickcode": "NEW2"})
        self.assertEqual(res4["updated"], 0)
        self.assertIn("disk full", res4["error"])


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    def _make(self, reverse=False, auto=False):
        d = tempfile.mkdtemp(prefix="p115-wino-")
        out = os.path.join(d, "out")
        os.makedirs(out)
        s = Store(d)
        s.updateConfig({
            "strm_reverse_delete": reverse, "strm_auto_delete": auto,
            "strm_auto_delete_migrated": True,
            "strm_mappings": [{"id": "m1", "name": "m1", "enabled": True, "source_cid": "1",
                               "source_name": "/Media", "target_dir": out}],
            "upload_media_extensions": ".mkv,.mp4", "strm_base_url": "http://127.0.0.1:3667",
        })
        srv = Server(s)
        srv.recordLog = lambda *a, **k: None
        srv._appendHistory = lambda *a, **k: None
        class F:
            async def deleteFile(self, *a):
                return True
            async def getDirList(self, *a):
                return []
        srv._getClient = lambda: F()
        return d, out, s, srv, srv._strmDeleteWatcher

    def _seed(self, srv, path, pc="pc1"):
        recs = srv._getStrmRecords()
        srv._upsertStrmRecord(recs, {
            "mapping_id": "m1", "mapping_name": "m1", "rel": os.path.basename(path), "path": path,
            "name": "a.mkv", "size": 100, "mtime": 1, "pickcode": pc,
            "cloud_path": "/Media/a.mkv", "cloud_dir": "/Media", "source_cid": "1",
            "target_dir": os.path.dirname(path), "synced_at": 1,
        })
        srv._saveStrmRecords(recs)

    def test_stale_watcher_events_dropped(self):
        d, out, s, srv, w = self._make()
        sub = os.path.join(out, "deepA")
        os.makedirs(sub)
        w._openWatcher(sub)
        info = w._watchTargets.get(sub)
        os.rename(sub, sub + ".old")
        w._onWatchEvent(sub, info, "rename", "a.strm")
        self.assertEqual(len(w._watchTimers), 0)
        # inode 重建
        sub2 = os.path.join(out, "deepB")
        os.makedirs(sub2)
        w._openWatcher(sub2)
        info2 = w._watchTargets.get(sub2)
        os.rename(sub2, sub2 + ".old")
        os.makedirs(sub2)
        w._onWatchEvent(sub2, info2, "rename", "b.strm")
        self.assertEqual(len(w._watchTimers), 0)
        w._closeWatcher(sub2, info2)
        w._openWatcher(sub2)
        info3 = w._watchTargets.get(sub2)
        w._onWatchEvent(sub2, info3, "rename", "b.strm")
        self.assertEqual(len(w._watchTimers), 1)
        w.stop()

    def test_deleted_strm_records_intent_and_tombstone(self):
        d, out, s, srv, w = self._make(reverse=False)
        target = os.path.join(out, "a.strm")
        self._seed(srv, target)
        w._openWatcher(out)
        info = w._watchTargets.get(out)
        w._onWatchEvent(out, info, "rename", "a.strm")
        self.assertEqual(len(w._watchTimers), 1)
        key = os.path.realpath(target) if os.path.exists(out) else target
        w._handleSettledPath(key)
        led = srv._intents()
        entries = led._load().get("entries", {})
        self.assertEqual(len(entries), 1)
        self.assertEqual(list(entries.values())[0]["source"], "watch")
        w.stop()

    async def test_auto_delete_identity_checks(self):
        d, out, s, srv, w = self._make(reverse=True, auto=True)
        deleted = []

        class C:
            async def getDirList(self, *a):
                return [{"n": "a.mkv", "fid": "F1", "s": 100, "pc": "PC-NEW"}]
            async def deleteFile(self, ids):
                deleted.extend(ids if isinstance(ids, (list, tuple)) else [ids])

        srv._getClient = lambda: C()
        entry = {"mapping_id": "m1", "name": "a.mkv", "rel": "a.mkv", "path": "/out/a.strm",
                 "cloud_dir": "/媒体库/t", "source_cid": "111", "source_path": "/媒体库/t",
                 "pickcode": "PC-NEW", "size": 100}
        map_cfg = [{"id": "m1", "name": "t", "source_cid": "111", "source_path": "/媒体库/t",
                    "target_dir": "/out", "enabled": True}]
        res = await w._deleteTrackedEntry("/out/a.strm", entry, {
            "strm_mappings": map_cfg, "upload_media_extensions": ".mkv"}, {})
        self.assertEqual(res, "deleted")
        self.assertEqual(deleted, ["F1"])
        entry2 = dict(entry, pickcode="PC-OLD")
        res2 = await w._deleteTrackedEntry("/out/a.strm", entry2, {
            "strm_mappings": map_cfg, "upload_media_extensions": ".mkv"}, {})
        self.assertEqual(res2, "identity_mismatch")
        self.assertEqual(len(deleted), 1)
        w.stop()


class ShadowIntegrationTests(unittest.TestCase):
    def test_shadow_fixture_replay(self):
        fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures", "sample-tree")
        if not os.path.isdir(fixture):
            self.skipTest("缺少 sample-tree 夹具")
        root = tempfile.mkdtemp(prefix="p115-shadow-")
        data_dir = os.path.join(root, "data")
        tree = os.path.join(root, "tree")
        os.makedirs(data_dir)
        shutil.copytree(fixture, tree)
        store = Store(data_dir)
        movie = os.path.join(tree, "movies", "Movie.A.2024", "Movie.A.2024.strm")
        show = os.path.join(tree, "shows", "S01", "E01.strm")
        broken = os.path.join(tree, "broken", "NoCoords.strm")
        degraded = os.path.join(tree, "movies", "Degraded.strm")
        open(degraded, "w").write("http://127.0.0.1:3667/redirect?file_name=Degraded.mkv")
        store.saveStrmRecords({
            "m1:Movie.A.2024.strm": {
                "mapping_id": "m1", "mapping_name": "Movies", "rel": "Movie.A.2024.strm", "path": movie,
                "name": "Movie.A.2024.mkv", "size": 100, "pickcode": "pcfixturea1",
                "cloud_dir": "/Movies", "cloud_path": "/Movies/Movie.A.2024.mkv", "source_cid": "c1",
                "target_dir": os.path.join(tree, "movies"), "synced_at": 1700000000,
            },
            "m1:shows/S01/E01.strm": {
                "mapping_id": "m1", "mapping_name": "Shows", "rel": "shows/S01/E01.strm", "path": show,
                "name": "E01.mkv", "size": 200, "pickcode": "pcfixturee1",
                "cloud_dir": "/Shows/S01", "cloud_path": "/Shows/S01/E01.mkv", "source_cid": "c2",
                "target_dir": os.path.join(tree, "shows"), "synced_at": 1700000001,
            },
            "m1:broken/NoCoords.strm": {
                "mapping_id": "m1", "mapping_name": "Broken", "rel": "broken/NoCoords.strm", "path": broken,
                "name": "", "size": 0, "pickcode": "", "cloud_path": "", "cloud_dir": "",
                "source_cid": "", "target_dir": os.path.join(tree, "broken"), "synced_at": 1700000002,
            },
            "m1:Degraded.strm": {
                "mapping_id": "m1", "mapping_name": "Movies", "rel": "Degraded.strm", "path": degraded,
                "name": "Degraded.mkv", "size": 300, "pickcode": "", "cloud_path": "/Movies/Degraded.mkv",
                "cloud_dir": "/Movies", "source_cid": "", "target_dir": os.path.join(tree, "movies"),
                "synced_at": 1700000003,
            },
        })
        uploads = IncrementalRecordStore({
            os.path.join(tree, "src", "Uploaded.mkv"): {
                "size": 10, "mtime_ns": "1", "target": "c9", "pickcode": "pcUploaded",
                "name": "Uploaded.mkv", "method": "upload", "uploaded_at": "2026-01-01T00:00:00",
            },
            os.path.join(tree, "src", "NoPick.mkv"): {
                "size": 11, "mtime_ns": "2", "target": "c9", "name": "NoPick.mkv",
                "uploaded_at": "2026-01-01T00:00:01",
            },
        })
        store.saveUploadRecords(uploads)
        tomb = os.path.join(tree, "gone", "Gone.strm")
        with open(os.path.join(store.dir, "strm_delete_tombstones.json"), "w", encoding="utf-8") as fh:
            json.dump({tomb: {
                "path": tomb, "mapping_id": "m1", "name": "Gone.mkv", "pickcode": "pcGone",
                "cloud_path": "/Gone/Gone.mkv", "cloud_dir": "/Gone", "state": "pending",
                "attempts": 0, "ts": 1700000004,
            }}, fh)
        snap = os.path.join(tree, "snap", "Unknown.strm")
        with open(os.path.join(store.dir, "strm_watch_snapshot.json"), "w", encoding="utf-8") as fh:
            json.dump({snap: {
                "path": snap, "mapping_id": "m1", "unresolved": True,
                "size": 1, "mtime": 1, "first_seen": 1700000005,
            }}, fh)
        os.unlink(show)
        report = shadow.runShadow({"store": store, "config": {"strm_shadow_max_items": 5000}})
        self.assertEqual(report["items_total"], 8)
        self.assertEqual(report["by_state"][shadow.STATES["SYNCED"]], 2)
        self.assertEqual(report["by_state"][shadow.STATES["CLOUD_ONLY"]], 2)
        self.assertEqual(report["by_state"][shadow.STATES["DELETE_INTENT"]], 1)
        self.assertEqual(report["by_state"][shadow.STATES["UNRESOLVED"]], 3)
        self.assertEqual(report["weak_anchor"]["count"], 4)
        self.assertTrue(report["written"])
        self.assertTrue(os.path.exists(os.path.join(data_dir, "shadow_report.json")))


if __name__ == "__main__":
    unittest.main()
