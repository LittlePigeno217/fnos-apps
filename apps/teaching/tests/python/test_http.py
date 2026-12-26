"""HTTP 层：前缀剥离、health、401、跨站 403、Bearer 兜底、配置布尔视图、静态路径穿越。"""

import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main
from test_audit_auth import UnixGateway
from version import VERSION

PREFIX = "/app/teaching"


class HttpTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(os.path.join(self.ui, "assets"))
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        with open(os.path.join(self.ui, "assets", "app.js"), "w", encoding="utf-8") as fh:
            fh.write("console.log('ok')")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(UnixGateway(self.app))
        self.auth = {"x-trim-userid": "1000", "x-trim-isadmin": "true"}
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            self.token = fh.read().strip()

    def test_health_with_and_without_prefix(self):
        for path in (f"{PREFIX}/api/health", "/api/health"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["data"]["service"], "teaching")
            self.assertEqual(body["data"]["version"], VERSION)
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

    def test_ui_header_does_not_bypass_cross_site_origin(self):
        # UI 标记仅兼容只读，不能代替写请求身份或豁免跨站来源。
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers={
                "x-teaching-ui": "1",
                "Origin": "https://example.com",
                "Host": "nas.local",
            },
            json={"mediaRoot": "/vol1/media"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_same_origin_write_allowed(self):
        resp = self.client.put(
            f"{PREFIX}/api/config",
            headers={**self.auth, "Origin": "http://nas.local:5666", "Host": "nas.local:5666"},
            json={"mediaRoot": "/vol1/media"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["mediaRoot"], "/vol1/media")

    def test_config_public_view_hides_secrets(self):
        self.client.put(
            f"{PREFIX}/api/config",
            headers=self.auth,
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
        self.assertIn("Teaching", resp.text)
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

    def test_update_endpoints_pass_configured_token(self):
        from unittest import mock
        import hotfix

        self.client.put(
            f"{PREFIX}/api/config",
            headers=self.auth,
            json={"github": {"token": "ghp-http-secret"}},
        )
        seen = {}

        def fake_check(app_dir, data_dir, token="", use_cache=False):
            seen["check"] = token
            return {"current_version": "0.1.0", "remote_version": "0.1.0", "changed": [], "up_to_date": True}

        def fake_apply(app_dir, data_dir, creds=None, token=""):
            seen["apply"] = token
            return {"success": True, "applied": [], "message": "ok", "restarting": False, "version": "0.1.0"}

        with mock.patch.object(hotfix, "check_hotfix", fake_check), \
             mock.patch.object(hotfix, "apply_hotfix", fake_apply):
            resp = self.client.get(f"{PREFIX}/api/update/check", headers={"x-trim-userid": "1000"})
            self.assertEqual(resp.status_code, 200)
            resp = self.client.post(f"{PREFIX}/api/update/apply", headers=self.auth, json={})
            self.assertEqual(resp.status_code, 200)
        self.assertEqual(seen["check"], "ghp-http-secret")
        self.assertEqual(seen["apply"], "ghp-http-secret")
        # 公开视图不泄露令牌
        data = self.client.get(f"{PREFIX}/api/config", headers={"x-trim-userid": "1000"}).json()["data"]
        self.assertTrue(data["github"]["hasToken"])
        self.assertNotIn("ghp-http-secret", str(data))
        self.assertNotIn("tokenEnc", str(data))


    def test_cache_root_can_be_changed_and_reset(self):
        from backend.services import cache as cache_service

        saved_env = os.environ.get("CACHE_ROOT")
        saved_boot = cache_service._BOOT_CACHE_ROOT
        cache_service._BOOT_CACHE_ROOT = ""
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            before = self.client.get(f"{PREFIX}/api/cache", headers=headers)
            self.assertEqual(before.status_code, 200)
            data = before.json()["data"]
            self.assertIn("cache_root", data)
            self.assertEqual(data["default_cache_root"], str(cache_service.default_root()))
            self.assertTrue(all(os.path.isabs(p) for p in data["roots"]))

            target = os.path.join(self.tmp, "my-cache")
            resp = self.client.post(
                f"{PREFIX}/api/cache",
                headers=headers,
                json={"max_gb": 2, "cache_root": target},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["success"])
            data = resp.json()["data"]
            self.assertEqual(data["cache_root"], target)
            self.assertEqual(data["max_gb"], 2.0)
            self.assertTrue(os.path.isdir(target))

            # 相对路径必须被拒绝，且不能改动已保存的设置
            bad = self.client.post(
                f"{PREFIX}/api/cache",
                headers=headers,
                json={"cache_root": "relative/cache"},
            )
            self.assertFalse(bad.json()["success"])
            self.assertEqual(
                self.client.get(f"{PREFIX}/api/cache", headers=headers).json()["data"]["cache_root"],
                target,
            )

            reset = self.client.post(f"{PREFIX}/api/cache", headers=headers, json={"cache_root": ""})
            self.assertTrue(reset.json()["success"])
            # 新约定：留空返回空串（前端显示"留空"），实际生效目录回落到 default_root
            self.assertEqual(reset.json()["data"]["cache_root"], "")
        finally:
            cache_service._BOOT_CACHE_ROOT = saved_boot
            if saved_env is None:
                os.environ.pop("CACHE_ROOT", None)
            else:
                os.environ["CACHE_ROOT"] = saved_env


if __name__ == "__main__":
    unittest.main()
