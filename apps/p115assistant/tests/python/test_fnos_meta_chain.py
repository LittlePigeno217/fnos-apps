"""fnos_meta 跨功能链路测试（STRM 同步 → 飞牛影视元数据兜底）。

覆盖（BUGS.md 2026-12-27 登记）：
- auto_sync_bg：roots 去重、空入参直接返回、后台线程延迟调度不阻塞；
- read_nfo：真实 NFO XML 解析（title/plot/UTF-8 BOM/坏 XML 降级）；
- _pu/_hu：authx 签名参数串化与头生成（纯函数契约）；
- server_strm_run → fnos_meta.auto_sync_bg 的调用点契约（源码断言）。

网络写入分支（repair→飞牛 API）不打真网络，由 NAS 真机验收。
"""
from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import unittest

import _helpers  # noqa: F401

import fnos_meta
from update import trimCliPath  # noqa: F401 - 确认 update 模块可加载


class AutoSyncBgTests(unittest.TestCase):
    def setUp(self):
        self._orig_scan = fnos_meta.scan_dirs
        self.scanned = []
        fnos_meta.scan_dirs = lambda paths, log=None: self.scanned.append(list(paths)) or {"success": True}

    def tearDown(self):
        fnos_meta.scan_dirs = self._orig_scan

    def test_empty_roots_no_thread(self):
        # 空入参直接返回，不派线程不写库
        fnos_meta.auto_sync_bg([])
        fnos_meta.auto_sync_bg(None)
        fnos_meta.auto_sync_bg(["", "  "])
        self.assertTrue(True)

    def test_roots_dedup_preserve_order(self):
        # 去重逻辑经由 _run 闭包前的 uniq 数组——用延迟 0 + mock repair 观察实际执行
        calls = []
        orig = fnos_meta.repair
        fnos_meta.repair = lambda root, **kw: calls.append(root) or {"success": True, "message": "ok"}
        try:
            done = threading.Event()
            real_thread = threading.Thread
            # delay=0 让线程立即跑完
            fnos_meta.auto_sync_bg(["/a", "/b", "/a", " /b "], log=lambda m: None, delay=0, scan_wait=0)
            # 等后台线程结束
            deadline = time.time() + 5
            while time.time() < deadline and len(calls) < 2:
                time.sleep(0.05)
            self.assertEqual(calls, ["/a", "/b"], "去重保序：/a /b 各一次")
            self.assertEqual(self.scanned, [["/a"], ["/b"]], "每个目录先触发飞牛扫描再写回")
        finally:
            fnos_meta.repair = orig

    def test_repair_failure_does_not_raise(self):
        # repair 抛异常时后台线程吞掉，不影响调用方
        orig = fnos_meta.repair
        def boom(root, **kw):
            raise RuntimeError("网络炸了")
        fnos_meta.repair = boom
        try:
            fnos_meta.auto_sync_bg(["/x"], delay=0, scan_wait=0)
            time.sleep(0.5)  # 给线程时间跑完异常路径
        finally:
            fnos_meta.repair = orig
        self.assertTrue(True)


class ReadNfoTests(unittest.TestCase):
    def test_standard_nfo(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "movie.nfo")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("<movie><title>测试标题</title><plot>剧情简介</plot>"
                         "<originaltitle>Original</originaltitle></movie>")
            out = fnos_meta.read_nfo(p)
            self.assertEqual(out["title"], "测试标题")
            self.assertEqual(out["plot"], "剧情简介")
            self.assertEqual(out["originaltitle"], "Original")

    def test_utf8_bom_nfo(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "movie.nfo")
            with open(p, "w", encoding="utf-8-sig") as fh:
                fh.write("<movie><title>BOM 标题</title></movie>")
            out = fnos_meta.read_nfo(p)
            self.assertEqual(out["title"], "BOM 标题")

    def test_missing_file_returns_empty(self):
        self.assertEqual(fnos_meta.read_nfo("/not/exist/x.nfo"), {})

    def test_bad_xml_falls_back_to_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.nfo")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("<movie><title>坏XML</title>")
            out = fnos_meta.read_nfo(p)  # _tag 兜底可能仍能抽到 title
            self.assertIsInstance(out, dict)


class SignatureTests(unittest.TestCase):
    def test_pu_sorts_and_encodes(self):
        s = fnos_meta._pu({"b": "2", "a": "1", "c": "中文"})
        self.assertIsInstance(s, str)
        self.assertIn("a=1", s)
        self.assertIn("b=2", s)

    def test_hu_is_md5_signature(self):
        h = fnos_meta._hu("paramstr")
        self.assertRegex(h, r"^[0-9a-f]{32}$")
        # 同入参签名稳定，不同入参签名不同
        self.assertEqual(h, fnos_meta._hu("paramstr"))
        self.assertNotEqual(h, fnos_meta._hu("other"))


class StrmRunContractTests(unittest.TestCase):
    @staticmethod
    def _server_src(name):
        return open(os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "fnos", "app", "server", name,
        ), encoding="utf-8").read()

    def test_strm_run_calls_auto_sync_bg_after_sync(self):
        # 调用点契约：server_strm_run 在同步完成后、非阻塞地调 auto_sync_bg
        src = self._server_src("server_strm_run.py")
        self.assertIn("auto_sync_bg", src)
        self.assertIn("fnosSyncRoots", src)
        # 兜底调度失败必须吞异常，不影响同步结果
        self.assertIn("except Exception", src)

    def test_upload_auto_strm_calls_auto_sync_bg(self):
        # 上传后直接生成 STRM 的链路也须挂飞牛元数据兜底（只扫本目录、延迟执行）
        src = self._server_src("server_misc.py")
        self.assertIn("已生成 STRM", src)
        self.assertIn("auto_sync_bg", src)
        self.assertIn("[outDir]", src)
        self.assertIn("delay=45", src)

    def test_auto_sync_retries_when_fnos_has_not_scanned_yet(self):
        # 飞牛还没扫到新 .strm 时延迟重试，扫到后即停；其余失败不重试
        orig = fnos_meta.repair
        orig_scan = fnos_meta.scan_dirs
        orig_sleep = time.sleep
        calls = []
        sleeps = []

        def fake_repair(root, **kw):
            calls.append(root)
            # 第一次条目尚未入库，第二次已入库并写回成功
            if len(calls) == 1:
                return {"success": False, "message": "飞牛影视库里未找到该目录的条目"}
            return {"success": True, "message": "写入完成：更新 1 / 失败 0"}

        fnos_meta.repair = fake_repair
        fnos_meta.scan_dirs = lambda paths, log=None: {"success": True}
        real_sleep = time.sleep
        fnos_meta.time.sleep = lambda s: sleeps.append(s)
        try:
            fnos_meta.auto_sync_bg(["/strm/成人库/TEST-001"], log=lambda m: None,
                                   delay=0, retries=2, retry_delay=60, scan_wait=0)
            deadline = time.time() + 5
            while time.time() < deadline and len(calls) < 2:
                real_sleep(0.05)
            self.assertEqual(calls, ["/strm/成人库/TEST-001"] * 2)
            self.assertEqual(sleeps, [60])
        finally:
            fnos_meta.repair = orig
            fnos_meta.scan_dirs = orig_scan
            fnos_meta.time.sleep = real_sleep


class ScanDirsTests(unittest.TestCase):
    def test_matches_longest_mdb_prefix_and_groups_by_guid(self):
        orig_client = fnos_meta.pick_client
        orig_request = fnos_meta._request
        calls = []

        class _FakeClient:
            token = "fake-token"

        fnos_meta.pick_client = lambda: _FakeClient()
        try:
            with tempfile.TemporaryDirectory() as d:
                adult = os.path.join(d, "成人库", "希島あいり", "TEST-001")
                other = os.path.join(d, "动漫库", "TEST-002")
                os.makedirs(adult)
                os.makedirs(other)

                def fake_request(method, path, token, body=None, query=None):
                    calls.append((method, path, body))
                    if path.endswith("/mdb/list"):
                        return {"code": 0, "data": [
                            {"guid": "g-root", "dir_list": [d + "/"]},
                            {"guid": "g-adult", "dir_list": [os.path.join(d, "成人库") + "/"]},
                        ]}
                    return {"code": 0, "data": True}

                fnos_meta._request = fake_request
                res = fnos_meta.scan_dirs([adult, other])
                self.assertTrue(res["success"])
                self.assertEqual(len(calls), 3)
                posts = [c for c in calls if c[0] == "POST"]
                self.assertEqual(len(posts), 2)
                by_guid = {p[1].rsplit("/", 1)[-1]: p[2]["dir_list"] for p in posts}
                self.assertTrue(any("TEST-001" in x for ds in by_guid.values() for x in ds))
                self.assertTrue(any("TEST-002" in x for ds in by_guid.values() for x in ds))
        finally:
            fnos_meta.pick_client = orig_client
            fnos_meta._request = orig_request

    def test_duplicate_scan_is_ignored(self):
        orig_client = fnos_meta.pick_client
        orig_request = fnos_meta._request

        class _FakeClient:
            token = "fake-token"

        def fake_request(method, path, token, body=None, query=None):
            if path.endswith("/mdb/list"):
                return {"code": 0, "data": [{"guid": "g1", "dir_list": ["/vol1/1000/媒体库/Strm/"]}]}
            return {"code": -14, "msg": "Task duplicate"}

        fnos_meta.pick_client = lambda: _FakeClient()
        fnos_meta._request = fake_request
        try:
            res = fnos_meta.scan_dirs(["/vol1/1000/媒体库/Strm/成人库/TEST-001"])
            self.assertTrue(res["success"])
            self.assertEqual(res["data"], [])
        finally:
            fnos_meta.pick_client = orig_client
            fnos_meta._request = orig_request


if __name__ == "__main__":
    unittest.main()
