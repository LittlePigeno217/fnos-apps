"""标题翻译多来源（MyMemory / 百度 / 自定义 LLM）测试。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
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
        title_translate.clear_transient_state()
        self.db = _FakeDB()
        self._dbp = mock.patch.object(title_translate, "_db", return_value=self.db)
        self._dbp.start()
        self._proxyp = mock.patch.object(title_translate, "_global_proxy", return_value="")
        self._proxyp.start()

    def tearDown(self):
        self.m.clear_transient_state()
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
        today = self.m._usage_day()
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
        today = self.m._usage_day()
        self.db.settings["translate_usage"] = {
            "day": today,
            "chars": 49995,
            "buckets": {"first@example.com": 49995},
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
        # used 封顶到上限，不再出现 50009 / 50000；到达上限即视为已用尽
        self.assertEqual([it["used"] for it in info["items"]], [50000, len("別の題名")])
        self.assertTrue(info["items"][0]["exhausted"])
        self.assertFalse(info["items"][1]["exhausted"])

    def test_mymemory_quota_error_switches_to_next_email(self):
        """站点说第一个邮箱额度用完了 → 本地记满并换下一个邮箱重试。"""
        cap = []

        def fake(req, timeout, proxy=""):
            cap.append(req.full_url)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            if q.get("de") == ["first@example.com"]:
                return _Resp(
                    json.dumps(
                        {
                            "responseStatus": 200,
                            "responseData": {
                                "translatedText": (
                                    "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY"
                                )
                            },
                        }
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
        # 额度失败不计字：used 保持真实提交量 0，只标 exhausted
        self.assertEqual(info["items"][0]["used"], 0)
        self.assertTrue(info["items"][0]["exhausted"])
        self.assertEqual(info["items"][1]["used"], len("テスト題名"))
        self.assertEqual(info["chars"], len("テスト題名"))

    def test_mymemory_all_emails_exhausted_reports_clearly(self):
        self.m.save_config(
            {"enabled": True, "provider": "mymemory", "mymemory_emails": ["a@example.com", "b@example.com"]}
        )
        today = self.m._usage_day()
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

    def test_mymemory_mark_exhausted_keeps_actual_used(self):
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_emails": ["u@example.com"]})
        self.m._record_usage(123, "u@example.com")
        self.m._mark_exhausted(self.m.get_config(), "u@example.com")
        info = self.m.usage_info()
        it = info["items"][0]
        self.assertEqual(it["used"], 123)
        self.assertEqual(it["chars"], 123)
        self.assertEqual(it["limit"], 50000)
        self.assertTrue(it["exhausted"])
        self.assertTrue(info["exhausted"])
        self.assertEqual(info["exhausted_count"], 1)
        self.assertEqual(info["remaining"], 0)
        self.assertEqual(info["chars"], 123)

    def test_mymemory_usage_info_compat_and_unconfigured_buckets(self):
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_emails": ["u@example.com"]})
        today = self.m._usage_day()
        # 旧 int 桶兼容：读取时视为 used
        self.db.settings["translate_usage"] = {
            "day": today,
            "chars": 20,
            "buckets": {"u@example.com": 20},
        }
        info = self.m.usage_info()
        self.assertEqual(info["items"][0]["used"], 20)
        self.assertFalse(info["items"][0]["exhausted"])
        # 旧顶层 chars 格式兼容
        self.db.settings["translate_usage"] = {"day": today, "chars": 15}
        info_old = self.m.usage_info()
        self.assertEqual(info_old["items"][0]["used"], 15)
        # 测试翻译用未保存邮箱 → 配置外桶也要在 usage 中可见
        self.db.settings["translate_usage"] = {
            "day": today,
            "chars": 20,
            "buckets": {"u@example.com": 20},
        }
        self.m._record_usage(30, "tmp@example.com")
        info2 = self.m.usage_info()
        extra = [it for it in info2["items"] if it["email"] == "tmp@example.com"]
        self.assertEqual(len(extra), 1)
        self.assertTrue(extra[0]["unconfigured"])
        self.assertEqual(extra[0]["used"], 30)
        # 顶层 chars 只汇总配置邮箱（20），配置外桶 30 仅在 items 可见，不计入顶层
        self.assertEqual(info2["chars"], 20)

    def test_mymemory_anonymous_quota_marks_exhausted_and_stops(self):
        payload = {
            "responseStatus": 200,
            "responseData": {
                "translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY"
            },
        }
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        cap = []
        with self._patch_open(payload, cap):
            r1 = self.m.translate_title("テスト題名", use_cache=False)
            r2 = self.m.translate_title("もう一本", use_cache=False)
        self.assertFalse(r1["ok"])
        self.assertIn("额度", r1["error"])
        self.assertFalse(r2["ok"])
        self.assertIn("额度", r2["error"])
        # 匿名额度用尽后再调用不发上游请求
        self.assertEqual(len(cap), 1)
        info = self.m.usage_info()
        self.assertEqual(len(info["items"]), 1)
        it = info["items"][0]
        self.assertEqual(it["email"], "")
        self.assertEqual(it["limit"], 5000)
        self.assertEqual(it["used"], 0)
        self.assertTrue(it["exhausted"])
        self.assertEqual(info["remaining"], 0)
        self.assertTrue(info["exhausted"])

    def test_mymemory_429_transient_not_marked_exhausted(self):
        self.m.save_config(
            {
                "enabled": True,
                "provider": "mymemory",
                "mymemory_emails": ["first@example.com", "second@example.com"],
            }
        )
        cap = []

        def fake(req, timeout, proxy=""):
            cap.append(req.full_url)
            raise urllib.error.HTTPError(
                req.full_url,
                429,
                "Too Many Requests",
                {"Retry-After": "0"},
                io.BytesIO(b"rate limit exceeded"),
            )

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("429", r["error"])
        # 瞬时限流只退避重试一次，不标满、不换邮箱
        self.assertEqual(len(cap), 2)
        self.assertTrue(all("de=first%40example.com" in u for u in cap))
        info = self.m.usage_info()
        self.assertFalse(info["items"][0]["exhausted"])
        self.assertEqual(info["items"][0]["used"], 0)
        self.assertFalse(info["exhausted"])

    def test_mymemory_non_200_quota_detail_switches_email(self):
        cap = []

        def fake(req, timeout, proxy=""):
            cap.append(req.full_url)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            if q.get("de") == ["first@example.com"]:
                body = {
                    "responseStatus": 403,
                    "responseDetails": (
                        "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY. "
                        "NEXT AVAILABLE IN 10 HOURS"
                    ),
                    "responseData": {},
                }
                return _Resp(json.dumps(body).encode("utf-8"))
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译"}}).encode("utf-8")
            )

        self.m.save_config(
            {
                "enabled": True,
                "provider": "mymemory",
                "mymemory_emails": ["first@example.com", "second@example.com"],
            }
        )
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "译")
        self.assertEqual(len(cap), 2)
        info = self.m.usage_info()
        first, second = info["items"]
        self.assertEqual(first["used"], 0)
        self.assertTrue(first["exhausted"])
        self.assertIn("next_available", first)
        self.assertEqual(second["used"], len("テスト題名"))
        self.assertFalse(second["exhausted"])
        self.assertEqual(info["chars"], len("テスト題名"))

    def test_mymemory_non_quota_warning_not_marked_exhausted(self):
        payload = {
            "responseStatus": 200,
            "responseData": {"translatedText": "MYMEMORY WARNING: INVALID EMAIL"},
        }
        self.m.save_config(
            {"enabled": True, "provider": "mymemory", "mymemory_email": "u@example.com"}
        )
        with self._patch_open(payload):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertNotIn("额度", r["error"])
        info = self.m.usage_info()
        self.assertFalse(info["items"][0]["exhausted"])

    def test_mymemory_record_usage_concurrent(self):
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_emails": ["u@example.com"]})
        with ThreadPoolExecutor(max_workers=10) as ex:
            list(ex.map(lambda _: self.m._record_usage(7, "u@example.com"), range(10)))
        info = self.m.usage_info()
        self.assertEqual(info["items"][0]["used"], 70)
        self.assertEqual(info["chars"], 70)

    def test_usage_day_uses_utc_and_resets_across_utc_midnight(self):
        fixed = 1704067200.0  # 2024-01-01 00:00:00 UTC
        with mock.patch.object(self.m, "_now", return_value=fixed):
            self.assertEqual(self.m._usage_day(), "2024-01-01")
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_emails": ["u@example.com"]})
        self.db.settings["translate_usage"] = {
            "day": "2023-12-31",
            "chars": 10,
            "buckets": {"u@example.com": {"used": 10, "exhausted": True}},
        }
        with mock.patch.object(self.m, "_now", return_value=fixed):
            info = self.m.usage_info()
        self.assertEqual(info["day"], "2024-01-01")
        self.assertEqual(info["items"][0]["used"], 0)
        self.assertFalse(info["items"][0]["exhausted"])
        self.assertEqual(info["remaining"], 50000)

    def test_mymemory_next_available_parsed_and_auto_unlocks(self):
        self.m.save_config({"enabled": True, "provider": "mymemory", "mymemory_emails": ["u@example.com"]})
        now = 1700000000.0
        with mock.patch.object(self.m, "_now", return_value=now):
            ts = self.m._parse_next_available("NEXT AVAILABLE IN 22 HOURS 59 MINUTES 50 SECONDS")
            self.assertAlmostEqual(ts, now + 22 * 3600 + 59 * 60 + 50)
            self.m._mark_exhausted(self.m.get_config(), "u@example.com", next_available=now + 3600)
            info = self.m.usage_info()
            self.assertTrue(info["items"][0]["exhausted"])
        with mock.patch.object(self.m, "_now", return_value=now + 3601):
            info2 = self.m.usage_info()
        self.assertFalse(info2["items"][0]["exhausted"])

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

    # --- 归一化 / 假名判定 ---
    def test_normalize_translate_source_and_shared_cache_key(self):
        self.assertEqual(
            self.m.normalize_translate_source("  SSIS-334 【期間限定】  テスト題名  "),
            "テスト題名",
        )
        self.assertEqual(
            self.m.normalize_translate_source("FC2-PPV-5009288 [bad] テスト題名"),
            "[bad] テスト題名",
        )
        self.assertEqual(self.m.normalize_translate_source("【期間限定】テスト題名"), "テスト題名")
        self.assertEqual(self.m.normalize_translate_source("  "), "")

        payload = {"responseStatus": 200, "responseData": {"translatedText": "测试译名"}}
        cap = []
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        with self._patch_open(payload, cap):
            r1 = self.m.translate_title("SSIS-334 【期間限定】テスト題名")
            r2 = self.m.translate_title("SSIS-334 テスト題名")
            r3 = self.m.translate_title("【期間限定】  テスト題名")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["zh"], "测试译名")
        self.assertTrue(r2["cached"])
        self.assertTrue(r3["cached"])
        # 同片三种输入归一化后共享缓存键，只产生一次上游调用
        self.assertEqual(len(cap), 1)

    def test_pure_cjk_without_kana_skipped(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        cap = []
        with mock.patch.object(self.m, "_open_url", side_effect=lambda *a, **k: cap.append(1)):
            r = self.m.translate_title("無修正動画中文标题")
            r2 = self.m.translate_title("中文片名")
        self.assertEqual(cap, [])
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "無修正動画中文标题")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["zh"], "中文片名")

    def test_force_bypasses_kana_guard(self):
        payload = {"responseStatus": 200, "responseData": {"translatedText": "强制译文"}}
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        cap = []
        with self._patch_open(payload, cap):
            r = self.m.translate_title("中文标题", use_cache=False, force=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "强制译文")
        self.assertEqual(len(cap), 1)

    def test_has_kana_ignores_middle_dot_and_long_mark(self):
        self.assertFalse(self.m.has_kana("中文・标题ー"))
        self.assertTrue(self.m.has_kana("テスト題名"))
        self.assertTrue(self.m.has_kana("ありがとう"))

    def test_test_config_overrides_provider_and_key(self):
        payload = {"trans_result": [{"dst": "测试成功"}]}
        self.db.settings["translate"] = {"enabled": True, "provider": "mymemory"}
        with self._patch_open(payload):
            r = self.m.test_config({"provider": "baidu", "baidu_appid": "A", "baidu_secret": "B"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["zh"], "测试成功")

    # --- C1-3 分块级缓存 ---
    def test_chunk_cache_reuses_successful_chunk_after_partial_failure(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        text = "あ" * 300 + "。" + "い" * 300 + "。"
        calls = []
        state = {"fail_second": True, "now": 1000000.0}

        def fake(req, timeout, proxy=""):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            chunk = q["q"][0]
            calls.append(chunk)
            if state["fail_second"] and chunk.startswith("い"):
                raise ConnectionError("boom")
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译文"}}).encode("utf-8")
            )

        with mock.patch.object(self.m, "_now", side_effect=lambda: state["now"]), mock.patch.object(
            self.m, "_open_url", side_effect=fake
        ):
            r1 = self.m.translate_title(text)
            self.assertFalse(r1["ok"])
            self.assertEqual(len(calls), 2)
            # 第 2 段失败后重试：第 1 段命中 chunk 缓存，只补失败的第 2 段
            state["fail_second"] = False
            r2 = self.m.translate_title(text)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["zh"], "译文译文")
            self.assertEqual(len(calls), 3)
            self.assertTrue(calls[2].startswith("い"))
            # 整条缓存仍正常：同一长文本再次翻译零请求
            r3 = self.m.translate_title(text)
            self.assertTrue(r3["cached"])
            self.assertEqual(len(calls), 3)

    # --- C1-4 失败短负缓存 ---
    def test_failed_translation_negative_cached_with_ttl(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        state = {"now": 1000000.0}
        calls = []

        def failing(req, timeout, proxy=""):
            calls.append(1)
            raise ConnectionError("down")

        with mock.patch.object(self.m, "_now", side_effect=lambda: state["now"]), mock.patch.object(
            self.m, "_open_url", side_effect=failing
        ):
            r1 = self.m.translate_title("テスト題名")
            r2 = self.m.translate_title("テスト題名")
            self.assertFalse(r1["ok"])
            self.assertFalse(r2["ok"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(r2["error"], r1["error"])
            # 设计口径：use_cache=False 跳过负缓存，会重新打上游
            r_skip = self.m.translate_title("テスト題名", use_cache=False)
            self.assertFalse(r_skip["ok"])
            self.assertEqual(len(calls), 2)
            # 再写入一条负缓存基线，验证 TTL 到期后恢复重试
            state["now"] += self.m.NEG_CACHE_TTL + 1
            r3 = self.m.translate_title("テスト題名")
            self.assertFalse(r3["ok"])
            self.assertEqual(len(calls), 3)

    def test_quota_error_not_negative_cached(self):
        self.m.save_config(
            {"enabled": True, "provider": "mymemory", "mymemory_email": "u@example.com"}
        )
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(1)
            if len(calls) == 1:
                body = {
                    "responseStatus": 200,
                    "responseData": {
                        "translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY"
                    },
                }
            else:
                body = {"responseStatus": 200, "responseData": {"translatedText": "恢复译文"}}
            return _Resp(json.dumps(body).encode("utf-8"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("テスト題名", use_cache=False)
            self.assertFalse(r1["ok"])
            self.assertIn("额度", r1["error"])
            # 模拟额度恢复后重试：同原文不应被普通负缓存拦住
            today = self.m._usage_day()
            self.db.settings["translate_usage"] = {
                "day": today,
                "chars": 0,
                "buckets": {"u@example.com": {"used": 0, "exhausted": False}},
            }
            r2 = self.m.translate_title("テスト題名", use_cache=False)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["zh"], "恢复译文")
            self.assertEqual(len(calls), 2)

    def test_success_clears_negative_cache(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        state = {"now": 1000000.0}

        def failing(req, timeout, proxy=""):
            raise ConnectionError("down")

        with mock.patch.object(self.m, "_now", side_effect=lambda: state["now"]), mock.patch.object(
            self.m, "_open_url", side_effect=failing
        ):
            r1 = self.m.translate_title("テスト題名")
            self.assertFalse(r1["ok"])
            self.assertIsNotNone(self.m._neg_get("テスト題名", "mymemory"))
            # 命中整条缓存得到成功译文时也应清掉该原文的负缓存
            self.m.cache_put("テスト題名", "恢复译文", "mymemory")
            r2 = self.m.translate_title("テスト題名")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["cached"])
            self.assertEqual(r2["zh"], "恢复译文")
            self.assertIsNone(self.m._neg_get("テスト題名", "mymemory"))

    # --- C3-3 并发去重与限流 ---
    def _concurrent_call(self, sources, n_workers=None):
        n = n_workers or len(sources)
        barrier = threading.Barrier(n)

        def worker(args):
            src, _ = args
            barrier.wait()
            return src, self.m.translate_title(src, use_cache=False)

        with ThreadPoolExecutor(max_workers=n) as ex:
            return list(ex.map(worker, [(s, i) for i, s in enumerate(sources)]))

    def test_concurrent_same_source_deduplicated(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(req.full_url)
            time.sleep(0.15)
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "并发译文"}}).encode("utf-8")
            )

        sources = ["テスト題名"] * 10
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self._concurrent_call(sources, n_workers=10)
        self.assertEqual(len(calls), 1)
        for _, r in results:
            self.assertTrue(r["ok"])
            self.assertEqual(r["zh"], "并发译文")

    def test_concurrent_different_sources_not_blocked(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            src = q["q"][0]
            with lock:
                calls.append(src)
            time.sleep(0.05)
            return _Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译" + src}}).encode("utf-8")
            )

        sources = ["テスト一", "テスト二"]
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self._concurrent_call(sources, n_workers=2)
        self.assertEqual(len(calls), 2)
        got = {src: r["zh"] for src, r in results}
        self.assertEqual(got, {"テスト一": "译テスト一", "テスト二": "译テスト二"})

    def test_concurrent_failure_shared_error(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(1)
            time.sleep(0.15)
            raise ConnectionError("net down")

        sources = ["テスト題名"] * 5
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self._concurrent_call(sources, n_workers=5)
        self.assertEqual(len(calls), 1)
        errs = set()
        for _, r in results:
            self.assertFalse(r["ok"])
            errs.add(r["error"])
        self.assertEqual(len(errs), 1)

    def test_mymemory_rate_limit_concurrency(self):
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        lock = threading.Lock()
        active = {"n": 0, "max": 0}
        calls = []

        def fake(req, timeout, proxy=""):
            with lock:
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
                calls.append(1)
            try:
                time.sleep(0.05)
                return _Resp(
                    json.dumps({"responseStatus": 200, "responseData": {"translatedText": "译"}}).encode("utf-8")
                )
            finally:
                with lock:
                    active["n"] -= 1

        sources = ["テスト一本", "テスト二本", "テスト三本", "テスト四本"]
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self._concurrent_call(sources, n_workers=4)
        self.assertTrue(all(r["ok"] for _, r in results))
        self.assertEqual(len(calls), 4)
        self.assertLessEqual(active["max"], self.m.MYMEMORY_MAX_CONCURRENCY)


if __name__ == "__main__":
    unittest.main()
