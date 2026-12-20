"""订阅补封面的本地缓存链路：必须复用广场/详情缓存，失败也要记住（全程 mock，不联网）。"""

import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

from backend import runtime
from backend.api import compat
from backend.clients import javdb
from backend.services import pt_square, sub_scheduler


class SubscriptionSnapshotProxyTests(unittest.TestCase):
    """订阅命中快照里的封面必须是本地代理地址，不能是裸图床 URL。"""

    def test_snapshot_wraps_raw_cover(self):
        rows = [{
            "number": "START-538",
            "title": "START-538 测试",
            "cover": "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/1start00538/1start00538pl.jpg",
        }]
        out = sub_scheduler.SubScheduler._snapshot(rows)
        self.assertEqual(len(out), 1)
        cov = out[0]["cover"]
        self.assertTrue(cov.startswith("/api/img?url="), cov)
        self.assertIn("number=START-538", cov)
        self.assertIn("slot=poster", cov)

    def test_proxy_cover_url_is_idempotent(self):
        original = "/api/img?url=https%3A%2F%2Fx.example%2Fa.jpg&number=START-538&slot=poster"
        self.assertEqual(sub_scheduler.proxy_cover_url(original, "START-538"), original)


class FakeDb:
    """只实现 fill_cover_for 用到的 kv 读写。"""

    def __init__(self, initial=None):
        self.data = dict(initial or {})

    def kv_get(self, key, default=None):
        return self.data.get(key, default)

    def kv_set(self, key, value):
        self.data[key] = value


class SubscriptionCoverUiTests(unittest.TestCase):
    def test_subscription_cover_img_is_not_lazy(self):
        """订阅卡片只有几张图，别用懒加载：嵌入式 WebView 可能不触发。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        subs = (root / "views/SubsView.vue").read_text(encoding="utf-8")
        card = subs[subs.index("<PosterCard"):]
        card = card[:card.index(">")]
        self.assertIn("coverOf(c)", card)
        self.assertNotIn("lazy", card)
        # 订阅页固定传 eager（不按序号切换），海报组件的 img 据此用 loading="eager"
        self.assertRegex(card, r"(?<!:)\beager\b")
        self.assertNotIn(":eager", card)
        poster = (root / "components/PosterCard.vue").read_text(encoding="utf-8")
        self.assertIn(":loading=\"eager ? 'eager' : 'lazy'\"", poster)


class SubscriptionCoverCacheTests(unittest.TestCase):
    def _run(self, fake_db, *, dmm=None, banned=True, detail=None):
        """在隔离的假 DB / 假站点里跑一次 fill_cover_for。"""
        with mock.patch.object(runtime, "db", fake_db), \
             mock.patch.object(pt_square, "_dmm_cover_probe", return_value=dmm) as probe, \
             mock.patch.object(javdb, "is_banned", return_value=banned), \
             mock.patch.object(javdb, "get_client") as get_client:
            client = get_client.return_value
            client.detail.return_value = {"cover": detail} if detail else {}
            result = pt_square.fill_cover_for("WANZ-698")
        return result, probe

    def test_reuses_legacy_num2thumb_dict_cache(self):
        """广场/详情写的是 num2thumb 字典；补封面必须命中它，不许再问站点。"""
        cached = "/api/img?url=https%3A%2F%2Fpics.dmm.co.jp%2Fa.jpg&number=WANZ-698&slot=poster"
        fake = FakeDb({"num2thumb": {"WANZ698": cached}})
        result, probe = self._run(fake)
        self.assertEqual(result, cached)
        probe.assert_not_called()

    def test_dmm_success_is_written_back_to_cache(self):
        """DMM 命中也要落缓存，否则每次进订阅页都重新猜一遍。"""
        fake = FakeDb()
        dmm = "https://pics.dmm.co.jp/mono/movie/adult/wanz698/wanz698pl.jpg"
        result, _ = self._run(fake, dmm=dmm)
        self.assertTrue(result.startswith("/api/img?url="))
        self.assertIn("number=WANZ-698", result)
        self.assertEqual(fake.data.get("num2thumb", {}).get("WANZ698"), result)
        # 第二次：站点不该再被调用
        result2, probe2 = self._run(fake)
        self.assertEqual(result2, result)
        probe2.assert_not_called()

    def test_javdb_result_is_proxied_and_cached(self):
        """javdb 原图地址必须包成本地 /api/img，否则浏览器直连图床 403。"""
        fake = FakeDb()
        raw = "https://c0.jdbstatic.com/covers/xx/Xx123.jpg"
        result, _ = self._run(fake, banned=False, detail=raw)
        self.assertTrue(result.startswith("/api/img?url="), result)
        self.assertNotEqual(result, raw)
        self.assertEqual(fake.data.get("num2thumb", {}).get("WANZ698"), result)

    def test_failure_is_remembered(self):
        """补不到的番号要记失败，否则每次刷新都重新打站点。"""
        fake = FakeDb()
        first, _ = self._run(fake, banned=True)
        self.assertEqual(first, "")
        self.assertTrue(fake.data.get("num2thumb_fail"), "失败必须落盘")
        # 第二次即使站点恢复可用，也不该立刻重试
        second, probe2 = self._run(fake, dmm="https://pics.dmm.co.jp/x.jpg", banned=False)
        self.assertEqual(second, "")
        probe2.assert_not_called()

    def test_non_number_keyword_is_skipped(self):
        """整句标题不是番号，不能拿去猜 DMM / 查 javdb。"""
        fake = FakeDb()
        with mock.patch.object(runtime, "db", fake), \
             mock.patch.object(pt_square, "_dmm_cover_probe") as probe:
            result = pt_square.fill_cover_for("Taboo I 1980 1080p BluRay DTS x264-HDS")
        self.assertEqual(result, "")
        probe.assert_not_called()


class PosterUrlCacheFirstTests(unittest.TestCase):
    """列表页拿到封面地址时，必须先用本地缓存覆盖源站地址。"""

    def test_proxy_images_prefers_cached_cover(self):
        cached = "/api/img?url=https%3A%2F%2Fcached.example%2Fa.jpg&number=WANZ-698&slot=poster"
        fresh = "https://fresh.example/b.jpg"
        movie = {"number": "WANZ-698", "cover_url": fresh, "thumb_url": fresh}
        out = compat._proxy_images(movie, {"WANZ698": cached})
        self.assertEqual(out["cover"], cached)
        self.assertEqual(out["thumb"], cached)

    def test_proxy_images_falls_back_to_upstream(self):
        fresh = "https://fresh.example/b.jpg"
        out = compat._proxy_images({"number": "WANZ-698", "cover_url": fresh}, {})
        self.assertTrue(out["cover"].startswith("/api/img?url="))
        self.assertIn("fresh.example", out["cover"])

    def test_proxy_images_uses_cache_even_if_upstream_has_no_cover(self):
        cached = "/api/img?url=https%3A%2F%2Fcached.example%2Fa.jpg&number=WANZ-698&slot=poster"
        out = compat._proxy_images({"number": "WANZ-698", "cover_url": ""}, {"WANZ698": cached})
        self.assertEqual(out["cover"], cached)


class AvatarCacheFirstTests(unittest.TestCase):
    """演员头像地址也要先读本地缓存，和海报同一份 num2thumb 字典。"""

    def test_proxy_images_uses_cached_avatar(self):
        cached = "/api/img?url=https%3A%2F%2Fcached.example%2Fa.jpg&number=actor%3A%E6%BC%94%E5%91%98A&slot=avatar"
        movie = {"number": "WANZ-698", "actors": [{"name": "演员A", "avatar_url": "https://fresh.example/a.jpg"}]}
        out = compat._proxy_images(movie, {"ACTOR演员A": cached})
        self.assertEqual(out["actors"][0]["avatar_url"], cached)

    def test_avatar_url_wraps_and_registers_write(self):
        cache = {}
        writes = {}
        url = compat._avatar_url("演员A", "https://fresh.example/a.jpg", cache, writes)
        self.assertTrue(url.startswith("/api/img?url="))
        self.assertIn("slot=avatar", url)
        self.assertEqual(cache.get("ACTOR演员A"), url)
        self.assertEqual(writes.get("ACTOR演员A"), url)

    def test_avatar_url_prefers_cache(self):
        cached = "/api/img?url=https%3A%2F%2Fcached.example%2Fa.jpg&slot=avatar"
        url = compat._avatar_url("演员A", "https://fresh.example/a.jpg", {"ACTOR演员A": cached})
        self.assertEqual(url, cached)


if __name__ == "__main__":
    unittest.main()
