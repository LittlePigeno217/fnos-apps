"""发现页分类筛选扩展（主分类/排序方向/内容标签）：CLI 参数、缓存隔离、参数校验回归。"""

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


class _DiscoverCliFilterBase(_helpers.TempDirMixin):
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


class DiscoverCliFiltersTests(_DiscoverCliFilterBase):
    def test_main_order_tag_args_forwarded_and_repeatable(self):
        client, log = self._client()
        data = client.category_latest(
            "censored", 2, main=["m", "p"], sort="release", order="asc",
            tags=["c2:158", "c3:3", "c2:158"],
        )
        self.assertEqual(data["movies"][0]["number"], "ABC-001")
        self.assertEqual(
            self._calls(log)[0],
            "browse --zone censored --page 2 --limit 40 "
            "--sort release --main m --main p --order asc --tag 158 --tag 3 --json",
        )
        # 方向仅 --sort release 生效，其它排序下不透传 --order
        client.category_latest("censored", 2, sort="hit", order="asc")
        self.assertNotIn("--order", self._calls(log)[1])

    def test_new_filters_cache_key_isolated_and_order_normalized(self):
        client, log = self._client()
        client.category_latest(
            "censored", 1, main=["p", "m"], order="desc", tags=["c2:158"]
        )
        self.assertEqual(len(self._calls(log)), 1)
        # 同一集合不同顺序命中缓存
        client.category_latest(
            "censored", 1, main=["m", "p"], order="desc", tags=["c2:158"]
        )
        self.assertEqual(len(self._calls(log)), 1)
        # 换排序方向重新请求
        client.category_latest(
            "censored", 1, main=["p", "m"], order="asc", tags=["c2:158"]
        )
        self.assertEqual(len(self._calls(log)), 2)
        # 换标签重新请求
        client.category_latest(
            "censored", 1, main=["p", "m"], order="desc", tags=["c2:158", "c3:3"]
        )
        self.assertEqual(len(self._calls(log)), 3)
        # 无筛选与带筛选缓存互不复用
        client.category_latest("censored", 1)
        self.assertEqual(len(self._calls(log)), 4)

    def test_invalid_new_filters_are_not_passed_to_cli(self):
        client, log = self._client()
        data = client.category_latest(
            "censored", 1, main=["x", "y"], order="sideways",
            tags=["", "a" * 65],
        )
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        self.assertEqual(call, "browse --zone censored --page 1 --limit 40 --json")
        for bad in ("--main", "--order", "--tag", "sideways", "a" * 65):
            self.assertNotIn(bad, call)

    def test_new_filters_use_web_then_fallback_cli_and_fail_explicitly(self):
        body = 'if [ "$1" = "browse" ]; then exit 1; fi\nexit 1\n'
        client, _log = self._client(body=body, log_name="fail.log")
        called = []
        from backend.clients import javdb_web

        original = javdb_web.category_latest

        def _boom(k, p, **kw):
            called.append((k, p, kw))
            raise RuntimeError("web down")

        javdb_web.category_latest = _boom
        client._try_web = lambda: True
        try:
            self.assertIsNone(client.category_latest("censored", 1, main=["p"]))
            self.assertEqual(
                called[-1],
                ("censored", 1, {"year": "", "main": ["p"], "tags": [], "has_magnets": False}),
            )
            self.assertIn("命令行通道", client.last_error)

            self.assertIsNone(client.category_latest("censored", 1, tags=["c2:158"]))
            self.assertEqual(
                called[-1],
                ("censored", 1, {"year": "", "main": [], "tags": ["c2:158"], "has_magnets": False}),
            )
            self.assertIn("命令行通道", client.last_error)

            # 裸 id 先按固定快照补成 cN:id 再交给官网 /tags
            with mock.patch.object(javdb, "web_tag_lookup", return_value={"158": "c2:158"}):
                self.assertIsNone(client.category_latest("censored", 1, tags=["158"]))
            self.assertEqual(called[-1][2]["tags"], ["c2:158"])
            self.assertIn("命令行通道", client.last_error)

            # 排序方向官网不承载，不调用网页、直接 CLI
            n = len(called)
            self.assertIsNone(client.category_latest("censored", 1, order="asc"))
            self.assertEqual(len(called), n)
        finally:
            javdb_web.category_latest = original

    def test_new_filters_cli_missing_fail_explicitly(self):
        client = javdb.JavDBClient(
            binary=os.path.join(self.tmp, "missing-javdb"), config_dir=self.tmp, proxy=""
        )
        self.assertIsNone(client.category_latest("censored", 1, tags=["c2:158"]))
        self.assertIn("命令行通道", client.last_error)

    def test_default_behavior_unchanged_without_new_filters(self):
        client, log = self._client()
        data = client.category_latest("censored", 1)
        self.assertIsNotNone(data)
        self.assertEqual(
            self._calls(log)[0],
            "browse --zone censored --page 1 --limit 40 --json",
        )
        for bad in ("--main", "--order", "--tag"):
            self.assertNotIn(bad, self._calls(log)[0])


class DiscoverCliApiValidationTests(_DiscoverCliFilterBase):
    def test_invalid_new_params_return_400(self):
        for kwargs in (
            {"main": ["x"]},
            {"main": [""]},
            {"order": "sideways"},
            {"tag": [""]},
            {"tag": ["a" * 65]},
            {"page": 0},
        ):
            resp = asyncio.run(compat.api_discover(**kwargs))
            self.assertIsInstance(resp, JSONResponse, kwargs)
            self.assertEqual(resp.status_code, 400, kwargs)
            body = json.loads(resp.body)
            self.assertFalse(body.get("success"))

    def test_valid_new_params_forwarded_to_client(self):
        captured = {}

        class _FakeClient:
            last_error = ""

            def category_latest(self, kind, page, year="", month=0,
                                has_magnets=False, sort="",
                                main=None, order="", tags=None):
                captured.update(
                    kind=kind, page=page, year=year, month=month,
                    has_magnets=has_magnets, sort=sort,
                    main=main, order=order, tags=tags,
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
                    kind="western", page=2,
                    main=["p", "m", "p"], order="asc",
                    tag=["c2:158", "c3:3", "c2:158"],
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
                "kind": "western", "page": 2, "year": "", "month": 0,
                "has_magnets": False, "sort": "",
                "main": ["p", "m"], "order": "asc", "tags": ["c2:158", "c3:3"],
            },
        )


class WebCategoryParamMappingTests(_DiscoverCliFilterBase):
    def test_category_latest_maps_filters_to_web_params(self):
        from backend.clients import javdb_web

        calls = []
        soup = object()
        with mock.patch.object(
            javdb_web, "_doc", side_effect=lambda path, **kw: calls.append((path, kw)) or soup
        ), mock.patch.object(
            javdb_web, "_movies", return_value=[{"number": "X-001"}]
        ), mock.patch.object(
            javdb_web, "_pagination_meta", return_value=(True, 3)
        ):
            data = javdb_web.category_latest(
                "uncensored", 2, year="2025", main=("p", "k"),
                tags=("c2:158", "c2:3", "c9:45-90"), has_magnets=True,
            )
        self.assertEqual(
            calls,
            [("/tags/uncensored", {
                "c10": "1,6,8", "c11": "2025", "c2": "158,3", "c9": "45-90", "page": 2,
            })],
        )
        self.assertEqual(data["movies"][0]["number"], "X-001")
        self.assertEqual(data["page"], 2)

    def test_category_latest_default_c10_and_main_k(self):
        from backend.clients import javdb_web

        calls = []
        soup = object()
        with mock.patch.object(
            javdb_web, "_doc", side_effect=lambda path, **kw: calls.append((path, kw)) or soup
        ), mock.patch.object(
            javdb_web, "_movies", return_value=[{"number": "X-001"}]
        ), mock.patch.object(
            javdb_web, "_pagination_meta", return_value=(False, 1)
        ):
            javdb_web.category_latest("censored", 1)
            javdb_web.category_latest("censored", 1, main=("k",))
        self.assertEqual(calls[0], ("/tags", {"c10": "1"}))
        self.assertEqual(calls[1], ("/tags", {"c10": "8"}))


if __name__ == "__main__":
    unittest.main()
