"""入库状态 folder 扫描根扩展测试：授权目录并入扫描根。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / ".." / ".." / "fnos" / "app" / "server"))

from backend.services import library_link  # noqa: E402
from backend import fnos_api  # noqa: E402


class AccessibleRootsTests(unittest.TestCase):
    def setUp(self):
        if hasattr(library_link._accessible_roots, "cache"):
            del library_link._accessible_roots.cache

    def test_accessible_roots_include_real_dirs(self):
        with mock.patch.object(
            fnos_api, "get_user_accessible_folders",
            return_value=["/tmp/existing", "/tmp/not-exist", ""],
        ), mock.patch("os.path.isdir", side_effect=lambda p: p == "/tmp/existing"):
            roots = library_link._accessible_roots()
        self.assertEqual(roots, ["/tmp/existing"])

    def test_accessible_roots_cached(self):
        calls = []

        def fake_query(uid):
            calls.append(uid)
            return ["/tmp/existing"]

        with mock.patch.object(fnos_api, "get_user_accessible_folders", side_effect=fake_query), \
             mock.patch("os.path.isdir", return_value=True):
            library_link._accessible_roots()
            library_link._accessible_roots()
        self.assertEqual(len(calls), 1)

    def test_folder_roots_include_accessible(self):
        with mock.patch.object(library_link, "_accessible_roots", return_value=["/tmp/acc-media"]), \
             mock.patch.object(library_link.scrape, "get_conf", return_value={"archive_dir": ""}), \
             mock.patch("os.path.isdir", return_value=True):
            roots = library_link._folder_roots({"folders": []})
        self.assertIn("/tmp/acc-media", roots)


if __name__ == "__main__":
    unittest.main()
