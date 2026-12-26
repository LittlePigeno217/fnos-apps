"""发现页分类筛选（年份/月份/是否有磁力/排序）：CLI 参数、缓存隔离、参数校验回归。"""

import asyncio
import json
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


class _DiscoverFilterBase(_helpers.TempDirMixin):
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

    def _fake_cli(self, body, log_name="browse.log"):
        log = os.path.join(self.tmp, log_name)
        fake = os.path.join(self.tmp, "javdb-" + log_name)
        script = "#!/bin/sh\n" + f'echo "$@" >> "{log}"\n' + body
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        return fake, log

    def _client(self, body=None, log_name="browse.log"):
        if body is None:
            body = (
                'if [ "$1" = "browse" ]; then '
                'printf \'{"movies":[{"id":"x","number":"ABC-001"}]}\'; exit 0; fi\n'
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


class DiscoverFiltersTests(_DiscoverFilterBase):
    def test_default_unchanged_and_cached(self):
        client, log = self._client()
        data = client.category_latest("censored", 1)
        self.assertEqual(data["movies"][0]["number"], "ABC-001")
        self.assertEqual(
            self._calls(log)[0],
            "browse --zone censored --page 1 --limit 40 --json",
        )
        # 相同参数命中缓存，不再起子进程
        self.assertIsNotNone(client.category_latest("censored", 1))
        self.assertEqual(len(self._calls(log)), 1)

    def test_filter_args_forwarded_and_cache_isolated(self):
        client, log = self._client()
        data = client.category_latest(
            "uncensored", 2, year="2025", month=3, has_magnets=True, sort="score"
        )
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        for token in (
            "browse --zone uncensored",
            "--page 2",
            "--limit 40",
            "--year 2025",
            "--has-magnets",
            "--sort score",
            "--json",
        ):
            self.assertIn(token, call)
        # --month 实测无效，不再透传给 CLI
        self.assertNotIn("--month", call)

        # 换排序必须重新请求（缓存 key 纳入筛选参数）
        client.category_latest(
            "uncensored", 2, year="2025", month=3, has_magnets=True, sort="release"
        )
        self.assertEqual(len(self._calls(log)), 2)
        # 相同筛选命中缓存
        client.category_latest(
            "uncensored", 2, year="2025", month=3, has_magnets=True, sort="release"
        )
        self.assertEqual(len(self._calls(log)), 2)
        # 无筛选与带筛选缓存互不复用
        client.category_latest("uncensored", 2)
        self.assertEqual(len(self._calls(log)), 3)

    def test_invalid_filters_are_not_passed_to_cli(self):
        client, log = self._client()
        data = client.category_latest(
            "censored", 1, year="20x5", month=13, has_magnets=False, sort="bogus"
        )
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        self.assertEqual(call, "browse --zone censored --page 1 --limit 40 --json")
        for bad in ("20x5", "13", "bogus", "--year", "--month", "--has-magnets", "--sort"):
            self.assertNotIn(bad, call)

    def test_filters_use_web_channel_when_available(self):
        client, _log = self._client()
        called = []
        from backend.clients import javdb_web

        original = javdb_web.category_latest
        javdb_web.category_latest = lambda k, p, **kw: (
            called.append((k, p, kw)) or {"movies": [{"id": "w1", "number": "WEB-001"}]}
        )
        client._try_web = lambda: True
        try:
            data = client.category_latest(
                "censored", 1, year="2025", main=["p"], tags=["c2:158"], has_magnets=True
            )
        finally:
            javdb_web.category_latest = original
        self.assertEqual(
            called,
            [("censored", 1, {"year": "2025", "main": ["p"], "tags": ["c2:158"], "has_magnets": True})],
        )
        self.assertEqual(data["movies"][0]["number"], "WEB-001")

    def test_filters_cli_missing_or_web_only_fail_explicitly(self):
        client = javdb.JavDBClient(
            binary=os.path.join(self.tmp, "missing-javdb"), config_dir=self.tmp, proxy=""
        )
        self.assertIsNone(client.category_latest("censored", 1, sort="hit"))
        self.assertIn("命令行通道", client.last_error)

        os.environ["JAVDB_WEB_MODE"] = "only"
        client2, _log = self._client(log_name="only.log")
        self.assertIsNone(client2.category_latest("censored", 1, month=6))
        self.assertIn("仅网页模式", client2.last_error)

    def test_web_fallback_still_works_without_filters(self):
        body = 'if [ "$1" = "browse" ]; then exit 1; fi\nexit 1\n'
        client, _log = self._client(body=body, log_name="web.log")
        called = []

        from backend.clients import javdb_web

        original = javdb_web.category_latest
        javdb_web.category_latest = lambda k, p, **kw: (
            called.append((k, p, kw)) or {"movies": [{"id": "w1", "number": "WEB-001"}]}
        )
        client._try_web = lambda: True
        try:
            data = client.category_latest("censored", 1)
        finally:
            javdb_web.category_latest = original
        self.assertEqual(called, [("censored", 1, {"year": "", "main": [], "tags": [], "has_magnets": False})])
        self.assertEqual(data["movies"][0]["number"], "WEB-001")


class DiscoverApiValidationTests(_DiscoverFilterBase):
    def test_invalid_params_return_400(self):
        for kwargs in (
            {"year": "abcd"},
            {"year": "20250"},
            {"month": "0"},
            {"month": "13"},
            {"month": "abc"},
            {"sort": "random"},
            {"page": 0},
        ):
            resp = asyncio.run(compat.api_discover(**kwargs))
            self.assertIsInstance(resp, JSONResponse, kwargs)
            self.assertEqual(resp.status_code, 400, kwargs)
            body = json.loads(resp.body)
            self.assertFalse(body.get("success"))

    def test_valid_params_forwarded_to_client(self):
        captured = {}

        class _FakeClient:
            last_error = ""

            def category_latest(self, kind, page, year="", month=0,
                                has_magnets=False, sort=""):
                captured.update(
                    kind=kind, page=page, year=year, month=month,
                    has_magnets=has_magnets, sort=sort,
                )
                return {"movies": [], "page": page, "has_more": False}

        orig_get = compat.javdb.get_client
        orig_load = compat.pt_square._thumbs_load
        orig_save = compat.pt_square._thumbs_save
        orig_mark = compat.pt_square._mark_downloaded
        compat.javdb.get_client = lambda: _FakeClient()
        compat.pt_square._thumbs_load = lambda: {}
        compat.pt_square._thumbs_save = lambda *a, **k: None
        compat.pt_square._mark_downloaded = lambda movies: None
        try:
            res = asyncio.run(
                compat.api_discover(
                    kind="western", page=2, year="2025", month="3",
                    has_magnets=True, sort="score",
                )
            )
        finally:
            compat.javdb.get_client = orig_get
            compat.pt_square._thumbs_load = orig_load
            compat.pt_square._thumbs_save = orig_save
            compat.pt_square._mark_downloaded = orig_mark
        self.assertNotIsInstance(res, JSONResponse)
        self.assertTrue(res.get("success", True))
        self.assertEqual(
            captured,
            {
                "kind": "western", "page": 2, "year": "2025", "month": 3,
                "has_magnets": True, "sort": "score",
            },
        )


class DiscoverQueryParamParsingTests(_DiscoverFilterBase):
    """HTTP 层回归：main/tag 是「可重复 query 参数」，必须能被 FastAPI 解析成 list。

    （曾因写成 Optional[List[str]] = None 被 FastAPI 当 body 参数，query 里的
    main/tag 全部被丢弃 → 主分类与内容标签筛选点了等于没点。）
    """

    def test_repeated_list_query_params_reach_handler(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        seen = {}

        class _FakeClient:
            last_error = ""

            def category_latest(self, kind, page, year, month, has_magnets, sort, **kw):
                seen.update(
                    {
                        "kind": kind, "page": page, "year": year, "month": month,
                        "has_magnets": has_magnets, "sort": sort,
                        "main": kw.get("main"), "order": kw.get("order"),
                        "tags": kw.get("tags"),
                    }
                )
                return {"movies": [{"id": "x", "number": "ABC-001"}], "page": page}

        orig_get = compat.javdb.get_client
        compat.javdb.get_client = lambda: _FakeClient()
        try:
            app = FastAPI()
            app.include_router(compat.router)
            # 此测试仅验证 query 解析；身份拒绝由独立 HTTP 审计用例覆盖。
            app.dependency_overrides[compat.require_auth] = lambda: True
            client = self.enterContext(TestClient(app))
            resp = client.get(
                "/api/discover",
                params=[
                    ("kind", "censored"), ("page", "1"),
                    ("main", "p"), ("main", "m"),
                    ("tag", "51"), ("tag", "52"),
                    ("order", "asc"),
                ],
            )
            self.assertEqual(resp.status_code, 200, resp.text[:200])
            body = resp.json()
            self.assertTrue(body.get("success", True))
        finally:
            compat.javdb.get_client = orig_get
        self.assertEqual(seen.get("main"), ["p", "m"])
        self.assertEqual(seen.get("tags"), ["51", "52"])
        self.assertEqual(seen.get("order"), "asc")


if __name__ == "__main__":
    unittest.main()
