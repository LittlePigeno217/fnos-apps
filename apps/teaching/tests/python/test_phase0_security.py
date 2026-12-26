"""Phase 0 安全与健壮性回归：槽位穿越、刮削下载、日志脱敏、密钥竞态、
热更重启参数化、图片 ETag 与扫描互斥。全部离线，临时目录内完成。
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from _helpers import TempDirMixin


class LogRedactionTests(unittest.TestCase):
    def test_authorization_bearer_entire_value_masked(self):
        from backend.api import compat

        for msg, leaked in (
            ("Authorization: Bearer secret-token-123", "secret-token-123"),
            ("authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
            ("Authorization=Bearer abc.def.ghi", "abc.def.ghi"),
        ):
            with self.subTest(msg=msg):
                out = compat.redact_log_secrets(msg)
                self.assertIn("***", out)
                self.assertNotIn(leaked, out)

    def test_other_secrets_masked(self):
        from backend.api import compat

        out = compat.redact_log_secrets(
            "api_key=ak-secret password: pw-secret token=tk-secret secret=sc-secret"
        )
        for value in ("ak-secret", "pw-secret", "tk-secret", "sc-secret"):
            self.assertNotIn(value, out)


class ImgproxySlotSecurityTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        env = {
            "TEACHING_DATA": self.tmp,
            "TEACHING_DATA_DIR": self.tmp,
            "CACHE_ROOT": os.path.join(self.tmp, "cache"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        from backend.services import imgproxy

        imgproxy._cache.clear()
        self.addCleanup(imgproxy._cache.clear)

    def test_invalid_slot_rejected_everywhere(self):
        from backend.services import imgproxy

        bad_slots = ("../evil", "a/b", "..", ".", "a" * 33, "a b", "x.y")
        for slot in bad_slots:
            with self.subTest(slot=slot):
                self.assertIsNone(
                    imgproxy._resolve_target("ABC-123", slot, "k" * 40, "image/jpeg")
                )
                self.assertIsNone(
                    imgproxy._disk_path("k" * 40, "image/jpeg", "ABC-123", slot)
                )
                self.assertEqual(
                    list(
                        imgproxy._disk_candidates(
                            imgproxy.cache_root(), "k" * 40, "ABC-123", slot
                        )
                    ),
                    [],
                )

    def test_invalid_slot_disk_set_writes_nothing(self):
        from backend.services import imgproxy

        imgproxy._disk_set(
            "k" * 40,
            b"image-data" * 200,
            "image/jpeg",
            number="ABC-123",
            slot="../evil",
        )
        root = imgproxy.cache_root()
        files = [p for p in root.rglob("*") if p.is_file()] if root.exists() else []
        self.assertEqual(files, [])

    def test_fix_mode_does_not_touch_outside_cache_root(self):
        from backend.services import imgproxy

        outside = Path(self.tmp) / "outside-cache"
        outside.mkdir(mode=0o700)
        target = outside / "file.jpg"
        target.write_bytes(b"x")
        os.chmod(outside, 0o700)
        os.chmod(target, 0o600)
        before_dir = stat.S_IMODE(outside.stat().st_mode)
        before_file = stat.S_IMODE(target.stat().st_mode)

        imgproxy._fix_mode(target)

        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), before_dir)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), before_file)


class _FakeStreamResponse:
    def __init__(self, status=200, final_url="", headers=None, chunks=()):
        self.status_code = status
        self.url = final_url
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.iterated = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aiter_bytes(self):
        self.iterated = True
        for chunk in self._chunks:
            yield chunk


class _FakeAsyncClient:
    response = None
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.stream_args = None
        _FakeAsyncClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url):
        self.stream_args = (method, url)
        return self.response


class ScrapeDownloadSecurityTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        from backend.services import imgproxy

        imgproxy.ALLOWED_HOSTS.add("127.0.0.1")
        self.addCleanup(imgproxy.ALLOWED_HOSTS.discard, "127.0.0.1")
        _FakeAsyncClient.response = None
        _FakeAsyncClient.instances = []

    def _download(self, url, dest):
        import httpx

        from backend.services.scrape import Scraper

        with mock.patch.object(httpx, "AsyncClient", _FakeAsyncClient):
            return asyncio.run(Scraper(db=None)._download_image(url, dest, None))

    def test_disallowed_url_rejected_before_httpx(self):
        dest = Path(self.tmp) / "out.jpg"
        self.assertFalse(self._download("http://127.0.0.2/a.jpg", dest))
        self.assertEqual(_FakeAsyncClient.instances, [])
        self.assertFalse(dest.exists())

    def test_final_redirect_url_rechecked(self):
        _FakeAsyncClient.response = _FakeStreamResponse(
            final_url="http://127.0.0.2/a.jpg", chunks=(b"x" * 2000,)
        )
        dest = Path(self.tmp) / "out.jpg"
        self.assertFalse(self._download("http://127.0.0.1/a.jpg", dest))
        self.assertFalse(dest.exists())

    def test_declared_content_length_limit(self):
        from backend.services import imgproxy

        _FakeAsyncClient.response = _FakeStreamResponse(
            final_url="http://127.0.0.1/a.jpg",
            headers={"content-length": "2048"},
            chunks=(b"x" * 2048,),
        )
        dest = Path(self.tmp) / "out.jpg"
        with mock.patch.object(imgproxy, "MAX_BYTES", 1024):
            self.assertFalse(self._download("http://127.0.0.1/a.jpg", dest))
        self.assertFalse(_FakeAsyncClient.response.iterated)
        self.assertFalse(dest.exists())

    def test_streaming_body_limit_discarded(self):
        from backend.services import imgproxy

        _FakeAsyncClient.response = _FakeStreamResponse(
            final_url="http://127.0.0.1/a.jpg",
            chunks=(b"x" * 700, b"y" * 700),
        )
        dest = Path(self.tmp) / "out.jpg"
        with mock.patch.object(imgproxy, "MAX_BYTES", 1024):
            self.assertFalse(self._download("http://127.0.0.1/a.jpg", dest))
        self.assertFalse(dest.exists())

    def test_success_splits_timeout_and_writes_file(self):
        import httpx

        _FakeAsyncClient.response = _FakeStreamResponse(
            final_url="http://127.0.0.1/a.jpg",
            chunks=(b"a" * 600, b"b" * 600),
        )
        dest = Path(self.tmp) / "out.jpg"
        self.assertTrue(self._download("http://127.0.0.1/a.jpg", dest))
        self.assertEqual(dest.read_bytes(), b"a" * 600 + b"b" * 600)
        timeout = _FakeAsyncClient.instances[0].kwargs["timeout"]
        self.assertIsInstance(timeout, httpx.Timeout)
        self.assertEqual(timeout.connect, 5.0)
        self.assertEqual(timeout.read, 20.0)
        self.assertEqual(_FakeAsyncClient.instances[0].stream_args,
                         ("GET", "http://127.0.0.1/a.jpg"))


class CryptoKeyCreationTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        import crypto
        from backend.core import secretbox

        crypto.reset_key_cache()
        secretbox._key_cache = None
        self.addCleanup(crypto.reset_key_cache)
        self.marker = "CONTINUE_CRYPTO"

    def _concurrent(self, fn, n=8):
        barrier = threading.Barrier(n)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(5)
                results.append(fn())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        return results

    def test_crypto_key_exclusive_creation_and_mode(self):
        import crypto

        results = self._concurrent(crypto.derive_key)
        self.assertEqual(len(results), 8)
        path = Path(self.tmp) / "keys" / "cred.key"
        self.assertEqual(len(path.read_bytes()), 32)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertTrue(all(r == path.read_bytes() for r in results))

    def test_db_key_exclusive_creation_and_mode(self):
        from backend.core import secretbox

        results = self._concurrent(secretbox._load_key)
        self.assertEqual(len(results), 8)
        path = Path(self.tmp) / "keys" / "db.key"
        self.assertEqual(len(path.read_bytes()), 32)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertTrue(all(r == path.read_bytes() for r in results))
class HotfixSecurityTests(TempDirMixin):
    def test_token_requires_https(self):
        import hotfix

        with mock.patch.object(hotfix, "_open") as op:
            with self.assertRaises(hotfix.HotfixError):
                hotfix._fetch("http://127.0.0.1/x", 100, token="t")
            op.assert_not_called()

    def test_redirect_with_auth_to_http_rejected(self):
        import hotfix

        req = urllib.request.Request(
            "https://example.test/a", headers={"Authorization": "Bearer t"}
        )
        handler = hotfix._SafeRedirectHandler()
        with self.assertRaises(hotfix.HotfixError):
            handler.redirect_request(
                req, None, 302, "Found", {}, "http://example.test/b"
            )

    def test_restart_passes_values_as_argv_not_script(self):
        import hotfix

        data_dir = Path(self.tmp) / "data"
        data_dir.mkdir()
        app_dir = self.tmp
        captured = []

        class FakePopen:
            def __init__(self, args, **kwargs):
                captured.append(args)
                state_path = args[7]
                Path(state_path).write_text(
                    json.dumps({"state": "ok", "version": "x"}), encoding="utf-8"
                )

        version = "1.0.0;touch /tmp/pwned"
        with mock.patch.object(hotfix, "_appcenter_cli", return_value="/bin/echo"), \
                mock.patch.object(hotfix.subprocess, "Popen", FakePopen):
            ok, why = hotfix._restart(
                str(data_dir), None, version=version, app_dir=app_dir
            )
        self.assertTrue(ok, why)
        self.assertEqual(why, "appcenter-cli")
        args = captured[0]
        self.assertEqual(args[:3], ["/bin/sh", "-c", args[2]])
        self.assertEqual(args[3:6], ["sh", "/bin/echo", hotfix.APP_NAME])
        self.assertEqual(args[6], os.path.join(app_dir, "app.sock"))
        self.assertEqual(args[7], hotfix._restart_state_path(str(data_dir)))
        self.assertEqual(args[8], version)
        self.assertNotIn(version, args[2])
        self.assertNotIn(app_dir, args[2])
class ImgApiEtagTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        os.environ["CACHE_ROOT"] = os.path.join(self.tmp, "cache")

    def _call(self, **kw):
        from backend.api import compat

        return asyncio.run(compat.api_img(**kw))

    def test_specific_match_304_without_fetch(self):
        from backend.services import imgproxy

        with mock.patch.object(imgproxy, "etag_for", return_value='"e1"'), \
                mock.patch.object(imgproxy, "fetch") as fetch:
            resp = self._call(
                url="http://img/a.jpg", if_none_match='"e1"',
                number="ABC-123", slot="poster",
            )
        self.assertEqual(resp.status_code, 304)
        fetch.assert_not_called()

    def test_wildcard_does_not_304_when_fetch_fails(self):
        from backend.services import imgproxy

        with mock.patch.object(imgproxy, "etag_for", return_value='"e1"'), \
                mock.patch.object(imgproxy, "fetch", return_value=(None, "", "403")) as fetch:
            resp = self._call(
                url="http://img/a.jpg", if_none_match="*",
                number="ABC-123", slot="poster",
            )
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        fetch.assert_called_once()

    def test_wildcard_304_after_successful_fetch(self):
        from backend.services import imgproxy

        with mock.patch.object(
            imgproxy, "etag_for", side_effect=['"old"', '"new"']
        ), mock.patch.object(
            imgproxy, "fetch", return_value=(b"data", "image/jpeg", "")
        ) as fetch:
            resp = self._call(
                url="http://img/a.jpg", if_none_match="*",
                number="ABC-123", slot="poster",
            )
        self.assertEqual(resp.status_code, 304)
        self.assertEqual(resp.headers.get("etag"), '"new"')
        fetch.assert_called_once()

    def test_200_uses_stateful_etag(self):
        from backend.services import imgproxy

        with mock.patch.object(imgproxy, "etag_for", return_value='"stateful"'), \
                mock.patch.object(imgproxy, "fetch", return_value=(b"data", "image/jpeg", "")):
            resp = self._call(
                url="http://img/a.jpg", if_none_match='"other"',
                number="ABC-123", slot="poster",
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("etag"), '"stateful"')
        self.assertEqual(resp.body, b"data")


class ScrapeMonitorLockTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        os.environ["DATA_DIR"] = self.tmp

    def test_scan_once_nonblocking_lock_returns_skipped(self):
        from backend.services.scrape_monitor import ScrapeMonitor

        mon = ScrapeMonitor(db=object())
        entered = threading.Event()
        release = threading.Event()
        out = []

        def slow(force=False):
            entered.set()
            release.wait(5)
            return {"processed": 1}

        mon._scan_once_locked = slow
        t = threading.Thread(target=lambda: out.append(mon.scan_once()))
        t.start()
        self.assertTrue(entered.wait(3))
        res = mon.scan_once()
        release.set()
        t.join(5)
        self.assertTrue(res.get("skipped"))
        self.assertEqual(out, [{"processed": 1}])
        self.assertTrue(mon._scan_lock.acquire(False))
        mon._scan_lock.release()

    def test_save_state_uses_unique_temp_name(self):
        from backend.services.scrape_monitor import ScrapeMonitor

        mon = ScrapeMonitor(db=object())
        mon._state = {"a": {"state": "done"}}
        mon._done = {"a"}
        state_path = Path(mon._state_path())
        state_path.parent.mkdir(parents=True, exist_ok=True)
        sentinel = state_path.with_suffix(".tmp")
        sentinel.write_text("sentinel", encoding="utf-8")
        mon._save_state()
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "sentinel")
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(payload.get("done"), ["a"])
        tmps = [p for p in state_path.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(tmps, [sentinel])


class CmdMainSocketPermissionTests(unittest.TestCase):
    def test_main_script_chmods_uds_socket(self):
        path = (Path(__file__).resolve().parents[2] / "fnos" / "cmd" / "main")
        src = path.read_text(encoding="utf-8")
        self.assertIn('chmod 0660 "$SOCKET_FILE"', src)

