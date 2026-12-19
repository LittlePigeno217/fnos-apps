"""演员页：源站作品总数与热门标签数据。"""

from __future__ import annotations

import unittest

import _helpers  # noqa: F401

from bs4 import BeautifulSoup

from backend.clients import javdb_web


class ActorPageTests(unittest.TestCase):
    def test_actor_total_from_source_page(self):
        html = "<html><body><div>出演过的电影 ( 128 )</div></body></html>"
        doc = BeautifulSoup(html, "html.parser")
        self.assertEqual(javdb_web._actor_total(doc), 128)

    def test_actor_total_traditional_and_missing(self):
        doc = BeautifulSoup("<div>出演過的電影（1,234）</div>", "html.parser")
        self.assertEqual(javdb_web._actor_total(doc), 1234)
        self.assertIsNone(javdb_web._actor_total(BeautifulSoup("<div>无计数</div>", "html.parser")))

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


if __name__ == "__main__":
    unittest.main()
