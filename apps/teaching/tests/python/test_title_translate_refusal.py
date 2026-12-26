"""标题翻译内容审核拒答识别、拦截、降级、读侧过滤与存量清理测试。

全部走本地临时 SQLite 与 mock _open_url，不发任何真实网络请求。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

import _helpers  # noqa: F401

REFUSAL_ZH = "抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译"
REFUSAL_ZH_2 = "很抱歉，我无法为您翻译该内容"
REFUSAL_EN = "I'm sorry, I can't translate this content because of policy."
REFUSAL_JA = "申し訳ありませんが、この内容は翻訳できません。"
REFUSAL_MYMEMORY = "PLEASE SELECT TWO DISTINCT LANGUAGES"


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


def _baidu_body(dst: str) -> bytes:
    return json.dumps(
        {"trans_result": [{"src": "テスト", "dst": dst}]}, ensure_ascii=False
    ).encode("utf-8")


class TitleTranslateRefusalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-translate-refusal-")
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

    def _patch_cfg(self, **overrides):
        orig = self.m.get_config

        def _cfg():
            c = orig()
            c.update(overrides)
            return c

        return mock.patch.object(self.m, "get_config", side_effect=_cfg)

    def _rows(self, sql="SELECT * FROM translate", params=()):
        return self.db.query(sql, params)

    def _insert_row(
        self,
        cache_key,
        source,
        translated,
        key_kind="src",
        number_norm="",
        field="",
        version="",
        model_name="mymemory",
    ):
        self.db.execute(
            "INSERT INTO translate(cache_key, source_text, translated_text, model_name, "
            "quality_tier, created_at, key_kind, number_norm, field, version, "
            "content_hash, src_chars, hits, last_hit_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                cache_key,
                source,
                translated,
                model_name,
                "mymemory",
                "2026-01-01 00:00:00",
                key_kind,
                number_norm,
                field,
                version,
                "",
                len(source),
                0,
                "",
            ),
        )

    # 1) 识别规则表驱动：正例命中，正常片名不误伤
    def test_refusal_reason_table_and_no_false_positives(self):
        positives = [
            REFUSAL_ZH,
            REFUSAL_ZH_2,
            "对不起，该请求包含敏感内容，无法处理",
            "您的内容违反了平台政策规定",
            "作为一个AI语言模型，我无法回答该问题",
            REFUSAL_EN,
            "I cannot assist with this request",
            "The input contains sensitive content",
            "This request violates our policy",
            REFUSAL_JA,
            "センシティブな内容はお答えできません",
            REFUSAL_MYMEMORY,
            "NO QUERY SPECIFIED",
            "INVALID SOURCE LANGUAGE",
            "QUERY LENGTH LIMIT EXCEEDED",
        ]
        for s in positives:
            with self.subTest(s=s):
                self.assertTrue(self.m._refusal_reason("src", s), s)

        normals = [
            "无法抗拒的诱惑",
            "敏感な彼女",
            "抱歉，我爱你",
            "敏感的女人",
            "我不能说的秘密",
            "翻訳",
            "この作品は翻訳されます",
            "抱歉，我不能再等你了",
            "第一次的诱惑",
            "SSIS-334 新人NO.1STYLE",
        ]
        for s in normals:
            with self.subTest(s=s):
                self.assertEqual(self.m._refusal_reason("src", s), "", s)

    def test_quota_text_still_quota_not_refusal(self):
        quota = "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY. NEXT AVAILABLE IN 10 HOURS"
        self.assertTrue(self.m._looks_like_quota_text(quota))
        self.assertEqual(self.m._refusal_reason("src", quota), "")

    def test_refusal_error_is_not_transient(self):
        err = self.m._RefusalError(self.m._REFUSAL_MSG)
        self.assertFalse(self.m._is_transient_error(err))

    # 2) LLM HTTP 200 返回拒答：判失败、不写缓存、不进负缓存
    def test_llm_http_200_refusal_not_cached(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            if "chat/completions" in req.full_url:
                return _Resp(_chat_body(REFUSAL_ZH))
            return _Resp(_mymemory_body(REFUSAL_ZH))

        cfgp = self._patch_cfg(
            provider="llm",
            base_url="http://llm.test/v1",
            model="test-model",
            api_key="k",
        )
        with cfgp, mock.patch.object(self.m, "_open_url", side_effect=fake):
            r1 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
            r2 = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")

        self.assertFalse(r1["ok"])
        self.assertEqual(r1["zh"], "")
        self.assertIn("拦截", r1["error"])
        self.assertFalse(r2["ok"])
        self.assertEqual(len(self._rows()), 0)
        # 拒答不写负缓存：第二次仍会打上游（仅做重试可能有上限；至少不是同次直接命中负缓存）
        self.assertGreaterEqual(len(calls), 2)

    # 3) LLM 拒答后换中性提示词重试成功
    def test_llm_refusal_alt_prompt_retry_success(self):
        bodies = []

        def fake(req, timeout, proxy=""):
            bodies.append(json.loads(req.data.decode("utf-8")))
            if len(bodies) == 1:
                return _Resp(_chat_body(REFUSAL_ZH))
            return _Resp(_chat_body("中性转写译文"))

        cfgp = self._patch_cfg(
            provider="llm",
            base_url="http://llm.test/v1",
            model="test-model",
            api_key="k",
        )
        with cfgp, mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")

        self.assertTrue(r["ok"], r)
        self.assertEqual(r["zh"], "中性转写译文")
        self.assertEqual(len(bodies), 2)
        self.assertIn("纯语言学转写", bodies[1]["messages"][0]["content"])
        rows = self._rows()
        self.assertEqual({r["translated_text"] for r in rows}, {"中性转写译文"})
        self.assertEqual(len(self._rows("SELECT * FROM translate WHERE key_kind='num'")), 1)

    # 3) LLM 拒答后降级到已配置的百度来源成功，且只写当前版本缓存一次
    def test_llm_refusal_falls_back_to_baidu(self):
        calls = []

        def fake(req, timeout, proxy=""):
            calls.append(req.full_url)
            if "chat/completions" in req.full_url:
                return _Resp(_chat_body(REFUSAL_ZH))
            if "baidu" in req.full_url:
                return _Resp(_baidu_body("百度译文"))
            return _Resp(_mymemory_body(REFUSAL_ZH))

        cfgp = self._patch_cfg(
            provider="llm",
            base_url="http://llm.test/v1",
            model="test-model",
            api_key="k",
            baidu_appid="aid",
            baidu_secret="sec",
            baidu_daily_limit=1000,
            llm_daily_limit=1000,
        )
        with cfgp, mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")

        self.assertTrue(r["ok"], r)
        self.assertEqual(r["zh"], "百度译文")
        self.assertTrue(any("baidu" in u for u in calls))
        num_rows = self._rows("SELECT * FROM translate WHERE key_kind='num'")
        self.assertEqual(len(num_rows), 1)
        self.assertEqual(num_rows[0]["translated_text"], "百度译文")
        self.assertEqual({r["translated_text"] for r in self._rows()}, {"百度译文"})
        self.assertEqual(self.m._provider_usage_today("llm"), 0)
        self.assertGreater(self.m._provider_usage_today("baidu"), 0)

    # 4) MyMemory responseStatus=200 但译文是拒答：不写 chunk 缓存，已有坏 chunk 读侧不命中
    def test_mymemory_refusal_not_cached_and_bad_chunk_filtered(self):
        chunk_source = "chunk|0|テスト題名"
        bad_key = hashlib.sha1(
            f"{self.m.PROMPT_VER}|mymemory|{chunk_source}".encode("utf-8")
        ).hexdigest()
        self._insert_row(bad_key, chunk_source, REFUSAL_ZH, key_kind="chunk")
        self.assertIsNone(self.m.cache_get(chunk_source, "mymemory"))

        def fake(req, timeout, proxy=""):
            return _Resp(_mymemory_body(REFUSAL_ZH))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("テスト題名", use_cache=False)
        self.assertFalse(r["ok"])
        self.assertIn("拦截", r["error"])
        chunk_rows = self._rows("SELECT * FROM translate WHERE key_kind='chunk'")
        self.assertEqual(len(chunk_rows), 1)  # 只有预置坏行，本次未新增

    # 5) 百度 trans_result 返回拒答：ok=False、不写缓存
    def test_baidu_refusal_not_cached(self):
        def fake(req, timeout, proxy=""):
            return _Resp(_baidu_body(REFUSAL_ZH))

        cfgp = self._patch_cfg(provider="baidu", baidu_appid="aid", baidu_secret="sec")
        with cfgp, mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("SSIS-334 テスト題名", number="SSIS-334")
        self.assertFalse(r["ok"])
        self.assertEqual(r["zh"], "")
        self.assertIn("拦截", r["error"])
        self.assertEqual(len(self._rows()), 0)

    # 6) 读侧过滤：num / src / any_version / map 均不返回拒答
    def test_read_side_filters_and_cross_version_bad_row_not_resurrected(self):
        current = self.version
        old = f"1|mymemory"
        src = "テスト題名"
        src_key = hashlib.sha1(
            f"{self.m.PROMPT_VER}|mymemory|{src}".encode("utf-8")
        ).hexdigest()
        self._insert_row(src_key, src, REFUSAL_ZH, key_kind="src", version=current)
        self._insert_row(
            f"num|SSIS334|title|{current}",
            src,
            REFUSAL_ZH,
            key_kind="num",
            number_norm="SSIS334",
            field="title",
            version=current,
        )
        self._insert_row(
            f"num|ZZZ999|title|{old}",
            "旧テスト",
            REFUSAL_ZH_2,
            key_kind="num",
            number_norm="ZZZ999",
            field="title",
            version=old,
        )

        self.assertIsNone(self.m.cache_get(src, "mymemory"))
        self.assertIsNone(self.m.cache_get_num("SSIS334", "title", current))
        self.assertIsNone(self.m.cache_get_num_any_version("ZZZ999", "title"))
        self.assertEqual(self.m.cache_titles_map(["SSIS-334", "ZZZ-999"]), {})

        # 跨版本坏行不得被复制到当前版本，正常上游结果可写入
        def fake(req, timeout, proxy=""):
            return _Resp(_mymemory_body("正常译文"))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.translate_title("ZZZ-999 旧テスト", number="ZZZ-999")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["zh"], "正常译文")
        rows = self._rows(
            "SELECT * FROM translate WHERE number_norm='ZZZ999' AND version=?",
            (current,),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["translated_text"], "正常译文")

    # 7) purge_refusals：只删拒答行（含 chunk），保留正常行并返回计数
    def test_purge_refusals(self):
        src_key = hashlib.sha1(
            f"{self.m.PROMPT_VER}|mymemory|正常原文".encode("utf-8")
        ).hexdigest()
        self._insert_row(src_key, "正常原文", "正常译文", key_kind="src")
        self._insert_row("bad-src-1", "テストA", REFUSAL_ZH, key_kind="src")
        self._insert_row("bad-chunk-1", "chunk|0|テストB", REFUSAL_ZH_2, key_kind="chunk")
        self._insert_row(
            "bad-num-1",
            "テストC",
            REFUSAL_EN,
            key_kind="num",
            number_norm="BAD001",
            field="title",
            version=self.version,
        )

        res = self.m.purge_refusals()
        self.assertEqual(res, {"scanned": 4, "deleted": 3})
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["translated_text"], "正常译文")
        self.assertEqual(self.m.cache_titles_map(["BAD-001"]), {})

    # 8) test_config 命中拒答返回 ok=False；translate_batch 混合条目互不串
    def test_test_config_refusal(self):
        def fake(req, timeout, proxy=""):
            if "chat/completions" in req.full_url:
                return _Resp(_chat_body(REFUSAL_ZH))
            return _Resp(_mymemory_body(REFUSAL_ZH))

        with mock.patch.object(self.m, "_open_url", side_effect=fake):
            r = self.m.test_config(
                {"provider": "llm", "base_url": "http://llm.test/v1", "model": "m", "api_key": "k"}
            )
        self.assertFalse(r["ok"])
        self.assertIn("拦截", r["error"])

    def test_translate_batch_mixed_refusal(self):
        def fake(req, timeout, proxy=""):
            if "chat/completions" in req.full_url:
                body = json.loads(req.data.decode("utf-8"))
                user = body["messages"][-1]["content"]
                if "拒答" in user:
                    return _Resp(_chat_body(REFUSAL_ZH))
                return _Resp(_chat_body("正常译文"))
            return _Resp(_mymemory_body(REFUSAL_ZH))

        cfgp = self._patch_cfg(
            provider="llm",
            base_url="http://llm.test/v1",
            model="test-model",
            api_key="k",
        )
        items = [
            {"text": "SSIS-334 拒答テスト", "number": "SSIS-334", "field": "title"},
            {"text": "SSIS-335 正常テスト", "number": "SSIS-335", "field": "title"},
        ]
        with cfgp, mock.patch.object(self.m, "_open_url", side_effect=fake):
            res = self.m.translate_batch(items)

        self.assertEqual(len(res), 2)
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["zh"], "")
        self.assertTrue(res[1]["ok"], res[1])
        self.assertEqual(res[1]["zh"], "正常译文")
        rows = self._rows()
        self.assertEqual({r["translated_text"] for r in rows}, {"正常译文"})
        self.assertEqual(len(self._rows("SELECT * FROM translate WHERE key_kind='num'")), 1)


if __name__ == "__main__":
    unittest.main()
