"""热更：路径白名单（safeRel/rawRel）、sha 校验、清单校验、apply 应用与回滚。"""

import hashlib
import json
import os
import shutil
import tempfile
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
    def _seed_local_version(self, data_dir: str, version: str = "0.1.0") -> None:
        """写入本地已应用版本，避免版本单调性检查把测试清单当成降级。"""
        with open(os.path.join(data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": version, "files": {}}, fh)

    def test_apply_writes_verified_files_and_restarts(self):
        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        os.makedirs(os.path.join(app_dir, "www"))
        self._seed_local_version(self.tmp)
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
        self._seed_local_version(self.tmp)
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
        self._seed_local_version(self.tmp)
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


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FetchTokenTests(unittest.TestCase):
    def test_fetch_adds_auth_headers_only_with_token(self):
        captured = []

        def fake_open(req, timeout=None):
            captured.append(req)
            return _FakeResp(b"ok")

        with mock.patch.object(hotfix, "_open", fake_open):
            self.assertEqual(hotfix._fetch("http://127.0.0.1/x", 100, token="fake-token-abc"), b"ok")
            self.assertEqual(hotfix._fetch("http://127.0.0.1/y", 100), b"ok")
        with_token, no_token = captured
        self.assertEqual(with_token.get_header("Authorization"), "Bearer fake-token-abc")
        self.assertEqual(with_token.get_header("Accept"), "application/vnd.github.raw+json")
        self.assertIsNone(no_token.get_header("Authorization"))
        self.assertIsNone(no_token.get_header("Accept"))

    def test_fetch_with_mirror_token_only_hits_primary(self):
        seen = []

        def fake_fetch(url, max_bytes, token=""):
            seen.append((url, token))
            return b"data"

        with mock.patch.object(hotfix, "_fetch", fake_fetch), \
             mock.patch.object(hotfix, "MIRRORS", ("https://mirror.example/",)):
            self.assertEqual(hotfix._fetch_with_mirror("http://primary/x", 100, token="tok"), b"data")
        self.assertEqual(seen, [("http://primary/x", "tok")])

    def test_fetch_with_mirror_no_token_falls_back(self):
        seen = []

        def fake_fetch(url, max_bytes, token=""):
            seen.append((url, token))
            if url == "http://primary/x":
                raise OSError("primary down")
            return b"data"

        with mock.patch.object(hotfix, "_fetch", fake_fetch), \
             mock.patch.object(hotfix, "MIRRORS", ("https://mirror.example/",)):
            self.assertEqual(hotfix._fetch_with_mirror("http://primary/x", 100), b"data")
        self.assertEqual(seen, [("http://primary/x", ""), ("https://mirror.example/http://primary/x", "")])

    def test_fetch_with_mirror_token_primary_failure_does_not_use_mirror(self):
        seen = []

        def fake_fetch(url, max_bytes, token=""):
            seen.append(url)
            raise OSError("primary down")

        with mock.patch.object(hotfix, "_fetch", fake_fetch), \
             mock.patch.object(hotfix, "MIRRORS", ("https://mirror.example/",)):
            with self.assertRaises(hotfix.HotfixError):
                hotfix._fetch_with_mirror("http://primary/x", 100, token="tok")
        self.assertEqual(seen, ["http://primary/x"])

    def test_fetch_with_mirror_error_text_has_no_token(self):
        def fake_fetch(url, max_bytes, token=""):
            raise OSError("boom")

        with mock.patch.object(hotfix, "_fetch", fake_fetch):
            with self.assertRaises(hotfix.HotfixError) as ctx:
                hotfix._fetch_with_mirror("http://primary/x", 100, token="super-secret-tok")
        self.assertNotIn("super-secret-tok", str(ctx.exception))


class TokenPassthroughTests(unittest.TestCase):
    def test_fetch_manifest_passes_token(self):
        seen = []

        def fake_fetch(url, max_bytes, token=""):
            seen.append(token)
            return json.dumps({"version": "0.1.1", "files": {"server/x.py": {"sha256": "a" * 64, "size": 1}}}).encode()

        with mock.patch.object(hotfix, "_fetch", fake_fetch):
            hotfix.fetch_manifest("tok-manifest")
        self.assertEqual(seen, ["tok-manifest"])

    def test_download_verified_passes_token(self):
        seen = []

        def fake_fetch_mirror(url, max_bytes, token=""):
            seen.append(token)
            return b"body"

        with mock.patch.object(hotfix, "_fetch_with_mirror", fake_fetch_mirror):
            hotfix._download_verified("server/x.py", sha(b"body"), "tok-file")
        self.assertEqual(seen, ["tok-file"])

    def test_check_and_apply_pass_token(self):
        app_dir = os.path.join(tempfile.mkdtemp(prefix="avhelper-tok-"), "app")
        self.addCleanup(shutil.rmtree, os.path.dirname(app_dir), True)
        os.makedirs(os.path.join(app_dir, "server"))
        data_dir = os.path.dirname(app_dir)

        seen = []

        def fake_fetch_manifest(token=""):
            seen.append(("manifest", token))
            return {"version": "0.1.1", "files": {}}

        with mock.patch.object(hotfix, "fetch_manifest", fake_fetch_manifest):
            hotfix.check_hotfix(app_dir, data_dir, token="tok-check")
            with mock.patch.object(hotfix, "_local_version", return_value="0.1.0"):
                hotfix.apply_hotfix(app_dir, data_dir, token="tok-apply")
        self.assertEqual(seen, [("manifest", "tok-check"), ("manifest", "tok-apply")])


if __name__ == "__main__":
    unittest.main()
