"""系统页 UI 源码契约；只读前端文件，不改后端运行逻辑。"""
import re
import unittest
from pathlib import Path


class SettingsSystemUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2] / "frontend/src"

    def read(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def test_system_text_uses_normal_size_and_color(self):
        for name in ("GeneralPanel", "CachePanel"):
            src = self.read(f"settings/{name}.vue")
            for token in ("--fs-caption1", "--fs-caption2", "--fs-footnote", "--tx-4", "btn-sm"):
                self.assertNotIn(token, src, name)
            self.assertEqual(src.count("<style scoped>"), 1)

    def test_six_system_anchors(self):
        src = self.read("settings/SystemPanel.vue")
        pairs = (("访问保护", "risk"), ("登录态", "javdb"), ("命令行通道", "cli"),
                 ("缓存占用", "cache-usage"), ("缓存设置", "cache-settings"), ("清理", "cache-clean"))
        self.assertEqual(len(re.findall(r"\{ label:", src)), 6)
        for label, anchor in pairs:
            self.assertIn(f"label: '{label}'", src)
            self.assertIn(f'[data-anchor="{anchor}"]', src)
            panel = "GeneralPanel" if anchor in ("risk", "javdb", "cli") else "CachePanel"
            self.assertIn(f'data-anchor="{anchor}"', self.read(f"settings/{panel}.vue"))
        self.assertIn("padding-bottom: 0", src)

    def test_danger_text_tokens_match_light_blocks(self):
        css = self.read("styles/app.css")
        self.assertEqual(re.findall(r"--err-text:\s*(#[\da-f]+);", css),
                         ["#e07a80", "#a83a42", "#a83a42"])
        self.assertRegex(css, r"\.btn-danger\s*\{[^}]*color: var\(--err-text\)")
        self.assertRegex(css, r"\.sec-title\s*\{[^}]*font-size: var\(--fs-subhead\)")
        self.assertIn(".input:focus-visible", css)

    def test_confirm_dialog_readable_danger_button(self):
        src = self.read("components/ConfirmDialog.vue")
        for selector in ("cd-msg", "cd-detail"):
            self.assertRegex(src, rf"\.{selector}\s*\{{[^}}]*font-size: var\(--fs-subhead\)")
        self.assertRegex(src, r"\.cd-detail\s*\{[^}]*color: var\(--tx-3\)")
        self.assertRegex(src, r"\.cd-ok.is-danger\s*\{[^}]*background: var\(--err-text\);\s*color: var\(--bg-0\)")

    def test_nav_accessibility_and_dynamic_offset(self):
        src = self.read("settings/SectionNav.vue")
        self.assertIn("rootNav.value?.getBoundingClientRect().height || ANCHOR_OFFSET", src)
        self.assertIn("prefers-reduced-motion: reduce", src)
        self.assertIn("window.getComputedStyle(scroller).paddingTop", src)
        self.assertIn("scrollerInset -", src)
        self.assertIn(':aria-current="active === i', src)
        self.assertIn("outline-offset: -2px", src)
        self.assertLess(src.index(".section-nav-chip::after"), src.index("@media (pointer: coarse)"))
        self.assertIn("padding: 6px 0", src)

    def test_risk_controls_visualized(self):
        src = self.read("settings/GeneralPanel.vue")
        for text in ("RISK_MODES", 'role="group"', "aria-pressed", "pickRiskMode",
                     "quotaRows", 'role="progressbar"', "quota-fill", "risk-desc",
                     "activeModeDesc", "risk-status",
                     "grid-template-columns: repeat(3, minmax(0, 1fr))",
                     "保守模式只预读本地详情", "均衡模式放宽后台等待", "宽松模式进一步提高访问额度"):
            self.assertIn(text, src)
        self.assertNotIn("risk-select", src)
        self.assertNotIn("risk-refresh", src)
        self.assertNotIn("刷新分类快照", src)
        self.assertNotIn('class="btn-row"', src)

    def test_general_busy_states_and_read_failure(self):
        src = self.read("settings/GeneralPanel.vue")
        recheck = src.split("async function recheck()", 1)[1].split("async function saveProxy()", 1)[0]
        self.assertNotIn("loading.value", recheck)
        self.assertIn("checking.value = true", recheck)
        for text in ("void loadCliInfo()", "riskMode.value = riskState.mode",
                     "检测中…",
                     'v-else-if="loadError"', "读取 JavDB 状态失败", '@click="load"',
                     "loginUserInput.value?.focus()", "loginEntry.value?.focus()", ':aria-label="capImage'):
            self.assertIn(text, src)
        self.assertIn('aria-hidden="true"', src)

    def test_cache_validation_failure_and_semantics(self):
        src = self.read("settings/CachePanel.vue")
        for text in ('v-else-if="loadError"', "读取缓存信息失败", '@click="load"',
                     ':aria-invalid="!!saveError"', 'id="cache-save-error"', 'role="progressbar"',
                     'aria-valuemin="0"', 'aria-valuemax="100"', "暂无缓存目录", "outline-offset: -2px"):
            self.assertIn(text, src)
        self.assertIn('aria-hidden="true"', src)
        self.assertNotIn('detail="', src)
        self.assertNotIn("封面 / 剧照 / 图片缓存", src)
        self.assertIn("影片记录、站点账号和离线内容都不会受影响", src)
        self.assertNotIn(".row-static", src)
        self.assertNotIn(".row-value", src)
        self.assertRegex(src, r"\.usage-pct\s*\{[^}]*color: var\(--tx-2\)")


if __name__ == "__main__":
    unittest.main()
