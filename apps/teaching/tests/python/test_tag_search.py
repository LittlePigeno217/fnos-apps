"""按类别标签搜影片：标签 id 校验、清单兜底、抓取参数构造（全程 mock，不联网）。"""

import sys
import types
import unittest
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

# 本地测试机没装 bs4；这里只测纯逻辑，注入最小桩即可
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import backend.clients.javdb as javdb
import backend.clients.javdb_web as javdb_web


class TagIdValidationTests(unittest.TestCase):
    def test_valid_ids(self):
        for value, expect in [
            ("c2:158", ("c2", "158")),
            ("c10:1", ("c10", "1")),
            (" c5:61 ", ("c5", "61")),
        ]:
            self.assertEqual(javdb_web._parse_tag_id(value), expect)

    def test_invalid_ids_rejected(self):
        for bad in ["", "158", "c2", "c2:", ":158", "c2:abc", "c2:158:9", "javascript:1", "../../etc", "C2:158", "c999:158", "c2:123456789"]:
            self.assertIsNone(javdb_web._parse_tag_id(bad), bad)

    def test_tag_search_rejects_bad_id_before_network(self):
        with mock.patch.object(javdb_web, "_doc") as doc:
            self.assertIsNone(javdb_web.tag_search("bad-id"))
            doc.assert_not_called()

    def test_tag_search_builds_params(self):
        soup = object()
        with mock.patch.object(javdb_web, "_doc", return_value=soup) as doc, \
             mock.patch.object(javdb_web, "_movies", return_value=[{"number": "ABP-001"}]) as movies:
            data = javdb_web.tag_search("c2:158", page=2)
        doc.assert_called_once_with("/tags", c2=158, page=2)
        movies.assert_called_once_with(soup)
        self.assertEqual(data["movies"][0]["number"], "ABP-001")
        self.assertEqual(data["tag"], "c2:158")
        self.assertEqual(data["page"], 2)

    def test_tag_search_page1_omits_page_param(self):
        with mock.patch.object(javdb_web, "_doc", return_value=object()) as doc, \
             mock.patch.object(javdb_web, "_movies", return_value=[{"number": "X"}]):
            javdb_web.tag_search("c3:106", page=1)
        doc.assert_called_once_with("/tags", c3=106)

    def test_tag_search_kind_selects_category_path(self):
        for kind, expect_path, expect_kind in [
            ("censored", "/tags", "censored"),
            ("uncensored", "/tags/uncensored", "uncensored"),
            ("fc2", "/tags/fc2", "fc2"),
            ("western", "/tags/western", "western"),
            ("bogus", "/tags", "censored"),
        ]:
            with mock.patch.object(javdb_web, "_doc", return_value=object()) as doc, \
                 mock.patch.object(javdb_web, "_movies", return_value=[{"number": "X"}]):
                data = javdb_web.tag_search("c2:158", page=1, kind=kind)
            doc.assert_called_once_with(expect_path, c2=158)
            self.assertEqual(data["kind"], expect_kind)

    def test_tag_search_no_movies_returns_none(self):
        with mock.patch.object(javdb_web, "_doc", return_value=object()), \
             mock.patch.object(javdb_web, "_movies", return_value=[]):
            self.assertIsNone(javdb_web.tag_search("c2:158"))


class TagListTests(unittest.TestCase):
    def test_fallback_is_builtin_when_web_fails(self):
        with mock.patch.object(javdb_web, "_doc", side_effect=RuntimeError("need login")):
            data = javdb_web.tag_list()
        self.assertEqual(data["source"], "builtin")
        self.assertTrue(data["tags"])
        self.assertTrue(all("id" in t and "name" in t for t in data["tags"]))

    def test_fallback_ids_are_parseable(self):
        for t in javdb_web._HOT_TAGS:
            self.assertIsNotNone(javdb_web._parse_tag_id(t["id"]), t)

    def test_tag_list_keeps_only_theme_groups(self):
        """c1~c9 题材保留，c10 功能筛选 / c11 年份排除。"""
        # 新实现遍历 dt.tag-category > strong(分组名) + a[href^="/tags?"]，
        # 用最小节点桩模拟（不依赖 bs4 真实解析）
        class _A:
            def __init__(self, href, text):
                self._href, self._text = href, text

            def get(self, key):
                return self._href if key == "href" else ""

            def get_text(self, *a, **k):
                return self._text

        class _Dt:
            def __init__(self, group, links):
                self._group, self._links = group, links

            def find(self, tag):
                return _A("", self._group)

            def select(self, sel):
                return self._links

        theme_dt = _Dt("主題", [
            _A("/tags?c1=107", "戀腿癖"),
            _A("/tags?c2=158", "女教師"),
            _A("/tags?c10=1", "含磁鏈"),
            _A("/tags?c11=2026", "2026"),
        ])
        soup = types.SimpleNamespace(select=lambda sel: [theme_dt] if "tag-category" in sel else [])
        with mock.patch.object(javdb_web, "_doc", return_value=soup):
            data = javdb_web.tag_list()
        ids = [t["id"] for t in data["tags"]]
        self.assertEqual(data["source"], "web")
        self.assertIn("c1:107", ids)
        self.assertIn("c2:158", ids)
        self.assertNotIn("c10:1", ids)
        self.assertNotIn("c11:2026", ids)


class ClientWrapperTests(_helpers.TempDirMixin):
    def test_tag_list_falls_back_even_when_web_disabled(self):
        c = javdb.JavDBClient()
        with mock.patch.object(c, "_try_web", return_value=False):
            data = c.tag_list()
        self.assertTrue(data.get("available"))
        self.assertEqual(len(data.get("tags", [])), 346)
        self.assertEqual(data.get("source"), "cli-snapshot")

    def test_tag_search_rejects_bad_id(self):
        c = javdb.JavDBClient()
        self.assertIsNone(c.tag_search("not:a:valid:id"))

    def test_tag_search_kind_separates_cache(self):
        c = javdb.JavDBClient()
        a = {"movies": [{"number": "A-001"}], "tag": "c2:158", "kind": "censored"}
        b = {"movies": [{"number": "B-001"}], "tag": "c2:158", "kind": "uncensored"}
        with mock.patch.object(c, "_try_web", return_value=True), \
             mock.patch.object(javdb_web, "tag_search", side_effect=[a, b]) as ts:
            r1 = c.tag_search("c2:158", 1, "censored")
            r2 = c.tag_search("c2:158", 1, "uncensored")
            r3 = c.tag_search("c2:158", 1, "censored")
            self.assertEqual(ts.call_count, 2)
        self.assertEqual(r1["movies"][0]["number"], "A-001")
        self.assertEqual(r2["movies"][0]["number"], "B-001")
        self.assertEqual(r3["movies"][0]["number"], "A-001")

    def test_tag_search_uses_web_when_available(self):
        c = javdb.JavDBClient()
        payload = {"movies": [{"number": "ABP-001"}], "tag": "c2:158"}
        with mock.patch.object(c, "_try_web", return_value=True), \
             mock.patch.object(javdb_web, "tag_search", return_value=payload):
            data = c.tag_search("c2:158")
        self.assertEqual(data["movies"][0]["number"], "ABP-001")


if __name__ == "__main__":
    unittest.main()


class DetailTagsTests(unittest.TestCase):
    """详情页题材标签：从「類別」行取名字 + 官网 id，跳过功能/年份标签。"""

    def test_detail_tags_keep_id_and_skip_duplicates(self):
        class Node:
            def __init__(self, text="", href="", children=None):
                self._text = text
                self.href = href
                self.children = children or []

            def get_text(self, sep=" ", strip=True):
                return self._text

            def get(self, key, default=""):
                return self.href if key == "href" else default

            def select(self, sel):
                return self.children

            def select_one(self, sel):
                return None

        class Row(Node):
            def __init__(self, label, links):
                super().__init__(children=links)
                self.label = label

            def select_one(self, sel):
                return Node(self.label) if "strong" in sel else None

        rows = [
            Row("类别：", [
                Node("美少女", "/tags?c1=107"),
                Node("美少女", "/tags?c1=107"),
                Node("女教師", "/tags?c2=158"),
            ]),
            Row("日期：", [Node("2026-12-15", "/tags?c11=2026")]),
        ]
        soup = Node(children=rows)
        tags = javdb_web._detail_tags(soup)
        self.assertEqual(tags, [
            {"id": "c1:107", "name": "美少女"},
            {"id": "c2:158", "name": "女教師"},
        ])

    def test_normalizer_passes_tags_through(self):
        client = javdb.JavDBClient.__new__(javdb.JavDBClient)
        out = client._normalize_web_detail({
            "number": "ABC-123",
            "tags": [{"id": "c2:158", "name": "女教師"}],
        })
        self.assertEqual(out["tags"], [{"id": "c2:158", "name": "女教師"}])
