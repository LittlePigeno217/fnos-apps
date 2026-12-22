"""发现页分类筛选扩展（主分类/排序方向/内容标签）：CLI 参数、缓存隔离、参数校验回归。"""

import asyncio
import json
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
import backend.api.compat as compat
from fastapi.responses import JSONResponse


class _DiscoverCliFilterBase(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self._old_env = {
            k: os.environ.get(k) for k in ("JAVDB_WEB_MODE", "DATA_DIR", "JAVDB_CONFIG_DIR")
        }
        os.environ["DATA_DIR"] = self.tmp
        os.environ["JAVDB_WEB_MODE"] = "0"
        javdb._BAN_UNTIL[0] = 0.0
        javdb._LAST_CALL_AT[0] = 0.0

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
            "censored", 2, main=["m", "p", "m"], order="asc",
            tags=["c2:158", "c3:3", "c2:158"],
        )
        self.assertEqual(data["movies"][0]["number"], "ABC-001")
        self.assertEqual(
            self._calls(log)[0],
            "browse --zone censored --page 2 --limit 40 "
            "--main m --main p --order asc --tag c2:158 --tag c3:3 --json",
        )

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
            "censored", 1, main=["x", "z"], order="sideways",
            tags=["", "a" * 65],
        )
        self.assertIsNotNone(data)
        call = self._calls(log)[0]
        self.assertEqual(call, "browse --zone censored --page 1 --limit 40 --json")
        for bad in ("--main", "--order", "--tag", "sideways", "a" * 65):
            self.assertNotIn(bad, call)

    def test_new_filters_bypass_web_and_fail_explicitly(self):
        body = 'if [ "$1" = "browse" ]; then exit 1; fi\nexit 1\n'
        client, _log = self._client(body=body, log_name="fail.log")
        called = []
        client._try_web = lambda: called.append(True) or True
        self.assertIsNone(client.category_latest("censored", 1, main=["p"]))
        self.assertEqual(called, [])
        self.assertIn("命令行通道", client.last_error)

        self.assertIsNone(client.category_latest("censored", 1, tags=["c2:158"]))
        self.assertEqual(called, [])
        self.assertIn("命令行通道", client.last_error)
        self.assertIsNone(client.category_latest("censored", 1, order="asc"))
        self.assertEqual(called, [])

    def test_new_filters_cli_missing_fail_explicitly(self):
        client = javdb.JavDBClient(
            binary=os.path.join(self.tmp, "missing-javdb"), config_dir=self.tmp, proxy=""
        )
        self.assertIsNone(client.category_latest("censored", 1, tags=["c2:158"]))
        self.assertIn("仅支持命令行通道", client.last_error)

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


if __name__ == "__main__":
    unittest.main()
