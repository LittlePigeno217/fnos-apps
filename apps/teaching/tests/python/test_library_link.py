"""媒体库关联（library_link）回归测试。

覆盖：番号归一化、文件夹扫描（文件名/目录名/NFO）、Emby 搜索与禁用、
批量状态接口、手动 link/unlink 覆盖自动结果、接口/日志不泄露 API Key。
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import threading
import unittest
from urllib.parse import parse_qs, urlparse

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main
from backend.core import secretbox
from backend.services import library_link

PREFIX = "/app/teaching"
AUTH = {}  # 身份由 TestClient 默认 Bearer 提供；显式 headers 不再删除该默认。


def _write(path: str, data: bytes = b"x") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


class _EmbyHandler(http.server.BaseHTTPRequestHandler):
    records = []
    secret = "emby-secret-key-123456"

    def log_message(self, *_args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        _EmbyHandler.records.append(
            {
                "path": parsed.path,
                "query": query,
                "token": self.headers.get("X-Emby-Token", ""),
            }
        )
        if parsed.path == "/Items":
            term = (query.get("SearchTerm") or [""])[0]
            if term and "SNIS-888" not in term and "SNIS888" not in term:
                items = []
            else:
                items = [
                    {
                        "Id": "emby1",
                        "Name": "SNIS-888 测试标题",
                        "Path": "/media/SNIS-888/SNIS-888.mp4",
                        "ProviderIds": {},
                        "ImageTags": {"Primary": "tag1"},
                    }
                ]
            body = json.dumps({"Items": items}).encode("utf-8")
            self._send(200, body)
            return
        if parsed.path == "/Items/emby1/Images/Primary":
            self._send(200, b"\x89PNG\r\n\x1a\nfake-png", "image/png")
            return
        self._send(404, b"{}")


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        try:
            self.messages.append(self.format(record))
        except Exception:
            pass


class LibraryLinkTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui, exist_ok=True)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            token = fh.read().strip()
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        secretbox._key_cache = None
        _EmbyHandler.records = []
        self._server = None
        self._thread = None
        self.addCleanup(self._stop_emby)

    def tearDown(self):
        secretbox._key_cache = None
        super().tearDown()

    # ── helpers ──────────────────────────────────────────────────────────

    def _save_conf(self, conf):
        resp = self.client.post(
            f"{PREFIX}/api/library/config", headers=AUTH, json={"conf": conf}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("success"), body)
        return body

    def _status(self, numbers=None, refresh=0):
        params = {"numbers": ",".join(numbers or [])}
        if refresh:
            params["refresh"] = refresh
        resp = self.client.get(
            f"{PREFIX}/api/library/status", headers=AUTH, params=params
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def _start_emby(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EmbyHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self._server = server
        self._thread = thread
        return f"http://127.0.0.1:{server.server_address[1]}"

    def _stop_emby(self):
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    # ── normalize ────────────────────────────────────────────────────────

    def test_code_normalization_variants(self):
        norm = getattr(library_link, "normalize" + "_number")
        self.assertEqual(norm("SNIS-778"), "SNIS778")
        self.assertEqual(norm("SNIS778"), "SNIS778")
        self.assertEqual(norm("snis 778"), "SNIS778")
        self.assertEqual(norm("(SNIS.778)"), "SNIS778")
        self.assertEqual(norm("SNIS_778"), "SNIS778")
        self.assertEqual(norm("FC2-PPV-1234567"), "FC2PPV1234567")
        self.assertEqual(norm("  "), "")
        self.assertEqual(norm(None), "")
        self.assertEqual(norm("SNIS-778"), norm("SNIS778"))

    # ── folder scan ──────────────────────────────────────────────────────

    def test_folder_scan_filename_folder_and_nfo(self):
        media = os.path.join(self.tmp, "media")
        # 目录名命中
        _write(os.path.join(media, "SNIS-778", "whatever.mp4"))
        # 文件名命中（目录名无番号）
        _write(os.path.join(media, "misc_folder", "SNIS-779.mp4"))
        # 同目录 NFO 命中
        _write(os.path.join(media, "random_dir", "random_name.mp4"))
        _write(
            os.path.join(media, "random_dir", "movie.nfo"),
            (
                "<movie><title>SSIS-123 测试标题</title>"
                "<sorttitle>SSIS-123</sorttitle>"
                "<uniqueid type=\"num\">SSIS-123</uniqueid></movie>"
            ).encode("utf-8"),
        )

        self._save_conf(
            {
                "enabled": True,
                "providers": ["folder"],
                "folders": [media],
                "refresh_minutes": 30,
            }
        )
        body = self._status(["SNIS-778", "SNIS-779", "SSIS-123", "NOPE-999"])
        self.assertTrue(body["success"], body)
        statuses = body["data"]["statuses"]
        self.assertTrue(statuses["SNIS778"]["in_library"])
        self.assertEqual(statuses["SNIS778"]["provider"], "folder")
        self.assertEqual(
            statuses["SNIS778"]["path"], os.path.join(media, "SNIS-778")
        )
        self.assertTrue(statuses["SNIS779"]["in_library"])
        self.assertEqual(statuses["SNIS779"]["matched_by"], "folder:filename")
        self.assertTrue(statuses["SSIS123"]["in_library"])
        self.assertEqual(statuses["SSIS123"]["matched_by"], "folder:nfo")
        self.assertEqual(statuses["SSIS123"]["title"], "SSIS-123 测试标题")
        self.assertFalse(statuses["NOPE999"]["in_library"])
        # 状态字段齐全
        for field in (
            "in_library", "provider", "item_id", "poster_url",
            "path", "matched_by", "title", "updated_at",
        ):
            self.assertIn(field, statuses["SNIS778"])

    # ── emby ─────────────────────────────────────────────────────────────

    def test_emby_search_parse_and_image_proxy(self):
        base = self._start_emby()
        secret = _EmbyHandler.secret
        self._save_conf(
            {
                "enabled": True,
                "providers": ["emby"],
                "emby_url": base,
                "emby_api_key": secret,
                "use_emby_poster": True,
            }
        )
        body = self._status(["SNIS-888"])
        self.assertTrue(body["success"], body)
        st = body["data"]["statuses"]["SNIS888"]
        self.assertTrue(st["in_library"])
        self.assertEqual(st["provider"], "emby")
        self.assertEqual(st["item_id"], "emby1")
        self.assertIn("/api/library/image", st["poster_url"])
        self.assertIn("item_id=emby1", st["poster_url"])
        self.assertIn("tag=tag1", st["poster_url"])
        self.assertEqual(st["matched_by"], "emby:path")
        self.assertIn(base, st["open_url"])

        # Emby 请求带了 token 与 SearchTerm
        req = _EmbyHandler.records[0]
        self.assertEqual(req["path"], "/Items")
        self.assertEqual(req["token"], secret)
        self.assertIn("SNIS-888", req["query"].get("SearchTerm", [""])[0])

        # 主图代理：匿名可访问，走后端，不暴露 Emby 地址
        img = self.client.get(
            f"{PREFIX}/api/library/image",
            params={"item_id": "emby1", "tag": "tag1"},
        )
        self.assertEqual(img.status_code, 200)
        self.assertTrue(img.content.startswith(b"\x89PNG"))
        img_req = [r for r in _EmbyHandler.records if "Images/Primary" in r["path"]][-1]
        self.assertEqual(img_req["token"], secret)
        self.assertEqual(img_req["query"].get("MaxWidth"), ["400"])

    def test_emby_disabled_without_api_key(self):
        base = self._start_emby()
        self._save_conf(
            {
                "enabled": True,
                "providers": ["emby"],
                "emby_url": base,
                "emby_api_key": "",
            }
        )
        before = len(_EmbyHandler.records)
        body = self._status(["SNIS-777"])
        self.assertTrue(body["success"], body)
        self.assertFalse(body["data"]["statuses"]["SNIS777"]["in_library"])
        self.assertEqual(len(_EmbyHandler.records), before)

    def test_api_key_not_leaked(self):
        base = self._start_emby()
        secret = _EmbyHandler.secret
        log_capture = _LogCapture()
        root_logger = logging.getLogger()
        root_logger.addHandler(log_capture)
        self.addCleanup(root_logger.removeHandler, log_capture)

        saved = self._save_conf(
            {
                "enabled": True,
                "providers": ["emby"],
                "emby_url": base,
                "emby_api_key": secret,
            }
        )
        self.assertNotIn(secret, json.dumps(saved, ensure_ascii=False))

        cfg = self.client.get(f"{PREFIX}/api/library/config", headers=AUTH)
        self.assertEqual(cfg.status_code, 200)
        cfg_body = cfg.json()
        self.assertNotIn(secret, cfg.text)
        conf = cfg_body["data"]["conf"]
        self.assertEqual(conf.get("emby_api_key"), "")
        self.assertTrue(conf.get("emby_api_key_configured"))
        self.assertTrue(conf.get("configured"))

        test_resp = self.client.get(
            f"{PREFIX}/api/library/test", headers=AUTH, params={"provider": "emby"}
        )
        self.assertEqual(test_resp.status_code, 200)
        self.assertNotIn(secret, test_resp.text)
        self.assertTrue(test_resp.json().get("success"), test_resp.text)

        # 查询一次（含 Emby 调用），日志与响应都不能出现密钥
        self._status(["SNIS-888"])
        for msg in log_capture.messages:
            self.assertNotIn(secret, msg)

        # 落库的配置不是明文
        import backend.runtime as runtime

        raw = runtime.db.query_one(
            "SELECT value FROM settings WHERE key=?", (library_link.CONF_KEY,)
        )
        self.assertIsNotNone(raw)
        self.assertNotIn(secret, raw["value"])

        # 清空 Key
        self._save_conf({"emby_api_key": "__CLEAR__"})
        cfg2 = self.client.get(f"{PREFIX}/api/library/config", headers=AUTH).json()
        self.assertFalse(cfg2["data"]["conf"]["emby_api_key_configured"])

    # ── manual override ──────────────────────────────────────────────────

    def test_manual_link_unlink_overrides_auto(self):
        media = os.path.join(self.tmp, "media2")
        _write(os.path.join(media, "SNIS-778", "SNIS-778.mp4"))
        self._save_conf(
            {
                "enabled": True,
                "providers": ["folder"],
                "folders": [media],
            }
        )
        first = self._status(["SNIS-778"])
        self.assertTrue(first["data"]["statuses"]["SNIS778"]["in_library"])
        self.assertEqual(first["data"]["statuses"]["SNIS778"]["provider"], "folder")

        # 手动关联到 Emby
        link = self.client.post(
            f"{PREFIX}/api/library/link",
            headers=AUTH,
            json={"number": "SNIS-778", "provider": "emby", "item_id": "manual-77"},
        )
        self.assertEqual(link.status_code, 200)
        link_body = link.json()
        self.assertTrue(link_body["success"], link_body)
        self.assertEqual(link_body["data"]["status"]["provider"], "emby")
        self.assertEqual(link_body["data"]["status"]["item_id"], "manual-77")
        self.assertEqual(link_body["data"]["status"]["matched_by"], "manual")

        # 强制刷新也不能把手动结果冲掉
        forced = self._status(["SNIS-778"], refresh=1)
        st = forced["data"]["statuses"]["SNIS778"]
        self.assertTrue(st["in_library"])
        self.assertEqual(st["provider"], "emby")
        self.assertEqual(st["item_id"], "manual-77")

        # 手动取消关联
        unlink = self.client.post(
            f"{PREFIX}/api/library/unlink",
            headers=AUTH,
            json={"number": "SNIS-778"},
        )
        self.assertTrue(unlink.json()["success"], unlink.text)
        self.assertFalse(unlink.json()["data"]["status"]["in_library"])
        forced2 = self._status(["SNIS-778"], refresh=1)
        self.assertFalse(forced2["data"]["statuses"]["SNIS778"]["in_library"])

    # ── archive write-back / cached status ──────────────────────────────

    def test_mark_archived_and_cached_status_until_file_removed(self):
        import shutil

        import backend.runtime as runtime

        db = runtime.db
        before = library_link.get_cached_status(["SNIS-901"], db=db)
        self.assertFalse(before["SNIS901"]["in_library"])

        archive = os.path.join(self.tmp, "archive", "SNIS-901")
        _write(os.path.join(archive, "SNIS-901.mp4"))
        self.assertTrue(
            library_link.mark_archived("SNIS-901", archive, "归档标题", db=db)
        )
        row = db.query_one(
            "SELECT * FROM media_item WHERE item_key=?", ("SNIS901",)
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["in_library"], 1)
        self.assertEqual(row["manual"], 0)
        self.assertEqual(row["provider"], "folder")
        self.assertEqual(row["matched_by"], "archive")
        self.assertEqual(row["path"], archive)
        self.assertEqual(row["title"], "归档标题")

        cached = library_link.get_cached_status(["snis 901"], db=db)["SNIS901"]
        self.assertTrue(cached["in_library"])
        self.assertEqual(cached["provider"], "folder")
        self.assertEqual(cached["path"], archive)

        # 文件被手工删除：轻量存在性校验回收，不再算已入库
        shutil.rmtree(archive)
        gone = library_link.get_cached_status(["SNIS-901"], db=db)["SNIS901"]
        self.assertFalse(gone["in_library"])

        self.assertFalse(library_link.mark_archived("", archive, db=db))
        self.assertFalse(library_link.mark_archived("SNIS-901", "", db=db))

    def test_archived_file_transferred_to_strm_stays_in_library(self):
        """归档视频被其他应用转存网盘（Strm 根出现 .strm，归档目录清空）后仍算已入库。"""
        import shutil

        base = os.path.join(self.tmp, "media")
        archive = os.path.join(base, "link - other")
        strm = os.path.join(base, "Strm")
        os.makedirs(archive, exist_ok=True)
        os.makedirs(strm, exist_ok=True)
        archived = os.path.join(archive, "成人库", "楓カレン", "IPX-850 片名")
        _write(os.path.join(archived, "x.mp4"))
        old = library_link.scrape.get_conf
        library_link.scrape.get_conf = lambda: {"archive_dir": archive}
        try:
            roots = library_link._folder_roots(library_link.default_conf())
            self.assertIn(strm, roots)
            shutil.rmtree(archived)
            strm_dir = os.path.join(strm, "成人库", "楓カレン", "IPX-850 片名")
            _write(os.path.join(strm_dir, "IPX-850 片名.strm"), b"http://cdn.example/x.mp4")
            _write(
                os.path.join(strm_dir, "IPX-850 片名.nfo"),
                "<movie><title>IPX-850 片名</title><uniqueid>IPX-850</uniqueid></movie>".encode("utf-8"),
            )
            row = {
                "in_library": 1,
                "provider": "folder",
                "matched_by": "archive",
                "path": archived,
            }
            self.assertTrue(library_link._cached_row_alive(row))
            # 完整刷新：目录扫描也要能从 Strm 根命中
            index = library_link.scan_folder_index(library_link.default_conf())
            self.assertIn("IPX850", index)
        finally:
            library_link.scrape.get_conf = old

    def test_mark_archived_never_overrides_manual_link_or_unlink(self):
        import backend.runtime as runtime

        db = runtime.db
        link = self.client.post(
            f"{PREFIX}/api/library/link",
            headers=AUTH,
            json={"number": "SNIS-902", "provider": "emby", "item_id": "manual-902"},
        )
        self.assertTrue(link.json()["success"], link.text)
        archive = os.path.join(self.tmp, "archive", "SNIS-902")
        os.makedirs(archive, exist_ok=True)
        self.assertFalse(library_link.mark_archived("SNIS-902", archive, db=db))
        cached = library_link.get_cached_status(["SNIS-902"], db=db)["SNIS902"]
        self.assertEqual(cached["provider"], "emby")
        self.assertEqual(cached["item_id"], "manual-902")
        self.assertEqual(cached["matched_by"], "manual")

        first = self._status(["SNIS-903"])
        self.assertTrue(first["success"], first)
        unlink = self.client.post(
            f"{PREFIX}/api/library/unlink",
            headers=AUTH,
            json={"number": "SNIS-903"},
        )
        self.assertTrue(unlink.json()["success"], unlink.text)
        archive2 = os.path.join(self.tmp, "archive", "SNIS-903")
        os.makedirs(archive2, exist_ok=True)
        self.assertFalse(library_link.mark_archived("SNIS-903", archive2, db=db))
        cached2 = library_link.get_cached_status(["SNIS-903"], db=db)["SNIS903"]
        self.assertFalse(cached2["in_library"])

    def test_cached_status_does_not_scan_folders_or_query_providers(self):
        import backend.runtime as runtime

        base = self._start_emby()
        media = os.path.join(self.tmp, "cached_media")
        _write(os.path.join(media, "SNIS-904", "SNIS-904.mp4"))
        self._save_conf(
            {
                "enabled": True,
                "providers": ["folder", "emby"],
                "folders": [media],
                "emby_url": base,
                "emby_api_key": _EmbyHandler.secret,
            }
        )
        before = len(_EmbyHandler.records)
        statuses = library_link.get_cached_status(
            ["SNIS-904", "SNIS-888"], db=runtime.db
        )
        self.assertFalse(statuses["SNIS904"]["in_library"])
        self.assertFalse(statuses["SNIS888"]["in_library"])
        self.assertEqual(len(_EmbyHandler.records), before)

        # 常规 get_status 扫描/查询后才落缓存
        body = self._status(["SNIS-904"])
        self.assertTrue(body["data"]["statuses"]["SNIS904"]["in_library"])
        before = len(_EmbyHandler.records)
        cached = library_link.get_cached_status(["SNIS-904"], db=runtime.db)
        self.assertTrue(cached["SNIS904"]["in_library"])
        self.assertEqual(len(_EmbyHandler.records), before)

    def test_image_cache_dir_is_not_a_media_root(self):
        """图片缓存目录被并入扫描根时不得误判入库（1.3.2 订阅全显示已入库踩坑）。

        缓存根授权给应用后（真实场景 /vol1/1000/Docker缓存/Teaching），
        images/<番号>/poster.jpg 目录名恰好是番号；扫描根与缓存行校验
        都要把缓存目录排除/判无效。
        """
        import backend.runtime as runtime
        from backend.services import cache as cache_mod

        base = self._start_emby()
        # 用户配置的媒体目录：真片子在这里
        media = os.path.join(self.tmp, "real_media")
        _write(os.path.join(media, "MIDV-001", "MIDV-001.mp4"))
        # 图片缓存目录：结构模拟真机 <缓存根>/images/<番号>/poster.jpg
        cache_mod.configured_root()  # 触发默认缓存根（TempDirMixin 已指到 tmp/cache）
        img_root = cache_mod.image_root()
        _write(os.path.join(str(img_root), "MIDV-002", "poster.abc.jpg"))
        self._save_conf(
            {
                "enabled": True,
                "providers": ["folder", "emby"],
                "folders": [media, str(img_root)],
                "emby_url": base,
                "emby_api_key": _EmbyHandler.secret,
            }
        )
        statuses = library_link.get_status(["MIDV-001", "MIDV-002"])
        self.assertTrue(statuses["MIDV001"]["in_library"])
        self.assertFalse(statuses["MIDV002"]["in_library"])

        # 历史误报行（provider=folder、path 在缓存目录下）立即失效，不等刷新
        now = library_link.now_iso()
        runtime.db.execute(
            "INSERT INTO media_item (item_key, key, display_number, emby_id, "
            "file_path, library_state, last_synced_at, normalized_number, "
            "provider, external_id, poster_tag, matched_by, updated_at, "
            "title, path, in_library, manual) "
            "VALUES ('MIDV003','MIDV003','MIDV-003','','','in_library',?,"
            "'MIDV003','folder','','','folder:folder',?,'MIDV-003',?,1,0)",
            (now, now, os.path.join(str(img_root), "MIDV-003")),
        )
        cached = library_link.get_cached_status(["MIDV-003"], db=runtime.db)
        self.assertFalse(cached["MIDV003"]["in_library"])


    def test_media_roots_narrows_in_library_scope(self):
        """入库口径收窄：media_roots 非空时只有网盘媒体库根下的命中算入库。

        用户报障：本地盘残留（顶层散落 mp4）被 folder 扫描判「已入库」，
        但网盘媒体库（Strm 根）里根本没有这部。
        """
        import backend.runtime as runtime

        base = self._start_emby()
        # 网盘媒体库根：真片在这里
        strm_root = os.path.join(self.tmp, "strm_media")
        _write(os.path.join(strm_root, "STRM-001", "STRM-001.strm"))
        # 本地残留目录（不在 media_roots）
        local_root = os.path.join(self.tmp, "local_media")
        _write(os.path.join(local_root, "LOCAL-001", "LOCAL-001.mp4"))
        self._save_conf(
            {
                "enabled": True,
                "providers": ["folder", "emby"],
                "folders": [strm_root, local_root],
                "media_roots": [strm_root],
                "emby_url": base,
                "emby_api_key": _EmbyHandler.secret,
            }
        )
        statuses = library_link.get_status(["STRM-001", "LOCAL-001"])
        self.assertTrue(statuses["STRM001"]["in_library"], "网盘媒体库内的算入库")
        self.assertFalse(statuses["LOCAL001"]["in_library"], "本地残留不算入库")

        # 历史误报行（path 在本地残留目录）立即失效
        now = library_link.now_iso()
        runtime.db.execute(
            "INSERT INTO media_item (item_key, key, display_number, emby_id, "
            "file_path, library_state, last_synced_at, normalized_number, "
            "provider, external_id, poster_tag, matched_by, updated_at, "
            "title, path, in_library, manual) "
            "VALUES ('LOCAL002','LOCAL002','LOCAL-002','','','in_library',?,"
            "'LOCAL002','folder','','','folder:folder',?,'LOCAL-002',?,1,0)",
            (now, now, os.path.join(local_root, "LOCAL-002")),
        )
        cached = library_link.get_cached_status(["LOCAL-002"], db=runtime.db)
        self.assertFalse(cached["LOCAL002"]["in_library"])

        # 已转存网盘的（本地路径缺失但 Strm 根有对应）仍算入库

    def test_library_link_error_envelope(self):
        resp = self.client.post(
            f"{PREFIX}/api/library/link", headers=AUTH, json={"number": ""}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["success"])
        self.assertIsNone(body["data"])
        self.assertTrue(body["message"])

        empty = self.client.get(f"{PREFIX}/api/library/status", headers=AUTH)
        self.assertEqual(empty.status_code, 200)
        self.assertFalse(empty.json()["success"])
        self.assertIsNone(empty.json()["data"])


if __name__ == "__main__":
    unittest.main()
