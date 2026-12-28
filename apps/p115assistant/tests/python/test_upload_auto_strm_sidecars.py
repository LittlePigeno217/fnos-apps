"""上传后自动生成 STRM 的 sidecar 就近复制链路测试。

背景（BUGS 2026-12-28 SAME-061）：upload_delete_source 会在上传成功后删掉
本地归档硬链接，而 STRM 同步从 115 网盘回拉 sidecar 时会被增量剪枝
（父目录 uet 未变）跳过新目录，导致飞牛影视首扫只读到「文件名.strm」，
没有 nfo/海报。这里在生成 STRM 后、删源前直接复制本地 sidecar。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import _helpers  # noqa: F401
from server_misc import MiscMixin


class _Stub:
    def _authorizedLocalPath(self, path):
        return os.path.realpath(path), None


class UploadAutoStrmSidecarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "link - other")
        self.dst = os.path.join(self.tmp.name, "Strm")
        rel = os.path.join("成人库", "演员", "TEST-001")
        src_dir = os.path.join(self.src, rel)
        dst_dir = os.path.join(self.dst, rel)
        os.makedirs(src_dir)
        os.makedirs(dst_dir)
        self.rel = os.path.join(rel, "TEST-001.mp4")
        self.src_dir = src_dir
        self.dst_dir = dst_dir
        self.mapping = {"source": self.src, "target_cid": "123"}
        self.conf = {
            "strm_copy_sidecar": True,
            "upload_include_sidecars": True,
            "upload_sidecar_extensions": ".nfo,.jpg,.jpeg,.png,.webp,.srt",
        }
        for fn, content in (
            ("TEST-001.nfo", "<movie><title>中文标题</title></movie>"),
            ("poster.jpg", "POSTERDATA"),
            ("fanart.jpg", "FANARTDATA"),
            ("TEST-001.mp4", "VIDEODATA"),
        ):
            with open(os.path.join(src_dir, fn), "w", encoding="utf-8") as fh:
                fh.write(content)

    def _call(self, conf=None, rel=None, mapping=None):
        return MiscMixin._copyAutoStrmSidecars(
            _Stub(),
            mapping or self.mapping,
            rel or self.rel,
            self.dst_dir,
            conf or self.conf,
        )

    def test_copies_sidecars_only(self):
        copied = self._call()
        self.assertEqual(copied, 3)
        self.assertEqual(
            sorted(os.listdir(self.dst_dir)),
            ["TEST-001.nfo", "fanart.jpg", "poster.jpg"],
        )
        with open(os.path.join(self.dst_dir, "TEST-001.nfo"), encoding="utf-8") as fh:
            self.assertIn("中文标题", fh.read())

    def test_idempotent_same_size_skips(self):
        self._call()
        self.assertEqual(self._call(), 0)

    def test_switch_off_skips(self):
        conf = dict(self.conf, strm_copy_sidecar=False)
        self.assertEqual(self._call(conf), 0)
        self.assertEqual(os.listdir(self.dst_dir), [])

    def test_escaped_source_path_is_rejected(self):
        # 越界相对路径不得复制
        self.assertEqual(self._call(rel=os.path.join("..", "..", "etc", "x.mp4")), 0)
