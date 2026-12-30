"""STRM 侧车 NFO 拒答标题防线回归（2026-12-30 云端坏侧车回灌）。"""

import asyncio
import os
import tempfile
import unittest

import _helpers  # noqa: F401
from server_strm_run import StrmRunMixin, _nfo_refusal_title


_BAD_NFO = (
    "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
    "<movie><title>IPX-850 抱歉，系统检测到您当前输入的信息存在敏感内容，"
    "我无法响应您的请求，请检查后重新输入。</title></movie>\n"
).encode("utf-8")

_GOOD_NFO = (
    "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
    "<movie><title>IPX-850 出差目的地遭遇创纪录的暴雨 与处男下属同住一间房</title>"
    "<plot>剧情简介里提到敏感内容四个字但属于正常正文</plot></movie>\n"
).encode("utf-8")


class _Client:
    def __init__(self, payload):
        self.payload = payload

    async def downloadFile(self, pickcode, out_path, overwrite=True, size=None):
        with open(out_path, "wb") as fh:
            fh.write(self.payload)
        return True


class StrmSidecarRefusalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.counts = {"scrapes": 0, "scrapes_errors": 0, "subtitles": 0, "subtitles_errors": 0}
        self.failed = set()
        self.mixin = StrmRunMixin()

    def tearDown(self):
        self.tmp.cleanup()

    def _sidecar(self, payload, name="IPX-850.nfo"):
        return {"name": name, "pickcode": "pc-1", "size": len(payload), "kind": "nfo"}

    def test_refusal_pattern_only_matches_titles(self):
        good = os.path.join(self.dir, "good.nfo")
        bad = os.path.join(self.dir, "bad.nfo")
        with open(good, "wb") as fh:
            fh.write(_GOOD_NFO)
        with open(bad, "wb") as fh:
            fh.write(_BAD_NFO)
        self.assertFalse(_nfo_refusal_title(good))
        self.assertTrue(_nfo_refusal_title(bad))

    async def test_refusal_cloud_nfo_restores_local_good_copy(self):
        out = os.path.join(self.dir, "IPX-850.nfo")
        with open(out, "wb") as fh:
            fh.write(_GOOD_NFO)
        sidecar = self._sidecar(_BAD_NFO)
        ret = await self.mixin._copySidecarFile(
            _Client(_BAD_NFO), sidecar, self.dir, self.counts, "label", self.failed, None
        )
        self.assertEqual(ret, 0)
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), _GOOD_NFO)
        self.assertEqual(self.counts["scrapes"], 0)
        self.assertEqual(self.counts["scrapes_errors"], 0)
        self.assertEqual(self.failed, set())

    async def test_refusal_cloud_nfo_removed_when_no_local_copy(self):
        sidecar = self._sidecar(_BAD_NFO)
        ret = await self.mixin._copySidecarFile(
            _Client(_BAD_NFO), sidecar, self.dir, self.counts, "label", self.failed, None
        )
        self.assertEqual(ret, 0)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "IPX-850.nfo")))
        self.assertEqual(self.counts["scrapes"], 0)
        self.assertEqual(self.counts["scrapes_errors"], 0)

    async def test_normal_cloud_nfo_still_overwrites_local(self):
        out = os.path.join(self.dir, "IPX-850.nfo")
        with open(out, "wb") as fh:
            fh.write(b"<movie><title>old</title></movie>")
        sidecar = self._sidecar(_GOOD_NFO)
        ret = await self.mixin._copySidecarFile(
            _Client(_GOOD_NFO), sidecar, self.dir, self.counts, "label", self.failed, None
        )
        self.assertEqual(ret, 0)
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), _GOOD_NFO)
        self.assertEqual(self.counts["scrapes"], 1)
        self.assertEqual(self.counts["scrapes_errors"], 0)

    async def test_bad_local_copy_is_not_restored(self):
        out = os.path.join(self.dir, "IPX-850.nfo")
        # 本地旧文件也是拒答文本且长度不同，云端换成坏文本时不应把坏文本当成好版本恢复。
        local_bad = _BAD_NFO.replace(b"IPX-850", b"IPX-850 ")
        with open(out, "wb") as fh:
            fh.write(local_bad)
        sidecar = self._sidecar(_BAD_NFO)
        ret = await self.mixin._copySidecarFile(
            _Client(_BAD_NFO), sidecar, self.dir, self.counts, "label", self.failed, None
        )
        self.assertEqual(ret, 0)
        self.assertFalse(os.path.exists(out))
        self.assertEqual(self.counts["scrapes"], 0)


if __name__ == "__main__":
    unittest.main()
