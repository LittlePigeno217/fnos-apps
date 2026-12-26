"""集成模块：PT 搜索/换票、qB 客户端、番号识别、刮削归档、内部凭据读取。

全部使用 fake HTTP 客户端与临时目录，不发真实网络请求。
"""

import json
import os
import unittest
from unittest import mock

import httpx

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

import config_store
import ptsearch
import qbclient
import scraper


# ── fake HTTP ─────────────────────────────────────────────────────────────


class FakeResp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeClient:
    """按 (method, url) 路由的假客户端，记录全部调用。"""

    def __init__(self, routes=None, error=None):
        self.routes = routes or {}
        self.error = error
        self.calls = []
        self.closed = False

    def _handle(self, method, url, headers=None, json_body=None, params=None, data=None, cookies=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers or {},
                "json": json_body,
                "params": params,
                "data": data,
                "cookies": cookies,
            }
        )
        if self.error is not None:
            raise self.error
        for (m, fragment), value in self.routes.items():
            if m == method and fragment in url:
                if isinstance(value, list):
                    return value.pop(0)
                return value
        return FakeResp(404, text="not found")

    def post(self, url, headers=None, json=None, params=None, data=None, cookies=None):
        return self._handle("POST", url, headers, json, params, data, cookies)

    def get(self, url, headers=None, params=None, data=None, cookies=None):
        return self._handle("GET", url, headers, None, params, data, cookies)

    def close(self):
        self.closed = True


def _config_with_sites(sites):
    return config_store.normalize_config({"sites": sites})


# ── config_store 内部凭据读取 ─────────────────────────────────────────────


class ConfigSecretTests(TempDirMixin):
    def test_site_api_key_and_cookie_decrypt(self):
        cfg = _config_with_sites(
            [{"id": "s1", "type": "mteam", "baseUrl": "https://api.m-team.cc", "apiKey": "k-plain", "cookie": "c-plain"}]
        )
        self.assertEqual(config_store.site_api_key(cfg, "s1"), "k-plain")
        self.assertEqual(config_store.site_cookie(cfg, "s1"), "c-plain")

    def test_missing_site_returns_empty(self):
        cfg = _config_with_sites([{"id": "s1", "type": "rousi"}])
        self.assertEqual(config_store.site_api_key(cfg, "nope"), "")
        self.assertEqual(config_store.site_cookie(cfg, "s1"), "")
        self.assertEqual(config_store.site_api_key({}, "s1"), "")

    def test_public_config_has_no_plaintext(self):
        cfg = _config_with_sites(
            [{"id": "s1", "type": "mteam", "apiKey": "secret-key", "cookie": "secret-cookie"}]
        )
        public = config_store.public_config(cfg)
        text = json.dumps(public, ensure_ascii=False)
        self.assertNotIn("secret-key", text)
        self.assertNotIn("secret-cookie", text)
        self.assertTrue(public["sites"][0]["hasApiKey"])
        self.assertTrue(public["sites"][0]["hasCookie"])
        self.assertNotIn("apiKey", public["sites"][0])


# ── PT 搜索 / 换票 ────────────────────────────────────────────────────────


class PTSearchTests(unittest.TestCase):
    def _mteam_cfg(self):
        return _config_with_sites(
            [{"id": "mt", "name": "馒头", "type": "mteam", "baseUrl": "https://m-team.cc", "apiKey": "MTKEY"}]
        )

    def _rousi_cfg(self):
        return _config_with_sites(
            [{"id": "rs", "name": "肉丝", "type": "rousi", "baseUrl": "https://rousi.pro", "apiKey": "RSKEY"}]
        )

    def test_mteam_search_adult_hit(self):
        adult = {
            "code": 0,
            "data": {
                "data": [
                    {
                        "id": 101,
                        "name": "SSIS-001 标题",
                        "smallDescr": "副标题",
                        "size": 2048,
                        "category": "410",
                        "createdDate": "2026-01-02",
                        "status": {"seeders": 12, "leechers": 3, "discount": "FREE"},
                    }
                ]
            },
        }
        client = FakeClient({("POST", "/api/torrent/search"): FakeResp(200, adult)})
        items, messages = ptsearch.search(self._mteam_cfg(), "SSIS", http_client=client)

        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["site_id"], "mt")
        self.assertEqual(item["torrent_id"], "101")
        self.assertEqual(item["title"], "SSIS-001 标题")
        self.assertEqual(item["seeders"], 12)
        self.assertEqual(item["discount_label"], "FREE")
        self.assertEqual(item["page_url"], "https://api.m-team.cc/detail/101")
        self.assertNotIn("download_url", item)

        call = client.calls[0]
        self.assertEqual(call["headers"]["x-api-key"], "MTKEY")
        self.assertEqual(call["json"]["mode"], "adult")
        self.assertEqual(call["json"]["pageNumber"], 1)
        self.assertIn("命中 1 条", messages[0])

    def test_mteam_falls_back_to_normal_mode(self):
        empty = {"code": 0, "data": {"data": []}}
        normal = {"code": 0, "data": {"data": [{"id": 7, "name": "ABC-123", "status": {}}]}}
        client = FakeClient({("POST", "/api/torrent/search"): [FakeResp(200, empty), FakeResp(200, normal)]})
        items, messages = ptsearch.search(self._mteam_cfg(), "ABC", page=1, http_client=client)

        self.assertEqual(len(items), 1)
        self.assertEqual(client.calls[0]["json"]["mode"], "adult")
        self.assertNotIn("mode", client.calls[1]["json"])
        self.assertEqual(client.calls[1]["json"]["pageNumber"], 2)
        self.assertIn("常规区", messages[0])

    def test_rousi_search(self):
        payload = {
            "data": {
                "torrents": [
                    {
                        "id": 555,
                        "title": "RKI-607",
                        "subtitle": "中文说明",
                        "size": 1024,
                        "seeders": 8,
                        "leechers": 1,
                        "category": "9kg",
                        "created_at": "2026-02-03",
                        "promotion": {"is_active": True, "down_multiplier": 0.5},
                    }
                ]
            }
        }
        client = FakeClient({("GET", "/api/v1/torrents"): FakeResp(200, payload)})
        items, messages = ptsearch.search(self._rousi_cfg(), "RKI", http_client=client)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["torrent_id"], "555")
        self.assertEqual(items[0]["subtitle"], "中文说明")
        self.assertEqual(items[0]["discount_label"], "50%")
        self.assertEqual(client.calls[0]["headers"]["Authorization"], "Bearer RSKEY")
        self.assertEqual(client.calls[0]["params"]["page"], 1)
        self.assertIn("命中 1 条", messages[0])

    def test_failure_message_redacts_credentials(self):
        client = FakeClient(error=RuntimeError("boom MTKEY"))
        items, messages = ptsearch.search(self._mteam_cfg(), "x", http_client=client)
        self.assertEqual(items, [])
        joined = " ".join(messages)
        self.assertNotIn("MTKEY", joined)
        self.assertIn("馒头", joined)

    def test_http_error_message_has_no_credentials(self):
        client = FakeClient({("POST", "/api/torrent/search"): FakeResp(401, text="bad key MTKEY")})
        _, messages = ptsearch.search(self._mteam_cfg(), "x", http_client=client)
        self.assertNotIn("MTKEY", " ".join(messages))
        self.assertIn("HTTP 401", messages[0])

    def test_site_without_key_skipped_and_disabled_ignored(self):
        cfg = config_store.normalize_config(
            {
                "sites": [
                    {"id": "a", "name": "无Key", "type": "mteam"},
                    {"id": "b", "name": "关闭", "type": "rousi", "enabled": False, "apiKey": "K"},
                ]
            }
        )
        client = FakeClient({})
        items, messages = ptsearch.search(cfg, "x", http_client=client)
        self.assertEqual(items, [])
        self.assertEqual(client.calls, [])
        self.assertEqual(len(messages), 1)
        self.assertIn("未配置 API Key", messages[0])

    def test_mteam_download_url(self):
        client = FakeClient({("POST", "/api/torrent/genDlToken"): FakeResp(200, {"code": 0, "data": "https://dl/x.torrent"})})
        url, err = ptsearch.download_url(self._mteam_cfg(), "mt", "101", http_client=client)
        self.assertEqual(err, "")
        self.assertEqual(url, "https://dl/x.torrent")
        self.assertEqual(client.calls[0]["params"], {"id": "101"})

    def test_rousi_download_url(self):
        client = FakeClient({("GET", "/api/v1/torrents/555"): FakeResp(200, {"data": {"download_url": "https://dl/r.torrent"}})})
        url, err = ptsearch.download_url(self._rousi_cfg(), "rs", "555", http_client=client)
        self.assertEqual(err, "")
        self.assertEqual(url, "https://dl/r.torrent")
        self.assertEqual(client.calls[0]["headers"]["Authorization"], "Bearer RSKEY")

    def test_download_url_unknown_site(self):
        url, err = ptsearch.download_url(self._mteam_cfg(), "ghost", "1", http_client=FakeClient({}))
        self.assertEqual(url, "")
        self.assertIn("未找到站点", err)

    def test_mteam_api_host_derivation(self):
        self.assertEqual(ptsearch.mteam_api_host({"baseUrl": "https://m-team.cc"}), "api.m-team.cc")
        self.assertEqual(ptsearch.mteam_api_host({"baseUrl": "https://api.m-team.cc/"}), "api.m-team.cc")


# ── qBittorrent 客户端 ────────────────────────────────────────────────────


class QBClientTests(unittest.TestCase):
    def _make(self, handler):
        fake = FakeClient()
        fake.handler = handler

        class _Fake:
            def __init__(self, *a, **kw):
                self.closed = False

            def post(self, *a, **kw):
                return handler("POST", *a, **kw)

            def get(self, *a, **kw):
                return handler("GET", *a, **kw)

            def close(self):
                self.closed = True

        with mock.patch.object(qbclient.httpx, "Client", _Fake):
            client = qbclient.QBClient("http://127.0.0.1:8080", "admin", "secret-pass")
        return client

    def test_login_success_and_failure(self):
        client = self._make(lambda m, *a, **kw: FakeResp(200, text="Ok."))
        ok, msg = client.login()
        self.assertTrue(ok)
        self.assertEqual(msg, "登录成功")

        client = self._make(lambda m, *a, **kw: FakeResp(200, text="Fails."))
        ok, msg = client.login()
        self.assertFalse(ok)
        self.assertIn("账号或密码错误", msg)

    def test_login_exception_hides_password(self):
        def boom(method, *a, **kw):
            raise RuntimeError("connect failed secret-pass")

        client = self._make(boom)
        ok, msg = client.login()
        self.assertFalse(ok)
        self.assertNotIn("secret-pass", msg)

    def test_add_url_form_body_and_hash(self):
        seen = {}

        def handler(method, url, **kw):
            seen["method"] = method
            seen["url"] = url
            seen["data"] = kw.get("data")
            return FakeResp(200, json_data={"added_torrent_ids": ["abc123"]}, text='{"added_torrent_ids": ["abc123"]}')

        client = self._make(handler)
        ok, msg, h = client.add_url("magnet:?xt=urn:btih:abc", save_path="/dl", category="av")
        self.assertTrue(ok)
        self.assertEqual(h, "abc123")
        self.assertEqual(seen["data"]["urls"], "magnet:?xt=urn:btih:abc")
        self.assertEqual(seen["data"]["savepath"], "/dl")
        self.assertEqual(seen["data"]["category"], "av")

    def test_add_url_rejected(self):
        client = self._make(lambda m, *a, **kw: FakeResp(200, text="Fails."))
        ok, msg, h = client.add_url("magnet:?xt=1")
        self.assertFalse(ok)
        self.assertEqual(h, "")
        self.assertIn("qB 拒绝", msg)

    def test_tasks_mapping(self):
        rows = [
            {
                "hash": "h1",
                "name": "SSIS-001",
                "state": "downloading",
                "progress": 0.5,
                "size": 1000,
                "downloaded": 500,
                "save_path": "/dl",
                "extra": "ignored",
            }
        ]
        client = self._make(lambda m, *a, **kw: FakeResp(200, json_data=rows, text="[]"))
        tasks = client.tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(
            tasks[0],
            {"hash": "h1", "name": "SSIS-001", "state": "downloading", "progress": 0.5, "size": 1000, "downloaded": 500, "save_path": "/dl"},
        )

    def test_tasks_on_error_returns_empty(self):
        client = self._make(lambda m, *a, **kw: FakeResp(500, text="err"))
        self.assertEqual(client.tasks(), [])


# ── 番号识别 ──────────────────────────────────────────────────────────────


class RecognizeTests(unittest.TestCase):
    def test_standard_formats(self):
        self.assertEqual(scraper.recognize_code("SSIS-001 标题"), "SSIS-001")
        self.assertEqual(scraper.recognize_code("SSIS001 标题"), "SSIS-001")
        self.assertEqual(scraper.recognize_code("[OFJE-506] 合集"), "OFJE-506")

    def test_fc2(self):
        self.assertEqual(scraper.recognize_code("FC2-1234567"), "FC2-1234567")
        self.assertEqual(scraper.recognize_code("FC2PPV1234567"), "FC2-1234567")

    def test_camera_prefix_not_code(self):
        self.assertEqual(scraper.recognize_code("IMG_5771.MP4"), "")
        self.assertEqual(scraper.recognize_code("VID_20241123.mp4"), "")

    def test_empty(self):
        self.assertEqual(scraper.recognize_code(""), "")
        self.assertEqual(scraper.recognize_code(None), "")


# ── JavBus 解析 / NFO / 归档 ──────────────────────────────────────────────


JAVBUS_HTML = """
<html><head><title>SSIS-001 页面标题</title></head><body>
<h3>SSIS-001 新・世界一のテスト</h3>
<div class="bigImage"><img src="https://img.example/cover.jpg"></div>
<div class="info">
  <p><span class="header">出演者:</span> <a href="/star/a">演员甲</a></p>
  <p><span class="header">發行日期:</span> 2026-03-15</p>
  <p><span class="header">長度:</span> 117分鐘</p>
  <p><span class="header">製作商:</span> S1</p>
</div>
</body></html>
"""


class ScraperTests(TempDirMixin):
    def test_parse_javbus_html(self):
        meta = scraper.parse_javbus_html(JAVBUS_HTML, "SSIS-001")
        self.assertEqual(meta["title"], "SSIS-001 新・世界一のテスト")
        self.assertEqual(meta["release_date"], "2026-03-15")
        self.assertEqual(meta["cover"], "https://img.example/cover.jpg")
        self.assertEqual(meta["duration"], "117分鐘")
        self.assertEqual(meta["studio"], "S1")
        self.assertEqual(meta["actress"], ["演员甲"])

    def test_fetch_metadata_with_fake_client(self):
        client = FakeClient({("GET", "/SSIS-001"): FakeResp(200, text=JAVBUS_HTML)})
        meta = scraper.fetch_metadata("ssis-001", http_client=client)
        self.assertEqual(meta["code"], "SSIS-001")
        self.assertIn("新・世界一", meta["title"])
        self.assertEqual(meta["error"], "")

    def test_fetch_metadata_http_error_no_raise(self):
        client = FakeClient({("GET", "/ABC-123"): FakeResp(404, text="")})
        meta = scraper.fetch_metadata("ABC-123", http_client=client)
        self.assertIn("HTTP 404", meta["error"])

    def test_fetch_metadata_exception_no_raise(self):
        client = FakeClient(error=RuntimeError("net down"))
        meta = scraper.fetch_metadata("ABC-123", http_client=client)
        self.assertIn("请求异常", meta["error"])

    def test_nfo_generation(self):
        meta = {
            "code": "SSIS-001",
            "title": "SSIS-001 新・世界一のテスト",
            "release_date": "2026-03-15",
            "duration": "117分鐘",
            "cover": "https://img.example/cover.jpg",
            "studio": "S1",
            "actress": ["演员甲"],
        }
        nfo = scraper.build_nfo(meta)
        self.assertIn('<?xml version="1.0" encoding="utf-8"', nfo)
        self.assertIn("<title>SSIS-001 新・世界一のテスト</title>", nfo)
        self.assertIn('<uniqueid type="num" default="true">SSIS-001</uniqueid>', nfo)
        self.assertIn("<premiered>2026-03-15</premiered>", nfo)
        self.assertIn("<runtime>117</runtime>", nfo)
        self.assertIn("<name>演员甲</name>", nfo)
        # 标题里的番号前缀只出现一次（originaltitle 保留原文，属预期）
        self.assertEqual(nfo.count("<title>SSIS-001 新"), 1)

    def test_archive_creates_month_folder_and_nfo(self):
        cfg = {"archiveDir": os.path.join(self.tmp, "archive"), "mediaRoot": "", "downloadDir": ""}
        result = scraper.archive(cfg, "SSIS-001", {"code": "SSIS-001", "title": "SSIS-001 标题", "release_date": "2026-03-15"})
        self.assertTrue(result["ok"])
        expected_dir = os.path.join(self.tmp, "archive", "202603", "SSIS-001 - 标题")
        self.assertEqual(result["output_path"], expected_dir)
        self.assertTrue(os.path.isfile(os.path.join(expected_dir, "movie.nfo")))
        self.assertEqual(len(result["files"]), 1)

    def test_archive_rejects_traversal(self):
        media = os.path.join(self.tmp, "media")
        os.makedirs(media)
        secret = os.path.join(self.tmp, "secret.mp4")
        with open(secret, "wb") as fh:
            fh.write(b"x")
        cfg = {"archiveDir": os.path.join(self.tmp, "archive"), "mediaRoot": media, "downloadDir": ""}
        result = scraper.archive(cfg, "ABC-123", {"code": "ABC-123"}, source_path=os.path.join(media, "..", "secret.mp4"))
        self.assertFalse(result["ok"])
        self.assertIn("越界", result["error"])

    def test_archive_rejects_outside_root(self):
        media = os.path.join(self.tmp, "media")
        other = os.path.join(self.tmp, "other")
        os.makedirs(media)
        os.makedirs(other)
        src = os.path.join(other, "v.mp4")
        with open(src, "wb") as fh:
            fh.write(b"x")
        cfg = {"archiveDir": os.path.join(self.tmp, "archive"), "mediaRoot": media, "downloadDir": ""}
        result = scraper.archive(cfg, "ABC-123", {"code": "ABC-123"}, source_path=src)
        self.assertFalse(result["ok"])
        self.assertEqual(result["files"], [])

    def test_archive_hardlink_within_root(self):
        media = os.path.join(self.tmp, "media")
        os.makedirs(media)
        src = os.path.join(media, "abc-123.mp4")
        with open(src, "wb") as fh:
            fh.write(b"video")
        cfg = {"archiveDir": os.path.join(self.tmp, "archive"), "mediaRoot": media, "downloadDir": ""}
        result = scraper.archive(cfg, "ABC-123", {"code": "ABC-123", "title": "ABC-123"}, source_path=src, mode="hardlink")
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["files"]), 2)
        dst = [f for f in result["files"] if f.endswith(".mp4")][0]
        self.assertTrue(os.path.isfile(dst))
        self.assertEqual(os.stat(src).st_ino, os.stat(dst).st_ino)

    def test_archive_cleans_illegal_filename_chars(self):
        cfg = {"archiveDir": os.path.join(self.tmp, "archive")}
        result = scraper.archive(cfg, "ABC-123", {"code": "ABC-123", "title": 'ABC-123 标题:带/斜杠*号?'})
        self.assertTrue(result["ok"])
        name = os.path.basename(result["output_path"])
        for ch in '\\/:*?"<>|':
            self.assertNotIn(ch, name)

    def test_archive_without_archive_dir_uses_temp(self):
        result = scraper.archive({}, "ABC-123", {"code": "ABC-123"})
        self.assertTrue(result["ok"])
        self.assertTrue(os.path.isdir(result["output_path"]))
        self.assertTrue(os.path.isfile(os.path.join(result["output_path"], "movie.nfo")))


# ── 多源刮削 ──────────────────────────────────────────────────────────────


JAV321_HTML = """
<html><head><title>SSIS-001 - JAV321</title></head><body>
<h3>SSIS-001 テスト作品 完全版</h3>
<div class="row"><div class="col-md-3"><img src="https://img.example/321.jpg"></div>
<div class="col-md-9">
  <div>品番: SSIS-001</div>
  <div>配信開始日: 2026-01-09</div>
  <div>メーカー: S1</div>
  <a href="/star/abc">演员乙</a>
</div></div>
</body></html>
"""

JAVDB_LIST_HTML = """
<html><body>
<div class="item"><a href="/v/abcd1234" class="box">SSIS-001</a></div>
<div class="item"><a href="/v/other99" class="box">SSIS-002</a></div>
</body></html>
"""

JAVDB_DETAIL_HTML = """
<html><head><title>SSIS-001 | JavDB</title></head><body>
<h2 class="title"><strong>SSIS-001 テスト作品</strong></h2>
<img class="video-cover" src="//jdb.example/cover.jpg">
<nav class="panel movie-panel-info">
  <div class="panel-block"><strong>日期:</strong><span class="value">2026-01-09</span></div>
  <div class="panel-block"><strong>片商:</strong><span class="value">S1</span></div>
  <div class="panel-block"><strong>演員:</strong><span class="value"><a href="/actors/a1">演员乙</a></span></div>
</nav>
</body></html>
"""


class MultiSourceScraperTests(unittest.TestCase):
    def test_parse_jav321_html(self):
        meta = scraper.parse_jav321_html(JAV321_HTML, "SSIS-001")
        self.assertEqual(meta["title"], "SSIS-001 テスト作品 完全版")
        self.assertEqual(meta["code"], "SSIS-001")
        self.assertEqual(meta["cover"], "https://img.example/321.jpg")
        self.assertEqual(meta["release_date"], "2026-01-09")
        self.assertEqual(meta["actress"], ["演员乙"])
        self.assertEqual(meta["studio"], "S1")

    def test_parse_javdb_detail_html(self):
        meta = scraper.parse_javdb_detail_html(JAVDB_DETAIL_HTML, "SSIS-001")
        self.assertEqual(meta["title"], "SSIS-001 テスト作品")
        self.assertEqual(meta["cover"], "https://jdb.example/cover.jpg")
        self.assertEqual(meta["release_date"], "2026-01-09")
        self.assertEqual(meta["actress"], ["演员乙"])
        self.assertEqual(meta["studio"], "S1")

    def test_provider_javbus_via_fake_client(self):
        client = FakeClient({("GET", "/SSIS-001"): FakeResp(200, text=JAVBUS_HTML)})
        meta = scraper.provider_javbus("ssis-001", client)
        self.assertIn("新・世界一", meta["title"])
        self.assertEqual(meta["error"], "")

    def test_provider_jav321_posts_form(self):
        client = FakeClient({("POST", "/search"): FakeResp(200, text=JAV321_HTML)})
        meta = scraper.provider_jav321("ssis-001", client)
        self.assertEqual(meta["title"], "SSIS-001 テスト作品 完全版")
        self.assertEqual(client.calls[0]["data"], {"sn": "SSIS-001"})

    def test_provider_javdb_search_then_detail_with_cookies(self):
        client = FakeClient(
            {
                ("GET", "/search?q=SSIS-001"): FakeResp(200, text=JAVDB_LIST_HTML),
                ("GET", "/v/abcd1234"): FakeResp(200, text=JAVDB_DETAIL_HTML),
            }
        )
        meta = scraper.provider_javdb("ssis-001", client)
        self.assertEqual(meta["title"], "SSIS-001 テスト作品")
        self.assertEqual(meta["studio"], "S1")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["cookies"], {"over18": "1", "locale": "zh"})
        self.assertEqual(client.calls[1]["cookies"], {"over18": "1", "locale": "zh"})
        self.assertTrue(client.calls[1]["url"].endswith("/v/abcd1234"))

    def test_provider_javdb_no_results(self):
        client = FakeClient({("GET", "/search"): FakeResp(200, text="<html>nothing</html>")})
        meta = scraper.provider_javdb("ABC-123", client)
        self.assertEqual(meta["title"], "")
        self.assertIn("搜索结果为空", meta["error"])

    def test_provider_http_error_and_exception_no_raise(self):
        meta = scraper.provider_jav321("ABC-123", FakeClient({("POST", "/search"): FakeResp(503)}))
        self.assertIn("HTTP 503", meta["error"])
        meta = scraper.provider_javdb("ABC-123", FakeClient(error=RuntimeError("net down")))
        self.assertIn("请求异常", meta["error"])

    def test_multi_source_order_first_success_wins(self):
        cfg = config_store.normalize_config({"scrape": {"sources": ["jav321", "javbus"]}})
        client = FakeClient(
            {
                ("POST", "/search"): FakeResp(200, text=JAV321_HTML),
                ("GET", "/SSIS-001"): FakeResp(200, text=JAVBUS_HTML),
            }
        )
        meta = scraper.fetch_metadata_multi("SSIS-001", cfg, http_client=client)
        self.assertEqual(meta["source"], "jav321")
        self.assertIn("テスト作品", meta["title"])
        # 第一个源命中即停，不再请求 javbus
        self.assertEqual([c["method"] for c in client.calls], ["POST"])

    def test_multi_source_falls_through_to_next(self):
        cfg = config_store.normalize_config({"scrape": {"sources": ["javdb", "jav321"]}})
        client = FakeClient(
            {
                ("GET", "/search"): FakeResp(200, text="<html>empty</html>"),
                ("POST", "/search"): FakeResp(200, text=JAV321_HTML),
            }
        )
        meta = scraper.fetch_metadata_multi("SSIS-001", cfg, http_client=client)
        self.assertEqual(meta["source"], "jav321")
        self.assertEqual(len(meta["errors"]), 1)
        self.assertEqual(meta["errors"][0]["source"], "javdb")

    def test_multi_source_all_fail_returns_errors(self):
        client = FakeClient({})
        meta = scraper.fetch_metadata_multi("ABC-123", http_client=client)
        self.assertEqual(meta["title"], "")
        self.assertEqual(meta["error"], "所有来源均未找到")
        self.assertEqual([e["source"] for e in meta["errors"]], ["javbus", "jav321", "javdb"])
        self.assertTrue(all(e["error"] for e in meta["errors"]))

    def test_multi_source_does_not_close_external_client(self):
        client = FakeClient({("GET", "/SSIS-001"): FakeResp(200, text=JAVBUS_HTML)})
        scraper.fetch_metadata_multi("SSIS-001", http_client=client)
        self.assertFalse(client.closed)

    def test_multi_source_proxy_passed_to_httpx_client(self):
        cfg = config_store.normalize_config(
            {"scrape": {"proxy": "http://user:pass@127.0.0.1:7890", "sources": ["javbus"]}}
        )
        captured = {}

        class FakeHttpxClient:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                self.closed = False

            def get(self, url, **kwargs):
                return FakeResp(200, text=JAVBUS_HTML)

            def close(self):
                self.closed = True

        with mock.patch.object(httpx, "Client", FakeHttpxClient):
            meta = scraper.fetch_metadata_multi("SSIS-001", cfg)
        self.assertEqual(meta["source"], "javbus")
        self.assertEqual(captured.get("proxy"), "http://user:pass@127.0.0.1:7890")
        self.assertEqual(captured.get("timeout"), scraper.DEFAULT_TIMEOUT)
        self.assertTrue(captured.get("follow_redirects"))

    def test_multi_source_no_proxy_passes_none(self):
        captured = {}

        class FakeHttpxClient:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def get(self, url, **kwargs):
                return FakeResp(404)

            def close(self):
                pass

        with mock.patch.object(httpx, "Client", FakeHttpxClient):
            meta = scraper.fetch_metadata_multi("ABC-123", {})
        self.assertIsNone(captured.get("proxy"))
        self.assertEqual(meta["error"], "所有来源均未找到")

    def test_multi_source_empty_code(self):
        meta = scraper.fetch_metadata_multi("   ", {})
        self.assertEqual(meta["code"], "")
        self.assertEqual(meta["errors"], [])

    def test_default_source_order_used_when_config_missing(self):
        client = FakeClient({("GET", "/SSIS-001"): FakeResp(200, text=JAVBUS_HTML)})
        meta = scraper.fetch_metadata_multi("SSIS-001", None, http_client=client)
        self.assertEqual(meta["source"], "javbus")


# ── 刮削配置：来源规范化 / 代理加密 ───────────────────────────────────────


class ScrapeConfigTests(TempDirMixin):
    def _store(self):
        store = config_store.ConfigStore(self.tmp)
        store.load()
        return store

    def test_sources_normalized_case_and_dedup(self):
        cfg = config_store.normalize_config(
            {"scrape": {"sources": ["JavBus", "jav321", "javbus", " unknown ", "JAVDB"]}}
        )
        self.assertEqual(cfg["scrape"]["sources"], ["javbus", "jav321", "javdb"])

    def test_sources_illegal_type_rejected(self):
        with self.assertRaises(config_store.ConfigValidationError):
            config_store.normalize_config({"scrape": {"sources": "javbus"}})

    def test_sources_max_items(self):
        with self.assertRaises(config_store.ConfigValidationError):
            config_store.normalize_config({"scrape": {"sources": ["javbus"] * 21}})

    def test_proxy_encrypted_on_disk_and_public_only_has_flag(self):
        store = self._store()
        saved = store.update({"scrape": {"proxy": "http://user:pass@127.0.0.1:7890"}})
        self.assertTrue(saved["scrape"]["proxyEnc"].startswith("enc:v1:"))
        with open(os.path.join(self.tmp, "config.json"), encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertNotIn("user:pass", raw_text)
        self.assertEqual(config_store.scrape_proxy(saved), "http://user:pass@127.0.0.1:7890")

        public = config_store.public_config(saved)
        self.assertEqual(public["scrape"]["hasProxy"], True)
        self.assertNotIn("proxy", public["scrape"])
        self.assertNotIn("proxyEnc", public["scrape"])
        public_text = json.dumps(public, ensure_ascii=False)
        self.assertNotIn("user:pass", public_text)
        self.assertNotIn(saved["scrape"]["proxyEnc"], public_text)

    def test_update_without_proxy_keeps_old(self):
        store = self._store()
        store.update({"scrape": {"proxy": "http://old:secret@1.2.3.4:8080"}})
        saved = store.update({"scrape": {"sources": ["jav321"]}})
        self.assertEqual(config_store.scrape_proxy(saved), "http://old:secret@1.2.3.4:8080")
        self.assertEqual(saved["scrape"]["sources"], ["jav321"])

    def test_clear_proxy(self):
        store = self._store()
        store.update({"scrape": {"proxy": "http://old:secret@1.2.3.4:8080"}})
        saved = store.update({"scrape": {"proxy": ""}})
        self.assertEqual(saved["scrape"]["proxyEnc"], "")
        self.assertEqual(config_store.scrape_proxy(saved), "")
        self.assertFalse(config_store.public_config(saved)["scrape"]["hasProxy"])

    def test_old_config_without_proxy_has_no_proxy(self):
        store = self._store()
        with open(os.path.join(self.tmp, "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "scrape": {"enabled": True, "sources": ["javbus"]}}, fh)
        store._cache = None
        cfg = store.load()
        self.assertEqual(cfg["scrape"]["proxyEnc"], "")
        self.assertFalse(config_store.public_config(cfg)["scrape"]["hasProxy"])
        self.assertEqual(config_store.scrape_proxy({}), "")


# ── 归档结果 → 入库缓存存活性 ─────────────────────────────────────────────


class ArchiveLibraryStateTests(TempDirMixin):
    def test_archive_result_alive_until_directory_removed(self):
        import shutil

        from backend.services import library_link

        cfg = {"archiveDir": os.path.join(self.tmp, "archive")}
        result = scraper.archive(
            cfg, "ABC-123", {"code": "ABC-123", "title": "ABC-123 归档测试"}
        )
        self.assertTrue(result["ok"], result)
        row = {
            "in_library": 1,
            "provider": "folder",
            "matched_by": "archive",
            "path": result["output_path"],
        }
        self.assertTrue(library_link._cached_row_alive(row))
        shutil.rmtree(result["output_path"])
        self.assertFalse(library_link._cached_row_alive(row))

    def test_cached_row_alive_edge_cases(self):
        from backend.services import library_link

        self.assertFalse(library_link._cached_row_alive(None))
        self.assertFalse(library_link._cached_row_alive({"in_library": 0}))
        self.assertFalse(library_link._cached_row_alive({"in_library": "x"}))
        self.assertFalse(
            library_link._cached_row_alive(
                {
                    "in_library": 1,
                    "provider": "folder",
                    "matched_by": "archive",
                    "path": "",
                }
            )
        )
        # 普通目录扫描行：目录里仍有媒体文件才算在库（nfo 空壳/目录消失不算）
        self.assertTrue(
            library_link._cached_row_alive(
                {"in_library": 1, "provider": "emby", "matched_by": "emby:path"}
            )
        )
        import tempfile

        def _write(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"x")

        with tempfile.TemporaryDirectory() as td:
            def row_for(dirname, matched_by="folder:filename"):
                return {
                    "in_library": 1,
                    "provider": "folder",
                    "matched_by": matched_by,
                    "path": os.path.join(td, dirname),
                }

            # 目录 + 视频文件 → 在库
            _write(os.path.join(td, "A-001", "A-001.mp4"))
            self.assertTrue(library_link._cached_row_alive(row_for("A-001")))
            # 只剩 nfo/海报空壳 → 不在库
            _write(os.path.join(td, "B-002", "B-002.nfo"))
            _write(os.path.join(td, "B-002", "poster.jpg"))
            self.assertFalse(
                library_link._cached_row_alive(row_for("B-002", "folder:nfo"))
            )
            # .strm 也算媒体文件（转存网盘场景）
            _write(os.path.join(td, "C-003", "C-003.strm"))
            self.assertTrue(
                library_link._cached_row_alive(row_for("C-003", "folder:folder"))
            )
            # 目录整个消失 → 不在库
            self.assertFalse(
                library_link._cached_row_alive(row_for("D-004", "folder:nfo"))
            )

    def test_mark_archived_invalid_input_false(self):
        from backend.services import library_link

        self.assertFalse(library_link.mark_archived("", "/tmp/x"))
        self.assertFalse(library_link.mark_archived("ABC-123", ""))


if __name__ == "__main__":
    unittest.main()
