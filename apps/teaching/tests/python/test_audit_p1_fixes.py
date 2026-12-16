"""审计 P1 修复回归：热更登录失败路径、宽松配置保留站点、测试下载器不泄露密码。"""

import asyncio
import json
import os
import subprocess
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import config_store
import hotfix
import main


class HotfixLoginFailureTests(TempDirMixin):
    def test_trim_login_failure_returns_message_without_nameerror(self):
        """登录失败分支曾引用未定义的 _trim_login_hint，会抛 NameError。"""
        fake_run = mock.Mock(
            return_value=subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="saved session is required"
            )
        )
        with mock.patch.object(hotfix, "_appcenter_cli", return_value=""), \
             mock.patch.object(hotfix, "_trim_cli", return_value="/usr/local/bin/trim-cli"), \
             mock.patch.object(hotfix.subprocess, "run", fake_run):
            ok, message = hotfix._restart(
                self.tmp, {"username": "tester", "password": "s3cret-value"}, version="1.0.0"
            )
        self.assertFalse(ok)
        self.assertIn("trim-cli 登录失败", message)
        self.assertNotIn("s3cret-value", message)


class LenientConfigSitesTests(TempDirMixin):
    def _write(self, payload):
        path = os.path.join(self.tmp, "config.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def test_absent_sites_preserves_previous(self):
        store = config_store.ConfigStore(self.tmp)
        self._write({"version": 1, "sites": [{"type": "mteam", "name": "A"}]})
        first = store.load()
        self.assertEqual(len(first["sites"]), 1)

        # 文件里不再出现 sites 键 —— 必须沿用上一次的站点，而不是清空
        self._write({"version": 1, "rules": {"minSeeders": 3}})
        second = store.load()
        self.assertEqual(second["sites"], first["sites"])
        self.assertEqual(second["btSources"], [])

    def test_absent_bt_sources_preserves_previous(self):
        store = config_store.ConfigStore(self.tmp)
        self._write({"version": 1, "btSources": [{"name": "B", "url": "http://x"}]})
        first = store.load()
        self.assertEqual(len(first["btSources"]), 1)

        self._write({"version": 1})
        self.assertEqual(store.load()["btSources"], first["btSources"])

    def test_present_invalid_sites_still_dropped(self):
        prev = config_store.default_config()
        out = config_store.normalize_config_lenient({"sites": [{"type": "bad"}]}, prev)
        self.assertEqual(out["sites"], [])

        out = config_store.normalize_config_lenient({"btSources": "not-a-list"}, prev)
        self.assertEqual(out["btSources"], [])


class TestDownloaderPasswordTests(unittest.TestCase):
    def _config(self):
        return config_store.normalize_config(
            {"downloader": {"host": "192.168.1.10", "port": 8080, "password": "stored-secret"}}
        )

    def _call(self, overrides):
        captured = {}

        class FakeResp:
            status_code = 200
            text = "Ok."

        class FakeClient:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            async def post(self, url, data=None):
                captured["url"] = url
                captured["data"] = data
                return FakeResp()

        with mock.patch.object(main.httpx, "AsyncClient", FakeClient):
            result = asyncio.run(main._test_downloader(overrides, self._config()))
        return result, captured

    def test_does_not_leak_stored_password_to_other_host(self):
        result, captured = self._call({"host": "evil.example.com"})
        self.assertTrue(result["reachable"])
        self.assertEqual(captured["data"]["password"], "")
        self.assertEqual(captured["url"], "http://evil.example.com:8080/api/v2/auth/login")

    def test_attaches_stored_password_for_configured_host(self):
        result, captured = self._call({})
        self.assertTrue(result["reachable"])
        self.assertEqual(captured["data"]["password"], "stored-secret")

    def test_explicit_override_password_is_used(self):
        _result, captured = self._call({"host": "evil.example.com", "password": "typed"})
        self.assertEqual(captured["data"]["password"], "typed")


if __name__ == "__main__":
    unittest.main()
