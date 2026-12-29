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
        return "/apps/teaching/runtime-manifest.json"

    def test_fetch_manifest_valid(self):
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": "a" * 64, "size": 10}}}
        base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}):
            got = hotfix.fetch_manifest()
        self.assertEqual(got["version"], "0.1.1")

    def test_fetch_manifest_retries_once_on_timeout(self):
        payload = {"version": "0.1.1", "files": {"server/x.py": {"sha256": "a" * 64, "size": 1}}}
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": "https://raw.githubusercontent.com/x/y/main/m.json"}, clear=False), \
             mock.patch.object(hotfix, "_fetch", side_effect=[TimeoutError("timeout"), json.dumps(payload).encode()]) as fetch:
            got = hotfix.fetch_manifest()
        self.assertEqual(fetch.call_count, 2)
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
                with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}):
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
        with open(os.path.join(self.tmp, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "0.1.0", "files": {}}, fh)
        manifest = {"version": "0.1.1", "files": {"server/main.py": {"sha256": sha(remote), "size": len(remote)}}}
        base, shutdown = serve_static_map({"/manifest.json": json.dumps(manifest).encode()})
        self.addCleanup(shutdown)
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}):
            result = hotfix.check_hotfix(app_dir, self.tmp, use_cache=False)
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
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}), \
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
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}), \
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
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": base + "/manifest.json"}):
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
            self.assertEqual(hotfix._fetch("https://127.0.0.1/x", 100, token="fake-token-abc"), b"ok")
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
        app_dir = os.path.join(tempfile.mkdtemp(prefix="teaching-tok-"), "app")
        self.addCleanup(shutil.rmtree, os.path.dirname(app_dir), True)
        os.makedirs(os.path.join(app_dir, "server"))
        data_dir = os.path.dirname(app_dir)

        seen = []

        def fake_fetch_manifest(token="", local_version=""):
            seen.append(("manifest", token))
            return {"version": "0.1.1", "files": {}}

        with mock.patch.object(hotfix, "fetch_manifest", fake_fetch_manifest):
            hotfix.check_hotfix(app_dir, data_dir, token="tok-check")
            with mock.patch.object(hotfix, "_local_version", return_value="0.1.0"):
                hotfix.apply_hotfix(app_dir, data_dir, token="tok-apply")
        self.assertEqual(seen, [("manifest", "tok-check"), ("manifest", "tok-apply")])



class MirrorShaRetryTests(unittest.TestCase):
    """主源 SHA 不匹配时只走镜像，不再反复命中旧主源。"""

    def test_sha_mismatch_retries_mirrors_only(self):
        good = b"good-content"
        with mock.patch.object(hotfix, "_fetch_with_mirror", return_value=b"stale-content") as primary, \
             mock.patch.object(hotfix, "_fetch_from_mirrors", return_value=good) as mirrors:
            out = hotfix._download_verified("server/x.py", sha(good))
        self.assertEqual(out, good)
        primary.assert_called_once()
        mirrors.assert_called_once()
        self.assertNotIn("ghproxy", primary.call_args.args[0])


class RestartStateTests(TempDirMixin):
    """重启状态持久化、检查回显与重试。"""

    def setUp(self):
        super().setUp()
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data, exist_ok=True)

    @staticmethod
    def _route(rel, data):
        return {rel: {"sha256": sha(data), "size": len(data)}}

    @staticmethod
    def _manifest(files, version="0.1.1"):
        return {"version": version, "files": files, "commit": "test", "generated_at": "test"}

    def _seed_app(self, files):
        app_dir = os.path.join(self.tmp, "app")
        for rel, data in files.items():
            path = os.path.join(app_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
        return app_dir

    def _seed_data(self, manifest):
        with open(os.path.join(self.data, "runtime-manifest.json"), "wb") as fh:
            fh.write(json.dumps(manifest).encode())

    def test_manifest_write_failure_rolls_back_files(self):
        app_dir = os.path.join(self.tmp, "app")
        self._seed_app({"server/a.py": b"old"})
        self._seed_data(self._manifest({}, version="0.1.0"))
        remote = self._manifest(self._route("server/a.py", b"new"), version="0.1.1")
        manifest_url = "https://raw.githubusercontent.com/x/y/main/m.json"
        routes = {
            manifest_url: (json.dumps(remote).encode(), {}),
            f"{hotfix.RAW_BASE}/{hotfix.raw_rel('server/a.py')}": (b"new", {}),
        }
        def fake_fetch(url, max_bytes=0, token=""):
            return routes[url.split("?")[0]][0]

        real_atomic = hotfix._atomic_replace

        def flaky(path, data):
            if path.endswith(os.path.join("data", "runtime-manifest.json")):
                raise OSError("disk full")
            return real_atomic(path, data)

        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": manifest_url}, clear=False), \
             mock.patch.object(hotfix, "_fetch", side_effect=fake_fetch), \
             mock.patch.object(hotfix, "MIRRORS", ()), \
             mock.patch.object(hotfix, "_atomic_replace", side_effect=flaky), \
             mock.patch.object(hotfix, "_restart", return_value=(True, "appcenter-cli")):
            with self.assertRaises(hotfix.HotfixError) as ctx:
                hotfix.apply_hotfix(app_dir, self.data)
        self.assertIn("写入版本清单失败", str(ctx.exception))
        with open(os.path.join(app_dir, "server", "a.py"), "rb") as fh:
            self.assertEqual(fh.read(), b"old")

    def test_restart_apply_without_pending_does_not_restart(self):
        with mock.patch.object(hotfix, "_restart") as restart:
            result = hotfix.restart_apply(self.data)
        self.assertFalse(result["success"])
        self.assertIn("没有待重启", result["message"])
        restart.assert_not_called()

    def test_check_reports_pending_restart(self):
        app_dir = os.path.join(self.tmp, "app")
        self._seed_app({"server/a.py": b"v2"})
        self._seed_data(self._manifest(self._route("server/a.py", b"v2"), version="0.1.1"))
        hotfix._write_restart_state(self.data, "failed", "0.1.2", "health-check-failed")
        remote = self._manifest(self._route("server/a.py", b"v2"), version="0.1.2")

        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": "https://raw.githubusercontent.com/x/y/main/m.json"}, clear=False), \
             mock.patch.object(hotfix, "fetch_manifest", return_value=remote):
            result = hotfix.check_hotfix(app_dir, self.data)
        self.assertTrue(result["up_to_date"])
        self.assertEqual(result["pending_restart"]["state"], "failed")
        self.assertEqual(result["pending_restart"]["version"], "0.1.2")

    def test_restart_apply_uses_pending_version(self):
        hotfix._write_restart_state(self.data, "failed", "0.1.2", "boom")
        with mock.patch.object(hotfix, "_restart", return_value=(True, "appcenter-cli")) as restart:
            result = hotfix.restart_apply(self.data)
        self.assertTrue(result["success"])
        self.assertEqual(result["version"], "0.1.2")
        self.assertEqual(restart.call_args.kwargs["version"], "0.1.2")

    def test_token_rejected_for_non_github_manifest_host(self):
        with mock.patch.dict(os.environ, {"TEACHING_MANIFEST_URL": "https://evil.example/manifest.json"}, clear=False), \
             mock.patch.object(hotfix, "_fetch") as fetch:
            with self.assertRaises(hotfix.HotfixError):
                hotfix.fetch_manifest("secret-token")
        fetch.assert_not_called()


class CheckCacheTests(unittest.TestCase):
    def test_check_cache_reuses_result(self):
        calls = []

        def fake(*args, **kwargs):
            calls.append(1)
            return {"current_version": "1.0.0", "remote_version": "1.0.0"}

        hotfix._check_cache.clear()
        with mock.patch.object(hotfix, "_check_hotfix_uncached", side_effect=fake):
            first = hotfix.check_hotfix("app", "data", use_cache=True)
            second = hotfix.check_hotfix("app", "data", use_cache=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(first, second)


    def test_check_falls_back_to_stale_cache_on_error(self):
        calls = []
        good = {"current_version": "1.0.0", "remote_version": "1.0.1"}

        def fake(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return good
            raise TimeoutError("read timed out")

        hotfix._check_cache.clear()
        with mock.patch.object(hotfix, "_check_hotfix_uncached", side_effect=fake), \
                mock.patch.object(hotfix, "CHECK_CACHE_TTL", 0):
            first = hotfix.check_hotfix("app", "data", use_cache=True)
            second = hotfix.check_hotfix("app", "data", use_cache=True)
        self.assertEqual(first, good)
        # 网络失败时回退到上次结果，但带 stale 标记，不伪装成"已是最新"（P2-10）
        self.assertEqual(second["current_version"], good["current_version"])
        self.assertEqual(second["remote_version"], good["remote_version"])
        self.assertTrue(second.get("stale"), "兜底结果应带 stale 标记")
        self.assertEqual(len(calls), 2)

    def test_stale_fallback_does_not_poison_cache(self):
        """stale 副本不能污染缓存：缓存命中仍返回干净结果（无 stale 标记）。"""
        calls = []
        good = {"current_version": "1.0.0", "remote_version": "1.0.1"}

        def fake(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return good
            raise TimeoutError("read timed out")

        hotfix._check_cache.clear()
        with mock.patch.object(hotfix, "_check_hotfix_uncached", side_effect=fake), \
                mock.patch.object(hotfix, "CHECK_CACHE_TTL", 60):
            hotfix.check_hotfix("app", "b", use_cache=True)          # 正常，写入缓存
            stale = hotfix.check_hotfix("app", "b", use_cache=True)  # 未过期 → 命中缓存
        self.assertTrue(stale.get("stale") is False or "stale" not in stale,
                        "TTL 内命中缓存应是干净结果，不带 stale")

    def test_check_raises_when_no_cache_and_error(self):
        hotfix._check_cache.clear()
        with mock.patch.object(hotfix, "_check_hotfix_uncached", side_effect=TimeoutError("read timed out")):
            with self.assertRaises(TimeoutError):
                hotfix.check_hotfix("app", "data", use_cache=True)


if __name__ == "__main__":
    unittest.main()
