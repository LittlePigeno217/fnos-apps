"""真机验证报告（p115-python-vue-realfunc-verify.md）问题修复回归测试。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from unittest import mock

import httpx

import _helpers  # noqa: F401
import hotfix
import log_rotate
import main as main_module
from server import Server
from server_watchers import FileWatcher
from store import Store


def _mk_server(patch=None):
    d = tempfile.mkdtemp(prefix="p115-fix-")
    s = Store(d)
    if patch:
        s.updateConfig(patch)
    srv = Server(s)
    srv.recordLog = lambda *a, **k: None
    srv._appendHistory = lambda *a, **k: None
    return d, s, srv


class SharedDirPollerTests(unittest.TestCase):
    """P0-1：共享单线程轮询替代每目录一线程。"""

    def _watcher(self, n_dirs=0):
        d = tempfile.mkdtemp(prefix="p115-poll-")
        out = os.path.join(d, "out")
        os.makedirs(out)
        for i in range(n_dirs):
            os.makedirs(os.path.join(out, f"d{i:03d}"), exist_ok=True)
        s = Store(d)
        s.updateConfig({
            "strm_reverse_delete": True,
            "strm_mappings": [{"id": "m1", "name": "m1", "enabled": True,
                               "source_cid": "1", "source_name": "/M", "target_dir": out}],
        })
        srv = Server(s)
        srv.recordLog = lambda *a, **k: None
        srv._appendHistory = lambda *a, **k: None
        return d, out, srv, srv._strmDeleteWatcher

    def test_single_poller_thread_for_many_dirs(self):
        d, out, srv, w = self._watcher(n_dirs=60)
        before = len(threading.enumerate())
        w._running = True
        w.syncWatchTargets()
        # 61 个目录（out + 60 子目录）只应新增一个 strm-watch-poller 线程
        pollers = [t for t in threading.enumerate() if t.name == "strm-watch-poller"]
        self.assertEqual(len(pollers), 1)
        self.assertLessEqual(len(threading.enumerate()) - before, 2)
        self.assertEqual(len(w._watchTargets), 61)
        self.assertTrue(all(v.get("ok") is True and v.get("watcher") is not None
                            for v in w._watchTargets.values()))
        try:
            w.stop()
        finally:
            self.assertFalse(any(t.name == "strm-watch-poller" for t in threading.enumerate()))

    def test_shared_poller_dispatches_change(self):
        d, out, srv, w = self._watcher()
        sub = os.path.join(out, "sub")
        os.makedirs(sub)
        target = os.path.join(sub, "a.strm")
        with open(target, "w") as fh:
            fh.write("x")
        seen = []
        w._dispatch_watch_event = lambda dir_path, info, name: seen.append((dir_path, name))
        w._openWatcher(sub)
        w._poller.POLL_INTERVAL = 0.05
        os.unlink(target)
        deadline = time.time() + 3.0
        while time.time() < deadline and not seen:
            time.sleep(0.02)
        self.assertIn((sub, "a.strm"), seen)
        w.stop()


class HotfixGuardTests(unittest.IsolatedAsyncioTestCase):
    """P0-2：热更清单护栏（不调用真实网络/应用）。"""

    def tearDown(self):
        hotfix.hotfixLastOk = None

    def _python_manifest(self, version="2.2.0"):
        return {
            "version": version,
            "generated_at": "2026-12-19T00:00:00.000Z",
            "files": {
                "server/main.py": {"sha256": "a" * 64, "size": 10},
                "www/index.html": {"sha256": "b" * 64, "size": 20},
            },
        }

    async def test_node_manifest_rejected(self):
        node_manifest = {
            "version": "2.2.0",
            "files": {
                "server/main.js": {"sha256": "a" * 64, "size": 10},
                "www/index.html": {"sha256": "b" * 64, "size": 20},
            },
        }
        with self.assertRaises(ValueError):
            hotfix.validateManifestLayout(node_manifest)
        async def fake_get(url):
            return json.dumps(node_manifest).encode()
        with mock.patch.object(hotfix, "httpsGet", fake_get):
            with self.assertRaises(ValueError):
                await hotfix.fetchManifest()

    async def test_python_manifest_passes_and_raw_rel(self):
        data = json.dumps(self._python_manifest()).encode()
        async def fake_get(url):
            return data
        with mock.patch.object(hotfix, "httpsGet", fake_get):
            m = await hotfix.fetchManifest()
        self.assertEqual(m["version"], "2.2.0")
        self.assertEqual(hotfix.rawRel("server/main.py"), "app/server/main.py")
        self.assertEqual(hotfix.rawRel("www/index.html"), "app/ui/index.html")
        # server/ 下非 .py / 缺 main.py 都拒绝
        bad = self._python_manifest()
        bad["files"]["server/package.json"] = {"sha256": "c" * 64, "size": 1}
        with self.assertRaises(ValueError):
            hotfix.validateManifestLayout(bad)
        no_main = {"version": "2.2.0", "files": {"www/index.html": {"sha256": "b" * 64, "size": 20}}}
        with self.assertRaises(ValueError):
            hotfix.validateManifestLayout(no_main)

    async def test_check_hotfix_rejects_same_or_lower_version(self):
        app_dir = tempfile.mkdtemp(prefix="p115-hotfix-app-")
        with open(os.path.join(app_dir, "VERSION"), "w") as fh:
            fh.write("2.1.0\n")
        for ver in ("2.1.0", "2.0.0"):
            data = json.dumps(self._python_manifest(ver)).encode()
            async def fake_get(url, _data=data):
                return _data
            hotfix.hotfixLastOk = None
            with mock.patch.object(hotfix, "httpsGet", fake_get):
                res = await hotfix.checkHotfix(app_dir)
            self.assertFalse(res["has_update"])
            self.assertEqual(res["changed"], [])
            self.assertIn("message", res)

    async def test_check_hotfix_higher_version_detects_changes(self):
        app_dir = tempfile.mkdtemp(prefix="p115-hotfix-app-")
        with open(os.path.join(app_dir, "VERSION"), "w") as fh:
            fh.write("2.1.0\n")
        data = json.dumps(self._python_manifest("2.2.0")).encode()
        async def fake_get(url):
            return data
        with mock.patch.object(hotfix, "httpsGet", fake_get):
            res = await hotfix.checkHotfix(app_dir)
        self.assertTrue(res["has_update"])
        self.assertEqual(res["version"], "2.2.0")
        self.assertGreaterEqual(len(res["changed"]), 1)

    async def test_hotfix_cache_fingerprint_guards_stale(self):
        app_dir = tempfile.mkdtemp(prefix="p115-hotfix-app-")
        with open(os.path.join(app_dir, "VERSION"), "w") as fh:
            fh.write("2.1.0\n")
        data = json.dumps(self._python_manifest("2.2.0")).encode()
        async def ok_get(url):
            return data
        async def fail_get(url):
            raise RuntimeError("network down")
        with mock.patch.object(hotfix, "httpsGet", ok_get):
            first = await hotfix.checkHotfix(app_dir)
        # 指纹匹配 → 拉取失败时返回缓存
        with mock.patch.object(hotfix, "httpsGet", fail_get):
            cached = await hotfix.checkHotfix(app_dir)
        self.assertEqual(cached, first)
        # 指纹不匹配（旧 schema）→ 不返回陈旧结果
        hotfix.hotfixLastOk["schema"] = 0
        with mock.patch.object(hotfix, "httpsGet", fail_get):
            with self.assertRaises(RuntimeError):
                await hotfix.checkHotfix(app_dir)

    async def test_restart_app_detects_trim_bin_candidate(self):
        calls = []
        def fake_popen(args, **kw):
            calls.append(args)
            return mock.MagicMock()
        def fake_exists(path):
            return path == "/usr/trim/bin/appcenter-cli"
        with mock.patch.object(hotfix.os.path, "exists", fake_exists):
            with mock.patch.object(hotfix.subprocess, "Popen", fake_popen):
                res = await hotfix.restartApp(tempfile.mkdtemp())
        self.assertTrue(res["ok"])
        self.assertEqual(res["out"], "appcenter-cli")
        self.assertIn("/usr/trim/bin/appcenter-cli", calls[0][2])
        self.assertIn("/usr/trim/bin/appcenter-cli", hotfix.APPCENTER_CLI_CANDIDATES)


class AccessLogAndRotationTests(unittest.IsolatedAsyncioTestCase):
    """P1-1 访问日志脱敏 + P2-1 日志轮转与时间戳。"""

    def test_cmd_main_disables_access_log(self):
        main_sh = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "fnos", "cmd", "main",
        )
        with open(main_sh, "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("--no-access-log", text)
        self.assertIn("P115_APP_LOG", text)

    def test_rotate_keeps_app_log_and_backup(self):
        with tempfile.TemporaryDirectory() as d:
            log_path = os.path.join(d, "app.log")
            with open(log_path, "wb") as fh:
                fh.write(b"old-line\n" * 200)  # > 阈值
            fd = os.open(log_path, os.O_WRONLY | os.O_APPEND)
            try:
                self.assertTrue(log_rotate.rotateLogIfNeeded(log_path, max_bytes=100, dup_fds=(fd,)))
                backup = log_path + ".1"
                self.assertTrue(os.path.exists(backup))
                with open(backup, "rb") as fh:
                    self.assertEqual(fh.read(), b"old-line\n" * 200)
                with open(log_path, "rb") as fh:
                    self.assertEqual(fh.read(), b"")
                # dup2 后继续通过旧 fd 写入，应落到新 app.log
                os.write(fd, b"new-line\n")
                with open(log_path, "rb") as fh:
                    self.assertIn(b"new-line\n", fh.read())
                # 未达阈值不轮转
                self.assertFalse(log_rotate.rotateLogIfNeeded(log_path, max_bytes=1024 * 1024, dup_fds=(fd,)))
                # 再次触发轮转覆盖旧 .1，只保留 app.log + app.log.1
                with open(log_path, "ab") as fh:
                    fh.write(b"x" * 200)
                self.assertTrue(log_rotate.rotateLogIfNeeded(log_path, max_bytes=100, dup_fds=(fd,)))
                self.assertEqual(sorted(os.listdir(d)), ["app.log", "app.log.1"])
                with open(backup, "rb") as fh:
                    self.assertIn(b"new-line\n", fh.read())
            finally:
                os.close(fd)

    def test_timestamp_stream_and_settings(self):
        raw = io.StringIO()
        stream = log_rotate.TimestampStream(raw)
        stream.write("first line\n")
        stream.write("part1")
        stream.write("part2\n")
        lines = raw.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2} ")
        self.assertTrue(lines[0].endswith("first line"))
        self.assertTrue(lines[1].endswith("part1part2"))
        self.assertEqual(log_rotate.rotationSettings({})[0], 5 * 1024 * 1024)
        mb, interval = log_rotate.rotationSettings({"P115_LOG_MAX_BYTES": "2048", "P115_LOG_ROTATE_INTERVAL": "1.5"})
        self.assertEqual(mb, 2048)
        self.assertEqual(interval, 1.5)


class LogTailParamTests(unittest.IsolatedAsyncioTestCase):
    """P2-2：log_tail 支持 query 字典与位置参数。"""

    async def test_log_tail_dict_and_positional(self):
        d, s, srv = _mk_server()
        srv._logTail = [f"line{i}" for i in range(1, 21)]
        # 不传参默认返回全部（少于 300 行）
        self.assertEqual(len(srv.logTail()["data"]["lines"]), 20)
        # 查询字典形态（GET 分支传入）
        r1 = srv.logTail({"limit": "5"})
        self.assertEqual(r1["data"]["lines"], [f"line{i}" for i in range(16, 21)])
        r2 = srv.logTail({"offset": "10", "limit": "5"})
        self.assertEqual(len(r2["data"]["lines"]), 5)
        self.assertEqual(r2["data"]["lines"][0], "line16")
        # 位置参数兼容
        r3 = srv.logTail(10, 5)
        self.assertEqual(r3["data"]["lines"], r2["data"]["lines"])
        r4 = srv.logTail(offset=0, limit=3)
        self.assertEqual(r4["data"]["lines"], ["line18", "line19", "line20"])

    async def test_log_tail_http_query_params(self):
        with tempfile.TemporaryDirectory(prefix="p115-http-") as tmp:
            data = os.path.join(tmp, "data")
            ui = os.path.join(tmp, "ui")
            os.makedirs(data)
            os.makedirs(ui)
            with open(os.path.join(ui, "index.html"), "w", encoding="utf-8") as fh:
                fh.write("<html></html>")
            app = main_module.create_app(data, ui)
            app.state.api._logTail = [f"line{i}" for i in range(1, 21)]
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
                r = await c.get("/action/log_tail?limit=5")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(len(r.json()["data"]["lines"]), 5)
                r2 = await c.get("/action/log_tail?offset=10&limit=5")
                self.assertEqual(len(r2.json()["data"]["lines"]), 5)
                self.assertEqual(r2.json()["data"]["lines"][0], "line16")


class FileWatcherGuardTests(unittest.IsolatedAsyncioTestCase):
    """P2-3：FileWatcher 防重入 / 链式调度。"""

    async def test_tick_not_reentrant(self):
        d, s, srv = _mk_server()
        fw = FileWatcher(srv)
        fw._started = True
        active = 0
        max_active = 0
        calls = 0

        async def slow_scan(mapping, config):
            nonlocal active, max_active, calls
            calls += 1
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1

        srv._riskLimited = lambda: False
        s.updateConfig({"upload_mappings": [{"id": "m1", "enabled": True, "source": "/tmp"}]})
        fw._scanMapping = slow_scan
        # _tickInner(self._scanMapping(...)) 调用的是 FileWatcher 自己方法
        await asyncio.gather(fw._tick(), fw._tick(), fw._tick())
        self.assertEqual(calls, 1)
        self.assertEqual(max_active, 1)

    async def test_stop_clears_chained_timer(self):
        d, s, srv = _mk_server()
        fw = FileWatcher(srv)
        fw._started = True
        fw._scheduleNext(60_000)
        self.assertIsNotNone(fw._nextTimer)
        fw.stop()
        self.assertIsNone(fw._nextTimer)
        self.assertFalse(fw._started)


class WatcherReopenAndShutdownTests(unittest.IsolatedAsyncioTestCase):
    """P2-4：单目录监听失败自动重开 + 停机清理。"""

    def _setup(self):
        d = tempfile.mkdtemp(prefix="p115-reopen-")
        out = os.path.join(d, "out")
        os.makedirs(out)
        s = Store(d)
        s.updateConfig({
            "strm_reverse_delete": True,
            "strm_mappings": [{"id": "m1", "name": "m1", "enabled": True,
                               "source_cid": "1", "source_name": "/M", "target_dir": out}],
        })
        srv = Server(s)
        srv.recordLog = lambda *a, **k: None
        srv._appendHistory = lambda *a, **k: None
        w = srv._strmDeleteWatcher
        return d, out, srv, w

    async def test_failed_dir_reopened_by_sync(self):
        d, out, srv, w = self._setup()
        w._running = True
        w.syncWatchTargets()
        info = w._watchTargets.get(out)
        self.assertTrue(info and info.get("ok") is True)
        # 模拟目录不可读导致监听失败（轮询线程标记 ok=False/watcher=None）
        w._poller.POLL_INTERVAL = 0.05
        os.rename(out, out + ".gone")
        deadline = time.time() + 3.0
        while time.time() < deadline and info.get("ok") is True:
            await asyncio.sleep(0.02)
        self.assertFalse(info.get("ok"))
        self.assertIsNone(info.get("watcher"))
        # 目录恢复后，syncWatchTargets 自动重开
        os.makedirs(out)
        w.syncWatchTargets()
        info2 = w._watchTargets.get(out)
        self.assertIsNotNone(info2)
        self.assertTrue(info2.get("ok"))
        self.assertIsNotNone(info2.get("watcher"))
        w.stop()

    async def test_shutdown_cleanup_stops_watchers_and_timer(self):
        stopped = {"strm": False, "file": False, "retry": False, "timer": False}

        class W:
            def stop(self):
                stopped["strm"] = True

        class FW:
            def stop(self):
                stopped["file"] = True

        class Timer:
            def cancel(self):
                stopped["timer"] = True

        class Api:
            _strmDeleteWatcher = W()
            _fileWatcher = FW()
            _watchRetryTimer = Timer()

            def _clearWatchRetry(self):
                stopped["retry"] = True

        api = Api()
        main_module._shutdown_components(api)
        self.assertTrue(stopped["strm"])
        self.assertTrue(stopped["file"])
        self.assertTrue(stopped["retry"])
        self.assertTrue(stopped["timer"])
        self.assertIsNone(api._watchRetryTimer)


class CheckinSourceTests(unittest.IsolatedAsyncioTestCase):
    """P2-5：checkinNow 忽略非字符串 source。"""

    async def test_dict_source_respects_switch_and_marks_manual(self):
        d, s, srv = _mk_server({"enabled": True, "checkin_enabled": False})
        called = []

        class C:
            async def checkin(self):
                called.append(1)
                return {"already": True, "continuous_day": 1, "points_num": 0, "message": "ok"}

        srv._getClient = lambda: C()
        res = await srv.checkinNow({})
        self.assertFalse(res["success"])
        self.assertIn("自动签到已关闭", res["message"])
        self.assertEqual(called, [])
        # 打开签到开关后，POST body {} 仍能签到且记为 manual
        s.updateConfig({"checkin_enabled": True})
        res2 = await srv.checkinNow({"source": "auto"})
        self.assertTrue(res2["success"])
        state = srv._readCheckinState() if hasattr(srv, "_readCheckinState") else None
        if state is None:
            with open(os.path.join(d, "checkin_state.json"), "r", encoding="utf-8") as fh:
                state = json.load(fh)
        self.assertEqual(state.get("source"), "manual")


if __name__ == "__main__":
    unittest.main()
