"""刮削复用已缓存数据：免翻译额度、免海报/剧照回源下载。"""

import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401

if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

from backend.services import scrape, title_translate


class NfoChineseReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="teaching-nfo-reuse-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.scraper = scrape.Scraper()

    def test_read_existing_nfo_reuses_zh_title_and_plot(self):
        nfo = self.root / "SSIS-001.nfo"
        nfo.write_text(
            "<movie><title>SSIS-001 中文片名</title>"
            "<plot>这是一段已经翻译好的中文简介。</plot></movie>",
            encoding="utf-8",
        )
        title, plot = self.scraper._read_existing_nfo_zh(nfo, "SSIS-001")
        self.assertEqual(title, "中文片名")
        self.assertEqual(plot, "这是一段已经翻译好的中文简介。")

    def test_read_existing_nfo_rejects_kana_and_placeholder(self):
        nfo = self.root / "SSIS-001.nfo"
        nfo.write_text(
            "<movie><title>あの子の秘密</title><plot>请填写影片中文标题</plot></movie>",
            encoding="utf-8",
        )
        title, plot = self.scraper._read_existing_nfo_zh(nfo, "SSIS-001")
        self.assertEqual(title, "")
        self.assertEqual(plot, "")

    def test_translate_skips_api_when_nfo_zh_present(self):
        nfo = self.root / "SSIS-001.nfo"
        nfo.write_text(
            "<movie><title>SSIS-001 中文片名</title>"
            "<plot>已有中文简介，不再消耗翻译额度。</plot></movie>",
            encoding="utf-8",
        )
        movie = {"title": "あの子の秘密", "description": "あの子のあらすじ"}
        with mock.patch.object(title_translate, "translate_title") as call:
            title_zh, plot_zh = self.scraper._translate(
                movie, {"translate": True}, code="SSIS-001", existing_nfo=nfo
            )
        call.assert_not_called()
        self.assertEqual(title_zh, "中文片名")
        self.assertEqual(plot_zh, "已有中文简介，不再消耗翻译额度。")


class LocalImageReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="teaching-img-reuse-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.scraper = scrape.Scraper()

    def test_existing_poster_reused_without_network(self):
        dest = self.root / "poster.jpg"
        dest.write_bytes(b"x" * 4096)
        with mock.patch("httpx.AsyncClient") as client, \
             mock.patch("backend.services.imgproxy.store") as store:
            ok = asyncio.run(self.scraper._download_image(
                "https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg",
                dest, "", number="SSIS-001", slot="poster",
            ))
        self.assertTrue(ok)
        client.assert_not_called()
        store.assert_called_once()
        self.assertEqual(dest.read_bytes(), b"x" * 4096)

    def test_missing_poster_falls_back_to_network(self):
        dest = self.root / "poster.jpg"
        with mock.patch("httpx.AsyncClient") as client, \
             mock.patch("backend.services.imgproxy.lookup_cached", return_value=None):
            client.return_value.__aenter__.side_effect = RuntimeError("network needed")
            ok = asyncio.run(self.scraper._download_image(
                "https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg",
                dest, "", number="SSIS-001", slot="poster",
            ))
        self.assertFalse(ok)
        client.assert_called_once()


if __name__ == "__main__":
    unittest.main()
