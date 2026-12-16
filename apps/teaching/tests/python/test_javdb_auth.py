"""JavDB 登录态配置：友好提示、会话目录持久化、无账号时不打 CLI ERROR。"""

import os
import stat
import sys
import types
import unittest

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

# 本地测试机没装 bs4；这里只测会话路径逻辑，注入最小桩即可
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import backend.clients.javdb as javdb
import backend.clients.javdb_web as javdb_web


class FriendlyMessageTests(unittest.TestCase):
    def test_account_not_found(self):
        raw = '[05:48:17.546] [javdb auth check] [ERROR] [cli/execution.go:87]: You need to sign in to run this query. Run \'javdb auth login\', then try again. error="account not found"'
        msg = javdb._friendly_auth_message(raw)
        self.assertIn("未登录", msg)
        self.assertNotIn("account not found", msg)
        self.assertNotIn("cli/execution.go", msg)

    def test_upgrade_required(self):
        msg = javdb._friendly_auth_message(
            "[ERROR]: request failed: UpgradeRequired: app version too old"
        )
        self.assertIn("网页登录", msg)

    def test_unknown_error_keeps_first_line(self):
        msg = javdb._friendly_auth_message("[ERROR]: network timeout\nsecond line")
        self.assertEqual(msg, "network timeout")


class WebModeFallbackTests(unittest.TestCase):
    def test_web_mode_failure_skips_cli_with_clean_message(self):
        c = javdb.JavDBClient.__new__(javdb.JavDBClient)
        old = os.environ.get("JAVDB_WEB_MODE")
        os.environ["JAVDB_WEB_MODE"] = "1"
        c._last_error = ""
        try:
            self.assertTrue(c._web_mode_failed("榜单"))
        finally:
            if old is None:
                os.environ.pop("JAVDB_WEB_MODE", None)
            else:
                os.environ["JAVDB_WEB_MODE"] = old
        self.assertIn("请稍后重试", c._last_error)
        self.assertNotIn("UpgradeRequired", c._last_error)
        self.assertNotIn("javdb-cli", c._last_error)

    def test_cli_mode_still_falls_back(self):
        c = javdb.JavDBClient.__new__(javdb.JavDBClient)
        old = os.environ.get("JAVDB_WEB_MODE")
        os.environ["JAVDB_WEB_MODE"] = "0"
        c._last_error = "old"
        try:
            self.assertFalse(c._web_mode_failed("榜单"))
        finally:
            if old is None:
                os.environ.pop("JAVDB_WEB_MODE", None)
            else:
                os.environ["JAVDB_WEB_MODE"] = old
        self.assertEqual(c._last_error, "old")


class SessionDirTests(_helpers.TempDirMixin):
    def test_session_dir_follows_app_data_dir(self):
        old = os.environ.get("TEACHING_DATA_DIR")
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        try:
            self.assertEqual(str(javdb_web._session_path()), os.path.join(self.tmp, "javdb-web.json"))
        finally:
            if old is None:
                os.environ.pop("TEACHING_DATA_DIR", None)
            else:
                os.environ["TEACHING_DATA_DIR"] = old


class CaptchaRouteTests(unittest.TestCase):
    def test_captcha_accepts_no_body(self):
        import asyncio

        import backend.api.compat as compat
        import backend.clients.javdb_web as javdb_web

        original = javdb_web.captcha
        javdb_web.captcha = lambda: {"ok": True, "captchaKey": "k", "image": "data:,"}
        try:
            res = asyncio.run(compat.api_javdb_captcha())
        finally:
            javdb_web.captcha = original
        self.assertTrue(res["success"])
        self.assertTrue(res["data"]["ok"])


class AuthCheckTests(_helpers.TempDirMixin):
    def test_no_account_returns_clean_message_without_cli_error(self):
        marker = os.path.join(self.tmp, "auth-check-called")
        fake = os.path.join(self.tmp, "javdb")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                'if [ "$2" = "list" ]; then echo "(no accounts)" >&2; exit 0; fi\n'
                'if [ "$2" = "check" ]; then touch "%s"; '
                'echo \'[ERROR]: account not found\' >&2; exit 1; fi\n'
                "exit 0\n" % marker
            )
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)

        old_mode = os.environ.get("JAVDB_WEB_MODE")
        os.environ["JAVDB_WEB_MODE"] = "0"
        try:
            client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
            res = client.auth_check()
        finally:
            if old_mode is None:
                os.environ.pop("JAVDB_WEB_MODE", None)
            else:
                os.environ["JAVDB_WEB_MODE"] = old_mode

        self.assertFalse(res["ok"])
        self.assertIn("未登录", res["message"])
        self.assertNotIn("account not found", res["message"])
        self.assertFalse(os.path.exists(marker), "无账号时不应再调 auth check 打 ERROR 日志")


if __name__ == "__main__":
    unittest.main()
