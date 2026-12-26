"""演员页：源站作品总数与热门标签数据。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import _helpers  # noqa: F401

try:
    from bs4 import BeautifulSoup
except ImportError:
    raise unittest.SkipTest('本机缺 bs4，按本轮验收要求排除 test_actor_page_total')

from backend.clients import javdb_web


def _movie_html(index: int) -> str:
    num = f"SSIS-{index:03d}"
    return f"""
      <a href="/v/vid{index:03d}">
        <div class="video-title"><strong>{num}</strong> 测试作品</div>
        <div class="tags">中字 含磁鏈 美乳</div>
        <img src="//img.example/{num}.jpg">
      </a>"""


def _actor_doc(
    movie_count: int,
    start_index: int = 1,
    total_text: str = "60 部影片",
    has_next: bool = False,
) -> BeautifulSoup:
    movies = "".join(
        _movie_html(i) for i in range(start_index, start_index + movie_count)
    )
    next_link = '<a rel="next" href="?page=2">下一页</a>' if has_next else ""
    html = f"""
    <html><body>
      <h2>三上悠亞, 另名 {total_text}</h2>
      <div class="tags">
        <a href="/actors/Av2e">全部</a>
        <a href="/actors/Av2e?t=17&sort_type=0">巨乳(207)</a>
        <a href="/actors/Av2e?t=8&sort_type=0">精選綜合(174)</a>
      </div>
      <div class="movie-list">{movies}</div>
      {next_link}
    </body></html>
    """
    return BeautifulSoup(html, "html.parser")


class ActorPageTests(unittest.TestCase):
    def test_actor_total_from_source_page(self):
        html = "<html><body><div>三上悠亜 324 部影片</div></body></html>"
        doc = BeautifulSoup(html, "html.parser")
        self.assertEqual(javdb_web._actor_total(doc), 324)

    def test_actor_total_ignores_tag_cloud(self):
        html = "<div>美少女電影(81) 偶像(76) 三上悠亜 324 部影片</div>"
        doc = BeautifulSoup(html, "html.parser")
        self.assertEqual(javdb_web._actor_total(doc), 324)

    def test_actor_total_traditional_and_missing(self):
        doc = BeautifulSoup("<div>出演過的電影（1,234）</div>", "html.parser")
        self.assertEqual(javdb_web._actor_total(doc), 1234)
        self.assertIsNone(javdb_web._actor_total(BeautifulSoup("<div>无计数</div>", "html.parser")))

    def test_actor_entity_from_source_page(self):
        html = "<h2>三上悠亜, 三上悠亞 鬼头桃菜 324 部影片</h2>"
        ent = javdb_web._actor_entity(BeautifulSoup(html, "html.parser"), "Av2e", "错名")
        self.assertEqual(ent["name"], "三上悠亜")
        self.assertEqual(ent["aliases"], ["三上悠亞", "鬼头桃菜"])
        self.assertEqual(ent["id"], "Av2e")

    def test_actor_hot_tags_from_source_tag_cloud(self):
        html = """
        <div class="tags">
          <a href="javascript:;">更多</a>
          <a href="/actors/a1">全部</a>
          <a href="/actors/a1?t=17&sort_type=0">巨乳(207)</a>
          <a href="/actors/a1?t=8&sort_type=0">精選綜合(174)</a>
          <a href="/actors/a1?t=d&sort_type=0">含磁鏈(99)</a>
        </div>
        """
        tags = javdb_web._actor_hot_tags(BeautifulSoup(html, "html.parser"))
        self.assertEqual(
            tags,
            [
                {"name": "巨乳", "count": 207, "code": "17"},
                {"name": "精選綜合", "count": 174, "code": "8"},
            ],
        )

    def test_actor_hot_tags_skips_movie_tag_blocks(self):
        html = """
        <div class="tags"><a href="/v/x">美乳</a></div>
        <div class="tags">
          <a href="/actors/a1?t=17&sort_type=0">巨乳(207)</a>
          <a href="/actors/a1?t=99&sort_type=0">无计数</a>
        </div>
        """
        tags = javdb_web._actor_hot_tags(BeautifulSoup(html, "html.parser"))
        self.assertEqual(tags, [{"name": "巨乳", "count": 207, "code": "17"}])

    def test_movie_tags_exclude_magnet_label(self):
        html = """
        <div class="movie-list">
          <a href="/v/abc123">
            <div class="video-title"><strong>SSIS-001</strong> 测试作品</div>
            <div class="tags">中字 含磁鏈 美乳</div>
            <img src="//img.example/cover.jpg">
          </a>
        </div>
        """
        rows = javdb_web._movies(BeautifulSoup(html, "html.parser"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tags"], ["中字", "美乳"])
        self.assertTrue(rows[0]["has_cnsub"])

    def test_actor_by_source_id_ignores_wrong_name_and_backfills_entity(self):
        calls = []

        def fake_doc(path, **params):
            calls.append((path, params))
            self.assertEqual(path, "/actors/Av2e")
            return _actor_doc(40, total_text="60 部影片", has_next=True)

        with patch.object(javdb_web, "_doc", side_effect=fake_doc):
            res = javdb_web.actor("完全错误的名字", page=1, limit=30, jid="Av2e")

        self.assertIsNotNone(res)
        self.assertEqual(calls[0][0], "/actors/Av2e")
        self.assertEqual(res["entity"]["id"], "Av2e")
        self.assertEqual(res["entity"]["name"], "三上悠亞")
        self.assertEqual(res["entity"]["aliases"], ["另名"])
        self.assertEqual(len(res["movies"]), 30)
        self.assertEqual(res["movies"][0]["number"], "SSIS-001")
        self.assertEqual(res["total"], 60)
        self.assertTrue(res["has_more"])
        self.assertEqual(
            res["hot_tags"][:2],
            [
                {"name": "巨乳", "count": 207, "code": "17"},
                {"name": "精選綜合", "count": 174, "code": "8"},
            ],
        )

    def test_actor_pagination_no_duplicate_or_missing_movies(self):
        pages = {
            1: _actor_doc(40, start_index=1, total_text="60 部影片", has_next=True),
            2: _actor_doc(20, start_index=41, total_text="60 部影片", has_next=False),
        }

        def fake_doc(path, **params):
            self.assertEqual(path, "/actors/Av2e")
            return pages[int(params.get("page") or 1)]

        with patch.object(javdb_web, "_doc", side_effect=fake_doc):
            first = javdb_web.actor("三上悠亞", page=1, limit=30, jid="Av2e")
            second = javdb_web.actor("三上悠亞", page=2, limit=30, jid="Av2e")

        first_nums = [m["number"] for m in first["movies"]]
        second_nums = [m["number"] for m in second["movies"]]
        self.assertTrue(first["has_more"])
        self.assertFalse(second["has_more"])
        self.assertEqual(len(first_nums), 30)
        self.assertEqual(len(second_nums), 30)
        self.assertEqual(len(set(first_nums + second_nums)), 60)
        self.assertEqual(first_nums[0], "SSIS-001")
        self.assertEqual(second_nums[-1], "SSIS-060")

    def test_actor_tag_filter_passes_source_tag_code(self):
        calls = []
        pages = {1: _actor_doc(10, start_index=1, total_text="9 部影片", has_next=False)}

        def fake_doc(path, **params):
            calls.append((path, params))
            self.assertEqual(path, "/actors/Av2e")
            return pages[int(params.get("page") or 1)]

        with patch.object(javdb_web, "_doc", side_effect=fake_doc):
            res = javdb_web.actor("错名", page=1, limit=30, tag="17", jid="Av2e")

        self.assertEqual(calls[0][1].get("t"), "17")
        self.assertEqual(calls[0][1].get("sort_type"), "0")
        self.assertEqual(len(res["movies"]), 10)
        self.assertFalse(res["has_more"])

    def test_actor_without_id_unique_name_uses_matched_id(self):
        search_doc = BeautifulSoup(
            '<div class="actors"><a href="/actors/Av2e">三上悠亞</a></div>',
            "html.parser",
        )
        calls = []

        def fake_doc(path, **params):
            calls.append((path, params))
            if path == "/search":
                return search_doc
            self.assertEqual(path, "/actors/Av2e")
            return _actor_doc(5, total_text="5 部影片", has_next=False)

        with patch.object(javdb_web, "_doc", side_effect=fake_doc):
            res = javdb_web.actor("三上悠亞", page=1, limit=30)

        self.assertIsNotNone(res)
        self.assertEqual(calls[0][0], "/search")
        self.assertEqual(calls[1][0], "/actors/Av2e")
        self.assertEqual(res["entity"]["id"], "Av2e")
        self.assertEqual(res["entity"]["name"], "三上悠亞")

    def test_actor_without_id_ambiguous_name_returns_clear_error(self):
        search_doc = BeautifulSoup(
            '<div class="actors">'
            '<a href="/actors/A1">同名演员</a>'
            '<a href="/actors/A2">同名演员</a>'
            "</div>",
            "html.parser",
        )
        calls = []

        def fake_doc(path, **params):
            calls.append((path, params))
            return search_doc

        with patch.object(javdb_web, "_doc", side_effect=fake_doc):
            res = javdb_web.actor("同名演员", page=1, limit=30)

        self.assertEqual(calls, [("/search", {"q": "同名演员", "f": "actor"})])
        self.assertEqual(res["movies"], [])
        self.assertTrue(res.get("error"))
        self.assertIn("2 位", res["error"])


if __name__ == "__main__":
    unittest.main()
