"""刮削器要认得下载器容器里的路径（/media/... → 宿主机媒体库根）。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _helpers import SERVER_DIR  # noqa: F401

from backend.services.scrape_monitor import ScrapeMonitor  # noqa: E402


class ScrapeHostPathTests(unittest.TestCase):
    def test_container_path_mapped_to_host(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "媒体库"
            media = root / "data - other" / "成人库"
            media.mkdir(parents=True)
            video = media / "snis778FHD.mp4"
            video.write_bytes(b"x")
            archive = root / "link - other" / "成人库"
            with patch(
                "backend.services.scrape_monitor.scrape.get_conf",
                return_value={"archive_dir": str(archive)},
            ):
                self.assertEqual(
                    ScrapeMonitor._host_path("/media/data - other/成人库/snis778FHD.mp4"),
                    video,
                )

    def test_host_path_untouched(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertEqual(ScrapeMonitor._host_path(f.name), Path(f.name))


if __name__ == "__main__":
    unittest.main()
