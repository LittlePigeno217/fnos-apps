"""存储层兼容性测试：Fernet 互操作、配置加密/损坏保护、旧格式兼容。"""

import json
import os
import tempfile
import unittest

import _helpers  # noqa: F401
import store

NODE_KEY = bytes(range(1, 33))


class StoreCompatTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p115-store-")
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_fernet_roundtrip_and_unpadded_format(self):
        enc = store.fernet_encrypt("hello-世界-fernet", NODE_KEY)
        self.assertNotIn("=", enc)  # Node base64url 无 padding
        self.assertEqual(store.fernet_decrypt(enc, NODE_KEY), "hello-世界-fernet")

    def test_fernet_node_vector(self):
        # 由 Node store.js 同 key 生成的密文（固定时间戳与 IV，来自测试夹具）
        fixtures = os.path.join(os.path.dirname(__file__), "fixtures", "fernet_vectors.json")
        if not os.path.exists(fixtures):
            self.skipTest("缺少 fernet 向量夹具")
        data = json.load(open(fixtures, encoding="utf-8"))
        key = bytes(data["key"])
        self.assertEqual(store.fernet_decrypt(data["enc"], key), data["plain"])
        parsed = store.decrypt_tokens(data["tokens"], key)
        self.assertEqual(parsed, data["tokens_plain"])

    def test_tokens_encrypt_and_decrypt(self):
        key = store.hashlib.pbkdf2_hmac("sha256", b"secret", b"salt", 1000, 32)
        enc = store.encrypt_tokens({"access_token": "a", "refresh_token": "b"}, key)
        self.assertEqual(store.decrypt_tokens(enc, key), {"access_token": "a", "refresh_token": "b"})
        self.assertEqual(store.encrypt_tokens({}, key), "")
        self.assertIsNone(store.decrypt_tokens("not-a-token", key))

    def test_config_defaults_and_persistence(self):
        s = store.Store(self.dir)
        cfg = s.get_config()
        self.assertEqual(cfg["version"], "2.1.0")
        self.assertEqual(cfg["relay_port"], 3667)
        self.assertFalse(cfg["enabled"])
        # 保存后敏感字段落盘为 Fernet 密文，读回为明文
        saved = dict(cfg)
        saved["cookie"] = "UID=123_abc; CID=xyz"
        saved["tokens"] = {"access_token": "tk"}
        saved["feishu_webhook"] = "https://open.feishu.cn/hook/x"
        saved["fnos_password"] = "pw"
        self.assertTrue(s.save_config(saved))
        raw = json.load(open(os.path.join(self.dir, "p115assistant_config.json"), encoding="utf-8"))
        self.assertTrue(raw["cookie"].startswith("gAAAAA"))
        self.assertTrue(raw["tokens"].startswith("gAAAAA"))
        self.assertTrue(raw["feishu_webhook"].startswith("gAAAAA"))
        self.assertTrue(raw["fnos_password"].startswith("gAAAAA"))
        got = s.get_config()
        self.assertEqual(got["cookie"], "UID=123_abc; CID=xyz")
        self.assertEqual(got["tokens"], {"access_token": "tk"})
        self.assertEqual(got["fnos_password"], "pw")

    def test_legacy_config_compat_strm_add_subtitles(self):
        s = store.Store(self.dir)
        # 写入旧配置（明文不是合法 Fernet 也无妨，空串不加密）
        raw = {
            "enabled": True,
            "strm_add_subtitles": False,
            "unknown_key": 1,
            "version": "1.0.0",
        }
        with open(os.path.join(self.dir, "p115assistant_config.json"), "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        cfg = s.get_config()
        self.assertTrue(cfg["enabled"])
        self.assertFalse(cfg["strm_copy_sidecar"])
        self.assertEqual(cfg["version"], "2.1.0")
        self.assertNotIn("unknown_key", cfg)

    def test_corrupt_config_backup_and_block_write(self):
        path = os.path.join(self.dir, "p115assistant_config.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        logs = []
        s = store.Store(self.dir)
        s.set_log_handler(lambda msg, lvl="ERROR": logs.append((lvl, msg)))
        cfg = s.get_config()
        self.assertEqual(cfg["version"], "2.1.0")
        self.assertIn("p115assistant_config", s.corrupt_files())
        backups = [n for n in os.listdir(self.dir) if n.startswith("p115assistant_config.json.corrupt-")]
        self.assertEqual(len(backups), 1)
        self.assertFalse(s.save_config(cfg))
        self.assertEqual(open(path, encoding="utf-8").read(), "{broken")
        self.assertTrue(any(lvl == "ERROR" for lvl, _ in logs))

    def test_tokens_undecryptable_preserved_on_write(self):
        s = store.Store(self.dir)
        # 构造不可解的 tokens 密文（gAAAAA 开头才会触发原样保留规则）
        raw = {"tokens": "gAAAAA_invalid_ciphertext_value"}
        with open(os.path.join(self.dir, "p115assistant_config.json"), "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        cfg = s.get_config()
        self.assertEqual(cfg["tokens"], {})
        s.save_config(cfg)
        written = json.load(open(os.path.join(self.dir, "p115assistant_config.json"), encoding="utf-8"))
        self.assertEqual(written["tokens"], "gAAAAA_invalid_ciphertext_value")

    def test_redirect_secret_plaintext_migration(self):
        s = store.Store(self.dir)
        plain = "a" * 64
        with open(os.path.join(self.dir, "p115liteassistant_redirect_secret.json"), "w", encoding="utf-8") as fh:
            json.dump(plain, fh)
        got = s.get_redirect_secret()
        self.assertEqual(got, plain)
        stored = json.load(open(os.path.join(self.dir, "p115liteassistant_redirect_secret.json"), encoding="utf-8"))
        self.assertTrue(stored.startswith("gAAAAA"))

    def test_atomic_write_no_tmp_leftover(self):
        s = store.Store(self.dir)
        cfg = s.get_config()
        s.save_config(cfg)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "p115assistant_config.json.tmp")))

    def test_upload_records_history_roundtrip(self):
        s = store.Store(self.dir)
        rec = s.get_upload_records()
        rec.upsert_by_key("/a/b.mkv", {"size": 1, "target": "42", "uploaded_at": "2026-01-01T00:00:00"})
        s.save_upload_records(rec)
        got = s.get_upload_records().get("/a/b.mkv")
        self.assertEqual(got["target"], "42")
        s.append_history({"ts": 1, "type": "upload", "title": "t", "detail": "d", "ok": True})
        self.assertEqual(len(s.get_history()), 1)
        self.assertEqual(s.clear_history(), 1)


if __name__ == "__main__":
    unittest.main()
