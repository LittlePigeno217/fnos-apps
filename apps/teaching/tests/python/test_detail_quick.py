"""详情页分段读取：第一段只读缓存，不触发 javdb 网络请求。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401

from backend.api import compat
from backend.clients.javdb import _Cache


_DEFAULT_DETAIL = object()


class _FakeClient:
    def __init__(self, detail=_DEFAULT_DETAIL):
        self.cache = _Cache()
        self.detail_quick_cache = _Cache()
        self.detail_calls = 0
        self.last_error = ""
        self._detail = (
            {"number": "SNIS-778", "title": "完整详情"}
            if detail is _DEFAULT_DETAIL
            else detail
        )

    def detail(self, *args, **kwargs):
        self.detail_calls += 1
        return dict(self._detail) if isinstance(self._detail, dict) else None

    def magnets(self, *args, **kwargs):
        return {"magnets": []}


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

    def test_quick_prefers_processed_cache_over_raw(self):
        client = _FakeClient()
        processed = {
            "number": "SNIS-778",
            "title_zh": "中文标题",
            "cover": "/api/img?url=https%3A%2F%2Fimg.example%2Fp.jpg",
            "date": "2026-01-01",
            "actors": [{"name": "演员", "avatar_url": "/api/img?url=a"}],
            "dl_state": "completed",
            "subscribed": True,
        }
        client.detail_quick_cache.set("detail:SNIS-778::1", processed, 60)
        client.cache.set("detail:SNIS-778::1", {"number": "SNIS-778", "title": "原始标题"}, 60)

        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))

        self.assertTrue(r["data"]["hit"])
        self.assertFalse(r["data"]["stale"])
        self.assertEqual(r["data"]["data"]["title_zh"], "中文标题")
        self.assertEqual(r["data"]["data"]["dl_state"], "completed")
        self.assertEqual(client.detail_calls, 0)

    def test_quick_supports_processed_cache_stale(self):
        client = _FakeClient()
        client.detail_quick_cache.set("detail:SNIS-778::1", {"number": "SNIS-778", "title_zh": "旧"}, -1)
        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))
        self.assertTrue(r["data"]["hit"])
        self.assertTrue(r["data"]["stale"])
        self.assertEqual(r["data"]["data"]["title_zh"], "旧")

    def test_quick_hits_number_alias_for_mid_request(self):
        client = _FakeClient()
        client.detail_quick_cache.set(
            "detail:SNIS-778::1", {"number": "SNIS-778", "title_zh": "按番号缓存"}, 60
        )
        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(
                compat.api_detail_quick(number="SNIS-778", mid="abc123", with_magnets=True)
            )
        self.assertTrue(r["data"]["hit"])
        self.assertEqual(r["data"]["data"]["title_zh"], "按番号缓存")

    def test_quick_raw_fallback_transforms_to_frontend_contract(self):
        client = _FakeClient()
        raw = {
            "number": "SNIS-778",
            "title": "原标题",
            "cover_url": "https://img.example/poster.jpg",
            "release_date": "2026-01-02",
            "actors": [{"name": "演员A", "avatar_url": "https://img.example/a.jpg"}],
            "preview_images": [
                {"large_url": "https://img.example/l.jpg", "thumb_url": "https://img.example/t.jpg"}
            ],
        }
        client.cache.set("detail:SNIS-778:abc123:1", raw, 60)

        with mock.patch.object(compat.javdb, "get_client", return_value=client):
            r = asyncio.run(
                compat.api_detail_quick(number="SNIS-778", mid="abc123", with_magnets=True)
            )

        data = r["data"]["data"]
        self.assertTrue(r["data"]["hit"])
        self.assertFalse(r["data"]["stale"])
        self.assertIn("/api/img?url=", data["cover"])
        self.assertEqual(data["title_zh"], "原标题")
        self.assertEqual(data["date"], "2026-01-02")
        self.assertIn("/api/img?url=", data["actors"][0]["avatar_url"])
        self.assertIn("/api/img?url=", data["preview_images"][0]["large_url"])
        self.assertEqual(client.detail_calls, 0)

    def test_detail_writes_processed_quick_cache(self):
        raw = {
            "number": "SNIS-778",
            "title": "原标题",
            "origin_title": "原标题",
            "cover_url": "https://img.example/poster.jpg",
            "release_date": "2026-01-01",
            "actors": [{"name": "演员A", "id": "a1", "avatar_url": "https://img.example/a.jpg"}],
            "preview_images": [],
            "tags": [{"id": "c1:1", "name": "题材"}],
            "magnets": [
                {
                    "hash": "a" * 40,
                    "name": "测试种子",
                    "size": 100,
                    "cnsub": True,
                    "hd": True,
                    "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
                }
            ],
            "magnets_count": 1,
            "has_cnsub": True,
        }
        client = _FakeClient(detail=raw)
        states = {
            "dl_state": "completed",
            "downloaded": True,
            "subscribed": True,
            "sub_id": "9",
        }
        with mock.patch.object(compat.javdb, "get_client", return_value=client), \
             mock.patch.object(compat.pt_square, "_thumbs_load", return_value={}), \
             mock.patch.object(compat.pt_square, "_thumbs_save"), \
             mock.patch.object(compat.pt_square, "_thumbs_put"), \
             mock.patch.object(compat, "_dz_states", return_value=states), \
             mock.patch.object(compat, "_detail_disk_put"):
            r = asyncio.run(compat.api_detail(number="SNIS-778", mid="", with_magnets=True))
            q = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))

        self.assertTrue(r["success"])
        self.assertEqual(r["data"]["dl_state"], "completed")
        self.assertNotIn("pt_torrents", r["data"])
        self.assertTrue(q["data"]["hit"])
        self.assertFalse(q["data"]["stale"])
        self.assertEqual(q["data"]["data"]["dl_state"], "completed")
        self.assertIn("/api/img?url=", q["data"]["data"]["cover"])
        self.assertEqual(client.detail_calls, 1)

    def test_quick_falls_back_to_disk_after_restart(self):
        """模拟进程重启：内存全空，只有落盘缓存，quick 仍应命中并标 stale。"""
        client = _FakeClient()  # 内存 detail_quick_cache / cache 都空
        disk_data = {
            "number": "SNIS-778",
            "title_zh": "落盘的中文标题",
            "cover": "/api/img?url=https%3A%2F%2Fimg.example%2Fp.jpg",
            "dl_state": "completed",
        }
        with mock.patch.object(compat.javdb, "get_client", return_value=client), \
             mock.patch.object(compat, "_detail_disk_get", return_value=disk_data) as dg:
            r = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))

        self.assertTrue(r["data"]["hit"])
        self.assertTrue(r["data"]["stale"])
        self.assertEqual(r["data"]["data"]["title_zh"], "落盘的中文标题")
        self.assertEqual(client.detail_calls, 0)
        dg.assert_called_once()

    def test_detail_writes_disk_cache(self):
        """完整详情拉回后应同时落盘，供重启后首屏命中。"""
        raw = {
            "number": "SNIS-778", "title": "原标题", "origin_title": "原标题",
            "cover_url": "https://img.example/poster.jpg", "release_date": "2026-01-01",
            "actors": [], "preview_images": [], "tags": [], "magnets": [],
        }
        client = _FakeClient(detail=raw)
        with mock.patch.object(compat.javdb, "get_client", return_value=client), \
             mock.patch.object(compat.pt_square, "_thumbs_load", return_value={}), \
             mock.patch.object(compat.pt_square, "_thumbs_save"), \
             mock.patch.object(compat.pt_square, "_thumbs_put"), \
             mock.patch.object(compat, "_dz_states", return_value={}), \
             mock.patch.object(compat, "_detail_disk_put") as dp:
            asyncio.run(compat.api_detail(number="SNIS-778", with_magnets=True))

        dp.assert_called_once()
        keys, data = dp.call_args[0]
        self.assertTrue(any("SNIS-778" in k for k in keys))
        self.assertEqual(data["number"], "SNIS-778")

    def test_disk_cache_real_roundtrip_after_restart(self):
        """真实落盘往返：完整详情写盘后，新客户端（模拟重启）quick 能按别名键命中。"""
        raw = {
            "number": "SNIS-778", "title": "原标题", "origin_title": "原标题",
            "cover_url": "https://img.example/poster.jpg", "release_date": "2026-01-01",
            "actors": [], "preview_images": [], "tags": [], "magnets": [],
        }
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(compat.cache_service, "configured_root", return_value=Path(td)):
            client = _FakeClient(detail=raw)
            with mock.patch.object(compat.javdb, "get_client", return_value=client), \
                 mock.patch.object(compat.pt_square, "_thumbs_load", return_value={}), \
                 mock.patch.object(compat.pt_square, "_thumbs_save"), \
                 mock.patch.object(compat.pt_square, "_thumbs_put"), \
                 mock.patch.object(compat, "_dz_states", return_value={}):
                r = asyncio.run(compat.api_detail(number="SNIS-778", mid="abc", with_magnets=True))

            fresh = _FakeClient()
            with mock.patch.object(compat.javdb, "get_client", return_value=fresh):
                q_no_mid = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))
                q_mid = asyncio.run(
                    compat.api_detail_quick(number="SNIS-778", mid="abc", with_magnets=True)
                )
            files = list((Path(td) / "detailcache" / "quick").glob("*"))

        self.assertTrue(r["success"])
        self.assertTrue(q_no_mid["data"]["hit"])
        self.assertTrue(q_no_mid["data"]["stale"])
        self.assertEqual(q_no_mid["data"]["data"]["number"], "SNIS-778")
        self.assertTrue(q_mid["data"]["hit"])
        self.assertEqual(fresh.detail_calls, 0)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(f.suffix == ".json" for f in files))

    def test_degraded_detail_is_cached_for_quick(self):
        client = _FakeClient(detail=None)
        shell = compat.ok(
            {
                "number": "SNIS-778",
                "title": "SNIS-778",
                "cover": "",
                "degraded": True,
                "pt_torrents": [],
                "dl_state": "",
                "subscribed": False,
            }
        )
        with mock.patch.object(compat.javdb, "get_client", return_value=client), \
             mock.patch.object(compat, "_detail_disk_put"), \
             mock.patch.object(compat, "_detail_pt_only", return_value=shell) as fallback:
            r = asyncio.run(compat.api_detail(number="SNIS-778", with_magnets=True))
            q = asyncio.run(compat.api_detail_quick(number="SNIS-778", with_magnets=True))

        fallback.assert_called_once()
        self.assertTrue(r["success"])
        self.assertTrue(r["data"]["degraded"])
        self.assertTrue(q["data"]["hit"])
        self.assertTrue(q["data"]["data"]["degraded"])


if __name__ == "__main__":
    unittest.main()
