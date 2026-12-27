"""状态接口网盘实况补全：限制单轮并发数量并轮转，避免状态请求超时。"""
import asyncio
import os
import sys
import time
import unittest
from unittest import mock
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "fnos", "app", "server"))

import server_manage  # noqa: E402


class ConfirmCloudThrottleTest(unittest.TestCase):
    def test_caps_batch_and_rotates_cursor(self):
        checked = []

        class Owner:
            def __init__(self):
                self._confirmCloudCache = {}
                self._confirmCloudCursor = 0

            async def _confirmCloudStat(self, pathKey, entry):
                checked.append(pathKey)
                await asyncio.sleep(0.02)
                return {"exists": True, "size": 10, "error": ""}

        owner = Owner()
        enrich = server_manage.ManageMixin._enrichConfirmCloud.__get__(owner, Owner)
        items = [{"kind": "ledger", "path": f"/p/{i}"} for i in range(66)]
        queue = {"items": items}

        t0 = time.monotonic()
        asyncio.run(enrich(queue))
        elapsed = time.monotonic() - t0
        self.assertLessEqual(len(checked), server_manage.CONFIRM_CLOUD_MAX_PER_STATUS)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(checked, [f"/p/{i}" for i in range(6)])
        self.assertEqual(owner._confirmCloudCursor, 6)
        self.assertEqual(items[0]["cloud"]["exists"], True)
        self.assertNotIn("cloud", items[10])

        # 第二轮从游标 6 继续，覆盖下一批
        asyncio.run(enrich(queue))
        self.assertEqual(checked[6:], [f"/p/{i}" for i in range(6, 12)])

    def test_timeout_does_not_fail_status(self):
        class Owner:
            def __init__(self):
                self._confirmCloudCache = {}
                self._confirmCloudCursor = 0

            async def _confirmCloudStat(self, pathKey, entry):
                await asyncio.sleep(0.3)
                return {"exists": True, "size": 1, "error": ""}

        owner = Owner()
        enrich = server_manage.ManageMixin._enrichConfirmCloud.__get__(owner, Owner)
        items = [{"kind": "ledger", "path": f"/t/{i}"} for i in range(8)]
        t0 = time.monotonic()
        with mock.patch.object(server_manage, "CONFIRM_CLOUD_STAT_TIMEOUT_S", 0.05):
            asyncio.run(enrich(queue={"items": items}))
        self.assertLess(time.monotonic() - t0, 0.2)
        self.assertEqual(items[0]["cloud"], {"exists": None, "size": 0, "error": ""})


if __name__ == "__main__":
    unittest.main()
