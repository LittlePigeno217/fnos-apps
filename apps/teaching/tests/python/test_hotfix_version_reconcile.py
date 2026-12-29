"""版本清单落后但运行文件已一致时的热更自愈：显示可更新并追平版本。"""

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


class VersionReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="teaching-reconcile-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app_dir = os.path.join(self.tmp, "app")
        self.data_dir = os.path.join(self.tmp, "data")
        os.makedirs(self.app_dir)
        os.makedirs(self.data_dir)
        self.manifest = {
            "version": "1.4.1",
            "files": {"server/hotfix.py": {"sha256": "0" * 64, "size": 1}},
            "notes": [],
        }
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "1.3.9", "files": {}}, fh)

    def test_check_reports_update_when_files_match_but_version_lags(self):
        with mock.patch.object(hotfix, "fetch_manifest", return_value=self.manifest), \
             mock.patch.object(hotfix, "_diff", return_value=[]):
            result = hotfix.check_hotfix(self.app_dir, self.data_dir, use_cache=False)
        self.assertEqual(result["current_version"], "1.3.9")
        self.assertEqual(result["remote_version"], "1.4.1")
        self.assertFalse(result["up_to_date"],
                         "远端版本更高时即使文件无差异也不能显示『已是最新功能版本』")

    def test_apply_reconciles_version_and_restarts(self):
        with mock.patch.object(hotfix, "fetch_manifest", return_value=self.manifest), \
             mock.patch.object(hotfix, "_diff", return_value=[]), \
             mock.patch.object(hotfix, "_restart", return_value=(True, "mock")) as restarted:
            result = hotfix.apply_hotfix(self.app_dir, self.data_dir)
        self.assertTrue(result["success"], result)
        self.assertFalse(result.get("noop"))
        self.assertTrue(result["restarting"])
        restarted.assert_called_once()
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], "1.4.1")

    def test_apply_still_noop_when_versions_equal(self):
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "1.4.1", "files": {}}, fh)
        with mock.patch.object(hotfix, "fetch_manifest", return_value=self.manifest), \
             mock.patch.object(hotfix, "_diff", return_value=[]), \
             mock.patch.object(hotfix, "_restart") as restarted:
            result = hotfix.apply_hotfix(self.app_dir, self.data_dir)
        self.assertTrue(result.get("noop"))
        restarted.assert_not_called()


if __name__ == "__main__":
    unittest.main()
