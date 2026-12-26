"""番号内容只翻译一次：缓存身份、归一化、开关、并发、额度与迁移测试。

全部走本地临时 SQLite 与 mock _open_url，不发任何真实网络请求。
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import _helpers  # noqa: F401


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _mymemory_body(text: str) -> bytes:
    return json.dumps(
        {"responseStatus": 200, "responseData": {"translatedText": text}}, ensure_ascii=False
    ).encode("utf-8")


def _chat_body(text: str) -> bytes:
    return json.dumps(
        {"choices": [{"message": {"content": text}}]}, ensure_ascii=False
    ).encode("utf-8")


class _TranslateTestBase(unittest.TestCase):
    """公共夹具：本地临时 SQLite + mock 上游（不发真实网络请求）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-translate-once-")
        self._env = mock.patch.dict(
            os.environ,
            {"TEACHING_DATA_DIR": self._tmp.name, "DATA_DIR": self._tmp.name},
            clear=False,
        )
        self._env.start()
        from backend.core import secretbox

        secretbox._key_cache = None
        from backend.db.conn import Database
        from backend.services import title_translate

        self.m = title_translate
        title_translate.clear_transient_state()
        title_translate._TOUCH_AT.clear()
        self.db = Database(os.path.join(self._tmp.name, "teaching.db"))
        self._dbp = mock.patch.object(title_translate, "_db", return_value=self.db)
        self._dbp.start()
        self._proxyp = mock.patch.object(title_translate, "_global_proxy", return_value="")
        self._proxyp.start()
        self.m.save_config({"enabled": True, "provider": "mymemory"})
        self.version = f"{self.m.PROMPT_VER}|mymemory"

    def tearDown(self):
        self.m.clear_transient_state()
        self._proxyp.stop()
        self._dbp.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _cfg(self, **overrides):
        """在原始 get_config 结果上做覆盖（避免与 mock 递归）。"""
        cfg = self._orig_get_config()
        cfg.update(overrides)
        return cfg

    def _patch_cfg(self, **overrides):
        self._orig_get_config = self.m.get_config
        return mock.patch.object(self.m, "get_config", side_effect=lambda: self._cfg(**overrides))


class TitleTranslateOnceTests(_TranslateTestBase):
    """覆盖设计文档 6.1 节 12 类用例。"""

    # 1) 同番号不同原文只翻一次
    def test_same_number_different_source_translated_once(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("第一次译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            r2 = self.m.translate_title("SSIS-334 別の表記", number="ssis_334")

        self.assertTrue(r1["ok"])
        self.assertFalse(r1["cached"])
        self.assertEqual(r1["key_kind"], "num")
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["key_kind"], "num")
        self.assertEqual(r2["zh"], "第一次译文")
        self.assertTrue(r2.get("stale"))
        self.assertEqual(len(calls), 1)

        num_rows = self.db.query(
            "SELECT * FROM translate WHERE key_kind='num' AND number_norm='SSIS334'"
        )
        self.assertEqual(len(num_rows), 1)
        self.assertEqual(num_rows[0]["field"], "title")
        self.assertEqual(num_rows[0]["cache_key"], f"num|SSIS334|title|{self.version}")
        src_rows = self.db.query("SELECT * FROM translate WHERE key_kind='src'")
        self.assertEqual(len(src_rows), 1)

    # 2) 字段隔离：title / plot 互不串
    def test_field_isolation_title_and_plot(self):
        calls = []

        def fake(req, timeout, proxy=""):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            chunk = q["q"][0]
            calls.append(chunk)
            return _Resp(_mymemory_body("译:" + chunk))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            t = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334", field="title")
            p = self.m.translate_title("SSIS-334 これはあらすじ", number="SSIS-334", field="plot")
            p2 = self.m.translate_title("SSIS-334 別のあらすじ", number="SSIS-334", field="plot")

        self.assertEqual(len(calls), 2)
        self.assertEqual(t["zh"], "译:テスト題名")
        self.assertEqual(p["zh"], "译:これはあらすじ")
        self.assertTrue(p2["cached"])
        self.assertEqual(p2["zh"], p["zh"])

        rows = self.db.query(
            "SELECT field, COUNT(*) AS n FROM translate "
            "WHERE key_kind='num' AND number_norm='SSIS334' GROUP BY field ORDER BY field"
        )
        self.assertEqual([(r["field"], r["n"]) for r in rows], [("plot", 1), ("title", 1)])

    # 3) 归一化：全半角 / 空白 / 大小写 / 繁简 / 方括号 / 行首番号前缀
    def test_normalization_fullwidth_space_case_traditional(self):
        self.assertEqual(self.m.normalize_number("ＳＳＩＳ－３３４"), "SSIS334")
        self.assertEqual(self.m.normalize_number("ssis  334"), "SSIS334")
        self.assertEqual(self.m.normalize_number("SSIS_334"), "SSIS334")
        self.assertEqual(self.m.normalize_number("FC2-PPV-1234567"), "FC2PPV1234567")

        # 送上游文本：NFKC / 去【】/ 剥前缀 / 压缩空白，但保留大小写与汉字字形
        self.assertEqual(
            self.m.clean_source_for_translate("【期間限定】ＳＳＩＳ－３３４  テスト題名  "),
            "テスト題名",
        )
        self.assertEqual(self.m.clean_source_for_translate("ＡＢＣ　Ｔｅｓｔ"), "ABC Test")
        # 指纹：全半角、空白、大小写、繁简、首尾标点都归一
        self.assertEqual(
            self.m.source_fingerprint(self.m.clean_source_for_translate("ABC Test")),
            self.m.source_fingerprint(self.m.clean_source_for_translate("ａｂｃ   test。")),
        )
        self.assertEqual(
            self.m.source_fingerprint("測試題名"),
            self.m.source_fingerprint("测试题名"),
        )
        # 行首番号前缀（空格拆开写法）也能提取到同一番号
        self.assertEqual(self.m.extract_number("ssis 334 テスト題名"), "SSIS334")
        self.assertEqual(self.m.extract_number("SSIS-334 テスト題名"), "SSIS334")
        self.assertEqual(self.m.extract_number("Hello world"), "")

        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("归一化译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("【期間限定】ＳＳＩＳ－３３４  テスト題名", number="ssis 334")
            r2 = self.m.translate_title("SSIS-334 テスト題名。", number="ＳＳＩＳ－３３４")
        self.assertEqual(len(calls), 1)
        self.assertTrue(r2["cached"])
        self.assertFalse(r2.get("stale", False))

    # 4) 无番号兜底：同文本归一化写法只翻一次，不写 num 行
    def test_no_number_fallback_src_key(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("无番号译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("【期間限定】テスト題名")
            r2 = self.m.translate_title("  テスト題名  ")

        self.assertEqual(len(calls), 1)
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["key_kind"], "src")
        self.assertEqual(r2["zh"], "无番号译文")
        rows = self.db.query("SELECT COUNT(*) AS n FROM translate WHERE key_kind='num'")
        self.assertEqual(rows[0]["n"], 0)

    # 5) 版本失效 + 跨模型复用（reuse_across_models / reused_from）
    def test_version_change_and_reuse_across_models(self):
        calls = []
        n = {"i": 0}

        def fake(req, timeout, proxy=""):
            n["i"] += 1
            calls.append(req.full_url)
            if req.full_url.endswith("/chat/completions"):
                return _Resp(_chat_body(f"模型译文{n['i']}"))
            return _Resp(_mymemory_body(f"来源译文{n['i']}"))

        llm_a = {
            "provider": "llm",
            "base_url": "http://127.0.0.1:3065/v1",
            "model": "model-a",
        }
        llm_b = {
            "provider": "llm",
            "base_url": "http://127.0.0.1:3065/v1",
            "model": "model-b",
        }

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            # 模型 A：首次翻译
            with self._patch_cfg(**llm_a):
                r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            self.assertTrue(r1["ok"])
            self.assertEqual(len(calls), 1)

            # 换模型 B + 关闭跨模型复用 → 旧 num 键不命中，触发上游
            with self._patch_cfg(reuse_across_models=False, **llm_b):
                r2 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            self.assertTrue(r2["ok"])
            self.assertFalse(r2["cached"])
            self.assertEqual(len(calls), 2)

            # 换模型 B + 开启跨模型复用：新番号用 A 翻过后，B 直接复用且无上游
            with self._patch_cfg(**llm_a):
                r3 = self.m.translate_title("IPX-123 別の題名", number="IPX-123")
            self.assertTrue(r3["ok"])
            self.assertEqual(len(calls), 3)

            with self._patch_cfg(reuse_across_models=True, **llm_b):
                r4 = self.m.translate_title("IPX-123 別の題名", number="ipx_123")
            self.assertTrue(r4["ok"])
            self.assertTrue(r4["cached"])
            self.assertEqual(r4["reused_from"], "model-a")
            self.assertEqual(r4["zh"], r3["zh"])
            self.assertEqual(len(calls), 3)

        # B 版本的 num 行已复制写入
        row = self.db.query(
            "SELECT * FROM translate WHERE cache_key=?",
            (f"num|IPX123|title|{self.m.PROMPT_VER}|model-b",),
        )
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["translated_text"], r3["zh"])

    # 6) 显式重译：use_cache=False, force=True 跳过缓存/负缓存，覆盖当前 version
    def test_explicit_retranslate_force_overwrites_current_version(self):
        calls = []
        n = {"i": 0}

        def fake(req, timeout, proxy=""):
            n["i"] += 1
            calls.append(req.full_url)
            return _Resp(_mymemory_body(f"第{n['i']}版"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            r2 = self.m.translate_title(
                "SSIS-334 別の題名", number="SSIS-334", use_cache=False, force=True
            )
            r3 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334")

        self.assertEqual(len(calls), 2)
        self.assertEqual(r1["zh"], "第1版")
        self.assertEqual(r2["zh"], "第2版")
        self.assertTrue(r3["cached"])
        self.assertEqual(r3["zh"], "第2版")
        num_row = self.db.query(
            "SELECT translated_text FROM translate WHERE key_kind='num' AND number_norm='SSIS334'"
        )
        self.assertEqual(len(num_row), 1)
        self.assertEqual(num_row[0]["translated_text"], "第2版")

        # 额度耗尽时显式重译被拦截且不发上游
        today = self.m._usage_day()
        self.db.set_setting(
            "translate_usage",
            {"day": today, "chars": 5000, "buckets": {"": {"used": 5000, "exhausted": False}}},
        )
        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r4 = self.m.translate_title(
                "SSIS-334 別の題名", number="SSIS-334", use_cache=False, force=True
            )
        self.assertFalse(r4["ok"])
        self.assertIn("额度", r4["error"])
        self.assertEqual(len(calls), 2)

    # 7) 开关顺序：enabled=False 命中缓存仍返回；cache_only 零上游零额度
    def test_disabled_cache_hit_and_cache_only(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("缓存译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            self.assertTrue(r1["ok"])
            self.assertEqual(len(calls), 1)

            self.m.save_config({"enabled": False, "provider": "mymemory"})
            # 关闭翻译：已缓存的番号仍直接返回
            r2 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["cached"])
            self.assertEqual(r2["zh"], "缓存译文")
            # 未命中 → 翻译功能未开启
            r3 = self.m.translate_title("IPX-123 未翻過", number="IPX-123")
            self.assertFalse(r3["ok"])
            self.assertIn("未开启", r3["error"])
            self.assertEqual(len(calls), 1)

            usage_before = self.db.get_setting("translate_usage")
            # cache_only 命中：返回译文
            r4 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334", cache_only=True)
            self.assertTrue(r4["ok"])
            self.assertTrue(r4["cached"])
            # cache_only 未命中：零上游、零额度写入
            r5 = self.m.translate_title("ZZZ-777 新的", number="ZZZ-777", cache_only=True)
            self.assertFalse(r5["ok"])
            self.assertTrue(r5.get("cache_only"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.db.get_setting("translate_usage"), usage_before)

    # 8) 并发 single-flight：同番号不同原文只发一次；use_cache 不同不合并；不同番号可并发
    def test_concurrent_single_flight_by_number(self):
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(req.full_url)
            time.sleep(0.15)
            return _Resp(_mymemory_body("并发译文"))

        barrier = threading.Barrier(2)

        def worker(text):
            barrier.wait()
            return self.m.translate_title(text, number="SSIS-334", use_cache=True)

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with ThreadPoolExecutor(max_workers=2) as ex:
                results = list(ex.map(worker, ["SSIS-334 テスト一", "SSIS-334 テスト二"]))
        self.assertEqual(len(calls), 1)
        self.assertEqual({r["zh"] for r in results}, {"并发译文"})
        self.assertTrue(all(r["ok"] for r in results))

    def test_concurrent_use_cache_true_false_not_merged(self):
        calls = []
        lock = threading.Lock()
        entered = threading.Event()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(req.full_url)
                if len(calls) >= 2:
                    entered.set()
            entered.wait(1.5)
            return _Resp(_mymemory_body("并发译文"))

        barrier = threading.Barrier(2)

        def worker(use_cache):
            barrier.wait()
            return self.m.translate_title(
                "SSIS-334 テスト題名", number="SSIS-334", use_cache=use_cache
            )

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with ThreadPoolExecutor(max_workers=2) as ex:
                results = list(ex.map(worker, [True, False]))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(r["ok"] for r in results))

    def test_concurrent_different_numbers_not_blocked(self):
        calls = []
        lock = threading.Lock()

        def fake(req, timeout, proxy=""):
            with lock:
                calls.append(req.full_url)
            time.sleep(0.1)
            return _Resp(_mymemory_body("各译"))

        barrier = threading.Barrier(2)

        def worker(num):
            barrier.wait()
            return self.m.translate_title(f"{num} テスト題名", number=num)

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with ThreadPoolExecutor(max_workers=2) as ex:
                results = list(ex.map(worker, ["SSIS-334", "IPX-123"]))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(r["ok"] for r in results))

    # 9) 负缓存：同番号退避、不同番号隔离、force 跳过、成功清理、额度不入负缓存
    def test_negative_cache_per_number_and_force(self):
        state = {"now": 1_000_000.0, "fail": True}
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            if state["fail"]:
                raise ConnectionError("down")
            return _Resp(_mymemory_body("恢复译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake), mock.patch.object(
            self.m, "_now", side_effect=lambda: state["now"]
        ):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            self.assertFalse(r1["ok"])
            self.assertEqual(len(calls), 1)

            # 300 秒内同番号（即使原文不同）直接命中负缓存
            r2 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334")
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error"], r1["error"])
            self.assertEqual(len(calls), 1)

            # 不同番号互不影响
            r3 = self.m.translate_title("IPX-123 別の題名", number="IPX-123")
            self.assertFalse(r3["ok"])
            self.assertEqual(len(calls), 2)

            # 显式重译 force 跳过负缓存，恢复后成功并清对应负缓存
            state["fail"] = False
            state["now"] += 1
            r4 = self.m.translate_title(
                "SSIS-334 別の題名", number="SSIS-334", use_cache=False, force=True
            )
            self.assertTrue(r4["ok"])
            self.assertEqual(len(calls), 3)
            self.assertIsNone(self.m._neg_get_key(self.m._neg_key_num("SSIS334", "title", self.version)))

            # IPX-123 的负缓存仍在（原文与 SSIS-334 不同，不共享原文键），到期后才重试
            r5 = self.m.translate_title("IPX-123 違う題名", number="IPX-123")
            self.assertFalse(r5["ok"])
            self.assertEqual(len(calls), 3)
            state["now"] += self.m.NEG_CACHE_TTL + 1
            r6 = self.m.translate_title("IPX-123 違う題名", number="IPX-123")
            self.assertTrue(r6["ok"])
            self.assertEqual(len(calls), 4)

    # 10) 分段缓存：部分失败后只补失败段；整句成功写 num/src；use_cache=False 不读写分段
    def test_chunk_cache_partial_failure_and_use_cache_false(self):
        text = "SSIS-334 " + "あ" * 300 + "。" + "い" * 300 + "。"
        calls = []
        state = {"fail_second": True}

        def fake(req, timeout, proxy=""):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            chunk = q["q"][0]
            calls.append(chunk)
            if state["fail_second"] and chunk.startswith("い"):
                raise ConnectionError("boom")
            return _Resp(_mymemory_body("二段" if chunk.startswith("い") else "一段"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title(text, number="SSIS-334")
            self.assertFalse(r1["ok"])
            self.assertEqual(len(calls), 2)

            state["fail_second"] = False
            r2 = self.m.translate_title(text, number="SSIS-334")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["zh"], "一段二段")
            self.assertEqual(len(calls), 3)  # 第 1 段命中分段缓存，只补第 2 段
            self.assertTrue(calls[2].startswith("い"))

            # 整句成功写 num/src 键：再次普通调用零请求
            r3 = self.m.translate_title(text, number="SSIS-334")
            self.assertTrue(r3["cached"])
            self.assertEqual(len(calls), 3)

            # use_cache=False 不读写分段缓存：全量重新发上游
            r4 = self.m.translate_title(text, number="SSIS-334", use_cache=False)
            self.assertTrue(r4["ok"])
            self.assertEqual(len(calls), 5)

        num_rows = self.db.query("SELECT COUNT(*) AS n FROM translate WHERE key_kind='num'")
        self.assertEqual(num_rows[0]["n"], 1)

    # 11) 额度：耗尽拦截不再发上游；缓存命中不计额度；批量遇额度停止后续上游
    def test_quota_blocks_upstream_and_batch_stops(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("额度译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            self.assertTrue(r1["ok"])
            self.assertEqual(len(calls), 1)

            stats_before = self.m.stats_info()
            usage_before = self.db.get_setting("translate_usage")
            # 缓存命中不计额度、不发上游
            r2 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334")
            self.assertTrue(r2["cached"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.db.get_setting("translate_usage"), usage_before)
            stats_after = self.m.stats_info()
            self.assertEqual(stats_after["cache_hit_num"], stats_before["cache_hit_num"] + 1)
            self.assertEqual(stats_after["upstream_calls"], stats_before["upstream_calls"])

            # 额度耗尽：直接返回友好错误、不再发上游、不写负缓存
            today = self.m._usage_day()
            self.db.set_setting(
                "translate_usage",
                {"day": today, "chars": 5000, "buckets": {"": {"used": 5000, "exhausted": False}}},
            )
            r3 = self.m.translate_title("NEW-001 新しい題名", number="NEW-001")
            self.assertFalse(r3["ok"])
            self.assertIn("额度", r3["error"])
            self.assertEqual(len(calls), 1)
            r4 = self.m.translate_title("NEW-001 別の題名", number="NEW-001")
            self.assertFalse(r4["ok"])
            self.assertIn("额度", r4["error"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.m.stats_info()["quota_rejected"], 2)
            self.assertIsNone(
                self.m._neg_get_key(self.m._neg_key_num("NEW001", "title", self.version))
            )

            # 批量接口：缓存命中照常返回，未命中遇额度错误后停止剩余上游
            results = self.m.translate_batch([
                {"text": "SSIS-334 別の題名", "number": "SSIS-334", "field": "title"},
                {"text": "NEW-002 テスト", "number": "NEW-002", "field": "title"},
                {"text": "NEW-003 テスト", "number": "NEW-003", "field": "title"},
            ])
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[0]["cached"])
        self.assertFalse(results[1]["ok"])
        self.assertIn("额度", results[1]["error"])
        self.assertFalse(results[2]["ok"])
        self.assertIn("额度", results[2]["error"])
        self.assertEqual(len(calls), 1)

    # 12) 迁移：旧 src 行命中后懒写 num 行，旧行保留；重复迁移幂等
    def test_legacy_src_row_lazy_migrates_to_num_key(self):
        self.m.cache_put("テスト題名", "旧缓存译文", "mymemory")
        self.assertEqual(
            len(self.db.query("SELECT * FROM translate WHERE key_kind='src'")), 1
        )
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("新译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            r2 = self.m.translate_title("SSIS-334 別の題名", number="ssis_334")

        self.assertEqual(calls, [])
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["cached"])
        self.assertEqual(r1["zh"], "旧缓存译文")
        self.assertEqual(r1["key_kind"], "src")
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["key_kind"], "num")
        self.assertEqual(r2["zh"], "旧缓存译文")
        # 旧 src 行保留；num 行恰好 1 条（重复迁移幂等）
        self.assertEqual(len(self.db.query("SELECT * FROM translate WHERE key_kind='src'")), 1)
        self.assertEqual(
            self.db.query("SELECT COUNT(*) AS n FROM translate WHERE key_kind='num'")[0]["n"], 1
        )

    # 补充：批量接口按 (number, field) 去重
    def test_batch_dedup_by_number_and_field(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body(f"译{len(calls)}"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            results = self.m.translate_batch([
                {"text": "SSIS-334 テスト一", "number": "SSIS-334", "field": "title"},
                {"text": "ssis_334 テスト二", "number": "ssis_334", "field": "title"},
                {"text": "SSIS-334 あらすじ", "number": "SSIS-334", "field": "plot"},
            ])
        self.assertEqual(len(calls), 2)  # title 1 次 + plot 1 次
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertTrue(results[1]["cached"])
        self.assertEqual(results[0]["zh"], results[1]["zh"])
        self.assertEqual(results[2]["zh"], "译2")

    # 补充：批量非法 field 拒绝 + cache_v2 回滚后按原文去重
    def test_batch_invalid_field_and_rollback_dedup(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body(f"译{len(calls)}"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            res = self.m.translate_batch([
                {"text": "SSIS-334 テスト一", "number": "SSIS-334", "field": "other"},
                {"text": "SSIS-334 テスト一", "number": "SSIS-334", "field": "title"},
            ])
        self.assertFalse(res[0]["ok"])
        self.assertIn("field", res[0]["error"])
        self.assertTrue(res[1]["ok"])
        self.assertEqual(len(calls), 1)  # 非法 field 不发上游

        # cache_v2=False：同番号不同原文不再按番号合并，按原文分别翻译
        with mock.patch.object(self.m, "_open_url", side_effect=fake), self._patch_cfg(cache_v2=False):
            res2 = self.m.translate_batch([
                {"text": "IPX-999 新しい題名", "number": "IPX-999", "field": "title"},
                {"text": "IPX-999 別の題名", "number": "IPX-999", "field": "title"},
                {"text": "IPX-999 別の題名", "number": "IPX-999", "field": "title"},
            ])
        self.assertEqual(len(calls), 3)  # 前 1 次非法 field + 2 次不同原文
        self.assertTrue(res2[0]["ok"] and res2[1]["ok"] and res2[2]["ok"])
        self.assertTrue(res2[2]["cached"])

    # 补充：save_config 布尔开关兼容字符串 "false"/"0"/"off"
    def test_save_config_bool_string_parsing(self):
        cfg = self.m.save_config({
            "enabled": "false", "provider": "mymemory",
            "cache_v2": "0", "reuse_across_models": "off",
        })
        self.assertFalse(cfg["enabled"])
        self.assertFalse(cfg["cache_v2"])
        self.assertFalse(cfg["reuse_across_models"])
        cfg = self.m.save_config({
            "enabled": "true", "provider": "mymemory",
            "cache_v2": "1", "reuse_across_models": "on",
        })
        self.assertTrue(cfg["enabled"])
        self.assertTrue(cfg["cache_v2"])
        self.assertTrue(cfg["reuse_across_models"])

    # 补充：回滚开关 cache_v2=False 只走旧原文键
    def test_cache_v2_rollback_uses_src_only(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body(f"译{len(calls)}"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            with self._patch_cfg(cache_v2=False):
                r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
                r2 = self.m.translate_title("SSIS-334 別の題名", number="SSIS-334")
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["key_kind"], "src")
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            self.db.query("SELECT COUNT(*) AS n FROM translate WHERE key_kind='num'")[0]["n"], 0
        )

    # 补充：旧库 schema 升级只加列 + 索引，旧行保留
    def test_old_translate_table_migrates_without_dropping_rows(self):
        import sqlite3

        path = os.path.join(self._tmp.name, "old.db")
        conn = sqlite3.connect(path)
        conn.executescript(
            "CREATE TABLE translate (cache_key TEXT PRIMARY KEY, source_text TEXT, "
            "translated_text TEXT, model_name TEXT, quality_tier TEXT, created_at TEXT);"
            "INSERT INTO translate VALUES('oldkey','テスト','旧译文','mymemory','mymemory',"
            "'2025-01-01 00:00:00');"
        )
        conn.commit()
        conn.close()

        from backend.db.conn import Database

        db = Database(path)
        cols = {r["name"] for r in db.query("PRAGMA table_info(translate)")}
        for c in (
            "key_kind", "number_norm", "field", "version",
            "content_hash", "src_chars", "hits", "last_hit_at",
        ):
            self.assertIn(c, cols)
        rows = db.query("SELECT * FROM translate WHERE cache_key='oldkey'")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key_kind"], "src")
        self.assertEqual(rows[0]["translated_text"], "旧译文")
        idx = {r["name"] for r in db.query("PRAGMA index_list(translate)")}
        self.assertIn("idx_translate_num", idx)
        self.assertIn("idx_translate_kind_last", idx)


class TranslateApiTests(_TranslateTestBase):
    """API 层透传 number / field / cache_only，并新增 /translate/batch 与 stats。"""

    def test_translate_title_api_passes_number_field_and_cache_only(self):
        from backend.api import compat

        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("接口译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            resp = asyncio.run(
                compat.api_translate_title(
                    {"text": "SSIS-334 テスト題名", "number": "SSIS-334", "field": "title"}
                )
            )
            self.assertTrue(resp["success"])
            self.assertEqual(resp["data"]["key_kind"], "num")
            self.assertEqual(resp["data"]["zh"], "接口译文")

            # 同番号 plot 字段独立翻译
            resp_plot = asyncio.run(
                compat.api_translate_title(
                    {"text": "SSIS-334 あらすじ", "number": "SSIS-334", "field": "plot"}
                )
            )
            self.assertTrue(resp_plot["success"])
            self.assertEqual(resp_plot["data"]["zh"], "接口译文")
            self.assertEqual(len(calls), 2)

            # cache_only 未命中：成功信封 + cache_only 标记，零上游
            resp_miss = asyncio.run(
                compat.api_translate_title(
                    {"text": "ZZZ-777 未翻", "number": "ZZZ-777", "cache_only": True}
                )
            )
            self.assertTrue(resp_miss["success"])
            self.assertFalse(resp_miss["data"]["ok"])
            self.assertTrue(resp_miss["data"]["cache_only"])
            self.assertEqual(len(calls), 2)

            # 非法 field 拒绝
            resp_bad = asyncio.run(
                compat.api_translate_title({"text": "テスト", "field": "other"})
            )
            self.assertFalse(resp_bad["success"])

    def test_translate_batch_api_and_stats(self):
        from backend.api import compat

        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            return _Resp(_mymemory_body("批量译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            resp = asyncio.run(
                compat.api_translate_batch(
                    {
                        "items": [
                            {"text": "SSIS-334 テスト一", "number": "SSIS-334"},
                            {"text": "ssis_334 テスト二", "number": "ssis_334"},
                        ]
                    }
                )
            )
        self.assertTrue(resp["success"])
        results = resp["data"]["results"]
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(len(calls), 1)

        cfg_view = asyncio.run(compat.api_translate_get())
        self.assertTrue(cfg_view["success"])
        stats = cfg_view["data"]["stats"]
        self.assertIn("cache_hit_num", stats)
        self.assertIn("upstream_calls", stats)
        self.assertGreaterEqual(stats["upstream_calls"], 1)
        self.assertIn("hit_rate", stats)
        # 只读统计不含原文/番号
        self.assertNotIn("SSIS334", json.dumps(stats, ensure_ascii=False))

    def test_translate_batch_api_truncation_flag(self):
        from backend.api import compat

        items = [{"text": ""} for _ in range(101)]
        resp = asyncio.run(compat.api_translate_batch({"items": items}))
        self.assertTrue(resp["success"])
        self.assertEqual(len(resp["data"]["results"]), 100)
        self.assertTrue(resp["data"]["truncated"])
        self.assertEqual(resp["data"]["total"], 101)

        resp2 = asyncio.run(compat.api_translate_batch({"items": items[:2]}))
        self.assertTrue(resp2["success"])
        self.assertFalse(resp2["data"]["truncated"])
        self.assertEqual(resp2["data"]["total"], 2)



class FullchainCacheTests(_TranslateTestBase):
    """全链路只读补中文：共享清洗、展示 hydration 与自动入口统计。"""

    def test_shared_normalization_fixtures(self):
        from pathlib import Path
        path = Path(__file__).resolve().parents[2] / "frontend/tests/helpers/translation-source-fixtures.json"
        for raw, clean, number in json.loads(path.read_text()):
            with self.subTest(raw=raw):
                self.assertEqual(self.m.clean_source_for_translate(raw), clean)
                self.assertEqual(self.m.extract_number(raw), number)

    def test_cache_only_disabled_or_exhausted_has_no_dispatch_or_quota(self):
        self.m.cache_put_num("CACHE1", "title", self.version, "かなタイトル", "缓存中文", model_name="mymemory")
        for enabled in (False, True):
            with self.subTest(enabled=enabled), self._patch_cfg(enabled=enabled), \
                    mock.patch.object(self.m, "budget_precheck", return_value="额度已耗尽"), \
                    mock.patch.object(self.m, "_dispatch") as dispatch:
                before = self.m.stats_info()
                hit = self.m.translate_title("CACHE-1 かな新文", number="CACHE-1", cache_only=True)
                miss = self.m.translate_title("MISS-1 かなタイトル", number="MISS-1", cache_only=True)
                self.assertTrue(hit["ok"] and hit["cached"])
                self.assertFalse(miss["ok"])
                self.assertTrue(miss["cache_only"])
                self.assertEqual(miss["error"], "")
                dispatch.assert_not_called()
                self.assertEqual(self.m.stats_info().get("quota_rejected", 0), before.get("quota_rejected", 0))

    def test_cache_titles_map_one_select_current_first_and_read_only(self):
        self.m.cache_put_num("SSIS334", "title", "old|mymemory", "かな", "旧版本中文", model_name="mymemory")
        self.m.cache_put_num("SSIS334", "title", self.version, "かな", "当前中文", model_name="mymemory")
        self.m.cache_put_num("OTHER1", "title", "old|mymemory", "かな", "跨模型中文", model_name="mymemory")
        self.m.cache_put_num("SSIS334", "plot", self.version, "かな", "说明中文", model_name="mymemory")
        before = self.m.stats_info()
        with mock.patch.object(self.db, "query", wraps=self.db.query) as query, \
                mock.patch.object(self.m, "_dispatch") as dispatch:
            titles = self.m.cache_titles_map(["SSIS-334", "ssis.334", "OTHER-1", "MISSING-1", ""])
            reads = [c for c in query.call_args_list if "SELECT number_norm, translated_text" in c.args[0]]
            self.assertEqual(len(reads), 1)
            self.assertEqual(titles, {"SSIS334": "当前中文", "OTHER1": "跨模型中文"})
            dispatch.assert_not_called()
        self.assertEqual(self.m.stats_info(), before)
        self.assertTrue(all(r["hits"] == 0 for r in self.db.query("SELECT hits FROM translate")))
        with self._patch_cfg(reuse_across_models=False):
            self.assertEqual(self.m.cache_titles_map(["OTHER-1"]), {})
        with self._patch_cfg(cache_v2=False):
            self.assertEqual(self.m.cache_titles_map(["SSIS-334"]), {"SSIS334": "当前中文"})

    def test_proxy_movies_and_quick_prepared_hydrate_with_zero_dispatch(self):
        from backend.api import compat
        self.m.cache_put_num("SSIS334", "title", self.version, "かなタイトル", "缓存中文", model_name="mymemory")
        raw = {"number": "SSIS-334", "title": "かなタイトル", "origin_title": "日本語かな原名"}
        missing = {"number": "MISS-1", "title": "かな未译", "origin_title": "かな原名"}
        with mock.patch.object(self.m, "_dispatch") as dispatch, \
                mock.patch.object(self.m, "cache_titles_map", wraps=self.m.cache_titles_map) as maps:
            movies = compat._proxy_movies([raw, missing, {"title": "无番号"}], {}, {})
            self.assertEqual(maps.call_count, 1)
            self.assertEqual(movies[0]["title_zh"], "缓存中文")
            self.assertEqual(movies[0]["title_ja"], "日本語かな原名")
            self.assertEqual(movies[0]["title"], "かなタイトル")
            self.assertEqual(movies[1]["title_zh"], "かな未译")
            self.assertEqual(movies[2]["title_zh"], "无番号")
            quick = compat._quick_detail_from_raw({"cover": "local", "title_zh": "かな旧文", "title": "かな标题"}, "SSIS-334")
            only_zh = compat._quick_detail_from_raw({"cover": "local", "title_zh": "旧中文"}, "MISS-1")
            self.assertEqual(only_zh["title_zh"], "旧中文")
            self.assertEqual(quick["title_zh"], "缓存中文")
            self.assertEqual(quick["cover"], "local")
            dispatch.assert_not_called()
        self.assertEqual(raw["title"], "かなタイトル")

    def test_discover_detail_quick_routes_cached_title(self):
        from backend.api import compat
        self.m.cache_put_num("SSIS334", "title", self.version, "かな", "接口中文", model_name="mymemory")
        raw = {"number": "SSIS-334", "title": "かな标题", "origin_title": "かな原名", "magnets": []}
        client = mock.Mock()
        client.category_latest.return_value = {"movies": [raw]}
        client.detail.return_value = dict(raw)
        client.detail_quick_cache = None
        client.cache.get_stale.return_value = None
        client.cache.get.return_value = {"cover": "local", "title": "かな标题", "title_zh": "かな旧文", "number": "SSIS-334"}
        with mock.patch.dict(os.environ, {"JAVDB_RISK_TEST_MODE": "1"}), \
                mock.patch.object(compat.javdb, "get_client", return_value=client), \
                mock.patch.object(compat.pt_square, "_thumbs_load", return_value={}), \
                mock.patch.object(compat.pt_square, "_thumbs_put"), \
                mock.patch.object(compat, "_dz_states", return_value={}), \
                mock.patch.object(compat, "_remember_quick_detail", new=mock.AsyncMock()), \
                mock.patch.object(self.m, "_dispatch") as dispatch:
            discover = asyncio.run(compat.api_discover(kind="censored", page=1, year="", month="", has_magnets=0, sort="", main=[], order="", tag=[]))
            detail = asyncio.run(compat.api_detail(number="SSIS-334"))
            quick = asyncio.run(compat.api_detail_quick(number="SSIS-334"))
            self.assertEqual(discover["data"]["movies"][0]["title_zh"], "接口中文")
            self.assertEqual(detail["data"]["title_zh"], "接口中文")
            self.assertEqual(detail["data"]["title_ja"], "かな原名")
            self.assertEqual(quick["data"]["data"]["title_zh"], "接口中文")
            dispatch.assert_not_called()

    def test_title_then_batch_then_cache_only_one_upstream_stats(self):
        from backend.api import compat
        with mock.patch.object(self.m, "_open_url", return_value=_Resp(_mymemory_body("全链路中文"))) as upstream:
            before = self.m.stats_info()
            title = asyncio.run(compat.api_translate_title({"text": "SSIS-334 かな一", "number": "SSIS-334"}))
            batch = asyncio.run(compat.api_translate_batch({"items": [{"text": "ssis_334 かな二", "number": "ssis_334"}]}))
            cached = self.m.translate_title("かな三", number="SSIS-334", cache_only=True)
            self.assertEqual(title["data"]["zh"], "全链路中文")
            self.assertEqual(batch["data"]["results"][0]["zh"], "全链路中文")
            self.assertEqual(cached["zh"], "全链路中文")
            upstream.assert_called_once()
            after = self.m.stats_info()
            self.assertEqual(after.get("cache_miss", 0) - before.get("cache_miss", 0), 1)
            self.assertEqual(after.get("retranslate", 0), before.get("retranslate", 0))


    def test_batch_memo_includes_request_flags(self):
        with mock.patch.object(self.m, "_open_url", return_value=_Resp(_mymemory_body("正常译文"))) as upstream:
            res = self.m.translate_batch([
                {"text": "SSIS-334 かな一", "number": "SSIS-334", "cache_only": True},
                {"text": "ssis_334 かな二", "number": "ssis_334"},
            ])
            self.assertFalse(res[0]["ok"])
            self.assertEqual(res[0]["error"], "")
            self.assertTrue(res[1]["ok"])
            self.assertEqual(res[1]["zh"], "正常译文")
            self.assertEqual(upstream.call_count, 1)
            again = self.m.translate_batch([
                {"text": "SSIS-334 かな一", "number": "SSIS-334", "cache_only": True},
            ])
            self.assertTrue(again[0]["ok"] and again[0]["cached"])
            self.assertEqual(upstream.call_count, 1)


    def test_batch_same_flags_dedup_and_force_no_cache_isolated(self):
        items = [
            {"text": "N-1 かな一", "number": "N-1"},
            {"text": "N-1 かな二", "number": "N-1"},
            {"text": "N-1 かな三", "number": "N-1", "force": True},
            {"text": "N-1 かな四", "number": "N-1", "use_cache": False},
            {"text": "N-1 かな五", "number": "N-1", "cache_only": True},
        ]
        with mock.patch.object(self.m, "translate_title", side_effect=lambda *a, **kw: {"ok": True, "zh": str(kw), "cached": False}) as translate:
            results = self.m.translate_batch(items)
        self.assertEqual(translate.call_count, 5)
        self.assertFalse(results[1]["cached"])
        self.assertTrue(translate.call_args_list[2].kwargs["force"])
        self.assertFalse(translate.call_args_list[3].kwargs["use_cache"])
        self.assertTrue(translate.call_args_list[4].kwargs["cache_only"])

    def test_quick_memory_and_disk_hydration(self):
        from backend.api import compat
        self.m.cache_put_num("SSIS334", "title", self.version, "かな", "最新中文", model_name="mymemory")
        raw = {"number": "SSIS-334", "cover": "local", "title": "かな原文", "title_zh": "かな旧文"}
        for source in ("memory", "disk"):
            with self.subTest(source=source):
                client = mock.Mock()
                client.cache.get.return_value = None
                client.cache.get_stale.return_value = None
                if source == "memory":
                    client.detail_quick_cache.get.return_value = dict(raw)
                else:
                    client.detail_quick_cache = None
                with mock.patch.object(compat.javdb, "get_client", return_value=client), \
                        mock.patch.object(compat, "_detail_disk_get", return_value=dict(raw)), \
                        mock.patch.object(self.m, "_dispatch") as dispatch:
                    result = asyncio.run(compat.api_detail_quick(number="SSIS-334"))
                    self.assertEqual(result["data"]["data"]["title_zh"], "最新中文")
                    self.assertEqual(result["data"]["data"]["cover"], "local")
                    dispatch.assert_not_called()



if __name__ == "__main__":
    unittest.main()
