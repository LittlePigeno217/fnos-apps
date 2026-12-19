"""辅助模块重点断言：限流/通知/更新/二维码编码/影子账本/状态台账/热更路径/客户端纯函数。"""

import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest

import _helpers  # noqa: F401
import limiter
import notify
import update
import qrcode_encoder
import shadow
import hotfix
import client
from upload_incremental import UploadDirty, UploadDirState
from strm_dir_state import StrmDirState, fingerprintOf
from intent_ledger import DeleteIntentLedger
from auto_delete_runs import append as ad_append, list as ad_list, make_run
from retransfer_journal import RetransferJournal
from rebuild_pending import RebuildPending
from empty_dir_prune import prune_empty_dirs
import cleanup


class AuxModuleTests(unittest.IsolatedAsyncioTestCase):
    def test_limiter_profiles_and_pacer(self):
        self.assertEqual(limiter.getRateLimitProfile("fast")["open_qps"], 3)
        self.assertEqual(limiter.getRateLimitProfile("unknown")["open_qps"], 2)

        async def go():
            pacer = limiter.RequestPacer({"open_qps": 0, "directory_qps": 0, "directory_page_cooldown": 0,
                                          "metadata_cooldown": 0, "upload_cooldown": 0, "mutation_cooldown": 0,
                                          "life_ios_cooldown": 0, "life_web_cooldown": 0, "download_link_qps": 0})
            await pacer.acquire("unknown_route", {"isOpen": True})
            await pacer.acquireDirectoryPage()
        asyncio.run(go())

    async def test_notifier_requires_enabled_webhook(self):
        n = notify.Notifier(lambda: {"feishu_enabled": False, "feishu_webhook": "https://x"})
        with self.assertRaises(notify.NotifyError):
            await n.test()
        n2 = notify.Notifier(lambda: {"feishu_enabled": True, "feishu_webhook": ""})
        with self.assertRaises(notify.NotifyError):
            await n2.test()

    def test_update_paths_and_empty_dir_prune(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, "out")
            os.makedirs(os.path.join(base, "a", "b"))
            leaf = os.path.join(base, "a", "b", "x.strm")
            open(leaf, "w").write("x")
            os.unlink(leaf)  # 模拟反向删除已移除 .strm
            asyncio.run(prune_empty_dirs(leaf, {"delayMs": 0, "root": base}))
            self.assertFalse(os.path.exists(os.path.join(base, "a", "b")))
            self.assertTrue(os.path.isdir(base))

    def test_qrcode_encoder_matches_node(self):
        r = qrcode_encoder.encode("hello-115-助手")
        self.assertEqual(r["version"], 1)
        self.assertEqual(r["size"], 21)
        self.assertEqual(r["score"], 1176)
        joined = "\n".join("".join(str(int(x)) for x in row) for row in r["matrix"])
        self.assertEqual(hashlib.sha256(joined.encode()).hexdigest(),
                         "1fd0f0e2f9b7f1bdf583bea7a21d90009ba9a837fce95455e42938168fc8da82")

    def test_shadow_pure_functions(self):
        base = {"mapping_id": "m1", "pickcode": "pc001", "cloud_path": "/ Movies/A.mkv", "rel": "A.strm"}
        a = shadow.deriveItemId(base)
        b = shadow.deriveItemId({**base, "cloud_path": "/Movies/Renamed/A.mkv", "rel": "Renamed/A.strm"})
        self.assertEqual(a["item_id"], "m1:pickcode:pc001")
        self.assertEqual(a["anchor_kind"], "pickcode")
        self.assertEqual(a, b)
        self.assertEqual(shadow.classifyProjection({"pickcode": "pc", "local_present": True})["state"], shadow.STATES["SYNCED"])
        self.assertEqual(shadow.classifyProjection({"pickcode": "pc", "local_present": False})["state"], shadow.STATES["CLOUD_ONLY"])
        self.assertEqual(shadow.normalizeCloudPath("\\a\\b\\"), "/a/b")
        text = shadow.formatReportLine({
            "items_total": 10,
            "by_state": {"SYNCED": 6, "CLOUD_ONLY": 3, "DELETE_INTENT": 1, "DELETE_FAILED": 0, "UNRESOLVED": 0},
            "weak_anchor": {"count": 2, "ratio": 0.2},
        })
        self.assertIn("共 10 个文件", text)
        self.assertIn("网盘和本地都有 6 个", text)
        self.assertIn("网盘有但本地缺 3 个", text)
        self.assertIn("其中 2 个文件没能准确对上", text)

    def test_upload_incremental_and_dir_state(self):
        with tempfile.TemporaryDirectory() as d:
            dirty = UploadDirty({"dataDir": d})
            fp = os.path.join(d, "a.mkv")
            open(fp, "wb").write(b"123")
            self.assertTrue(dirty.add(fp, {"size": 3, "mappingId": "m1"}))
            self.assertIn("m1", dirty.mapping_ids())
            self.assertEqual(len(dirty.list("m1")), 1)
            self.assertTrue(dirty.add(fp, {"size": 3, "mappingId": "m1"}))  # add 为 upsert，重复调用仍返回 true
            dirty.remove(fp)
            self.assertEqual(dirty.list("m1"), [])
            ds = UploadDirState({"dataDir": d})
            info = {"mtimeMs": 1, "childCount": 2}
            ds.remember("m1", "/a", info)
            self.assertTrue(ds.can_skip("m1", "/a", info))
            self.assertFalse(ds.can_skip("m1", "/a", {"mtimeMs": 2, "childCount": 2}))
            self.assertTrue(ds.forget("m1", "/a"))

    def test_strm_dir_state_fingerprint_and_wheel(self):
        name = lambda it: it["fn"]
        size = lambda it: it.get("size", 0)
        uet = lambda it: it.get("uet", 0)
        a1 = [{"fn": "a.mkv", "size": 10, "uet": 100}, {"fn": "b.mkv", "size": 20, "uet": 100}]
        a2 = [{"fn": "a-renamed.mkv", "size": 10, "uet": 100}, {"fn": "b.mkv", "size": 20, "uet": 100}]
        self.assertNotEqual(fingerprintOf(a1, name, size, uet), fingerprintOf(a2, name, size, uet))
        with tempfile.TemporaryDirectory() as d:
            clock = [1000]
            st = StrmDirState({"dataDir": d, "now": lambda: clock[0], "wheelMs": 3600000})
            st.remember("m1", "cid-2", {"uet": 100, "childCount": 2, "fingerprint": "sha1:x"})
            self.assertFalse(st.shouldEnter("m1", "cid-2", 100, None, False))
            self.assertTrue(st.shouldEnter("m1", "cid-2", 101, None, False))
            self.assertTrue(st.shouldEnter("m1", "cid-2", 100, None, True))
            clock[0] += 3600001
            self.assertTrue(st.shouldEnter("m1", "cid-2", 100, None, False))

    def test_intent_ledger_rebuild_pending_and_journal(self):
        with tempfile.TemporaryDirectory() as d:
            led = DeleteIntentLedger({"dataDir": d, "retentionDays": 90})
            led.record("/out/a.strm", {"mapping_id": "m1", "name": "a.mkv"})
            self.assertIn("pending", led.get("/out/a.strm")["state"])
            self.assertTrue(led.blocking("/out/a.strm"))
            self.assertTrue(led.mark("/out/a.strm", "deleted"))
            self.assertEqual(led.get("/out/a.strm")["state"], "deleted")
            self.assertTrue(led.revive("/out/a.strm"))
            rp = RebuildPending({"dataDir": d})
            self.assertEqual(rp.add(["/out/a.strm", "/out/b.strm"], "test"), 2)
            self.assertTrue(rp.has("/out/a.strm"))
            self.assertTrue(rp.clear("/out/a.strm"))
            j = RetransferJournal({"dir": d})
            j.begin("job1", {"file": "/m/a.mkv"})
            j.stage("job1", {"state": "uploaded", "new_pickcode": "NEW"})
            self.assertEqual(j.get("job1")["new_pickcode"], "NEW")
            self.assertTrue(j.transient("job1"))
            j.finish("job1", {"state": "done"})
            self.assertFalse(j.transient("job1"))

    def test_auto_delete_runs_ndjson(self):
        with tempfile.TemporaryDirectory() as d:
            run = make_run({"trigger": "tick", "deleted": 2, "pending": 1, "items": [{"path": "/a"}]})
            ad_append(d, run)
            ad_append(d, make_run({"trigger": "manual", "deleted": 1}))
            rows = ad_list(d)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["deleted"], 1)  # list 最新在前

    def test_cleanup_keeps_newest_backups(self):
        with tempfile.TemporaryDirectory() as d:
            backups = os.path.join(d, "patches", "backup")
            os.makedirs(backups)
            for i in range(8):
                p = os.path.join(backups, f"2026-01-0{i+1}T00-00-00-000Z")
                os.makedirs(p)
                open(os.path.join(p, "f.txt"), "w").write("x" * (i + 1))
                t = time.time() - (8 - i) * 100
                os.utime(p, (t, t))
            res = cleanup.run_cleanup({"dataDir": d, "log": lambda *a: None})
            self.assertEqual(len(res["removed"]), 3)
            self.assertEqual(len(os.listdir(backups)), cleanup.KEEP_PATCH_BACKUPS)

    def test_hotfix_path_mapping_and_validation(self):
        self.assertEqual(hotfix.safeRel("server/main.py"), "server/main.py")
        self.assertEqual(hotfix.safeRel("www/assets/app.js"), "www/assets/app.js")
        for bad in ("../etc/passwd", "/etc/passwd", "server/../../x", "server/./main.py", ""):
            with self.assertRaises((ValueError, RuntimeError)):
                hotfix.safeRel(bad)
        self.assertEqual(hotfix.rawRel("server/main.py"), "app/server/main.py")
        self.assertEqual(hotfix.rawRel("www/index.html"), "app/ui/index.html")
        self.assertTrue(hotfix.isSha256Hex("a" * 64))
        self.assertFalse(hotfix.isSha256Hex("xyz"))
        self.assertTrue(hotfix.isVersionLine("2.1.0"))
        self.assertFalse(hotfix.isVersionLine("2.1"))

    def test_client_pure_helpers(self):
        self.assertEqual(client.b64encodeAsString("abc"), "YWJj")
        self.assertEqual(client.determinePartSize(100, None), 100)
        self.assertEqual(client.determinePartSize(11 * 1024 * 1024, None), 10 * 1024 * 1024)
        self.assertEqual(client.posixBasename("/a/b/c.strm/"), "c.strm")
        res = client.canonicalizeOssResource("/bucket/obj", {"uploadId": "u1", "partNumber": "2", "acl": "", "encoding-type": "url"})
        self.assertEqual(res, "/bucket/obj?acl&partNumber=2&uploadId=u1")
        c = client.U115Client({})
        self.assertEqual(client.U115Client._itemId({"fid": "123"}), "123")
        self.assertEqual(client.U115Client._itemName({"fn": "a.mkv"}), "a.mkv")
        self.assertTrue(client.U115Client._isDirectory({"fc": "0"}))
        self.assertFalse(c.isAuthenticated())


if __name__ == "__main__":
    unittest.main()
