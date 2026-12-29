"""旧客户端经 1.3.9 过渡清单升级到 latest 清单的双阶段链路回归。"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..",
                                "fnos", "app", "server"))
import hotfix

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
TEACHING = os.path.join(REPO, "apps", "teaching")
LEGACY_LIMIT = 8 * 1024 * 1024


def _load_manifest(name):
    with open(os.path.join(TEACHING, name), encoding="utf-8") as fh:
        return json.load(fh)


class DualStageChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="teaching-dual-stage-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app_dir = os.path.join(self.tmp, "app")
        self.data_dir = os.path.join(self.tmp, "data")
        os.makedirs(os.path.join(self.app_dir, "server"))
        os.makedirs(self.data_dir)
        hotfix._check_cache.clear()
        self.addCleanup(hotfix._check_cache.clear)

    def _write_data_manifest(self, version, files=None):
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": version, "files": files or {}}, fh)

    def _write_app_version(self, version):
        with open(os.path.join(self.app_dir, "server", "version.py"), "w", encoding="utf-8") as fh:
            fh.write(f'VERSION = "{version}"\n')

    def test_manifests_are_dual_stage_and_legacy_safe(self):
        stage = _load_manifest("runtime-manifest.json")
        latest = _load_manifest("runtime-manifest-latest.json")
        self.assertEqual(stage["version"], hotfix.STAGE_VERSION)
        self.assertEqual(stage["version"], "1.3.9")
        self.assertGreater(hotfix._version_tuple(latest["version"]),
                           hotfix._version_tuple(stage["version"]))
        self.assertLessEqual(max(f["size"] for f in stage["files"].values()), LEGACY_LIMIT,
                             "1.3.8 客户端上限 8MB，过渡清单不能包含大文件")
        self.assertLessEqual(max(f["size"] for f in latest["files"].values()), hotfix.FILE_MAX_BYTES)
        self.assertGreater(max(f["size"] for f in latest["files"].values()), LEGACY_LIMIT,
                           "latest 清单须包含 18MB 随包 CLI 以覆盖 1.4.x 功能")
        self.assertIn("server/bin/javdb", latest["files"])
        self.assertNotIn("server/bin/javdb", stage["files"])
        self.assertEqual(stage["files"]["server/hotfix.py"]["sha256"],
                         latest["files"]["server/hotfix.py"]["sha256"])

    def test_manifest_url_routes_legacy_to_stage_and_newer_to_latest(self):
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": ""}, clear=False):
            self.assertTrue(hotfix.manifest_url("1.3.8").endswith("/runtime-manifest.json"))
            self.assertTrue(hotfix.manifest_url("").endswith("/runtime-manifest.json"))
            self.assertTrue(hotfix.manifest_url("1.3.9").endswith("/" + hotfix.LATEST_MANIFEST_FILE))
            self.assertTrue(hotfix.manifest_url("1.4.3").endswith("/" + hotfix.LATEST_MANIFEST_FILE))

    def test_stage_manifest_with_new_code_reconciles_to_latest(self):
        """1.3.8 -> 主清单 1.3.9 后：过渡清单 + 1.4.3 代码须识别为有效版本 1.4.3。"""
        latest = _load_manifest("runtime-manifest-latest.json")
        latest_version = latest["version"]
        javdb = {"rel": "server/bin/javdb", "size": latest["files"]["server/bin/javdb"]["size"],
                 "sha256": latest["files"]["server/bin/javdb"]["sha256"]}
        self._write_data_manifest(hotfix.STAGE_VERSION)
        self._write_app_version(latest_version)
        self.assertEqual(hotfix._effective_local_version(self.data_dir, self.app_dir), latest_version)
        with mock.patch.object(hotfix, "fetch_manifest", return_value=latest), \
             mock.patch.object(hotfix, "_diff", return_value=[javdb]):
            check = hotfix.check_hotfix(self.app_dir, self.data_dir, use_cache=False)
        self.assertEqual(check["current_version"], latest_version)
        self.assertEqual(check["remote_version"], latest_version)
        self.assertFalse(check["up_to_date"], "latest 清单仍有大文件未下载时不能显示已是最新")
        with mock.patch.object(hotfix, "fetch_manifest", return_value=latest), \
             mock.patch.object(hotfix, "_diff", return_value=[javdb]), \
             mock.patch.object(hotfix, "_download_verified", return_value=b"javdb-payload") as download, \
             mock.patch.object(hotfix, "_restart", return_value=(True, "mock")):
            result = hotfix.apply_hotfix(self.app_dir, self.data_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["version"], latest_version)
        download.assert_called_once_with(javdb["rel"], javdb["sha256"], "")
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], latest_version)

    def test_legacy_stage_files_never_exceed_old_limit(self):
        """用 git 中 1.3.8 的 hotfix.py 常量校验过渡清单可直接被旧客户端消费。"""
        import subprocess
        legacy = subprocess.run(
            ["git", "show", "b08bba4:apps/teaching/fnos/app/server/hotfix.py"],
            cwd=REPO, capture_output=True, text=True, check=True).stdout
        self.assertIn("FILE_MAX_BYTES = 8 * 1024 * 1024", legacy)
        stage = _load_manifest("runtime-manifest.json")
        self.assertLessEqual(max(f["size"] for f in stage["files"].values()), LEGACY_LIMIT)


if __name__ == "__main__":
    unittest.main()
