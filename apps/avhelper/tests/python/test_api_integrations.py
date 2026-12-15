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

PREFIX = "/app/avhelper"
AUTH = {"x-trim-userid": "1000"}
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
            fh.write("<html>AVHelper</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)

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

    # ── /api/scrape/run ──────────────────────────────────────────────────

    def test_scrape_run_archive_success(self):
        resp = self.client.post(
            f"{PREFIX}/api/scrape/run",
            headers=AUTH,
            json={"code": "SSIS-001", "sourcePath": "/media/ssis-001.mp4"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["code"], "SSIS-001")
        self.assertEqual(data["metadata"]["title"], "SSIS-001 测试标题")
        self.assertTrue(data["archived"]["ok"])
        self.assertEqual(self.archive_calls, [{"code": "SSIS-001", "source_path": "/media/ssis-001.mp4", "mode": "hardlink"}])

    def test_scrape_run_without_source_path_only_metadata(self):
        resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={"code": "SSIS-001"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["code"], "SSIS-001")
        self.assertIsNone(data["archived"])
        self.assertEqual(self.archive_calls, [])

    def test_scrape_run_recognizes_code_from_title(self):
        with mock.patch.object(scraper, "recognize_code", return_value="ABC-123"):
            resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={"title": "ABC-123 标题"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["code"], "ABC-123")

    def test_scrape_run_unrecognizable_code_400(self):
        resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={"title": "IMG_1234.mp4"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "bad_request")

    def test_scrape_run_fetch_failure_is_200_with_error(self):
        resp = self.client.post(
            f"{PREFIX}/api/scrape/run",
            headers=AUTH,
            json={"code": "FAIL-404", "sourcePath": "/media/x.mp4"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["code"], "FAIL-404")
        self.assertIn("HTTP 404", body["data"]["metadata"]["error"])
        self.assertIsNone(body["data"]["archived"])
        self.assertEqual(self.archive_calls, [])

    def test_scrape_run_passes_loaded_config_to_multi_source(self):
        resp = self.client.post(f"{PREFIX}/api/scrape/run", headers=AUTH, json={"code": "SSIS-001"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(self.fetch_calls), 1)
        cfg = self.fetch_calls[0]["config"]
        self.assertIn("scrape", cfg)
        self.assertIn("sources", cfg["scrape"])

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

    # ── 鉴权 ─────────────────────────────────────────────────────────────

    def test_new_routes_require_auth(self):
        cases = [
            ("post", "/api/search", {"keyword": "x"}),
            ("post", "/api/download/push", {"siteId": "mt", "torrentId": "1"}),
            ("get", "/api/download/tasks", None),
            ("post", "/api/scrape/run", {"code": "ABC-123"}),
        ]
        for method, path, payload in cases:
            with self.subTest(path=path):
                fn = getattr(self.client, method)
                resp = fn(f"{PREFIX}{path}", json=payload) if payload is not None else fn(f"{PREFIX}{path}")
                self.assertEqual(resp.status_code, 401)
                self.assertEqual(resp.json()["error"]["code"], "unauthorized")


if __name__ == "__main__":
    unittest.main()
