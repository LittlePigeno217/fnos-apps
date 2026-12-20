"""标题翻译多来源（MyMemory / 百度 / 自定义 LLM）测试。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

import _helpers  # noqa: F401


class _FakeDB:
    def __init__(self):
        self.settings = {}
        self.cache = {}

    def get_setting(self, key):
        return self.settings.get(key)

    def set_setting(self, key, val):
        self.settings[key] = val

    def query(self, sql, params=()):
        if "translate" in sql and "cache_key" in sql:
            row = self.cache.get(params[0])
            return [{"translated_text": row}] if row else []
        return []

    def execute(self, sql, params=()):
        if "INSERT INTO translate" in sql:
            self.cache[params[0]] = params[2]


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TitleTranslateProviderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-translate-")
        self._env = mock.patch.dict(
            os.environ,
            {"TEACHING_DATA_DIR": self._tmp.name, "DATA_DIR": self._tmp.name},
            clear=False,
        )
        self._env.start()
        from backend.core import secretbox

        secretbox._key_cache = None
        from backend.services import title_translate

        self.m = title_translate
        self.db = _FakeDB()
        self._dbp = mock.patch.object(title_translate, "_db", return_value=self.db)
        self._dbp.start()
        self._proxyp = mock.patch.object(title_translate, "_global_proxy", return_value="")
        self._proxyp.start()

    def tearDown(self):
        self._proxyp.stop()
        self._dbp.stop()
        self._env.stop()
        self._tmp.cleanup()

    # --- 配置 ---
    def test_default_is_mymemory_no_key_needed(self):
        cfg = self.m.get_config()
        self.assertEqual(cfg["provider"], "mymemory")
        self.assertTrue(cfg["enabled"])

    def test_legacy_config_without_provider_stays_llm(self):
        self.db.settings["translate"] = {
            "enabled": True,
            "base_url": "http://127.0.0.1:3065/v1",
            "model": "main-fast",
            "api_key": "",
            "timeout": 40,
        }
        cfg = self.m.get_config()
        self.assertEqual(cfg["provider"], "llm")
        self.assertEqual(cfg["model"], "main-fast")

    def test_secrets_encrypted_and_clear_semantics(self):
        self.m.save_config(
            {
                "enabled": True,
                "provider": "baidu",
                "baidu_appid": "20250101",
                "baidu_secret": "s3cr3t-value",
                "api_key": "sk-abc",
                "timeout": 30,
            }
        )
        raw = self.db.settings["translate"]
        self.assertNotEqual(raw["baidu_secret"], "s3cr3t-value")
        self.assertNotEqual(raw["api_key"], "sk-abc")
        self.assertTrue(str(raw["baidu_secret"]).startswith("v1:"))
        cfg = self.m.get_config()
        self.assertEqual(cfg["baidu_secret"], "s3cr3t-value")
        self.assertEqual(cfg["baidu_appid"], "20250101")
        self.assertEqual(cfg["provider"], "baidu")
        # 空串 = 保留原密文
        self.m.save_config({"enabled": True, "provider": "baidu", "baidu_appid": "20250101", "baidu_secret": ""})
        self.assertEqual(self.m.get_config()["baidu_secret"], "s3cr3t-value")
        # __CLEAR__ = 清空
        self.m.save_config({"enabled": True, "provider": "baidu", "baidu_secret": "__CLEAR__"})
        self.assertEqual(self.m.get_config()["baidu_secret"], "")

    # --- MyMemory ---
    def _patch_open(self, payload, capture=None):
        def fake(req, timeout, proxy=""):
            if capture is not None:
                capture.append(req)
            return _Resp(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        return mock.patch.object(self.m, "_open_url", side_effect=fake)

    def test_mymemory_translates_and_sends_email(self):
        cap = []
        payload = {"responseStatus": 200, "responseData": {"translatedText": "测试中文标题"}}
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_email": "u@example.com", "timeout": 20})
        with self._patch_open(payload, cap):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "测试中文标题")
        self.assertEqual(r["model"], "mymemory")
        url = cap[0].full_url
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["langpair"], ["ja|zh-CN"])
        self.assertEqual(q["de"], ["u@example.com"])

    def test_mymemory_quota_warning_maps_friendly_error(self):
        payload = {
            "responseStatus": 200,
            "responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY"},
        }
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        with self._patch_open(payload):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("额度", r["error"])

    def test_mymemory_long_text_chunked(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "段"}}).encode("utf-8")
            )

        self.m.save_config({"enabled": True, "provider": "mymemory"})
        long_text = "あ" * 1000
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            zh, err = self.m._mymemory(self.m.get_config(), long_text)
        self.assertEqual(err, "")
        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(zh, "段" * len(calls))

    def test_mymemory_usage_counts_source_chars_per_site(self):
        payload = {"responseStatus": 200, "responseData": {"translatedText": "测试"}}
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        today = time.strftime("%Y-%m-%d")
        self.db.settings["translate_usage"] = {"day": "2000-01-01", "chars": 999}
        with self._patch_open(payload):
            r = self.m.translate_title("テスト題名", use_cache=False)
            r2 = self.m.translate_title("もう一本", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertTrue(r2["ok"])
        raw = self.db.settings["translate_usage"]
        self.assertEqual(raw["day"], today)
        self.assertEqual(raw["chars"], len("テスト題名") + len("もう一本"))
        info = self.m.usage_info()
        self.assertEqual(info["chars"], raw["chars"])
        self.assertEqual(info["limit"], 5000)

    def test_mymemory_usage_limit_raised_by_email(self):
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_email": "u@example.com"})
        info = self.m.usage_info()
        self.assertEqual(info["limit"], 50000)
        self.assertEqual(info["items"][0]["email"], "u@example.com")

    def test_mymemory_multiple_emails_used_in_order(self):
        """多邮箱：按填写顺序用，前一个记满就换下一个；用量按邮箱分开记。"""
        cap = []

        def fake(req, timeout, proxy=""):
            cap.append(req.full_url)
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译"}}).encode("utf-8")
            )

        self.m.save_config(
            {
                "enabled": True,
                "provider": "mymemory",
                "mymemory_emails": ["first@example.com", "second@example.com", "FIRST@example.com"],
            }
        )
        cfg = self.m.get_config()
        self.assertEqual(cfg["mymemory_emails"], ["first@example.com", "second@example.com"])
        self.assertEqual(cfg["mymemory_email"], "first@example.com")
        self.assertEqual(self.m.usage_info(cfg)["limit"], 100000)
        today = time.strftime("%Y-%m-%d")
        self.db.settings["translate_usage"] = {
            "day": today,
            "chars": 49999,
            "buckets": {"first@example.com": 49999},
        }
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        q = urllib.parse.parse_qs(urllib.parse.urlparse(cap[0]).query)
        self.assertEqual(q["de"], ["first@example.com"])
        # 第一个邮箱满了 → 自动换第二个
        self.m._record_usage(5, "first@example.com")
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r2 = self.m.translate_title("別の題名", use_cache=False)
        self.assertTrue(r2["ok"])
        q2 = urllib.parse.parse_qs(urllib.parse.urlparse(cap[1]).query)
        self.assertEqual(q2["de"], ["second@example.com"])
        info = self.m.usage_info()
        self.assertEqual([it["chars"] for it in info["items"]], [50009, len("別の題名")])

    def test_mymemory_quota_error_switches_to_next_email(self):
        """站点说第一个邮箱额度用完了 → 本地记满并换下一个邮箱重试。"""
        cap = []

        def fake(req, timeout, proxy=""):
            cap.append(req.full_url)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            if q.get("de") == ["first@example.com"]:
                return _Resp(
                    json.dumps(
                        {"responseStatus": 200, "responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL"}}
                    ).encode("utf-8")
                )
            return _Resp(json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译"}}).encode("utf-8"))

        self.m.save_config(
            {"enabled": True, "provider": "mymemory", "mymemory_emails": ["first@example.com", "second@example.com"]}
        )
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertEqual(len(cap), 2)
        self.assertIn("de=first%40example.com", cap[0])
        self.assertIn("de=second%40example.com", cap[1])
        info = self.m.usage_info()
        self.assertEqual(info["items"][0]["chars"], 50000)

    def test_mymemory_all_emails_exhausted_reports_clearly(self):
        self.m.save_config(
            {"enabled": True, "provider": "mymemory", "mymemory_emails": ["a@example.com", "b@example.com"]}
        )
        today = time.strftime("%Y-%m-%d")
        self.db.settings["translate_usage"] = {
            "day": today,
            "chars": 100000,
            "buckets": {"a@example.com": 50000, "b@example.com": 50000},
        }
        called = []
        with mock.patch.object(self.m, "_open_url", side_effect=lambda *a, **k: called.append(1)):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("额度", r["error"])
        self.assertEqual(called, [])

    # --- 百度 ---
    def test_baidu_sign_and_result(self):
        cap = []
        payload = {"trans_result": [{"src": "テスト", "dst": "测试"}]}
        self.m.save_config(
            {"enabled": True, "provider": "baidu", "baidu_appid": "APP1", "baidu_secret": "KEY1", "timeout": 20}
        )
        with self._patch_open(payload, cap):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "测试")
        self.assertEqual(r["model"], "baidu")
        body = cap[0].data.decode("utf-8")
        q = urllib.parse.parse_qs(body)
        self.assertEqual(q["from"], ["jp"])
        self.assertEqual(q["to"], ["zh"])
        self.assertEqual(q["appid"], ["APP1"])
        self.assertEqual(q["q"], ["テスト題名"])
        salt = q["salt"][0]
        want = hashlib.md5(("APP1" + "テスト題名" + salt + "KEY1").encode("utf-8")).hexdigest()
        self.assertEqual(q["sign"], [want])

    def test_baidu_missing_key_error(self):
        self.m.save_config({"enabled": True, "provider": "baidu", "baidu_appid": "", "baidu_secret": ""})
        r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("APP ID", r["error"])

    def test_baidu_error_code_mapped(self):
        payload = {"error_code": "52003", "error_msg": "UNAUTHORIZED USER"}
        self.m.save_config(
            {"enabled": True, "provider": "baidu", "baidu_appid": "APP1", "baidu_secret": "KEY1"}
        )
        with self._patch_open(payload):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("52003", r["error"])
        self.assertIn("APP ID 或密钥不正确", r["error"])

    # --- 自定义 LLM ---
    def test_llm_path_unchanged(self):
        payload = {"choices": [{"message": {"content": "译文：中文标题"}}]}
        self.m.save_config(
            {
                "enabled": True,
                "provider": "llm",
                "base_url": "http://127.0.0.1:3065/v1",
                "model": "main-fast",
                "api_key": "k",
            }
        )
        cap = []
        with self._patch_open(payload, cap):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "中文标题")
        self.assertEqual(r["model"], "main-fast")
        self.assertTrue(cap[0].full_url.endswith("/chat/completions"))

    # --- 缓存 ---
    def test_cache_key_separates_providers_and_hit(self):
        payload = {"responseStatus": 200, "responseData": {"translatedText": "缓存译文"}}
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        with self._patch_open(payload):
            r1 = self.m.translate_title("テスト題名")
            r2 = self.m.translate_title("テスト題名")
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["cached"])
        # 第二次命中缓存（FakeDB 的 execute 已写入 cache）
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["zh"], "缓存译文")

    def test_test_config_overrides_provider_and_key(self):
        payload = {"trans_result": [{"dst": "测试成功"}]}
        self.db.settings["translate"] = {"enabled": True, "provider": "mymemory"}
        with self._patch_open(payload):
            r = self.m.test_config({"provider": "baidu", "baidu_appid": "A", "baidu_secret": "B"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "测试成功")


if __name__ == "__main__":
    unittest.main()
