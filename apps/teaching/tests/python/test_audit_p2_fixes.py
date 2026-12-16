"""审计 P2 低风险修复回归：站点串号、刮削源白名单、热更缓存 stale 标记。

所有凭据均为虚构测试值，不涉及真实 token/password/cookie。
"""

import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import config_store
import hotfix


class SiteCredentialIsolationTests(unittest.TestCase):
    """P2-5：空/非法/重复 id 自动生成的站点不得继承旧站点凭据。"""

    def test_auto_id_does_not_inherit_previous_credentials(self):
        prev = [{
            "id": "mteam-1", "type": "mteam", "name": "old",
            "apiKey": config_store.crypto.encrypt_value("prev-key-placeholder"),
            "cookie": config_store.crypto.encrypt_value("prev-cookie-placeholder"),
        }]
        # 第一个站点没有 id → 生成 mteam-1，恰好撞上旧站点 id；不得继承其凭据
        raw = [{"type": "mteam", "name": "new"}]
        out = config_store.normalize_sites(raw, prev)
        self.assertEqual(out[0]["id"], "mteam-1")
        self.assertEqual(out[0]["apiKey"], "")
        self.assertEqual(out[0]["cookie"], "")

    def test_explicit_id_still_inherits_previous_credentials(self):
        prev = [{
            "id": "my-site", "type": "rousi", "name": "old",
            "cookie": config_store.crypto.encrypt_value("prev-cookie-placeholder"),
        }]
        # 用户显式填了合法 id → 行为不变，仍继承旧凭据
        raw = [{"id": "my-site", "type": "rousi", "name": "same"}]
        out = config_store.normalize_sites(raw, prev)
        self.assertEqual(out[0]["id"], "my-site")
        self.assertEqual(
            config_store.crypto.decrypt_value(out[0]["cookie"]),
            "prev-cookie-placeholder",
        )

    def test_auto_id_returns_flag(self):
        used = set()
        sid, auto = config_store._site_id("", "mteam", 0, used)
        self.assertEqual(sid, "mteam-1")
        self.assertTrue(auto)
        sid2, auto2 = config_store._site_id("good-id", "mteam", 1, used)
        self.assertEqual(sid2, "good-id")
        self.assertFalse(auto2)


class ScrapeSourceWhitelistTests(unittest.TestCase):
    """P2-8：白名单与实际支持的刮削源对齐。"""

    def test_all_supported_sources_accepted(self):
        # SOURCE_MODULES 的键 + 历史兼容 jav321
        wanted = ["javbus", "javdb", "avsox", "avmoo", "fc2", "dmm", "jav321"]
        out = config_store.normalize_scrape_sources(wanted)
        self.assertEqual(out, wanted)

    def test_unknown_source_ignored(self):
        out = config_store.normalize_scrape_sources(["javbus", "not-a-real-source"])
        self.assertEqual(out, ["javbus"])


class HotfixStaleCacheTests(TempDirMixin):
    """P2-10(a)：缓存兜底结果带 stale 标记。"""

    def test_cached_fallback_marked_stale(self):
        from unittest import mock

        good = {"current_version": "1.0.0", "remote_version": "1.0.1"}
        calls = []

        def fake(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return good
            raise RuntimeError("net down")

        hotfix._check_cache.clear()
        with mock.patch.object(hotfix, "_check_hotfix_uncached", side_effect=fake), \
                mock.patch.object(hotfix, "CHECK_CACHE_TTL", 0):
            hotfix.check_hotfix("app", "data", "tok", use_cache=True)  # 成功，写入缓存
            result = hotfix.check_hotfix("app", "data", "tok", use_cache=True)  # 过期→失败→stale
        self.assertTrue(result.get("stale"))
        self.assertEqual(result["current_version"], "1.0.0")
        # 缓存中的原结果未被污染
        cached_val = next(iter(hotfix._check_cache.values()))[1]
        self.assertNotIn("stale", cached_val)


if __name__ == "__main__":
    unittest.main()
