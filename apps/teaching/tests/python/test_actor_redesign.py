"""ActorsView 演员重设计静态源码约束测试。"""

import re
import unittest
from pathlib import Path

VIEW = Path(__file__).resolve().parents[2] / "frontend/src/views/ActorsView.vue"

FORBIDDEN_TOKENS = (
    "--fs-footnote",
    "--fs-caption1",
    "--fs-caption2",
    "--tx-3",
    "--tx-4",
)

MARKUP_TOKENS = (
    "<h1",
    "收藏演员",
    "作品史",
    "aria-pressed",
    'role="tablist"',
    'role="tab"',
    'role="status"',
    'role="alert"',
    "aria-busy",
    "confirmDialog",
    "pickerError",
    "actorBack",
    "aliasLine",
    "别名：",
    "取消收藏",
    "清除筛选",
    "搜索本页演员",
    "本页没有匹配",
    "加载更多作品",
    "暂无作品记录",
    "还没有收藏演员",
    "没有匹配的演员",
    "avatarOf",
    "avatarSrc",
    "displayName",
    "PosterCard",
    "posterBadgeItems",
    "imgUrl",
    "pushBackLayer",
    "popBackLayer",
    "watch(",
    "useBackLayer(pickerOpen)",
    "confirmDialog(",
)


class ActorRedesignTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = VIEW.read_text(encoding="utf-8")
        idx = cls.src.find("<style")
        if idx == -1:
            cls.style = ""
            cls.markup = cls.src
        else:
            cls.style = cls.src[idx:]
            cls.markup = cls.src[:idx]

    def test_single_style_and_no_preview(self):
        self.assertEqual(self.src.count("<style"), 1)
        self.assertEqual(self.src.count("</style>"), 1)
        self.assertNotIn("定版预览 view-actors", self.src)

    def test_profile_selectors_declared_once(self):
        for sel in (".profile {", ".pf-avatar {", ".pf-name {"):
            self.assertEqual(self.style.count(sel), 1, sel)

    def test_no_forbidden_tokens(self):
        for tok in FORBIDDEN_TOKENS:
            self.assertNotIn(tok, self.style, tok)

    def test_no_small_literal_fonts(self):
        for num in re.findall(r"font-size\s*:\s*([0-9.]+)px", self.style):
            self.assertGreaterEqual(float(num), 14.0, num + "px")
        for num in re.findall(r"font-size\s*:\s*([0-9.]+)rem", self.style):
            self.assertGreaterEqual(float(num), 0.875, num + "rem")

    def test_pf_tags_wrap_without_clip(self):
        blocks = re.findall(r"\.pf-tags\s*\{([^}]*)\}", self.style)
        self.assertTrue(blocks, ".pf-tags rule missing")
        for block in blocks:
            self.assertIn("flex-wrap: wrap", block)
            self.assertNotIn("max-width: 52%", block)
            self.assertNotIn("overflow-x: auto", block)
        self.assertNotIn("max-width: 52%", self.style)
        self.assertNotIn("overflow-x: auto", self.style)

    def test_markup_required_tokens(self):
        for tok in MARKUP_TOKENS:
            self.assertIn(tok, self.markup, tok)

    def test_breakpoints_grid_and_coarse(self):
        # 网格列数由全局 .archive-grid 统一提供，演员页只复用不改写断点
        for tok in (
            'class="works archive-grid"',
            'class="archive-grid"',
            "@media (pointer: coarse)",
            "--touch-min",
        ):
            self.assertIn(tok, self.src, tok)

    def test_coarse_pointer_raises_controls(self):
        idx = self.style.find("@media (pointer: coarse)")
        self.assertNotEqual(idx, -1)
        coarse = self.style[idx:]
        self.assertIn("min-height: var(--touch-min)", coarse)
        for cls in (
            ".av-btn",
            ".av-add",
            ".av-clear",
            ".av-back",
            ".av-fav",
            ".av-cancel",
            ".pf-tag",
            ".pf-tag-clear",
            ".fs-clear",
            ".av-more",
            ".pk-kind",
            ".pk-add",
            ".pk-page",
            ".pk-retry",
        ):
            self.assertIn(cls, coarse, cls)

    def test_responsive_vars_and_face_tokens(self):
        for tok in (
            "--av-face: 64px",
            "--pk-face: 64px",
            "--pf-av: 64px",
            "--pf-pad: 14px",
            "--pf-gap: 12px",
            "--pf-name-fs: var(--fs-title2)",
            "--av-card-pad: 10px",
            "--av-face: 72px",
            "--pk-face: 72px",
            "--pf-av: 80px",
            "--pf-pad: 16px",
            "--pf-gap: 16px",
            "--pf-name-fs: var(--fs-title1)",
            "--av-card-pad: 12px",
            "--av-face: 84px",
            "--pf-av: 96px",
            "--pf-pad: 20px",
            "width: var(--face, 64px)",
            "height: var(--face, 64px)",
            "--face: var(--av-face)",
            "--face: var(--pk-face)",
        ):
            self.assertIn(tok, self.style, tok)


if __name__ == "__main__":
    unittest.main()
