"""javdb 高价值功能：影片评论 + 搜索筛选与类型（CLI-only 路径）回归。"""

import asyncio
import os
import stat
import sys
import types
import unittest
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

# 本地测试机没装 bs4；只测链路逻辑，注入最小桩即可
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import backend.clients.javdb as javdb
import backend.api.compat as compat
from fastapi.responses import JSONResponse


class _CliFeatureBase(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self._old_env = {
            k: os.environ.get(k) for k in ("JAVDB_WEB_MODE", "DATA_DIR", "JAVDB_CONFIG_DIR")
        }
        os.environ["DATA_DIR"] = self.tmp
        self.risk_env = mock.patch.dict(os.environ, {"TEACHING_DATA_DIR": self.tmp, "JAVDB_RISK_TEST_MODE": "1"})
        self.risk_env.start()
        self.addCleanup(self.risk_env.stop)
        os.environ["JAVDB_WEB_MODE"] = "0"

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def _fake_cli(self, body, log_name="args.log"):
        log = os.path.join(self.tmp, log_name)
        fake = os.path.join(self.tmp, "javdb-" + log_name)
        script = (
            "#!/bin/sh\n"
            f'echo "$@" >> "{log}"\n'
            + body
        )
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        return fake, log

    def _client(self, body=None, log_name="args.log"):
        if body is None:
            body = (
                'if [ "$1" = "auth" ] && [ "$2" = "check" ]; then echo "ok tester"; exit 0; fi\n'
                'if [ "$1" = "search" ]; then printf \'{"movies":[{"number":"ABC-001"}]}\'; exit 0; fi\n'
                'if [ "$1" = "comments" ]; then printf \'{"comments":[{"author":"u1","content":"hello","time":"2026-01-01"}]}\'; exit 0; fi\n'
                "exit 1\n"
            )
        fake, log = self._fake_cli(body, log_name=log_name)
        client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
        client._min_interval = 0
        client._try_web = lambda: False
        return client, log

    @staticmethod
    def _calls(log):
        if not os.path.exists(log):
            return []
        with open(log, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]


class SearchFiltersTests(_CliFeatureBase):
    def test_default_search_unchanged(self):
        client, log = self._client()
        data = client.search("ABC-001")
        self.assertEqual(data["movies"][0]["number"], "ABC-001")
        self.assertEqual(self._calls(log), ["search ABC-001 --json"])
        # 第二次命中缓存，不再起子进程
        self.assertIsNotNone(client.search("ABC-001"))
        self.assertEqual(len(self._calls(log)), 1)

    def test_filter_args_forwarded_and_cache_isolated(self):
        client, log = self._client()
        data = client.search(
            "kw",
            type="movie",
            zone="uncensored",
            cnsub=True,
            hd=True,
            min_size="4GB",
            sort="score",
            page=2,
        )
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        for token in (
            "search kw",
            "--page 2",
            "--type movie",
            "--zone uncensored",
            "--sort score",
            "--magnets 0",
            "--cnsub",
            "--hd",
            "--min-size 4GB",
            "--json",
        ):
            self.assertIn(token, call)
        # 换排序必须重新请求（缓存 key 纳入筛选参数）
        client.search("kw", type="movie", zone="uncensored", cnsub=True, hd=True,
                      min_size="4GB", sort="release", page=2)
        self.assertEqual(len(self._calls(log)), 2)
        # 相同筛选命中缓存
        client.search("kw", type="movie", zone="uncensored", cnsub=True, hd=True,
                      min_size="4GB", sort="release", page=2)
        self.assertEqual(len(self._calls(log)), 2)

    def test_invalid_filters_are_not_passed_to_cli(self):
        client, log = self._client()
        data = client.search("kw", type="bogus", zone="moon", min_size="huge", sort="random")
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        self.assertEqual(call, "search kw --json")
        self.assertNotIn("bogus", call)

    def test_filters_do_not_use_web_channel(self):
        client, _log = self._client(body='if [ "$1" = "search" ]; then exit 1; fi\nexit 1\n')
        called = []
        client._try_web = lambda: called.append(True) or True
        data = client.search("kw", zone="censored")
        self.assertIsNone(data)
        self.assertEqual(called, [])
        self.assertIn("命令行通道", client.last_error)

    def test_filters_cli_missing_or_web_only_fail_explicitly(self):
        client = javdb.JavDBClient(binary=os.path.join(self.tmp, "missing-javdb"), config_dir=self.tmp, proxy="")
        self.assertIsNone(client.search("kw", type="movie"))
        self.assertIn("仅支持命令行通道", client.last_error)

        os.environ["JAVDB_WEB_MODE"] = "only"
        client2, _log = self._client(log_name="args2.log")
        self.assertIsNone(client2.search("kw", type="movie"))
        self.assertIn("仅网页模式", client2.last_error)


class CommentsTests(_CliFeatureBase):
    def test_comments_args_shape_and_cache(self):
        client, log = self._client()
        data = client.comments("ABC-001", page=2, limit=10)
        self.assertEqual(len(data["comments"]), 1)
        self.assertEqual(data["comments"][0]["content"], "hello")
        self.assertEqual(data["page"], 2)
        self.assertEqual(data["limit"], 10)
        call = self._calls(log)[0]
        self.assertIn("comments ABC-001", call)
        self.assertIn("--page 2", call)
        self.assertIn("--limit 10", call)
        self.assertTrue(call.endswith("--json"))
        self.assertNotIn("--id", call)
        client.comments("ABC-001", page=2, limit=10)
        self.assertEqual(len(self._calls(log)), 1)

    def test_comments_use_id_and_list_response(self):
        body = (
            'if [ "$1" = "comments" ]; then printf \'[{"content":"nice"}]\'; exit 0; fi\n'
            "exit 1\n"
        )
        client, log = self._client(body=body, log_name="list.log")
        data = client.comments("0ex2dE", use_id=True)
        self.assertEqual(data["comments"][0]["content"], "nice")
        self.assertIn("--id", self._calls(log)[0])

    def test_comments_login_error_is_friendly(self):
        body = (
            'if [ "$1" = "comments" ]; then '
            'echo "You need to sign in to run this query. error=\\"account not found\\"" >&2; exit 1; fi\n'
            "exit 1\n"
        )
        client, _log = self._client(body=body, log_name="login.log")
        self.assertIsNone(client.comments("ABC-001"))
        self.assertIn("未登录", client.last_error)
        self.assertNotIn("account not found", client.last_error)

    def test_comments_cli_missing_and_empty_number(self):
        client = javdb.JavDBClient(binary=os.path.join(self.tmp, "missing-javdb"), config_dir=self.tmp, proxy="")
        self.assertIsNone(client.comments("ABC-001"))
        self.assertIn("仅支持命令行通道", client.last_error)
        self.assertIsNone(client.comments(""))
        self.assertIn("缺少番号", client.last_error)


class CompatRouteTests(_CliFeatureBase):
    def test_comments_route_registered(self):
        paths = [getattr(r, "path", "") for r in compat.router.routes]
        self.assertIn("/api/comments", paths)

    def test_search_rejects_invalid_filter_with_400(self):
        resp = asyncio.run(compat.api_search(keyword="kw", type="nope"))
        self.assertIsInstance(resp, JSONResponse)
        self.assertEqual(resp.status_code, 400)

    def test_search_forwards_valid_filters(self):
        captured = {}

        class StubClient:
            last_error = ""

            def search(self, *args):
                captured["args"] = args
                return {"movies": [], "page": 2, "pages": 5, "total": 42}

        original = javdb.get_client
        javdb.get_client = lambda: StubClient()
        try:
            resp = asyncio.run(
                compat.api_search(keyword="kw", type="movie", zone="western",
                                  cnsub=True, hd=False, min_size="500MB",
                                  sort="hit", page=2)
            )
        finally:
            javdb.get_client = original
        self.assertTrue(resp["success"])
        self.assertEqual(
            captured["args"], ("kw", "movie", "western", True, False, "500MB", "hit", 2)
        )
        self.assertEqual(resp["data"]["page"], 2)
        self.assertEqual(resp["data"]["pages"], 5)
        self.assertEqual(resp["data"]["total"], 42)

    def test_comments_endpoint_success_and_error(self):
        captured = {}

        class StubClient:
            last_error = ""

            def comments(self, target, page, limit, use_id):
                captured["args"] = (target, page, limit, use_id)
                return {"comments": [{"content": "hi"}], "page": page, "limit": limit}

        original = javdb.get_client
        javdb.get_client = lambda: StubClient()
        try:
            resp = asyncio.run(compat.api_comments(number="ABC-001", id="", page=1, limit=20))
            self.assertTrue(resp["success"])
            self.assertEqual(resp["data"]["comments"][0]["content"], "hi")
            self.assertEqual(captured["args"], ("ABC-001", 1, 20, False))
            empty = asyncio.run(compat.api_comments(number="", id="", page=1, limit=20))
            self.assertFalse(empty["success"])
        finally:
            javdb.get_client = original


if __name__ == "__main__":
    unittest.main()
