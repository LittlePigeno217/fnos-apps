"""JavDB CLI 模型标识校验测试：id 段允许含斜杠（ddddocr/common-old@r1）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".." / ".." / "fnos" / "app" / "server"))

from backend.clients.javdb import MODEL_REF_RE  # noqa: E402


class ModelRefTests(unittest.TestCase):
    def test_nested_id_accepted(self):
        self.assertTrue(MODEL_REF_RE.match("ddddocr/common-old@r1"))
        self.assertTrue(MODEL_REF_RE.match("a/b/c@rev-1.2"))

    def test_flat_id_accepted(self):
        self.assertTrue(MODEL_REF_RE.match("ddddocr@r1"))

    def test_invalid_rejected(self):
        self.assertFalse(MODEL_REF_RE.match(""))
        self.assertFalse(MODEL_REF_RE.match("no-revision"))
        self.assertFalse(MODEL_REF_RE.match("@r1"))
        self.assertFalse(MODEL_REF_RE.match("id@"))
        self.assertFalse(MODEL_REF_RE.match("id r1"))
        self.assertFalse(MODEL_REF_RE.match("../etc@r1"))


if __name__ == "__main__":
    unittest.main()
