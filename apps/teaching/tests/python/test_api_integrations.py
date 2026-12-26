"""业务路由：PT 搜索 / 推送下载 / 任务列表 / 刮削归档。

全部离线：ptsearch / qbclient / scraper 的同步函数与类都用 fake 替换，不发真实网络请求。
"""

import os
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main
import ptsearch
import qbclient
import scraper

PREFIX = "/app/teaching"
AUTH = {}  # 身份由 TestClient 默认 Bearer 提供；显式 headers 不再删除该默认。
SECRET_PASS = "dl-secret-pass"


class FakeQB:
    """假 qB 客户端：记录构造参数与调用，返回值可配置。"""

    instances = []
    login_result = (True, "登录成功")
    add_result = (True, "已提交下载", "HASH1")
    tasks_result = [{"hash": "h1", "name": "SSIS-001", "state": "downloading", "progress": 0.5}]

    def __init__(self, host, username="", password="", timeout=15):
        self.host = host
        self.username = username
        self.password = password
        self.login_calls = 0
        self.add_calls = []
        self.tasks_calls = 0
        self.closed = False
        FakeQB.instances.append(self)

    def login(self):
        self.login_calls += 1
        return FakeQB.login_result

    def add_url(self, url, save_path=None, category=None):
        self.add_calls.append({"url": url, "save_path": save_path, "category": category})
        return FakeQB.add_result

    def tasks(self):
        self.tasks_calls += 1
        return list(FakeQB.tasks_result)

    def close(self):
        self.closed = True


class ApiIntegrationTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            token = fh.read().strip()
        self.client.headers.update({"Authorization": f"Bearer {token}"})

        FakeQB.instances = []
        FakeQB.login_result = (True, "登录成功")
        FakeQB.add_result = (True, "已提交下载", "HASH1")

        patches = [
            mock.patch.object(ptsearch, "search", side_effect=self._fake_search),
            mock.patch.object(ptsearch, "download_url", side_effect=self._fake_download_url),
            mock.patch.object(qbclient, "QBClient", FakeQB),
            mock.patch.object(scraper, "recognize_code", side_effect=lambda t: ""),
            mock.patch.object(scraper, "fetch_metadata_multi", side_effect=self._fake_fetch),
            mock.patch.object(scraper, "archive", side_effect=self._fake_archive),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.search_calls = []
        self.download_url_calls = []
        self.archive_calls = []
        self.fetch_calls = []

    # ── fakes ────────────────────────────────────────────────────────────

    def _fake_search(self, config, keyword, page=0, http_client=None):
        self.search_calls.append({"keyword": keyword, "page": page})
        return ([{"site_id": "mt", "torrent_id": "101", "title": f"命中 {keyword}"}], ["馒头 命中 1 条"])

    def _fake_download_url(self, config, site_id, torrent_id, http_client=None):
        self.download_url_calls.append({"site_id": site_id, "torrent_id": torrent_id})
        if site_id == "bad":
            return "", "站点未配置 API Key"
        return "https://dl.example/fake.torrent", ""

    def _fake_fetch(self, code, config=None, http_client=None):
        self.fetch_calls.append({"code": code, "config": config})
        if code == "FAIL-404":
            return {"code": code, "error": "HTTP 404", "errors": [{"source": "javbus", "error": "HTTP 404"}]}
        return {"code": code, "title": f"{code} 测试标题", "error": "", "source": "javbus"}

    def _fake_archive(self, config, code, meta, source_path=None, mode="hardlink"):
        self.archive_calls.append({"code": code, "source_path": source_path, "mode": mode})
        return {"ok": True, "output_path": "/tmp/fake/202601/x", "files": ["/tmp/fake/202601/x/movie.nfo"], "error": ""}

    # ── helpers ──────────────────────────────────────────────────────────

    def _enable_downloader(self):
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers=AUTH,
            json={"downloader": {"host": "127.0.0.1", "port": 8080, "username": "admin", "password": SECRET_PASS, "enabled": True}},
        )
        self.assertEqual(resp.status_code, 200)

    # ── /api/search ──────────────────────────────────────────────────────

    def test_search_success(self):
        resp = self.client.post(f"{PREFIX}/api/search", headers=AUTH, json={"keyword": "SSIS", "page": 2})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["data"]["items"]), 1)
        self.assertEqual(body["data"]["items"][0]["torrent_id"], "101")
        self.assertEqual(body["data"]["messages"], ["馒头 命中 1 条"])
        self.assertEqual(self.search_calls, [{"keyword": "SSIS", "page": 2}])

    def test_search_empty_keyword_400(self):
        for payload in ({"keyword": ""}, {"keyword": "   "}, {"keyword": 123}, {}):
            resp = self.client.post(f"{PREFIX}/api/search", headers=AUTH, json=payload)
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json()["error"]["code"], "bad_request")
        self.assertEqual(self.search_calls, [])

    def test_search_bad_page_400(self):
        for page in (-1, 10001, "1", True, 1.5):
            resp = self.client.post(f"{PREFIX}/api/search", headers=AUTH, json={"keyword": "x", "page": page})
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json()["error"]["code"], "bad_request")

    # ── /api/download/push ───────────────────────────────────────────────

    def test_push_success_uses_resolved_url_and_hash(self):
        self._enable_downloader()
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "mt", "torrentId": "101", "title": "SSIS-001", "savePath": "/dl", "category": "av"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"], {"hash": "HASH1", "message": "已提交下载", "title": "SSIS-001"})
        self.assertEqual(self.download_url_calls, [{"site_id": "mt", "torrent_id": "101"}])

        self.assertEqual(len(FakeQB.instances), 1)
        qb = FakeQB.instances[0]
        self.assertEqual(qb.host, "http://127.0.0.1:8080")
        self.assertEqual(qb.username, "admin")
        self.assertEqual(qb.password, SECRET_PASS)  # 路由层解密后交给客户端
        self.assertEqual(qb.add_calls, [{"url": "https://dl.example/fake.torrent", "save_path": "/dl", "category": "av"}])
        self.assertTrue(qb.closed)
        self.assertNotIn(SECRET_PASS, resp.text)

    def test_push_with_explicit_download_url_skips_ticket(self):
        self._enable_downloader()
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "mt", "torrentId": "101", "downloadUrl": "magnet:?xt=urn:btih:abc"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.download_url_calls, [])
        self.assertEqual(FakeQB.instances[0].add_calls[0]["url"], "magnet:?xt=urn:btih:abc")

    def test_push_missing_site_id_400(self):
        self._enable_downloader()
        for payload in ({"torrentId": "1"}, {"siteId": "", "torrentId": "1"}, {"siteId": "mt"}):
            resp = self.client.post(f"{PREFIX}/api/download/push", headers=AUTH, json=payload)
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json()["error"]["code"], "bad_request")

    def test_push_download_url_failure_502(self):
        self._enable_downloader()
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "bad", "torrentId": "1"},
        )
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "download_url_failed")
        self.assertEqual(FakeQB.instances, [])

    def test_push_downloader_disabled_400(self):
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "mt", "torrentId": "1"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "downloader_disabled")

    def test_push_login_failure_502(self):
        self._enable_downloader()
        FakeQB.login_result = (False, "登录失败：账号或密码错误")
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "mt", "torrentId": "1"},
        )
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "downloader_login_failed")
        self.assertNotIn(SECRET_PASS, resp.text)

    def test_push_add_failure_502(self):
        self._enable_downloader()
        FakeQB.add_result = (False, "qB 拒绝：种子可能已存在或格式错误", "")
        resp = self.client.post(
            f"{PREFIX}/api/download/push",
            headers=AUTH,
            json={"siteId": "mt", "torrentId": "1"},
        )
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "download_push_failed")

    # ── /api/download/tasks ──────────────────────────────────────────────

    def test_tasks_success(self):
        self._enable_downloader()
        resp = self.client.get(f"{PREFIX}/api/download/tasks", headers=AUTH)
        self.assertEqual(resp.status_code, 200)
        tasks = resp.json()["data"]["tasks"]
        self.assertEqual(tasks[0]["hash"], "h1")
        self.assertEqual(FakeQB.instances[0].tasks_calls, 1)
        self.assertTrue(FakeQB.instances[0].closed)

    def test_tasks_downloader_disabled_empty(self):
        resp = self.client.get(f"{PREFIX}/api/download/tasks", headers=AUTH)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["tasks"], [])
        self.assertEqual(FakeQB.instances, [])

    def test_tasks_login_failure_502(self):
        self._enable_downloader()
        FakeQB.login_result = (False, "登录失败：HTTP 403")
        resp = self.client.get(f"{PREFIX}/api/download/tasks", headers=AUTH)
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "downloader_tasks_failed")

    # ── /api/scrape/run（compat 新路由，转发 scrape_monitor.scan_once） ──

    def test_scrape_run_forwards_force_to_scan_once(self):
        from backend import runtime
        with mock.patch.object(
            runtime.scrape_monitor, "scan_once",
            return_value={"processed": 2, "failed": 0, "partial": 0},
        ) as scan:
            resp = self.client.post(
                f"{PREFIX}/api/scrape/run", headers=AUTH, json={"force": True}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json().get("ok", resp.json().get("success")))
        scan.assert_called_once_with(force=True)
        self.assertIn("2", resp.json().get("message", ""))

    def test_scrape_run_skipped_and_error(self):
        from backend import runtime
        with mock.patch.object(
            runtime.scrape_monitor, "scan_once",
            return_value={"skipped": True, "reason": "刮削未启用"},
        ):
            resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("未启用", resp.json().get("message", ""))
        with mock.patch.object(
            runtime.scrape_monitor, "scan_once", return_value={"error": "boom"}
        ):
            resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={})
        self.assertFalse(resp.json().get("ok", resp.json().get("success")))

    def test_config_proxy_flag_roundtrip(self):
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers=AUTH,
            json={"scrape": {"proxy": "http://user:pass@127.0.0.1:7890", "sources": ["JavDB", "javbus"]}},
        )
        self.assertEqual(resp.status_code, 200)
        scrape = resp.json()["data"]["scrape"]
        self.assertTrue(scrape["hasProxy"])
        self.assertEqual(scrape["sources"], ["javdb", "javbus"])
        self.assertNotIn("proxy", scrape)
        self.assertNotIn("user:pass", resp.text)

        resp = self.client.put(f"{PREFIX}/api/config", headers=AUTH, json={"scrape": {"proxy": ""}})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["data"]["scrape"]["hasProxy"])

    # ── 订阅链路：终态字段与跳过检查 ─────────────────────────────────────

    def _add_sub(self, keyword):
        resp = self.client.post(
            f"{PREFIX}/api/subs/add", headers=AUTH, json={"keyword": keyword}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("success"), body)
        return body["data"]["sub"]

    def test_subs_list_batches_download_and_library_fields(self):
        from backend import runtime
        from backend.services import library_link

        db = runtime.db
        self._add_sub("TERM-001")
        self._add_sub("LIB-002")
        db.execute(
            "INSERT INTO downloads (key, number, state) VALUES (?,?,?)",
            ("TERM001", "TERM-001", "completed"),
        )
        archive = os.path.join(self.tmp, "archive", "LIB-002")
        os.makedirs(archive)
        self.assertTrue(library_link.mark_archived("LIB-002", archive, "入库片", db=db))

        resp = self.client.get(f"{PREFIX}/api/subs", headers=AUTH)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("success"), body)
        by_kw = {s["keyword"]: s for s in body["data"]["subs"]}
        term = by_kw["TERM-001"]
        self.assertTrue(term["downloaded"])
        self.assertEqual(term["dl_state"], "completed")
        self.assertFalse(term["in_library"])
        lib = by_kw["LIB-002"]
        self.assertFalse(lib["downloaded"])
        self.assertEqual(lib["dl_state"], "")
        self.assertTrue(lib["in_library"])

    def test_subs_add_returns_terminal_fields(self):
        from backend import runtime
        from backend.services import library_link

        runtime.db.execute(
            "INSERT INTO downloads (key, number, state) VALUES (?,?,?)",
            ("TERM003", "TERM-003", "completed"),
        )
        term = self._add_sub("TERM-003")
        self.assertTrue(term["downloaded"])
        self.assertEqual(term["dl_state"], "completed")
        self.assertFalse(term["in_library"])

        archive = os.path.join(self.tmp, "archive", "LIB-004")
        os.makedirs(archive)
        self.assertTrue(
            library_link.mark_archived("LIB-004", archive, db=runtime.db)
        )
        lib = self._add_sub("LIB-004")
        self.assertFalse(lib["downloaded"])
        self.assertTrue(lib["in_library"])

    def test_subs_mark_read_clears_new_count_only(self):
        from backend import runtime

        sub = self._add_sub("READ-001")
        db = runtime.db
        db.touch_sub(
            sub["id"],
            hits=2,
            new_count=2,
            items=[{"number": "READ-001", "title": "已读测试"}],
            ids=["mt:1"],
            meta={"first_check_done": True},
        )
        before = db.query_one("SELECT * FROM sub WHERE id = ?", (sub["id"],))
        self.assertEqual(int(before["new_count"]), 2)

        resp = self.client.post(
            f"{PREFIX}/api/subs/mark-read", headers=AUTH, json={"id": sub["id"]}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("success"), body)
        self.assertEqual(body["data"]["new_count"], 0)

        after = db.query_one("SELECT * FROM sub WHERE id = ?", (sub["id"],))
        self.assertEqual(int(after["new_count"]), 0)
        for field in (
            "check_count",
            "hits",
            "last_hit",
            "last_check",
            "payload_json",
            "updated_at",
        ):
            self.assertEqual(after[field], before[field], field)
        # 快照 ids 原样保留，下一轮检查仍按差集算新命中
        self.assertEqual(db.get_sub_payload(after).get("ids"), ["mt:1"])

        missing = self.client.post(
            f"{PREFIX}/api/subs/mark-read", headers=AUTH, json={"id": "no-such-id"}
        )
        self.assertEqual(missing.status_code, 200)
        self.assertFalse(missing.json().get("success"))

        empty = self.client.post(
            f"{PREFIX}/api/subs/mark-read", headers=AUTH, json={}
        )
        self.assertEqual(empty.status_code, 200)
        self.assertFalse(empty.json().get("success"))

    def test_subs_check_skips_terminal_sub_without_searching(self):
        from backend import runtime

        sub = self._add_sub("DONE-001")
        runtime.db.execute(
            "INSERT INTO downloads (key, number, state) VALUES (?,?,?)",
            ("DONE001", "DONE-001", "completed"),
        )
        with mock.patch.object(
            runtime.sub_scheduler, "_check_one",
            side_effect=AssertionError("终态订阅不应发起搜索"),
        ):
            resp = self.client.post(
                f"{PREFIX}/api/subs/check",
                headers=AUTH,
                json={"id": sub["id"]},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("success"), body)
        data = body["data"]
        self.assertTrue(data["skipped"])
        self.assertEqual(data["reason"], "downloaded")
        self.assertEqual(data["new"], 0)
        self.assertFalse(data["auto_queued"])
        self.assertIn("跳过检查", body["message"])

    def test_subs_check_forwards_force_and_returns_auto_queued(self):
        from backend import runtime

        sub = self._add_sub("FORCE-001")
        with mock.patch.object(
            runtime.sub_scheduler,
            "check_sub",
            return_value={
                "ok": True,
                "total": 2,
                "new_ids": ["1", "2"],
                "first": False,
                "skipped": False,
                "auto_queued": True,
            },
        ) as check_sub:
            resp = self.client.post(
                f"{PREFIX}/api/subs/check",
                headers=AUTH,
                json={"id": sub["id"], "force": True},
            )
        check_sub.assert_called_once_with(sub["id"], force=True)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["new"], 2)
        self.assertTrue(data["auto_queued"])
        self.assertFalse(data["skipped"])

        with mock.patch.object(
            runtime.sub_scheduler,
            "check_once",
            return_value={
                "checked": 1,
                "hit": 0,
                "new": 0,
                "skipped": 3,
                "auto_queued": 0,
            },
        ) as check_once:
            resp2 = self.client.post(
                f"{PREFIX}/api/subs/check", headers=AUTH, json={}
            )
        check_once.assert_called_once_with(force=True)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["data"]["skipped"], 3)

    def test_subs_delete_and_batch_delete_clear_auto_tokens(self):
        from backend import runtime

        db = runtime.db
        one = self._add_sub("DEL-001")
        two = self._add_sub("DEL-002")
        db.kv_set(
            "sub_auto_queued",
            {
                one["id"]: ["tok-1"],
                two["id"]: ["tok-2"],
                "keep": ["tok-k"],
            },
        )
        resp = self.client.post(
            f"{PREFIX}/api/subs/del", headers=AUTH, json={"id": one["id"]}
        )
        self.assertTrue(resp.json().get("success"), resp.text)
        tokens = db.kv_get("sub_auto_queued") or {}
        self.assertNotIn(one["id"], tokens)
        self.assertIn(two["id"], tokens)
        self.assertIn("keep", tokens)

        resp2 = self.client.post(
            f"{PREFIX}/api/subs/batch",
            headers=AUTH,
            json={"ids": [two["id"]], "action": "delete"},
        )
        self.assertTrue(resp2.json().get("success"), resp2.text)
        tokens2 = db.kv_get("sub_auto_queued") or {}
        self.assertNotIn(two["id"], tokens2)
        self.assertIn("keep", tokens2)

    # ── 鉴权 ─────────────────────────────────────────────────────────────

    def test_new_routes_require_auth(self):
        # P2-6 废弃路由与契约路由共用 401 信封；有效 Bearer 已在 client 默认头，
        # 该用例改为直接验证匿名请求被拒绝，不重复业务断言。
        for path, method in (("/api/search", "post"), ("/api/download/tasks", "get")):
            with self.subTest(path=path):
                self.client.headers.clear()
                try:
                    if method == "get":
                        resp = self.client.get(f"{PREFIX}{path}")
                    else:
                        resp = self.client.post(f"{PREFIX}{path}", json={"keyword": "x"})
                finally:
                    with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
                        self.client.headers.update({"Authorization": f"Bearer {fh.read().strip()}"})
                self.assertEqual(resp.status_code, 401)
                self.assertEqual(resp.json()["error"]["code"], "unauthorized")


if __name__ == "__main__":
    unittest.main()
