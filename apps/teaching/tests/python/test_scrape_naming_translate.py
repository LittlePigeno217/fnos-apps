"""刮削命名方案、翻译联动与配置归一化的单元测试。"""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import _helpers  # noqa: F401  （统一 sys.path / 测试环境）

# 本地测试机没装 bs4；这里只测纯逻辑，注入最小桩即可（test_scrape_host_path 等模块同理）
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

from backend.services import scrape, title_translate
from backend import scrapers as scrapers_pkg


class NamingTemplateTests(unittest.TestCase):
    """自定义模板：占位符、番号前缀、截断、非法字符、演员模式。"""

    def _movie(self, **kw):
        m = {
            "code": "SSIS-334",
            "title": "SSIS-334 新人No.1 STYLE",
            "release_date": "2023-05-12",
            "actors": ["三上悠亚"],
            "tags": ["单体", "女优", "高清", "忽略的第四个"],
        }
        m.update(kw)
        return m

    def test_default_template_zh_title_appends_prefixed_code_once(self):
        conf = scrape.default_conf()
        out = scrape.render_naming_template(
            "{code} {title}", "SSIS-334", self._movie(), conf,
            title_zh="SSIS-334 新人出道作品",
        )
        self.assertEqual(out, "SSIS-334 新人出道作品")

    def test_title_zh_fallback_to_original_when_translation_missing(self):
        conf = scrape.default_conf()
        out = scrape.render_naming_template(
            "{code} {title}", "SSIS-334", self._movie(), conf, title_zh="",
        )
        self.assertEqual(out, "SSIS-334 新人No.1 STYLE")

    def test_title_falls_back_to_original_when_zh_disabled(self):
        conf = scrape.default_conf()
        conf["folder_title_zh"] = False
        out = scrape.render_naming_template(
            "{code} {title}", "SSIS-334", self._movie(), conf,
            title_zh="新人出道作品",
        )
        self.assertEqual(out, "SSIS-334 新人No.1 STYLE")

    def test_code_is_auto_prefixed_and_deduplicated(self):
        conf = scrape.default_conf()
        out = scrape.render_naming_template(
            "{title} {code} {year}", "SSIS-334", self._movie(), conf,
            title_zh="新人出道作品",
        )
        self.assertTrue(out.startswith("SSIS-334 "), out)
        self.assertEqual(out.count("SSIS-334"), 1)
        self.assertIn("新人出道作品", out)
        self.assertIn("2023", out)

    def test_code_only_template(self):
        conf = scrape.default_conf()
        out = scrape.render_naming_template("{code}", "SSIS-334", self._movie(), conf)
        self.assertEqual(out, "SSIS-334")

    def test_actor_first_and_all_modes(self):
        conf = scrape.default_conf()
        movie = self._movie(actors=["演员甲", "演员乙", "演员丙"])
        conf["folder_actor_mode"] = "first"
        out_first = scrape.render_naming_template(
            "{code} {title} {actor}", "IPX-123", movie, conf, title_zh="中文片名",
        )
        self.assertEqual(out_first, "IPX-123 中文片名 演员甲")
        conf["folder_actor_mode"] = "all"
        out_all = scrape.render_naming_template(
            "{code} {title} {actor}", "IPX-123", movie, conf, title_zh="中文片名",
        )
        self.assertEqual(out_all, "IPX-123 中文片名 演员甲 演员乙 演员丙")

    def test_actor_all_caps_at_seven(self):
        conf = scrape.default_conf()
        conf["folder_actor_mode"] = "all"
        movie = self._movie(actors=[f"演员{i}" for i in range(10)])
        out = scrape.render_naming_template("{code} {actor}", "ABC-001", movie, conf)
        self.assertEqual(out.count("演员"), 7)

    def test_dict_actors_and_tags_supported(self):
        conf = scrape.default_conf()
        movie = self._movie(
            actors=[{"name": "三上悠亚"}, {"name": "三上悠亚"}, {"name": "演员乙"}],
            tags=[{"name": "单体"}, "高清"],
        )
        out = scrape.render_naming_template(
            "{code} {title} {actor} {tags}", "SSIS-334", movie, conf,
            title_zh="中文片名",
        )
        self.assertEqual(out, "SSIS-334 中文片名 三上悠亚 单体 高清")

    def test_no_actor_and_empty_title_falls_back_to_code(self):
        conf = scrape.default_conf()
        movie = self._movie(title="SSIS-334", actors=[])
        out = scrape.render_naming_template("{code} {title} {actor}", "SSIS-334", movie, conf)
        self.assertEqual(out, "SSIS-334")

    def test_illegal_chars_and_slashes_are_cleaned(self):
        conf = scrape.default_conf()
        movie = self._movie(title="SSIS-334 危险/路径:名字*?\"<>|")
        out = scrape.render_naming_template(
            "{code} {title}", "SSIS-334", movie, conf, title_zh="危险/路径:名字*?\"<>|",
        )
        for ch in '\\/:*?"<>|':
            self.assertNotIn(ch, out)
        self.assertTrue(out.startswith("SSIS-334 "))

    def test_long_title_truncated_within_200_bytes_and_keeps_code(self):
        conf = scrape.default_conf()
        long_zh = "超长片名" * 40
        movie = self._movie(title="SSIS-334 " + long_zh)
        out = scrape.render_naming_template(
            "{code} {title}", "SSIS-334", movie, conf, title_zh=long_zh,
        )
        self.assertLessEqual(len(out.encode("utf-8")), 200)
        self.assertTrue(out.startswith("SSIS-334 "))
        out.encode("utf-8").decode("utf-8")  # 不切断多字节字符

    def test_unknown_placeholder_dropped(self):
        conf = scrape.default_conf()
        out = scrape.render_naming_template(
            "{code} {unknown} {title}", "SSIS-334", self._movie(), conf,
            title_zh="中文片名",
        )
        self.assertEqual(out, "SSIS-334 中文片名")


class MultiLevelNamingTests(unittest.TestCase):
    """模板用 / 分多级目录：逐段清洗截断、番号补位、安全不逃逸。"""

    def _movie(self, **kw):
        m = {
            "code": "SSIS-334",
            "title": "SSIS-334 新人No.1 STYLE",
            "release_date": "2023-05-12",
            "actors": ["三上悠亚"],
            "tags": ["单体"],
        }
        m.update(kw)
        return m

    def test_actor_then_code_title(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "template"
        conf["naming_template"] = "{actor}/{code} {title}"
        folder = scrape.folder_name(
            "SSIS-334", self._movie(), conf, title_zh="新人出道作品",
        )
        self.assertEqual(folder, "三上悠亚/SSIS-334 新人出道作品")
        self.assertEqual(
            scrape.video_stem("SSIS-334", self._movie(), conf, "新人出道作品"),
            "SSIS-334 新人出道作品",
        )

    def test_year_then_code(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "template"
        conf["naming_template"] = "{year}/{code}"
        movie = self._movie()
        self.assertEqual(
            scrape.folder_name("SSIS-334", movie, conf), "2023/SSIS-334",
        )
        self.assertEqual(
            scrape.video_stem("SSIS-334", movie, conf), "SSIS-334",
        )

    def test_last_segment_gets_code_prefix_once(self):
        conf = scrape.default_conf()
        movie = self._movie()
        conf["naming_template"] = "{actor}/{title} {year}"
        self.assertEqual(
            scrape.render_naming_template(
                conf["naming_template"], "SSIS-334", movie, conf,
                title_zh="新人出道作品",
            ),
            "三上悠亚/SSIS-334 新人出道作品 2023",
        )
        conf["naming_template"] = "{actor}/{title} {code}"
        out = scrape.render_naming_template(
            conf["naming_template"], "SSIS-334", movie, conf, title_zh="新人出道作品",
        )
        self.assertEqual(out, "三上悠亚/SSIS-334 新人出道作品")
        self.assertEqual(out.count("SSIS-334"), 1)

    def test_single_level_template_unchanged(self):
        conf = scrape.default_conf()
        conf["naming_template"] = "{code} {title}"
        out = scrape.render_naming_template(
            conf["naming_template"], "SSIS-334", self._movie(), conf,
            title_zh="新人出道作品",
        )
        self.assertEqual(out, "SSIS-334 新人出道作品")
        self.assertNotIn("/", out)

    def test_each_segment_cleaned_and_truncated_independently(self):
        conf = scrape.default_conf()
        conf["naming_template"] = "{actor}/{code} {title}"
        long_actor = "演员" * 60  # 360 字节，应独自截断到 200 内
        long_title = "片名" * 80  # 480 字节
        movie = self._movie(
            actors=[long_actor], title="SSIS-334 " + long_title,
        )
        out = scrape.render_naming_template(
            conf["naming_template"], "SSIS-334", movie, conf,
            title_zh=long_title,
        )
        parts = out.split("/")
        self.assertEqual(len(parts), 2)
        for seg in parts:
            self.assertLessEqual(len(seg.encode("utf-8")), 200, seg)
            seg.encode("utf-8").decode("utf-8")
        self.assertTrue(parts[1].startswith("SSIS-334 "))
        # 第一段被截断后不应把第二段挤没
        self.assertTrue(parts[0])

    def test_each_segment_illegal_chars_cleaned(self):
        conf = scrape.default_conf()
        conf["naming_template"] = "{actor}/{code} {title}"
        movie = self._movie(actors=['演员:A/B*?"<>|'])
        out = scrape.render_naming_template(
            conf["naming_template"], "SSIS-334", movie, conf,
            title_zh='片名:C/D*?"<>|',
        )
        parts = out.split("/")
        self.assertEqual(len(parts), 2)
        for seg in parts:
            for ch in '\\:*?"<>|':
                self.assertNotIn(ch, seg)

    def test_unsafe_segments_filtered_and_path_stays_inside_archive(self):
        conf = scrape.default_conf()
        movie = self._movie()
        cases = {
            "../{code}": "SSIS-334",
            "../../{code}": "SSIS-334",
            "/{code}": "SSIS-334",
            "/etc/{code}": "etc/SSIS-334",
            "{actor}/../{code}": "三上悠亚/SSIS-334",  # .. 段被过滤
            "///": "SSIS-334",
        }
        for tpl, expected in cases.items():
            out = scrape.render_naming_template(tpl, "SSIS-334", movie, conf)
            self.assertEqual(out, expected, tpl)
            self.assertNotIn("..", out.split("/"), tpl)
            self.assertFalse(out.startswith("/"), tpl)

        # 标题/演员里带路径字符也会被清洗成单段，不会多出目录层级
        evil = self._movie(actors=["../坏人"], title="SSIS-334 ../危险/路径")
        out = scrape.render_naming_template(
            "{actor}/{code} {title}", "SSIS-334", evil, conf,
            title_zh="../危险/路径",
        )
        self.assertTrue(all(p and p not in (".", "..") for p in out.split("/")), out)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "archive"
            root.mkdir()
            conf2 = dict(conf, archive_dir=str(root), sidecar_dir="")
            work_dir, _ = scrape._resolve_archive_paths(conf2, out, "SSIS-334")
            self.assertEqual(
                work_dir.resolve().relative_to(root.resolve()).as_posix(),
                out,
            )

    def test_empty_first_segment_skipped(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "template"
        conf["naming_template"] = "{actor}/{code} {title}"
        movie = self._movie(actors=[])
        out = scrape.render_naming_template(
            "{actor}/{code} {title}", "SSIS-334", movie, conf,
            title_zh="新人出道作品",
        )
        self.assertEqual(out, "SSIS-334 新人出道作品")
        self.assertEqual(scrape.video_stem("SSIS-334", movie, conf, "新人出道作品"),
                         "SSIS-334 新人出道作品")


class ArchivePathResolveTests(unittest.TestCase):
    """多级目录落盘、防重复归档与 sidecar 镜像路径。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.archive = self.root / "archive"
        self.sidecar = self.root / "sidecar"
        self.archive.mkdir()
        self.conf = scrape.default_conf()
        self.conf.update({
            "archive": True,
            "archive_dir": str(self.archive),
            "sidecar_dir": str(self.sidecar),
            "folder_naming": "template",
            "naming_template": "{actor}/{code} {title}",
        })
        self.movie = {
            "code": "SSIS-334",
            "title": "SSIS-334 新人No.1 STYLE",
            "actors": ["三上悠亚"],
        }

    def test_nested_paths_and_sidecar_mirror(self):
        folder = scrape.folder_name(
            "SSIS-334", self.movie, self.conf, title_zh="新人出道作品",
        )
        work, side = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        self.assertEqual(work, self.archive / "三上悠亚" / "SSIS-334 新人出道作品")
        self.assertEqual(
            side, self.sidecar / "三上悠亚" / "SSIS-334 新人出道作品",
        )

    def test_repeat_same_template_reuses_same_dir(self):
        folder = scrape.folder_name(
            "SSIS-334", self.movie, self.conf, title_zh="新人出道作品",
        )
        work, _ = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        work.mkdir(parents=True)
        work2, side2 = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        self.assertEqual(work2, work)
        self.assertEqual(side2, self.sidecar / "三上悠亚" / "SSIS-334 新人出道作品")
        self.assertEqual(
            [p for p in self.archive.rglob("*") if p.is_dir() and p.name.startswith("SSIS-334")],
            [work],
        )

    def test_reuses_existing_top_level_dir_after_template_change(self):
        old = self.archive / "SSIS-334 旧目录"
        old.mkdir()
        folder = scrape.folder_name(
            "SSIS-334", self.movie, self.conf, title_zh="新人出道作品",
        )
        work, side = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        self.assertEqual(work, old)
        self.assertEqual(side, self.sidecar / "SSIS-334 旧目录")

    def test_reuses_existing_nested_dir_after_template_change(self):
        old = self.archive / "旧演员" / "SSIS-334 旧目录"
        old.mkdir(parents=True)
        self.conf["naming_template"] = "{actor}/{code} {title}"
        self.conf["actors"] = ["新演员"]
        self.movie["actors"] = ["新演员"]
        folder = scrape.folder_name(
            "SSIS-334", self.movie, self.conf, title_zh="新片名",
        )
        work, side = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        self.assertEqual(work, old)
        self.assertEqual(side, self.sidecar / "旧演员" / "SSIS-334 旧目录")

    def test_similar_code_dir_not_reused(self):
        other = self.archive / "SSIS-3345"
        other.mkdir()
        folder = "三上悠亚/SSIS-334 新人出道作品"
        work, side = scrape._resolve_archive_paths(self.conf, folder, "SSIS-334")
        self.assertEqual(work, self.archive / "三上悠亚" / "SSIS-334 新人出道作品")
        self.assertEqual(side, self.sidecar / "三上悠亚" / "SSIS-334 新人出道作品")

    def test_no_sidecar_when_root_empty(self):
        conf = dict(self.conf, sidecar_dir="  ")
        folder = "三上悠亚/SSIS-334 新人出道作品"
        work, side = scrape._resolve_archive_paths(conf, folder, "SSIS-334")
        self.assertEqual(work, self.archive / "三上悠亚" / "SSIS-334 新人出道作品")
        self.assertIsNone(side)


class LegacyFolderNamingTests(unittest.TestCase):
    """旧版 5 个 folder_naming 值必须保持原行为（防重复归档）。"""

    def _movie(self):
        return {
            "code": "SSIS-334",
            "title": "SSIS-334 日文原名",
            "actors": ["三上悠亚", "演员乙"],
        }

    def test_five_legacy_modes_unchanged(self):
        movie = self._movie()
        cases = {
            "code": "SSIS-334",
            "code_title": "SSIS-334 中文片名",
            "code_actor": "SSIS-334 三上悠亚",
            "code_title_actor": "SSIS-334 中文片名 三上悠亚",
            "actor": "三上悠亚",
        }
        for mode, expected in cases.items():
            conf = scrape.default_conf()
            conf["folder_naming"] = mode
            self.assertEqual(
                scrape.folder_name("SSIS-334", movie, conf, title_zh="中文片名"),
                expected,
                mode,
            )

    def test_legacy_actor_mode_all(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "actor"
        conf["folder_actor_mode"] = "all"
        self.assertEqual(
            scrape.folder_name("SSIS-334", self._movie(), conf), "三上悠亚 演员乙",
        )

    def test_legacy_uses_original_title_when_zh_off(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "code_title"
        conf["folder_title_zh"] = False
        movie = self._movie()
        movie["title"] = "日文原名"
        self.assertEqual(
            scrape.folder_name("SSIS-334", movie, conf, title_zh="中文片名"),
            "SSIS-334 日文原名",
        )

    def test_video_stem_legacy_is_code_only(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "code_title"
        self.assertEqual(
            scrape.video_stem("SSIS-334", self._movie(), conf, "中文片名"), "SSIS-334",
        )

    def test_video_stem_template_matches_folder_name(self):
        conf = scrape.default_conf()
        conf["folder_naming"] = "template"
        conf["naming_template"] = "{code} {title}"
        movie = self._movie()
        self.assertEqual(
            scrape.video_stem("SSIS-334", movie, conf, "中文片名"),
            scrape.folder_name("SSIS-334", movie, conf, "中文片名"),
        )


class ScrapeTranslateTests(unittest.TestCase):
    """刮削翻译联动：剥番号、未就绪不调用、关闭不翻、失败回退。"""

    def setUp(self):
        self.scraper = scrape.Scraper()
        self.conf = scrape.default_conf()

    def test_disabled_returns_empty_without_calls(self):
        conf = dict(self.conf, translate=False)
        with mock.patch.object(title_translate, "ready_info") as ri, \
                mock.patch.object(title_translate, "translate_title") as tt:
            self.assertEqual(self.scraper._translate({"title": "SSIS-334 片名"}, conf, "SSIS-334"), ("", ""))
            ri.assert_not_called()
            tt.assert_not_called()

    def test_not_ready_skips_translation(self):
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": False, "reason": "未配置"}), \
                mock.patch.object(title_translate, "translate_title") as tt:
            out = self.scraper._translate(
                {"title": "SSIS-334 片名", "description": "x" * 50}, self.conf, "SSIS-334",
            )
            self.assertEqual(out, ("", ""))
            tt.assert_not_called()

    def test_code_prefix_stripped_before_translate(self):
        calls = []

        def fake_translate(text, use_cache=True, force=False, number="", field="title", cache_only=False):
            calls.append({"text": text, "number": number, "field": field})
            return {"ok": True, "zh": "中文片名" if text == "テスト題名" else "中文简介"}

        with mock.patch.object(title_translate, "ready_info", return_value={"ready": True}), \
                mock.patch.object(title_translate, "translate_title", side_effect=fake_translate):
            title_zh, plot_zh = self.scraper._translate(
                {
                    "title": "SSIS-334 テスト題名",
                    "description": "これは十日以上ある日本語の紹介文です",
                },
                self.conf,
                "SSIS-334",
            )
        self.assertEqual(title_zh, "中文片名")
        self.assertEqual(plot_zh, "中文简介")
        self.assertEqual(calls[0]["text"], "テスト題名")
        # 标题 / 简介分别以 field=title / plot、number=番号 调用，供后端按番号去重
        self.assertEqual(calls[0]["number"], "SSIS-334")
        self.assertEqual(calls[0]["field"], "title")
        self.assertEqual(calls[1]["number"], "SSIS-334")
        self.assertEqual(calls[1]["field"], "plot")
        for c in calls:
            self.assertNotIn("SSIS-334", c["text"])

    def test_code_only_title_is_not_translated(self):
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": True}), \
                mock.patch.object(title_translate, "translate_title") as tt:
            out = self.scraper._translate({"title": "SSIS-334", "description": ""}, self.conf, "SSIS-334")
            self.assertEqual(out, ("", ""))
            tt.assert_not_called()

    def test_translate_failure_falls_back_to_original(self):
        movie = {"title": "SSIS-334 テスト題名", "description": "これは十日以上ある日本語の紹介文です"}
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": True}), \
                mock.patch.object(title_translate, "translate_title", return_value={"ok": False, "error": "限流"}):
            self.assertEqual(self.scraper._translate(movie, self.conf, "SSIS-334"), ("", ""))
        # 失败原因保留给 scrape_one 写入 translate_warning
        self.assertEqual(self.scraper._last_translate_error, "限流")
        # 结果为空时命名自动回退原名（由 _naming_title 保证）
        self.assertEqual(
            scrape.render_naming_template("{code} {title}", "SSIS-334", movie, self.conf, ""),
            "SSIS-334 テスト題名",
        )

    def test_prefers_movie_title_zh_without_translating_title(self):
        calls = []

        def fake_translate(text, use_cache=True, force=False, number="", field="title", cache_only=False):
            calls.append(text)
            return {"ok": True, "zh": "中文简介"}

        movie = {
            "title": "SSIS-334 テスト題名",
            "title_zh": "自带中文片名",
            "description": "这是一段中文简介内容",
        }
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": True}), \
                mock.patch.object(title_translate, "translate_title", side_effect=fake_translate):
            title_zh, plot_zh = self.scraper._translate(movie, self.conf, "SSIS-334")
        self.assertEqual(title_zh, "自带中文片名")
        self.assertEqual(plot_zh, "")
        self.assertEqual(calls, [])

    def test_chinese_title_and_desc_skipped_without_kana(self):
        movie = {"title": "SSIS-334 中文片名", "description": "这是一段超过十个字的原始中文简介内容"}
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": True}), \
                mock.patch.object(title_translate, "translate_title") as tt:
            self.assertEqual(self.scraper._translate(movie, self.conf, "SSIS-334"), ("", ""))
            tt.assert_not_called()


class ScrapeTranslateOnceCacheTests(unittest.TestCase):
    """刮削侧按番号缓存：番号键命中零上游，简介不串标题缓存。"""

    class _Resp:
        def __init__(self, body: bytes):
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-scrape-translate-")
        self._env = mock.patch.dict(
            os.environ,
            {"TEACHING_DATA_DIR": self._tmp.name, "DATA_DIR": self._tmp.name},
            clear=False,
        )
        self._env.start()
        from backend.db.conn import Database

        title_translate.clear_transient_state()
        self.db = Database(os.path.join(self._tmp.name, "translate.db"))
        self._dbp = mock.patch.object(title_translate, "_db", return_value=self.db)
        self._dbp.start()
        self._proxyp = mock.patch.object(title_translate, "_global_proxy", return_value="")
        self._proxyp.start()
        self.scraper = scrape.Scraper()
        self.conf = scrape.default_conf()
        self.version = f"{title_translate.PROMPT_VER}|mymemory"

    def tearDown(self):
        title_translate.clear_transient_state()
        self._proxyp.stop()
        self._dbp.stop()
        self._env.stop()
        self._tmp.cleanup()

    def test_title_num_cache_hit_does_not_call_upstream(self):
        title_translate.cache_put_num(
            "SSIS334", "title", self.version, "テスト題名", "已缓存中文标题",
            model_name="mymemory",
        )
        calls = []

        def fake_open(req, timeout, proxy=""):
            calls.append(req.full_url)
            raise AssertionError("命中番号缓存后不应触发上游")

        movie = {"title": "SSIS-334 テスト題名", "description": ""}
        with mock.patch.object(title_translate, "_open_url", side_effect=fake_open):
            title_zh, plot_zh = self.scraper._translate(movie, self.conf, "SSIS-334")
        self.assertEqual(title_zh, "已缓存中文标题")
        self.assertEqual(plot_zh, "")
        self.assertEqual(calls, [])
        rows = self.db.query("SELECT key_kind, COUNT(*) AS n FROM translate WHERE number_norm='SSIS334' GROUP BY key_kind")
        self.assertEqual([(r["key_kind"], r["n"]) for r in rows], [("num", 1)])

    def test_plot_does_not_reuse_title_cache(self):
        title_translate.cache_put_num(
            "SSIS334", "title", self.version, "テスト題名", "标题译文",
            model_name="mymemory",
        )
        calls = []

        def fake_open(req, timeout, proxy=""):
            calls.append(req.full_url)
            return self._Resp(
                json.dumps({"responseStatus": 200, "responseData": {"translatedText": "剧情译文"}}).encode("utf-8")
            )

        movie = {"title": "SSIS-334 テスト題名", "description": "これは十日以上ある日本語の紹介文です"}
        with mock.patch.object(title_translate, "_open_url", side_effect=fake_open):
            title_zh, plot_zh = self.scraper._translate(movie, self.conf, "SSIS-334")
        self.assertEqual(title_zh, "标题译文")
        self.assertEqual(plot_zh, "剧情译文")
        self.assertEqual(len(calls), 1)
        fields = {
            r["field"] for r in self.db.query(
                "SELECT field FROM translate WHERE key_kind='num' AND number_norm='SSIS334'"
            )
        }
        self.assertEqual(fields, {"title", "plot"})


    def test_not_ready_reuses_title_plot_cache_and_miss_stays_empty(self):
        title_translate.cache_put_num("SSIS334", "title", self.version, "かな片名", "片名中文", model_name="mymemory")
        title_translate.cache_put_num("SSIS334", "plot", self.version, "かな紹介", "简介中文", model_name="mymemory")
        movie = {"title": "SSIS-334 かな片名", "description": "これは十日以上ある日本語の紹介文です"}
        with mock.patch.object(title_translate, "ready_info", return_value={"ready": False, "reason": "额度耗尽"}), \
                mock.patch.object(title_translate, "_dispatch") as dispatch:
            self.assertEqual(self.scraper._translate(movie, self.conf, "SSIS-334"), ("片名中文", "简介中文"))
            self.assertEqual(self.scraper._translate(movie, self.conf, "MISS-1"), ("", ""))
            self.assertEqual(self.scraper._translate(movie, {**self.conf, "translate": False}, "SSIS-334"), ("", ""))
            self.assertEqual(self.scraper._translate({**movie, "title_zh": "源数据中文"}, self.conf, "SSIS-334"), ("源数据中文", "简介中文"))
            dispatch.assert_not_called()


class ReadyInfoTests(unittest.TestCase):
    """标题翻译状态：刮削面板据此显示是否可用。"""

    def setUp(self):
        self._fake_db = mock.Mock()
        self._fake_db.get_setting.return_value = None
        self._dbp = mock.patch.object(title_translate, "_db", return_value=self._fake_db)
        self._dbp.start()

    def tearDown(self):
        self._dbp.stop()

    def test_mymemory_default_ready(self):
        info = title_translate.ready_info({"enabled": True, "provider": "mymemory"})
        self.assertTrue(info["ready"])
        self.assertTrue(info["configured"])
        self.assertTrue(info["available_today"])
        self.assertEqual(info["remaining"], 5000)
        self.assertEqual(info["provider_name"], "MyMemory")
        self.assertEqual(info["reason"], "")

    def test_mymemory_quota_exhausted_not_ready(self):
        today = title_translate._usage_day()
        self._fake_db.get_setting.return_value = {
            "day": today,
            "chars": 100000,
            "buckets": {
                "a@example.com": {"used": 50000, "exhausted": True},
                "b@example.com": {"used": 50000, "exhausted": True},
            },
        }
        info = title_translate.ready_info(
            {
                "enabled": True,
                "provider": "mymemory",
                "mymemory_emails": ["a@example.com", "b@example.com"],
            }
        )
        self.assertTrue(info["configured"])
        self.assertFalse(info["available_today"])
        self.assertEqual(info["remaining"], 0)
        self.assertFalse(info["ready"])
        self.assertIn("今日免费额度已用完", info["reason"])

    def test_disabled_reason(self):
        info = title_translate.ready_info({"enabled": False, "provider": "mymemory"})
        self.assertFalse(info["ready"])
        self.assertIn("还没开启", info["reason"])

    def test_baidu_requires_keys(self):
        info = title_translate.ready_info(
            {"enabled": True, "provider": "baidu", "baidu_appid": "", "baidu_secret": ""}
        )
        self.assertFalse(info["ready"])
        self.assertFalse(info["configured"])
        self.assertIn("APP ID 和密钥", info["reason"])
        ok = title_translate.ready_info(
            {"enabled": True, "provider": "baidu", "baidu_appid": "a", "baidu_secret": "b"}
        )
        self.assertTrue(ok["ready"])
        self.assertEqual(ok["provider_name"], "百度翻译")

    def test_llm_requires_base_url_and_model(self):
        info = title_translate.ready_info(
            {"enabled": True, "provider": "llm", "base_url": "", "model": ""}
        )
        self.assertFalse(info["ready"])
        self.assertIn("地址和模型", info["reason"])
        ok = title_translate.ready_info(
            {"enabled": True, "provider": "llm", "base_url": "http://x/v1", "model": "m"}
        )
        self.assertTrue(ok["ready"])


class SaveConfNormalizationTests(unittest.TestCase):
    """保存配置白名单与类型归一化。"""

    def _save(self, payload):
        saved = {}
        fake_db = mock.Mock()
        fake_db.kv_set.side_effect = lambda k, v: saved.__setitem__(k, v)
        with mock.patch("backend.runtime.db", fake_db):
            out = scrape.save_conf(payload)
        self.assertEqual(saved.get("scrape_conf"), out)
        return out

    def test_defaults_and_template_mode_roundtrip(self):
        out = self._save({
            "folder_naming": "template",
            "naming_template": "  {code} {title}  ",
            "folder_actor_mode": "all",
            "interval": 5,
            "unknown_key": "dropped",
        })
        self.assertEqual(out["folder_naming"], "template")
        self.assertEqual(out["naming_template"], "{code} {title}")
        self.assertEqual(out["folder_actor_mode"], "all")
        self.assertEqual(out["interval"], 10)  # 下限 10
        self.assertNotIn("unknown_key", out)

    def test_invalid_folder_naming_falls_back(self):
        self.assertEqual(self._save({"folder_naming": "bogus"})["folder_naming"], "code_title")
        for legacy in ("code", "code_title", "code_actor", "code_title_actor", "actor"):
            self.assertEqual(self._save({"folder_naming": legacy})["folder_naming"], legacy)

    def test_empty_or_long_template_normalized(self):
        self.assertEqual(self._save({"naming_template": "   "})["naming_template"], "{code} {title}")
        self.assertEqual(len(self._save({"naming_template": "x" * 500})["naming_template"]), 200)

    def test_sources_dedup_and_bool_coercion(self):
        out = self._save({
            "sources": "javbus, javdb,javbus, ",
            "translate": "false",
            "fs_use_proxy": 0,
        })
        self.assertEqual(out["sources"], ["javbus", "javdb"])
        self.assertIs(out["translate"], False)
        self.assertIs(out["fs_use_proxy"], False)


class ScrapeConfigAdapterTests(unittest.TestCase):
    """刮削设置里的专用代理优先于全局网络代理。"""

    def test_dedicated_proxy_wins_and_falls_back(self):
        from backend.scrapers import _avh_config

        fake_db = mock.Mock()
        fake_db.kv_get.return_value = {
            "proxy": " http://dedicated:7890 ",
            "javdb_fs_url": "http://fs:8191",
            "fs_use_proxy": False,
            "missav_enabled": True,
            "missav_base": "https://missav.test",
        }
        fake_db.get_setting.return_value = {"enabled": True, "url": "http://global:7890"}
        with mock.patch.object(_avh_config, "_db", return_value=fake_db):
            cfg = _avh_config.load()
        self.assertEqual(cfg["proxy"], "http://dedicated:7890")
        self.assertEqual(cfg["javdb_flaresolverr_url"], "http://fs:8191")
        self.assertIs(cfg["javdb_flaresolverr_use_proxy"], False)
        self.assertIs(cfg["fc2_missav_enabled"], True)
        self.assertEqual(cfg["fc2_missav_base"], "https://missav.test")

        fake_db.kv_get.return_value = {"proxy": ""}
        with mock.patch.object(_avh_config, "_db", return_value=fake_db):
            cfg = _avh_config.load()
        self.assertEqual(cfg["proxy"], "http://global:7890")



class JavbusDescriptionFallbackTests(unittest.TestCase):
    """javbus 命中但无简介时，从 javdb 兜底补 description（BUGS 2026-12-27）。"""

    def setUp(self):
        self.scraper = scrape.Scraper()
        self.conf = scrape.default_conf()

    def _run(self, javbus_row, javdb_detail):
        """mock：javbus 搜索+enrich 命中（无简介），javdb 列表/详情返回 javdb_detail。"""
        async def fake_search_source_status(code, mode, src, proxy, max_results=5):
            return ([javbus_row], "ok") if src == "javbus" else ([], "skip")

        async def fake_enrich(items, proxy=None, **kw):
            return [dict(items[0])] if items else [None]

        async def fake_javdb_search(query, mode, proxy=None, max_results=300):
            return ([{"code": javbus_row.get("code", "TEST-001"),
                      "url": "https://javdb.test/v/abc"}], "ok")

        async def fake_javdb_detail(url, proxy=None):
            return javdb_detail

        with mock.patch.object(scrapers_pkg, "search_source_status",
                               side_effect=fake_search_source_status), \
                mock.patch.object(scrapers_pkg, "enrich",
                                  side_effect=fake_enrich), \
                mock.patch.object(scrapers_pkg.javdb, "search_list_status",
                                  side_effect=fake_javdb_search), \
                mock.patch.object(scrapers_pkg.javdb, "fetch_detail",
                                  side_effect=fake_javdb_detail):
            # 直接驱动 asyncio
            import asyncio
            return asyncio.run(self.scraper._search("TEST-001", self.conf))

    def test_javbus_hit_falls_back_to_javdb_description(self):
        movie = self._run(
            {"code": "TEST-001", "title": "TEST-001 テスト題名",
             "url": "https://javbus.test/TEST-001", "cover": "c",
             "actors": [], "tags": [], "description": ""},
            {"code": "TEST-001", "title": "TEST-001 テスト題名",
             "description": "これはテスト用のあらすじです", "actors": ["演者"],
             "tags": ["タグ"], "director": "監督", "studio": "制作"},
        )
        self.assertIsNotNone(movie)
        self.assertEqual(movie.get("_source_used"), "javbus")
        self.assertEqual(movie.get("description"), "これはテスト用のあらすじです")
        # 空字段从 javdb 补齐
        self.assertEqual(movie.get("director"), "監督")
        self.assertEqual(movie.get("studio"), "制作")
        self.assertEqual(movie.get("actors"), ["演者"])

    def test_javbus_with_description_skips_fallback(self):
        # javbus 自带简介时不触发 javdb 兜底
        called = []

        async def fake_javdb_search(*a, **kw):
            called.append("search")
            return ([], "ok")

        async def fake_search_source_status(code, mode, src, proxy, max_results=5):
            return ([{"code": "TEST-001", "title": "TEST-001 題名",
                      "url": "https://javbus.test/TEST-001", "cover": "c",
                      "actors": [], "tags": [],
                      "description": "既にある简介文本说明"}], "ok")

        async def fake_enrich(items, proxy=None, **kw):
            return [dict(items[0])] if items else [None]

        with mock.patch.object(scrapers_pkg, "search_source_status",
                               side_effect=fake_search_source_status), \
                mock.patch.object(scrapers_pkg, "enrich",
                                  side_effect=fake_enrich), \
                mock.patch.object(scrapers_pkg.javdb, "search_list_status",
                                  side_effect=fake_javdb_search):
            import asyncio
            movie = asyncio.run(self.scraper._search("TEST-001", self.conf))
        self.assertEqual(movie.get("description"), "既にある简介文本说明")
        self.assertEqual(called, [], "已有简介不应触发 javdb 兜底")

    def test_javdb_failure_is_silent(self):
        # javdb 兜底失败静默，主链路照常返回 javbus 结果
        async def fake_search_source_status(code, mode, src, proxy, max_results=5):
            return ([{"code": "TEST-001", "title": "TEST-001 題名",
                      "url": "https://javbus.test/TEST-001", "cover": "c",
                      "actors": [], "tags": [], "description": ""}], "ok")

        async def fake_enrich(items, proxy=None, **kw):
            return [dict(items[0])] if items else [None]

        async def boom(*a, **kw):
            raise RuntimeError("javdb 挂了")

        with mock.patch.object(scrapers_pkg, "search_source_status",
                               side_effect=fake_search_source_status), \
                mock.patch.object(scrapers_pkg, "enrich",
                                  side_effect=fake_enrich), \
                mock.patch.object(scrapers_pkg.javdb, "search_list_status",
                                  side_effect=boom):
            import asyncio
            movie = asyncio.run(self.scraper._search("TEST-001", self.conf))
        self.assertIsNotNone(movie)
        self.assertEqual(movie.get("_source_used"), "javbus")
        self.assertEqual(movie.get("description"), "")


if __name__ == "__main__":
    unittest.main()
