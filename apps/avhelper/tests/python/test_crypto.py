"""凭据加密往返测试。"""

import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import crypto


class CryptoTests(TempDirMixin):
    def test_roundtrip_and_format(self):
        plain = "super-secret-cookie-value"
        enc = crypto.encrypt_value(plain)
        self.assertTrue(enc.startswith("enc:v1:"))
        parts = enc.split(":")
        self.assertEqual(len(parts), 4)
        self.assertEqual(len(parts[2]), 24)  # 12 字节 IV
        self.assertTrue(crypto.is_encrypted(enc))
        self.assertEqual(crypto.decrypt_value(enc), plain)

    def test_random_iv(self):
        self.assertNotEqual(crypto.encrypt_value("same"), crypto.encrypt_value("same"))

    def test_empty_and_none(self):
        self.assertEqual(crypto.encrypt_value(""), "")
        self.assertEqual(crypto.encrypt_value(None), "")
        self.assertEqual(crypto.decrypt_value(""), "")
        self.assertEqual(crypto.decrypt_value(None), "")

    def test_tampered_returns_empty(self):
        enc = crypto.encrypt_value("tamper-me")
        iv_hex, body_hex = enc[len("enc:v1:"):].split(":", 1)
        flipped = ("01" if body_hex[-2:] != "01" else "02")
        tampered = "enc:v1:" + iv_hex + ":" + body_hex[:-2] + flipped
        self.assertEqual(crypto.decrypt_value(tampered), "")

    def test_garbage_and_plaintext(self):
        self.assertEqual(crypto.decrypt_value("enc:v1:zzzz:zzzz"), "")
        self.assertEqual(crypto.decrypt_value("enc:v1:aabb:cc"), "")
        # 非密文一律视为无凭据（Python 版不兼容历史明文）
        self.assertEqual(crypto.decrypt_value("plain-text"), "")


if __name__ == "__main__":
    unittest.main()
