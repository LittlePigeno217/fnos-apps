"""热更：路径白名单（safeRel/rawRel）、sha 校验、清单校验、apply 应用与回滚。"""

import hashlib
import json
import os
import unittest
from unittest import mock

from _helpers import TempDirMixin, serve_static_map  # noqa: F401 - 先把 server 目录加入 sys.path
import hotfix


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SafeRelTests(unittest.TestCase):
    def test_allowed(self):
        self.assertEqual(hotfix.safe_rel("server/main.py"), "server/main.py")
        self.assertEqual(hotfix.safe_rel("www/assets/app.js"), "www/assets/app.js")

    def test_rejected(self):
        for bad in ("../etc/passwd", "/etc/passwd", "server/../../x", "config/main.py", "server//main.py",
                    "server/./main.py", "server/a\\b", "server/\x00x", ""):
            with self.assertRaises(hotfix.HotfixError, msg=bad):
                hotfix.safe_rel(bad)

    def test_raw_rel(self):
        self.assertEqual(hotfix.raw_rel("server/main.py"), "app/server/main.py")
        self.assertEqual(hotfix.raw_rel("www/assets/app.js"), "app/ui/assets/app.js")


class ManifestValidationTests(TempDirMixin):
    def _manifest_route(self, manifest: dict) -> str:
        return "/apps/avhelper/runtime-manifest.json"

    def test_fetch_manifest_valid(self):
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": "a" * 64, "size": 10}}}
        base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}):
            got = hotfix.fetch_manifest()
        self.assertEqual(got["version"], "0.1.1")

    def test_fetch_manifest_rejects_bad_fields(self):
        cases = [
            {"version": "0.1", "files": {}},
            {"version": "0.1.1", "files": {}},
            {"version": "0.1.1", "files": {"etc/passwd": {"sha256": "a" * 64, "size": 1}}},
            {"version": "0.1.1", "files": {"server/x.py": {"sha256": "xyz", "size": 1}}},
            {"version": "0.1.1", "files": {"server/x.py": {"sha256": "a" * 64, "size": -1}}},
            {"version": "0.1.1", "files": {"server/x.py": {"sha256": "a" * 64, "size": "1"}}},
        ]
        for manifest in cases:
            base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
            try:
                with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}):
                    with self.assertRaises(hotfix.HotfixError, msg=manifest):
                        hotfix.fetch_manifest()
            finally:
                shutdown()

    def test_check_hotfix_reports_changed(self):
        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        local = b"old-content"
        with open(os.path.join(app_dir, "server", "main.py"), "wb") as fh:
            fh.write(local)
        remote = b"new-content"
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": sha(remote), "size": len(remote)}}}
        base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}):
            result = hotfix.check_hotfix(app_dir, self.tmp)
        self.assertFalse(result["up_to_date"])
        self.assertEqual(result["remote_version"], "0.1.1")
        self.assertEqual(result["changed"][0]["rel"], "server/main.py")


class ApplyHotfixTests(TempDirMixin):
    def test_apply_writes_verified_files_and_restarts(self):
        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        os.makedirs(os.path.join(app_dir, "www"))
        remote = b"# new backend\n"
        remote_js = b"console.log(1)\n"
        manifest = {
            "version": "0.1.1",
            "files": {
                "server/main.py": {"sha256": sha(remote), "size": len(remote)},
                "www/app.js": {"sha256": sha(remote_js), "size": len(remote_js)},
            },
        }
        routes = {
            "/manifest.json": json.dumps(manifest).encode(),
            "/app/server/main.py": remote,
            "/app/ui/app.js": remote_js,
        }
        base, shutdown = serve_static_map(routes)
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}), \
             mock.patch.object(hotfix, "RAW_BASE", base), \
             mock.patch.object(hotfix, "MIRRORS", ()), \
             mock.patch.object(hotfix, "_restart", return_value=(True, "appcenter-cli")):
            result = hotfix.apply_hotfix(app_dir, self.tmp)
        self.assertTrue(result["success"])
        self.assertTrue(result["restarting"])
        self.assertEqual(result["version"], "0.1.1")
        with open(os.path.join(app_dir, "server", "main.py"), "rb") as fh:
            self.assertEqual(fh.read(), remote)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "runtime-manifest.json")))

    def test_apply_rolls_back_on_sha_mismatch(self):
        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        original = b"original"
        with open(os.path.join(app_dir, "server", "main.py"), "wb") as fh:
            fh.write(original)
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": "b" * 64, "size": 8}}}
        routes = {
            "/manifest.json": json.dumps(manifest).encode(),
            "/app/server/main.py": b"tampered",
        }
        base, shutdown = serve_static_map(routes)
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}), \
             mock.patch.object(hotfix, "RAW_BASE", base), \
             mock.patch.object(hotfix, "MIRRORS", ()):
            with self.assertRaises(hotfix.HotfixError):
                hotfix.apply_hotfix(app_dir, self.tmp)
        with open(os.path.join(app_dir, "server", "main.py"), "rb") as fh:
            self.assertEqual(fh.read(), original)  # 回滚成功

    def test_apply_noop_when_up_to_date(self):
        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        data = b"same"
        with open(os.path.join(app_dir, "server", "main.py"), "wb") as fh:
            fh.write(data)
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": sha(data), "size": len(data)}}}
        base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"AVHELPER_MANIFEST_URL": base + "/manifest.json"}):
            result = hotfix.apply_hotfix(app_dir, self.tmp)
        self.assertTrue(result["success"])
        self.assertEqual(result["applied"], [])
        self.assertFalse(result["restarting"])


if __name__ == "__main__":
    unittest.main()
