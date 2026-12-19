"""详情页分段读取：第一段只读缓存，不触发 javdb 网络请求。"""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

import _helpers  # noqa: F401

from backend.api import compat
from backend.clients.javdb import _Cache


class _FakeClient:
    def __init__(self):
        self.cache = _Cache()
        self.detail_calls = 0

    def detail(self, *args, **kwargs):
        self.detail_calls += 1
        return {"number": "SNIS-778", "title": "完整详情"}


class DetailQuickTests(unittest.TestCase):
    def test_quick_reads_only_cache_and_supports_stale(self):
        client = _FakeClient()
        client.cache.set("detail:SNIS-778::1", {"number": "SNIS-778", "title": "缓存详情"}, -1)

        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))

        self.assertTrue(r["success"])
        self.assertTrue(r["data"]["hit"])
        self.assertTrue(r["data"]["stale"])
        self.assertEqual(r["data"]["data"]["title"], "缓存详情")
        self.assertEqual(client.detail_calls, 0)

    def test_quick_reports_miss_without_network(self):
        client = _FakeClient()
        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(compat.api_detail_quick(number="NO-CACHE", with_magnets=True))
        self.assertTrue(r["success"])
        self.assertFalse(r["data"]["hit"])
        self.assertEqual(client.detail_calls, 0)


if __name__ == "__main__":
    unittest.main()
