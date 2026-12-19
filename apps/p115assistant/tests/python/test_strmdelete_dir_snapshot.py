"""STRM 反向删除：事件监听只在真实变化时派发，不再持续扫目录。"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "fnos", "app", "server"))

import server_strmdelete  # noqa: E402


class FakeOwner:
    def __init__(self):
        self.calls = []
        self.fallback = False

    def _dispatch_watch_event(self, root, info, eventType, fullPath):
        self.calls.append((root, eventType, fullPath))

    def _logWatchErrorThrottled(self, *args):
        pass

    def _activateFallback(self, reason=""):
        self.fallback = True

    def _deactivateFallback(self):
        self.fallback = False


def wait_for(condition, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class RootEventWatchTest(unittest.TestCase):
    def test_file_change_dispatches_event(self):
        owner = FakeOwner()
        with tempfile.TemporaryDirectory() as root:
            watcher = server_strmdelete._RootEventWatcher(owner)
            watcher.sync({root: {"ok": True}})
            time.sleep(0.3)
            target = os.path.join(root, "x.strm")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("x")
            self.assertTrue(wait_for(lambda: any(c[2] == target for c in owner.calls)))
            self.assertTrue(any(c[0] == root for c in owner.calls))
            watcher.stop()

    def test_directory_change_dispatches_event(self):
        owner = FakeOwner()
        with tempfile.TemporaryDirectory() as root:
            watcher = server_strmdelete._RootEventWatcher(owner)
            watcher.sync({root: {"ok": True}})
            time.sleep(0.3)
            sub = os.path.join(root, "sub")
            os.mkdir(sub)
            self.assertTrue(wait_for(lambda: any(c[2] == sub for c in owner.calls)))
            watcher.stop()

    def test_sync_new_root_dispatches_event(self):
        owner = FakeOwner()
        with tempfile.TemporaryDirectory() as root1, tempfile.TemporaryDirectory() as root2:
            watcher = server_strmdelete._RootEventWatcher(owner)
            watcher.sync({root1: {"ok": True}})
            time.sleep(0.2)
            watcher.sync({root1: {"ok": True}, root2: {"ok": True}})
            time.sleep(0.4)
            target = os.path.join(root2, "y.strm")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("y")
            self.assertTrue(wait_for(lambda: any(c[2] == target and c[0] == root2 for c in owner.calls)))
            watcher.stop()

    def test_stop_prevents_events(self):
        owner = FakeOwner()
        with tempfile.TemporaryDirectory() as root:
            watcher = server_strmdelete._RootEventWatcher(owner)
            watcher.sync({root: {"ok": True}})
            time.sleep(0.3)
            watcher.stop()
            with open(os.path.join(root, "after-stop.strm"), "w", encoding="utf-8") as fh:
                fh.write("x")
            time.sleep(0.6)
            self.assertFalse(owner.calls)


class DirSnapshotTest(unittest.TestCase):
    def test_unchanged_dir_reuses_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.strm")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")
            fp, files = server_strmdelete._snapshot_dir_files(d)
            fp2, files2 = server_strmdelete._snapshot_dir_files(d, {"fp": fp, "files": files})
            self.assertEqual(fp2, fp)
            self.assertIs(files2, files)

    def test_added_file_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.strm"), "w", encoding="utf-8") as fh:
                fh.write("x")
            fp, files = server_strmdelete._snapshot_dir_files(d)
            with open(os.path.join(d, "b.strm"), "w", encoding="utf-8") as fh:
                fh.write("y")
            fp2, files2 = server_strmdelete._snapshot_dir_files(d, {"fp": fp, "files": files})
            self.assertNotEqual(fp2, fp)
            self.assertIn("b.strm", files2)


if __name__ == "__main__":
    unittest.main()
