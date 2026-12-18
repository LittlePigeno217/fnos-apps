"""缓存目录统一：换目录时所有缓存分区一起搬，不只 images。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.services import cache


class CacheRootFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_no_setting_uses_app_data_cache_dir(self):
        """没设 CACHE_ROOT 时落到应用数据目录内的 cache 默认目录。"""
        data = self.base / "appdata"
        with mock.patch.dict(os.environ, {"TEACHING_DATA_DIR": str(data)}, clear=False):
            env = dict(os.environ)
            env.pop("CACHE_ROOT", None)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(cache.configured_root(), data / "cache")
                self.assertEqual(cache.image_root(), data / "cache" / "images")

    def test_setting_overrides_default(self):
        custom = self.base / "custom"
        with mock.patch.dict(os.environ, {"CACHE_ROOT": str(custom), "TEACHING_DATA_DIR": str(self.base / "appdata")}, clear=False):
            self.assertEqual(cache.configured_root(), custom)
            self.assertEqual(cache.image_root(), custom / "images")


class CacheRootMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.src = self.base / "old"
        self.dst = self.base / "new"
        for name in ("images", "detailcache", "meta"):
            (self.src / name).mkdir(parents=True)
            (self.src / name / f"{name}.txt").write_text(name)
        self.dst.mkdir()

    def test_all_cache_subdirs_move(self):
        moved = cache.migrate_subdirs(self.src, self.dst)
        self.assertEqual(moved, 3)
        for name in ("images", "detailcache", "meta"):
            self.assertTrue((self.dst / name / f"{name}.txt").exists(), name)
            self.assertFalse((self.src / name / f"{name}.txt").exists(), name)

    def test_same_name_target_is_kept(self):
        (self.dst / "images").mkdir()
        (self.dst / "images" / "images.txt").write_text("NEW")
        cache.migrate_subdirs(self.src, self.dst)
        self.assertEqual((self.dst / "images" / "images.txt").read_text(), "NEW")

    def test_skips_source_inside_target(self):
        nested = self.dst / "children"
        (nested / "images").mkdir(parents=True)
        (nested / "images" / "x.txt").write_text("x")
        moved = cache.migrate_subdirs(nested, self.dst)
        self.assertEqual(moved, 0)

    def test_migrate_images_still_works(self):
        moved = cache.migrate_images(self.src, self.dst)
        self.assertEqual(moved, 1)
        self.assertTrue((self.dst / "images" / "images.txt").exists())


if __name__ == "__main__":
    unittest.main()
