"""PT 站点瞬时故障（Cloudflare 502 等）的处理。

- 馒头偶发 502/503/504 时自动重试；
- 403/302 属于配置错误，不重试。
"""

import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.clients import sites
from backend.services import pt_square


class RequestRetryTests(unittest.TestCase):
    def test_retries_transient_502_then_succeeds(self):
        calls = []

        def fake(method, url, headers, **kw):
            calls.append(1)
            if len(calls) < 3:
                return None, "HTTP 502 站点暂时不可用"
            return {"code": 0, "data": {}}, ""

        with mock.patch.object(sites, "_request", side_effect=fake), \
                mock.patch.object(sites.time, "sleep"):
            data, err = sites._request_retry(
                "POST", "https://api.m-team.cc/api/torrent/search", {}
            )
        self.assertEqual(data, {"code": 0, "data": {}})
        self.assertEqual(err, "")
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_attempts(self):
        calls = []

        def fake(method, url, headers, **kw):
            calls.append(1)
            return None, "HTTP 503 站点暂时不可用"

        with mock.patch.object(sites, "_request", side_effect=fake), \
                mock.patch.object(sites.time, "sleep"):
            data, err = sites._request_retry(
                "POST", "https://api.m-team.cc/api/torrent/search", {}
            )
        self.assertIsNone(data)
        self.assertIn("503", err)
        self.assertEqual(len(calls), 3)

    def test_403_is_not_retried(self):
        calls = []

        def fake(method, url, headers, **kw):
            calls.append(1)
            return None, "HTTP 403 Forbidden"

        with mock.patch.object(sites, "_request", side_effect=fake), \
                mock.patch.object(sites.time, "sleep"):
            data, err = sites._request_retry("POST", "https://x", {})
        self.assertIsNone(data)
        self.assertIn("403", err)
        self.assertEqual(len(calls), 1)

    def test_timeout_is_transient(self):
        self.assertTrue(sites._is_transient("TimeoutError: timed out"))
        self.assertFalse(sites._is_transient("HTTP 403 Forbidden"))
        self.assertFalse(sites._is_transient("HTTP 302 重定向到 x（未跟随）"))


class SquareStaleFallbackTests(unittest.TestCase):
    """站点暂时失败时不要把上一轮好数据顶成「0 部」。"""

    def setUp(self):
        pt_square._cache.clear()

    def tearDown(self):
        pt_square._cache.clear()

    def test_failed_refresh_falls_back_to_stale(self):
        ck = pt_square._cache_key(1, "all", "", False, False, False, False, None)
        good = {
            "items": [{"number": "OLD-001"}],
            "sites": [],
            "total": 1,
            "page": 1,
            "has_more": False,
            "messages": ["馒头 最新 1 条"],
        }
        # ttl=-1：已过期，但仍在 STALE_TTL 宽限期内
        pt_square._cache_set(ck, good, ttl=-1)
        site = {"id": 1, "name": "馒头", "domain": "kp.m-team.cc", "active": True}

        with mock.patch.object(pt_square, "_usable_sites", return_value=[site]), \
                mock.patch.object(
                    pt_square.browse_client,
                    "browse_site",
                    return_value={
                        "rows": [],
                        "note": "馒头 浏览失败：HTTP 502 站点暂时不可用",
                        "has_more": False,
                    },
                ):
            out = pt_square._do_fetch(page=1)

        self.assertTrue(out.get("stale"))
        self.assertEqual([i["number"] for i in out.get("items") or []], ["OLD-001"])
        self.assertTrue(any("502" in m for m in out.get("messages") or []))


if __name__ == "__main__":
    unittest.main()
