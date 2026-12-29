"""功能热更真机审计问题的回归测试。"""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
import urllib.error

import _helpers  # noqa: F401

if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..",
                                "fnos", "app", "server"))
import hotfix


class EffectiveVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="teaching-effver-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app_dir = self.root / "app"
        self.data_dir = self.root / "data"
        (self.app_dir / "server").mkdir(parents=True)
        self.data_dir.mkdir()
        (self.data_dir / "runtime-manifest.json").write_text(
            json.dumps({"version": hotfix.STAGE_VERSION, "files": {}}), encoding="utf-8")

    def test_stage_manifest_with_new_version_py_routes_to_latest(self):
        (self.app_dir / "server" / "version.py").write_text(
            f'VERSION = "{hotfix.version.VERSION}"\n', encoding="utf-8")
        self.assertEqual(
            hotfix._effective_local_version(str(self.data_dir), str(self.app_dir)),
            hotfix.version.VERSION,
        )
        self.assertIn(hotfix.LATEST_MANIFEST_FILE,
                      hotfix.manifest_url(hotfix._effective_local_version(str(self.data_dir), str(self.app_dir))))

    def test_stage_manifest_without_new_version_py_stays_stage(self):
        self.assertEqual(
            hotfix._effective_local_version(str(self.data_dir), str(self.app_dir)),
            hotfix.STAGE_VERSION,
        )

    def test_applied_notes_uses_running_version(self):
        (self.data_dir / "runtime-manifest.json").write_text(
            json.dumps({"version": hotfix.version.VERSION,
                        "notes": [{"version": hotfix.version.VERSION, "title": "功能热更稳定性优化",
                                   "summary": "修复说明", "items": []}]}),
            encoding="utf-8",
        )
        got = hotfix.applied_notes(str(self.data_dir))
        self.assertEqual(got["version"], hotfix.version.VERSION)
        self.assertTrue(got["available"])
        self.assertEqual(got["notes"][0]["title"], "功能热更稳定性优化")


class ManifestRetryAndErrorTests(unittest.TestCase):
    def test_fetch_manifest_retry_keeps_local_version_url(self):
        url = "https://raw.githubusercontent.com/x/y/main/runtime-manifest-latest.json"
        seen = []

        def fake_fetch(u, max_bytes, token=""):
            seen.append(u)
            if len(seen) == 1:
                raise TimeoutError("temporary")
            return json.dumps({"version": "1.4.3",
                               "files": {"server/main.py": {"sha256": "0" * 64, "size": 1}}}).encode()

        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": url}), \
             mock.patch.object(hotfix, "_fetch", side_effect=fake_fetch):
            got = hotfix.fetch_manifest("")
        self.assertEqual(got["version"], "1.4.3")
        self.assertEqual(len(seen), 2)
        self.assertEqual([u.split("?")[0] for u in seen], [url, url])

    def test_is_missing_error_handles_urllib_404(self):
        err = urllib.error.HTTPError("https://x", 404, "Not Found", {}, None)
        self.assertTrue(hotfix._is_missing_error(err))
        self.assertTrue(hotfix._is_missing_error(Exception("HTTP Error 404: Not Found")))
        self.assertFalse(hotfix._is_missing_error(Exception("HTTP 500")))

    def test_download_verified_with_token_never_uses_mirrors(self):
        import hashlib
        good = b"good-payload"
        sha = hashlib.sha256(good).hexdigest()
        calls = []

        def fake_fetch(url, max_bytes, token=""):
            calls.append(token)
            return b"stale-cdn" if len(calls) == 1 else good

        with mock.patch.object(hotfix, "RAW_BASE", "https://raw.githubusercontent.com/x/y/main"), \
             mock.patch.object(hotfix, "_fetch", side_effect=fake_fetch), \
             mock.patch.object(hotfix, "_fetch_from_mirrors") as mirrors:
            data = hotfix._download_verified("server/main.py", sha, "tok")
        self.assertEqual(data, good)
        self.assertEqual(calls, ["tok", "tok"])
        mirrors.assert_not_called()


class CacheAndBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="teaching-audit-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_check_cache_key_includes_proxy_and_apply_clears_it(self):
        app_dir = str(self.root / "app")
        data_dir = str(self.root / "data")
        os.makedirs(os.path.join(app_dir, "server"))
        os.makedirs(data_dir)
        hotfix._check_cache.clear()
        manifest = {"version": "9.9.9", "files": {}}
        with mock.patch.object(hotfix, "fetch_manifest", return_value=manifest), \
             mock.patch.object(hotfix, "_diff", return_value=[]), \
             mock.patch.object(hotfix, "_resolve_proxy_url", return_value="http://proxy-a:7890"):
            hotfix.check_hotfix(app_dir, data_dir, use_cache=True)
            self.assertEqual(len(hotfix._check_cache), 1)
            with mock.patch.object(hotfix, "_resolve_proxy_url", return_value="http://proxy-b:7890"):
                hotfix.check_hotfix(app_dir, data_dir, use_cache=True)
            self.assertEqual(len(hotfix._check_cache), 2)
        with mock.patch.object(hotfix, "fetch_manifest", side_effect=hotfix.HotfixError("stop")):
            with self.assertRaises(hotfix.HotfixError):
                hotfix.apply_hotfix(app_dir, data_dir)
        self.assertEqual(len(hotfix._check_cache), 0)

    def test_backup_keeps_only_three_and_empty_rels_creates_nothing(self):
        data_dir = str(self.root / "data")
        backup_root = Path(data_dir) / "patches" / "backup"
        for i in range(5):
            d = backup_root / f"2026122{i}-000000-{i}"
            d.mkdir(parents=True)
            (d / "marker").write_text(str(i))
        self.assertEqual(hotfix._backup(str(self.root / "app"), data_dir, []), "")
        self.assertEqual(len(list(backup_root.iterdir())), 3)
        self.assertEqual(hotfix._rollback(str(self.root / "app"), "", ["server/a.py"]), [])


if __name__ == "__main__":
    unittest.main()
