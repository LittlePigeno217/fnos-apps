"""下载速度字段口径：qB torrents/info 用 dlspeed/upspeed，properties 才用 dl_speed/up_speed。"""

import unittest
from pathlib import Path

from _helpers import SERVER_DIR  # noqa: F401  确保 server 目录进 sys.path

from backend.services.download import _torrent_speeds  # noqa: E402


class TorrentSpeedsTests(unittest.TestCase):
    def test_torrents_info_field_names(self):
        self.assertEqual(_torrent_speeds({"dlspeed": 12345, "upspeed": 678}), (12345.0, 678.0))

    def test_properties_field_names(self):
        self.assertEqual(_torrent_speeds({"dl_speed": 100, "up_speed": 20}), (100.0, 20.0))

    def test_missing_and_invalid(self):
        self.assertEqual(_torrent_speeds({}), (0.0, 0.0))
        self.assertEqual(_torrent_speeds({"dlspeed": "x", "upspeed": -1}), (0.0, 0.0))


class SubscriptionKeptAfterCompletionTests(unittest.TestCase):
    def test_no_auto_unsubscribe_on_completion(self):
        src = (
            Path(__file__).resolve().parents[2]
            / "fnos/app/server/backend/services/download.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("del_sub_by_number", src)


if __name__ == "__main__":
    unittest.main()
