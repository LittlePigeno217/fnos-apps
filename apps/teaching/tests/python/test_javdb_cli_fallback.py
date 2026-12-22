"""JavDB 网页优先 + CLI 兜底：回落判定、cli-login 端点。"""

import asyncio
import os
import stat
import sys
import types
import unittest

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

# 本地测试机没装 bs4；只测链路逻辑，注入最小桩即可
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import backend.clients.javdb as javdb
import backend.clients.javdb_web as javdb_web


class CliFallbackDecisionTests(_helpers.TempDirMixin):
    def _fake_cli(self, script_body):
        fake = os.path.join(self.tmp, "javdb")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n" + script_body)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        return fake

    def _with_web_mode(self, fn):
        old = os.environ.get("JAVDB_WEB_MODE")
        os.environ["JAVDB_WEB_MODE"] = "1"
        try:
            return fn()
        finally:
            if old is None:
                os.environ.pop("JAVDB_WEB_MODE", None)
            else:
                os.environ["JAVDB_WEB_MODE"] = old

    def test_web_failure_falls_back_when_cli_logged_in(self):
        fake = self._fake_cli(
            'if [ "$1" = "auth" ] && [ "$2" = "check" ]; then echo "ok tester"; exit 0; fi\n'
            "exit 1\n"
        )
        client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
        client._last_error = ""

        def run():
            return client._web_mode_failed("榜单")

        self.assertFalse(self._with_web_mode(run))
        self.assertEqual(client._last_error, "")

    def test_web_failure_errors_when_cli_not_logged_in(self):
        fake = self._fake_cli(
            'if [ "$1" = "auth" ] && [ "$2" = "check" ]; then exit 1; fi\n'
            "exit 1\n"
        )
        client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
        client._last_error = ""

        def run():
            return client._web_mode_failed("分类列表")

        self.assertTrue(self._with_web_mode(run))
        self.assertIn("请稍后重试", client._last_error)
        self.assertIn("网页通道和命令行通道都失败", client._last_error)
        self.assertNotIn("javdb-cli", client._last_error)

    def test_web_failure_errors_when_cli_missing(self):
        client = javdb.JavDBClient(binary="", config_dir=self.tmp, proxy="")
        client._last_error = ""

        def run():
            return client._web_mode_failed("榜单")

        self.assertTrue(self._with_web_mode(run))
        self.assertIn("请稍后重试", client._last_error)

    def test_category_latest_falls_back_to_cli_browse(self):
        fake = self._fake_cli(
            'if [ "$1" = "auth" ] && [ "$2" = "check" ]; then echo "ok tester"; exit 0; fi\n'
            'if [ "$1" = "browse" ]; then '
            'printf \'{"movies":[{"id":"x","number":"ABC-001"}]}\'; exit 0; fi\n'
            "exit 1\n"
        )
        client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
        client._try_web = lambda: True
        original = javdb_web.category_latest

        def boom(*_a, **_kw):
            raise RuntimeError("quota exhausted")

        javdb_web.category_latest = boom
        try:
            def run():
                return client.category_latest("censored", 1)

            data = self._with_web_mode(run)
        finally:
            javdb_web.category_latest = original

        self.assertIsInstance(data, dict)
        self.assertEqual(data["movies"][0]["number"], "ABC-001")
        self.assertEqual(data.get("source"), "cli")


class CliLoginRouteTests(unittest.TestCase):
    def test_route_registered(self):
        import backend.api.compat as compat

        paths = [getattr(r, "path", "") for r in compat.router.routes]
        self.assertIn("/api/javdb/cli-login", paths)

    def test_login_success_passes_credentials_in_memory(self):
        import backend.api.compat as compat

        calls = []

        class StubClient:
            def auth_login_ocr(self, username, password):
                calls.append((username, password))
                return {"ok": True, "logged_in": True, "source": "cli",
                        "message": "登录成功（u）"}

        original = javdb.get_client
        javdb.get_client = lambda: StubClient()
        try:
            res = asyncio.run(compat.api_javdb_cli_login(
                {"username": " u ", "password": "pw-in-memory"}
            ))
        finally:
            javdb.get_client = original

        self.assertTrue(res["success"])
        self.assertTrue(res["data"]["ok"])
        self.assertEqual(calls, [("u", "pw-in-memory")])

    def test_empty_credentials_rejected_without_cli_call(self):
        import backend.api.compat as compat

        called = []

        class StubClient:
            def auth_login_ocr(self, username, password):
                called.append(1)
                return {"ok": True}

        original = javdb.get_client
        javdb.get_client = lambda: StubClient()
        try:
            res = asyncio.run(compat.api_javdb_cli_login(None))
        finally:
            javdb.get_client = original

        self.assertTrue(res["success"])
        self.assertFalse(res["data"]["ok"])
        self.assertIn("账号和密码", res["data"]["message"])
        self.assertEqual(called, [])

    def test_exception_hides_password_and_logs_only_type(self):
        import backend.api.compat as compat

        class StubClient:
            def auth_login_ocr(self, username, password):
                raise RuntimeError("boom pw-must-not-leak")

        original = javdb.get_client
        javdb.get_client = lambda: StubClient()
        try:
            with self.assertLogs(compat.logger, level="INFO") as cm:
                res = asyncio.run(compat.api_javdb_cli_login(
                    {"username": "u", "password": "pw-must-not-leak"}
                ))
        finally:
            javdb.get_client = original

        self.assertTrue(res["success"])
        self.assertFalse(res["data"]["ok"])
        self.assertIn("RuntimeError", res["data"]["message"])
        self.assertNotIn("pw-must-not-leak", res["data"]["message"])
        self.assertFalse(any("pw-must-not-leak" in line for line in cm.output))


if __name__ == "__main__":
    unittest.main()
