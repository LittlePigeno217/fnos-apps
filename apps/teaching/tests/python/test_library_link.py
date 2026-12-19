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
AUTH = {"x-trim-userid": "1000"}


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
