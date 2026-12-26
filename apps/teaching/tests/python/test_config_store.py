"""配置存储：白名单/类型校验/加密落盘/公开视图/损坏自愈。"""

import json
import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import config_store
import version


class ConfigStoreTests(TempDirMixin):
    def _store(self):
        store = config_store.ConfigStore(self.tmp)
        store.load()
        return store

    def test_defaults_on_missing_file(self):
        store = self._store()
        cfg = store.load()
        self.assertEqual(cfg["version"], 1)
        self.assertEqual(cfg["downloader"]["port"], 8080)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "config.json")))

    def test_whitelist_and_validation(self):
        store = self._store()
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"sites": "not-an-array"})
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"sites": [{"type": "unknown"}]})
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"downloader": {"port": 70000}})
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"rules": {"minSeeders": -1}})
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"mediaRoot": 123})
        with self.assertRaises(config_store.ConfigValidationError):
            store.update({"downloader": {"port": True}})

    def test_unknown_fields_dropped_and_credentials_encrypted(self):
        store = self._store()
        saved = store.update(
            {
                "sites": [
                    {
                        "id": "mt-1",
                        "name": "M-Team",
                        "type": "mteam",
                        "baseUrl": "https://api.m-team.cc",
                        "apiKey": "api-key-plain",
                        "cookie": "cookie-plain",
                        "evilField": "drop-me",
                    }
                ],
                "downloader": {"host": "192.168.1.2", "port": 8080, "username": "admin", "password": "qb-pass", "enabled": True},
                "unknownTopLevel": "drop-me",
            }
        )
        self.assertNotIn("unknownTopLevel", saved)
        self.assertNotIn("evilField", saved["sites"][0])
        with open(os.path.join(self.tmp, "config.json"), encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertNotIn("api-key-plain", raw_text)
        self.assertNotIn("qb-pass", raw_text)
        self.assertIn("enc:v1:", raw_text)

        public = config_store.public_config(saved)
        site = public["sites"][0]
        self.assertTrue(site["hasApiKey"])
        self.assertTrue(site["hasCookie"])
        self.assertTrue(public["downloader"]["hasPassword"])
        self.assertNotIn("apiKey", site)
        self.assertNotIn("password", public["downloader"])

    def test_credential_keep_on_omit_and_clear_on_empty(self):
        store = self._store()
        store.update({"sites": [{"id": "s1", "type": "mteam", "apiKey": "keep-me"}]})
        # 省略 apiKey → 沿用旧密文
        saved = store.update({"sites": [{"id": "s1", "type": "mteam", "name": "renamed"}]})
        self.assertEqual(config_store.crypto.decrypt_value(saved["sites"][0]["apiKey"]), "keep-me")
        # 显式空串 → 清除
        saved = store.update({"sites": [{"id": "s1", "type": "mteam", "apiKey": ""}]})
        self.assertEqual(saved["sites"][0]["apiKey"], "")

    def test_corrupt_config_self_heals(self):
        path = os.path.join(self.tmp, "config.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        store = config_store.ConfigStore(self.tmp)
        cfg = store.load()
        self.assertEqual(cfg["version"], 1)
        self.assertTrue(os.path.isfile(path + ".corrupt"))
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], 1)

    def test_atomic_write_creates_backup(self):
        store = self._store()
        store.update({"mediaRoot": "/vol1/media"})
        store.update({"mediaRoot": "/vol1/media2"})
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "config.json.bak")))
        with open(os.path.join(self.tmp, "config.json.bak"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["mediaRoot"], "/vol1/media")

    def test_lenient_load_drops_bad_field(self):
        path = os.path.join(self.tmp, "config.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "sites": [{"type": "bad"}], "rules": {"minSeeders": 5, "preferChinese": False}}, fh)
        cfg = config_store.ConfigStore(self.tmp).load()
        self.assertEqual(cfg["sites"], [])  # 坏站点丢弃
        self.assertEqual(cfg["rules"]["minSeeders"], 5)  # 好字段保留


class GitHubTokenTests(TempDirMixin):
    def _store(self):
        store = config_store.ConfigStore(self.tmp)
        store.load()
        return store

    def test_default_has_empty_github(self):
        cfg = self._store().load()
        self.assertEqual(cfg["github"], {"tokenEnc": ""})
        self.assertEqual(config_store.public_config(cfg)["github"], {"hasToken": False})

    def test_token_encrypted_and_hidden_from_public_view(self):
        store = self._store()
        saved = store.update({"github": {"token": "ghp-plain-secret"}})
        self.assertTrue(saved["github"]["tokenEnc"].startswith("enc:v1:"))
        with open(os.path.join(self.tmp, "config.json"), encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertNotIn("ghp-plain-secret", raw_text)
        self.assertIn("enc:v1:", raw_text)

        public = config_store.public_config(saved)
        self.assertEqual(public["github"], {"hasToken": True})
        blob = json.dumps(public, ensure_ascii=False)
        self.assertNotIn("ghp-plain-secret", blob)
        self.assertNotIn("tokenEnc", blob)

    def test_update_keeps_token_when_github_omitted(self):
        store = self._store()
        first = store.update({"github": {"token": "keep-me"}})
        enc = first["github"]["tokenEnc"]
        saved = store.update({"mediaRoot": "/vol1/media"})
        self.assertEqual(saved["github"]["tokenEnc"], enc)
        self.assertEqual(config_store.github_token(saved), "keep-me")

    def test_empty_token_clears(self):
        store = self._store()
        store.update({"github": {"token": "to-clear"}})
        saved = store.update({"github": {"token": ""}})
        self.assertEqual(saved["github"]["tokenEnc"], "")
        self.assertFalse(config_store.public_config(saved)["github"]["hasToken"])
        self.assertEqual(config_store.github_token(saved), "")

    def test_explicit_token_enc_preserved_as_is(self):
        store = self._store()
        enc = config_store.crypto.encrypt_value("raw-enc-path")
        saved = store.update({"github": {"tokenEnc": enc}})
        self.assertEqual(saved["github"]["tokenEnc"], enc)
        self.assertEqual(config_store.github_token(saved), "raw-enc-path")

    def test_invalid_types_raise(self):
        store = self._store()
        for bad in ("not-an-object", 123, ["x"], {"token": 123}, {"tokenEnc": 5}):
            with self.assertRaises(config_store.ConfigValidationError, msg=bad):
                store.update({"github": bad})

    def test_github_token_decrypt_and_corrupt(self):
        self.assertEqual(config_store.github_token({}), "")
        self.assertEqual(config_store.github_token({"github": "bad"}), "")
        good = {"github": {"tokenEnc": config_store.crypto.encrypt_value("tok-123")}}
        self.assertEqual(config_store.github_token(good), "tok-123")
        self.assertEqual(config_store.github_token({"github": {"tokenEnc": "enc:v1:zz:zz"}}), "")
        self.assertEqual(config_store.github_token({"github": {"tokenEnc": "plain-text"}}), "")


class P2VersionSplitTests(unittest.TestCase):
    """P2-4：schema_version（配置结构）与 release_version（功能版本）拆分且向后兼容。"""

    def test_default_has_all_three_fields(self):
        c = config_store.default_config()
        self.assertEqual(c["version"], 1)
        self.assertEqual(c["schema_version"], 1)
        self.assertEqual(c["release_version"], version.VERSION)
        self.assertEqual(c["version"], c["schema_version"])

    def test_normalize_keeps_versions(self):
        out = config_store.normalize_config({"mediaRoot": "/x"})
        self.assertEqual(out["schema_version"], 1)
        self.assertEqual(out["release_version"], version.VERSION)
        self.assertEqual(out["version"], 1)

    def test_public_view_exposes_both(self):
        pub = config_store.public_config(config_store.default_config())
        self.assertEqual(pub["version"], 1)
        self.assertEqual(pub["schema_version"], 1)
        self.assertEqual(pub["release_version"], version.VERSION)

    def test_lenient_read_backfills_versions(self):
        # 旧格式 config.json（只有 version=1）读入后应补齐新字段。
        out = config_store.normalize_config_lenient({"version": 1, "sites": []})
        self.assertEqual(out["schema_version"], 1)
        self.assertEqual(out["release_version"], version.VERSION)


if __name__ == "__main__":
    unittest.main()
