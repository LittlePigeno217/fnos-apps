"""密钥存放加固回归（P2-1 拒写明文 / P2-2 随机密钥文件）。

所有凭据均为虚构测试值，不涉及真实 token/password/cookie。
每个用例都把密钥文件落在临时目录，并在结束后恢复环境变量与缓存。
"""

from pathlib import Path

import os
import stat
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import crypto
from backend.core import secretbox


class _KeyEnvMixin(TempDirMixin):
    def setUp(self):
        super().setUp()
        self._old_env = {
            k: os.environ.get(k) for k in ("TEACHING_DATA_DIR", "DATA_DIR")
        }
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        crypto.reset_key_cache()
        secretbox._key_cache = None

    def tearDown(self):
        crypto.reset_key_cache()
        secretbox._key_cache = None
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class SecretboxRefusePlaintextTests(_KeyEnvMixin):
    """P2-1：加密链路任何环节失败都必须拒写，绝不把明文写进库。"""

    def test_roundtrip_still_works(self):
        enc = secretbox.encrypt("虚构密码-value")
        self.assertTrue(enc.startswith("v1:"))
        self.assertEqual(secretbox.decrypt(enc), "虚构密码-value")

    def test_key_unavailable_raises_not_plaintext(self):
        plain = "this-must-never-be-stored-as-plaintext"
        with mock.patch.object(secretbox, "_load_key", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                secretbox.encrypt(plain)
        # 异常信息本身也不能回显明文
        self.assertNotIn(plain, str(ctx.exception))

    def test_import_error_raises_not_plaintext(self):
        plain = "import-error-placeholder"
        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name.startswith("cryptography"):
                raise ImportError("simulated")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(RuntimeError):
                secretbox.encrypt(plain)

    def test_empty_string_still_passthrough(self):
        # 空值不加密、不报错，保持原行为
        self.assertEqual(secretbox.encrypt(""), "")


class CryptoRandomKeyFileTests(_KeyEnvMixin):
    """P2-2：密钥来自随机文件，不依赖 machine-id / 固定 salt。"""

    def test_key_file_is_random_and_600(self):
        enc = crypto.encrypt_value("虚构令牌-token")
        key_file = os.path.join(self.tmp, "keys", "cred.key")
        self.assertTrue(os.path.isfile(key_file), "应生成 cred.key")
        mode = stat.S_IMODE(os.stat(key_file).st_mode)
        self.assertEqual(mode, 0o600, "密钥文件权限必须是 600")
        raw = Path(key_file).read_bytes()
        self.assertEqual(len(raw), 32)
        self.assertEqual(crypto.decrypt_value(enc), "虚构令牌-token")

    def test_key_with_ascii_whitespace_edge_bytes_survives_reload(self):
        """回归：随机密钥首尾字节恰为 ASCII 空白时，读取不能 .strip() 否则变 31 字节。"""
        key_file = Path(self.tmp, "keys", "cred.key")
        key_file.parent.mkdir(parents=True, exist_ok=True)
        # 首尾用 0x20(空格)/0x0a(换行)，中间补齐 30 字节，构造 32 字节合法密钥
        edge_key = b" " + b"\n" + bytes([0x41]) * 28 + b"\t" + b" "
        self.assertEqual(len(edge_key), 32)
        key_file.write_bytes(edge_key)
        os.chmod(key_file, 0o600)
        crypto.reset_key_cache()
        enc = crypto.encrypt_value("edge-bytes-secret")
        # 换进程语义：清缓存后从文件重载，仍须拿到原始 32 字节并解密成功
        crypto.reset_key_cache()
        self.assertEqual(crypto.derive_key(), edge_key)
        self.assertEqual(crypto.decrypt_value(enc), "edge-bytes-secret")

    def test_machine_id_change_does_not_break_decryption(self):
        enc = crypto.encrypt_value("跨机器指纹-placeholder")
        # 即使 machine-id 源被改掉，缓存清掉后从密钥文件重载，仍能解密
        self.assertEqual(crypto.read_machine_id(), b"", "密钥不再来自机器指纹")
        crypto.reset_key_cache()
        self.assertEqual(crypto.decrypt_value(enc), "跨机器指纹-placeholder")

    def test_different_dirs_generate_different_keys(self):
        enc_a = crypto.encrypt_value("dir-a-secret")
        key_a = Path(self.tmp, "keys", "cred.key").read_bytes()

        # 换到另一个临时目录
        other = os.path.join(self.tmp, "another")
        os.environ["TEACHING_DATA_DIR"] = other
        crypto.reset_key_cache()
        enc_b = crypto.encrypt_value("dir-a-secret")
        key_b = Path(other, "keys", "cred.key").read_bytes()

        self.assertNotEqual(key_a, key_b, "不同目录应生成不同随机密钥")
        self.assertNotEqual(enc_a, enc_b)
        # 目录 B 当前仍是激活密钥，用它解 enc_b
        self.assertEqual(crypto.decrypt_value(enc_b), "dir-a-secret")
        # 切回目录 A，密钥重载后能解开 enc_a（证明解密只认密钥文件，不认 machine-id）
        os.environ["TEACHING_DATA_DIR"] = self.tmp
        crypto.reset_key_cache()
        self.assertEqual(crypto.decrypt_value(enc_a), "dir-a-secret")

    def test_format_unchanged(self):
        enc = crypto.encrypt_value("format-check")
        parts = enc.split(":")
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[0], "enc")
        self.assertEqual(parts[1], "v1")
        self.assertEqual(len(parts[2]), 24)


if __name__ == "__main__":
    unittest.main()
