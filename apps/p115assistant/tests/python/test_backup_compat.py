"""备份数据兼容性测试：直接读取 NAS 数据备份（本机存在时运行，否则跳过）。

只读解压到临时目录，绝不写回 NAS；不打印任何凭据。
"""

import hashlib
import json
import os
import shutil
import tarfile
import tempfile
import unittest

import _helpers  # noqa: F401
import store

BACKUP_TGZ = os.environ.get(
    "P115_BACKUP_TGZ",
    os.path.expanduser("~/WorkSpace/Nas/p115assistant/Backups/20261219-054905/p115assistant_data.tgz"),
)
ORIG_DATA_DIR = "/vol1/@appdata/p115assistant"


@unittest.skipUnless(os.path.exists(BACKUP_TGZ), "本机无备份数据，跳过")
class BackupCompatTests(unittest.TestCase):
    def test_reads_existing_nas_data(self):
        with tempfile.TemporaryDirectory(prefix="p115-backup-") as tmp:
            with tarfile.open(BACKUP_TGZ, "r:gz") as tf:
                tf.extractall(tmp, filter="data")
            src = os.path.join(tmp, "p115assistant")
            self.assertTrue(os.path.isdir(src))
            # 原始数据目录路径参与派生 stable key：用原路径解开 redirect secret，再按临时路径重新包装
            basis = f"p115assistant|{ORIG_DATA_DIR}"
            key0 = hashlib.pbkdf2_hmac(
                "sha256", basis.encode("utf-8"),
                (store.ENCRYPTION_SALT + ":redirect:v1").encode("utf-8"), 100000, 32,
            )
            with open(os.path.join(src, "p115liteassistant_redirect_secret.json"), encoding="utf-8") as fh:
                stored_secret = json.load(fh)
            plain_secret = store.fernet_decrypt(stored_secret, key0)
            self.assertIsNotNone(plain_secret)
            key1 = hashlib.pbkdf2_hmac(
                "sha256", f"p115assistant|{src}".encode("utf-8"),
                (store.ENCRYPTION_SALT + ":redirect:v1").encode("utf-8"), 100000, 32,
            )
            with open(os.path.join(src, "p115liteassistant_redirect_secret.json"), "w", encoding="utf-8") as fh:
                json.dump(store.fernet_encrypt(plain_secret, key1), fh, separators=(",", ":"))

            s = store.Store(src)
            cfg = s.get_config()
            self.assertEqual(cfg["version"], "2.1.0")
            self.assertTrue(cfg["cookie"])
            self.assertIn("access_token", cfg["tokens"])
            self.assertTrue(cfg["fnos_password"])
            self.assertTrue(cfg["feishu_webhook"])
            self.assertGreater(len(s.get_upload_records().to_dict()), 1000)
            self.assertGreater(len(s.get_strm_records()), 1000)
            self.assertEqual(len(s.get_history()), 50)
            # 再经一轮加密落盘，仍可解回原明文（配置字段互操作）
            saved = dict(cfg)
            self.assertTrue(s.save_config(saved))
            got = s.get_config()
            self.assertEqual(got["cookie"], cfg["cookie"])
            self.assertEqual(got["tokens"], cfg["tokens"])


if __name__ == "__main__":
    unittest.main()
