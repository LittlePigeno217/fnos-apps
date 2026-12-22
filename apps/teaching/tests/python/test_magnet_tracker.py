"""磁力 tracker 补全：javdb 磁力不带 &tr=，推送前补公共 tracker。"""

from __future__ import annotations

import unittest

import _helpers  # noqa: F401

from backend.api import compat


class MagnetTrackerTests(unittest.TestCase):
    def test_adds_trackers_to_bare_magnet(self):
        mg = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=test"
        out = compat._magnet_with_trackers(mg)
        self.assertIn("&tr=", out)
        self.assertIn("xt=urn:btih:" + "a" * 40, out)
        self.assertEqual(out.count("&tr="), len(compat._PUBLIC_TRACKERS))

    def test_keeps_existing_tracker_unchanged(self):
        mg = "magnet:?xt=urn:btih:" + "b" * 40 + "&tr=udp%3A%2F%2Fcustom%3A80"
        out = compat._magnet_with_trackers(mg)
        self.assertEqual(out, mg)  # 已有 tracker 原样返回，不重复补

    def test_non_magnet_unchanged(self):
        self.assertEqual(compat._magnet_with_trackers("http://example/x.torrent"), "http://example/x.torrent")
        self.assertEqual(compat._magnet_with_trackers(""), "")

    def test_tracker_urls_are_url_encoded(self):
        mg = "magnet:?xt=urn:btih:" + "c" * 40
        out = compat._magnet_with_trackers(mg)
        # 协议分隔符 : / 被保留，其余编码；不应出现裸的 :// 未编码在 tr= 值里
        self.assertIn("tr=udp%3A%2F%2F", out)


if __name__ == "__main__":
    unittest.main()
