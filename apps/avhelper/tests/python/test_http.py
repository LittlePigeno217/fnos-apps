"""HTTP 层：前缀剥离、health、401、跨站 403、Bearer 兜底、配置布尔视图、静态路径穿越。"""

import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main

PREFIX = "/app/avhelper"


class HttpTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(os.path.join(self.ui, "assets"))
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>AVHelper</html>")
        with open(os.path.join(self.ui, "assets", "app.js"), "w", encoding="utf-8") as fh:
            fh.write("console.log('ok')")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            self.token = fh.read().strip()

    def test_health_with_and_without_prefix(self):
        for path in (f"{PREFIX}/api/health", "/api/health"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["data"]["service"], "avhelper")
            self.assertEqual(body["data"]["version"], "0.1.0")
            self.assertIn("python", body["data"])

    def test_unauthorized_without_identity(self):
        resp = self.client.get(f"{PREFIX}/api/config")
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(resp.json()["error"]["code"], "unauthorized")

    def test_bearer_fallback(self):
        resp = self.client.get(f"{PREFIX}/api/config", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(resp.status_code, 200)
        resp_bad = self.client.get(f"{PREFIX}/api/config", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(resp_bad.status_code, 401)

    def test_trim_userid_passes(self):
        resp = self.client.get(f"{PREFIX}/api/config", headers={"x-trim-userid": "1000"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["version"], 1)
        self.assertIn("hasPassword", data["downloader"])

    def test_cross_site_origin_forbidden(self):
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers={"x-trim-userid": "1000", "Origin": "https://evil.example", "Host": "nas.local"},
            json={"mediaRoot": "/x"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["error"]["code"], "cross_site_forbidden")

    def test_same_origin_write_allowed(self):
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers={"x-trim-userid": "1000", "Origin": "http://nas.local:5666", "Host": "nas.local:5666"},
            json={"mediaRoot": "/vol1/media"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["mediaRoot"], "/vol1/media")

    def test_config_public_view_hides_secrets(self):
        self.client.put(
            f"{PREFIX}/api/config",
            headers={"x-trim-userid": "1000"},
            json={
                "sites": [{"id": "s1", "type": "mteam", "apiKey": "secret-key", "cookie": "secret-cookie"}],
                "downloader": {"host": "1.2.3.4", "port": 8080, "password": "secret-pass"},
            },
        )
        data = self.client.get(f"{PREFIX}/api/config", headers={"x-trim-userid": "1000"}).json()["data"]
        site = data["sites"][0]
        self.assertTrue(site["hasApiKey"])
        self.assertTrue(site["hasCookie"])
        self.assertTrue(data["downloader"]["hasPassword"])
        raw = str(data)
        self.assertNotIn("secret-key", raw)
        self.assertNotIn("secret-cookie", raw)
        self.assertNotIn("secret-pass", raw)

    def test_static_serving_and_traversal(self):
        resp = self.client.get(f"{PREFIX}/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("AVHelper", resp.text)
        resp_js = self.client.get(f"{PREFIX}/assets/app.js")
        self.assertEqual(resp_js.status_code, 200)
        self.assertIn("console.log", resp_js.text)
        # 路径穿越：FastAPI/Starlette 会先规范化 ../，落到不存在路径 → 404；编码穿越也不得读出上层文件
        for bad in (f"{PREFIX}/../data/auth_token", f"{PREFIX}/%2e%2e/%2e%2e/etc/passwd", f"{PREFIX}/assets/../../data/auth_token"):
            resp_bad = self.client.get(bad)
            self.assertIn(resp_bad.status_code, (403, 404))
            self.assertNotIn(self.token, resp_bad.text)

    def test_resolve_static_file_blocks_escape(self):
        ui = os.path.abspath(self.ui)
        self.assertIsNone(main.resolve_static_file(__import__("pathlib").Path(ui), "/../data/auth_token"))
        self.assertIsNone(main.resolve_static_file(__import__("pathlib").Path(ui), "/a\x00b"))
        target = main.resolve_static_file(__import__("pathlib").Path(ui), "/assets/app.js")
        self.assertIsNotNone(target)

    def test_write_method_not_allowed_on_static(self):
        resp = self.client.post(f"{PREFIX}/index.html", headers={"x-trim-userid": "1000"})
        self.assertEqual(resp.status_code, 405)


if __name__ == "__main__":
    unittest.main()
