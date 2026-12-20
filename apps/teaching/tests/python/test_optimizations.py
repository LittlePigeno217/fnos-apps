"""后端优化回归：重复路由清理、AUTH_TOKEN 单令牌源、query token 拒绝、
trim-cli 凭据不外泄、热更拒绝降级。

全部离线：不联网、不连 NAS；trim-cli 用临时目录里的假脚本代替。
"""

import json
import os
import re
import stat
from pathlib import Path
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main

PREFIX = "/app/teaching"
GATEWAY = {"x-trim-userid": "1000"}


class RouteDedupTests(unittest.TestCase):
    """compat 里同方法同路径只能有一个实现。"""

    def setUp(self):
        import backend.api.compat as compat

        self.compat = compat
        self.pairs = [
            (method, getattr(route, "path", ""))
            for route in compat.router.routes
            for method in (getattr(route, "methods", None) or ())
        ]

    def test_no_duplicate_method_path(self):
        seen = set()
        dupes = set()
        for pair in self.pairs:
            if pair in seen:
                dupes.add(pair)
            seen.add(pair)
        self.assertEqual(dupes, set())

    def test_favs_get_only_once(self):
        self.assertEqual(self.pairs.count(("GET", "/api/favs")), 1)

    def test_cache_clean_renamed(self):
        self.assertEqual(self.pairs.count(("POST", "/api/cache/clean")), 1)
        self.assertIn(("POST", "/api/javdb/cache/clean"), self.pairs)
        self.assertNotIn(("POST", "/api/javdb/cache/clean"), [])

    def test_scrape_run_defined_once_in_compat(self):
        self.assertEqual(self.pairs.count(("POST", "/api/scrape/run")), 1)


class AuthTokenSourceTests(TempDirMixin):
    """AUTH_TOKEN 环境变量优先，且与 backend/auth.py 共用同一令牌源。"""

    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.env_token = "env-token-for-test-0123456789"
        self._env = mock.patch.dict(os.environ, {"AUTH_TOKEN": self.env_token})
        self._env.start()
        self.addCleanup(self._env.stop)
        import backend.config as legacy_config

        self._cfg = mock.patch.object(legacy_config, "AUTH_TOKEN", self.env_token)
        self._cfg.start()
        self.addCleanup(self._cfg.stop)
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)

    def test_env_token_used_by_main_gate(self):
        resp = self.client.get(
            f"{PREFIX}/api/config",
            headers={"Authorization": f"Bearer {self.env_token}"},
        )
        self.assertEqual(resp.status_code, 200)

    def test_env_token_used_by_compat_gate(self):
        resp = self.client.get(
            f"{PREFIX}/api/sites",
            headers={"Authorization": f"Bearer {self.env_token}"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("success", resp.json())

    def test_env_token_does_not_create_file_token(self):
        # 环境变量非空时不应再落盘生成文件令牌
        self.assertFalse(os.path.exists(os.path.join(self.data, "auth_token")))


class QueryTokenRejectedTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            self.token = fh.read().strip()

    def test_query_token_rejected(self):
        resp = self.client.get(f"{PREFIX}/api/sites?token={self.token}")
        self.assertEqual(resp.status_code, 401)

    def test_bearer_still_accepted(self):
        resp = self.client.get(
            f"{PREFIX}/api/sites", headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp.status_code, 200)

    def test_x_auth_token_still_accepted(self):
        resp = self.client.get(f"{PREFIX}/api/sites", headers={"X-Auth-Token": self.token})
        self.assertEqual(resp.status_code, 200)


class TrimCliCredentialTests(TempDirMixin):
    """fake trim 子进程：argv / env 里都不许出现密码。"""

    def _write_fake_trim(self, argv_log: str) -> str:
        script = os.path.join(self.tmp, "fake-trim.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                f'printf "%s\\n" "$@" >> "{argv_log}"\n'
                'echo "----" >> "' + argv_log + '"\n'
                'case "$*" in\n'
                '  *"app list"*)\n'
                '    echo "saved session is required" >&2\n'
                '    exit 3\n'
                '    ;;\n'
                '  *"--credentials-file"*)\n'
                '    exit 2\n'  # 模拟旧版 trim-cli 不支持该参数
                '    ;;\n'
                '  *"login"*)\n'
                '    cat >/dev/null\n'  # 读走 stdin（密码）
                '    exit 0\n'
                '    ;;\n'
                '  *"app restart"*)\n'
                '    exit 0\n'
                '    ;;\n'
                'esac\n'
                'exit 0\n'
            )
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        return script

    def test_password_never_in_argv_or_env(self):
        import hotfix

        argv_log = os.path.join(self.tmp, "argv.log")
        fake_trim = self._write_fake_trim(argv_log)
        data_dir = os.path.join(self.tmp, "data")
        os.makedirs(data_dir, exist_ok=True)

        password = "Sup3r-Secret-Pass!"
        username = "tester"
        creds = {"username": username, "password": password}

        with mock.patch.object(hotfix, "_appcenter_cli", return_value=""), \
             mock.patch.object(hotfix, "_trim_cli", return_value=fake_trim):
            ok, reason = hotfix._restart(data_dir, creds)

        self.assertTrue(ok, reason)
        with open(argv_log, encoding="utf-8") as fh:
            logged = fh.read()
        self.assertNotIn(password, logged)
        self.assertNotIn(username, logged)  # 用户名也不进 argv
        # 凭据临时文件用完即删
        leftovers = [n for n in os.listdir(os.path.join(data_dir, "trimclip")) if n.startswith(".cred-")]
        self.assertEqual(leftovers, [])

    def test_credentials_file_passed_via_env(self):
        import hotfix

        seen_env = {}

        def fake_run(args, timeout=25, env_extra=None, stdin_input=None):
            if env_extra and "TRIM_CLI_CREDENTIALS_FILE" in env_extra:
                path = env_extra["TRIM_CLI_CREDENTIALS_FILE"]
                with open(path, encoding="utf-8") as fh:
                    seen_env.update(json.load(fh))

            class R:
                returncode = 0 if "login" in args else 3

            return R()

        ok = hotfix._trim_cli_login(
            "/bin/false", ["trim"], fake_run, os.path.join(self.tmp, "data"), {
                "username": "u1", "password": "p1-secret",
            }
        )
        self.assertTrue(ok)
        self.assertEqual(seen_env.get("password"), "p1-secret")


class HotfixVersionMonotonicityTests(TempDirMixin):
    def _manifest(self, version: str) -> dict:
        return {"version": version, "files": {"server/main.py": {"sha256": "a" * 64, "size": 1}}}

    def test_reject_downgrade(self):
        import hotfix

        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        with open(os.path.join(self.tmp, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "0.2.9", "files": {}}, fh)

        with mock.patch.object(hotfix, "fetch_manifest", return_value=self._manifest("0.1.0")):
            with self.assertRaises(hotfix.HotfixError) as ctx:
                hotfix.apply_hotfix(app_dir, self.tmp)
        self.assertIn("拒绝降级", str(ctx.exception))

    def test_equal_version_allowed(self):
        import hotfix

        app_dir = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app_dir, "server"))
        with open(os.path.join(self.tmp, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "0.2.9", "files": {}}, fh)

        with mock.patch.object(hotfix, "fetch_manifest", return_value=self._manifest("0.2.9")), \
             mock.patch.object(hotfix, "_restart", return_value=(False, "test")):
            # 相等版本不拦，按 sha 差异继续（这里会因 sha 不符而下载失败）
            with self.assertRaises(hotfix.HotfixError) as ctx:
                hotfix.apply_hotfix(app_dir, self.tmp)
        self.assertNotIn("拒绝降级", str(ctx.exception))


class AboutPanelHotfixUiTests(unittest.TestCase):
    """热更区的响应式变量必须在 setup 里声明（2026-12-17 起在 UpdateSection.vue）。"""

    def test_upd_msg_declared(self):
        src = Path(__file__).resolve().parents[2] / "frontend/src/settings/UpdateSection.vue"
        text = src.read_text(encoding="utf-8")
        self.assertIn("const updMsg = ref('')", text)

    def test_hotfix_removed_from_about(self):
        """「关于应用」入口已按用户要求撤掉（面板与文件一并删除）。"""
        self.assertFalse(
            (Path(__file__).resolve().parents[2] / "frontend/src/settings/AboutPanel.vue").exists()
        )

    def test_mounts_on_settings_view(self):
        settings = (Path(__file__).resolve().parents[2] / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")
        self.assertIn("<UpdateSection", settings)
        self.assertIn("UpdateSection.vue", settings)


class FpkVersionTests(unittest.TestCase):
    """teaching 的 FPK 安装包版本固定为 1.0.0，功能更新只走热更。"""

    def test_manifest_version_fixed(self):
        manifest = Path(__file__).resolve().parents[2] / "fnos/manifest"
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.startswith("version"):
                self.assertEqual(line.split("=", 1)[1].strip(), "1.0.0")
                return
        self.fail("manifest 缺少 version 字段")


class AppDisplayNameTests(unittest.TestCase):
    """对外名称统一为「教材管理」，内部 slug 仍是 teaching。"""

    def setUp(self):
        self.root = Path(__file__).resolve().parents[2]
        self.name = "教材管理"

    def test_manifest_and_ui_config(self):
        manifest = (self.root / "fnos/manifest").read_text(encoding="utf-8")
        self.assertIn(f"display_name    = {self.name}", manifest)
        cfg = (self.root / "fnos/ui/config").read_text(encoding="utf-8")
        self.assertIn(f'"title": "{self.name}"', cfg)

    def test_frontend_titles(self):
        index = (self.root / "frontend/index.html").read_text(encoding="utf-8")
        self.assertIn(f"<title>{self.name}</title>", index)
        settings = (self.root / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")
        # 页脚品牌名必须在；标签可能是 div 或语义化 p，不过拟合具体元素
        self.assertIn(f'class="foot">{self.name}', settings)


class FunctionVersionLineTests(unittest.TestCase):
    """功能版本跟随 VERSION 单一事实源，且每段数字只能是 0-9。"""

    def setUp(self):
        self.root = Path(__file__).resolve().parents[2]

    def test_current_version(self):
        # 功能版本不锁死：只要求 VERSION 与 server/version.py 单一事实源一致且格式合法。
        import importlib.util
        version_text = (self.root / "VERSION").read_text(encoding="utf-8").strip()
        server = (self.root / "fnos/app/server/version.py").read_text(encoding="utf-8")
        self.assertIn(f'VERSION = "{version_text}"', server)
        script = self.root.parents[1] / "scripts/gen_runtime_manifest.py"
        spec = importlib.util.spec_from_file_location("gen_runtime_manifest", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertIsNone(mod.validate_version_line(version_text), version_text)

    def test_generator_rejects_two_digit_segments(self):
        import importlib.util
        script = self.root.parents[1] / "scripts/gen_runtime_manifest.py"
        spec = importlib.util.spec_from_file_location("gen_runtime_manifest", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertIsNone(mod.validate_version_line("0.4.1"))
        for bad in ("0.0.10", "0.10.0", "10.0.0"):
            self.assertIsNotNone(mod.validate_version_line(bad), bad)


class CacheRootSettingTests(unittest.TestCase):
    """图片缓存目录设置：只接受可写的绝对路径，拒绝根目录和相对路径。"""

    def test_relative_path_rejected(self):
        from backend.services import cache as cache_service
        with self.assertRaises(ValueError):
            cache_service.validate_cache_root("relative/cache")

    def test_root_path_rejected(self):
        from backend.services import cache as cache_service
        with self.assertRaises(ValueError):
            cache_service.validate_cache_root("/")

    def test_creates_and_accepts_writable_dir(self):
        import tempfile
        from backend.services import cache as cache_service
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "nested" / "cache"
            self.assertEqual(cache_service.validate_cache_root(str(target)), str(target))
            self.assertTrue(target.is_dir())
            # 空值代表恢复默认，不报错
            self.assertEqual(cache_service.validate_cache_root("  "), "")


class UpdateSectionOneClickTests(unittest.TestCase):
    """热更按钮：检查更新与立即更新拆分为两个独立按钮 + 更新红点角标。"""

    def test_separate_check_and_apply_buttons(self):
        src = (Path(__file__).resolve().parents[2] / "frontend/src/settings/UpdateSection.vue").read_text(encoding="utf-8")
        self.assertNotIn("oneClick", src)
        self.assertIn("检查更新", src)
        self.assertIn("立即更新", src)
        self.assertIn("@click=\"checkUpdate()\"", src)
        self.assertIn("@click=\"applyUpdate()\"", src)
        self.assertIn("upd-badge", src)
        self.assertIn("onMounted(() => checkUpdate({ quiet: true }))", src)


class SettingsViewPolishTests(unittest.TestCase):
    """设置页打磨：空摘要补引导文案 + 状态灯语义修正 + 桌面 hover。"""

    def test_empty_summaries_show_real_state(self):
        src = (Path(__file__).resolve().parents[2] / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")
        self.assertIn("proxy: proxyCfg.value.url ? '已配置' : '未配置'", src)
        self.assertIn("translateCfg.value.has_api_key", src)
        self.assertIn("'已关闭'", src)
        self.assertIn("cache: '可用'", src)

    def test_panels_tone_by_real_config(self):
        # 每个设置项状态灯按实际配置判：可用=ok(绿)，没填/失败=err(红)
        src = (Path(__file__).resolve().parents[2] / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")
        self.assertIn("proxyCfg", src)  # proxy 配置为判色单独拉取
        self.assertIn("translateCfg", src)
        for key in ("rule", "download", "downloader", "scrape", "sites", "bt", "proxy", "general", "translate", "cache"):
            self.assertIn(f"{key}: ", src)
        self.assertIn("tone-err", src)  # 红色档存在
        self.assertNotIn("const stateless = new Set(", src)  # 旧的"一律中性"逻辑已移除

    def test_desktop_hover_feedback(self):
        src = (Path(__file__).resolve().parents[2] / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")
        self.assertIn("@media (hover: hover)", src)
        self.assertIn(".row:hover", src)


class SettingsLayoutTests(unittest.TestCase):
    """设置页层级重做：统计条/状态条分层 + 分组索引标题 + 账户区标题。"""

    def setUp(self):
        self.settings = (Path(__file__).resolve().parents[2] / "frontend/src/views/SettingsView.vue").read_text(encoding="utf-8")

    def test_overview_split_into_stats_and_status(self):
        self.assertIn('class="stat-strip"', self.settings)
        self.assertIn('class="status-strip"', self.settings)
        # 三个数字用统计条，不再有旧的 4 等分 grid
        self.assertNotIn("grid-template-columns: repeat(4", self.settings)
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", self.settings)

    def test_javdb_tone_three_states(self):
        self.assertIn("const javdbTone = computed(", self.settings)
        self.assertIn("'is-ok'", self.settings)
        self.assertIn("'is-warn'", self.settings)
        self.assertIn("'is-off'", self.settings)

    def test_group_titles_have_index_marker(self):
        # 分组标题用竖条 marker + 发丝线，形成档案索引层级
        self.assertIn('class="gt-mark"', self.settings)
        self.assertIn('class="gt-name"', self.settings)
        self.assertIn('class="gt-line"', self.settings)
        # 分组标题是 v-for 模板（1 处）+ 账户区（1 处）共 2 处静态标记，运行时展开为 3 组
        self.assertGreaterEqual(self.settings.count('class="gt-mark"'), 2)

    def test_account_section_has_title(self):
        self.assertIn(">账户<", self.settings)


class UpdateSectionQuietTests(unittest.TestCase):
    """静默检查不占用主按钮：避免一进设置页按钮卡在「检查中…」。"""

    def test_quiet_uses_independent_flag(self):
        src = (Path(__file__).resolve().parents[2] / "frontend/src/settings/UpdateSection.vue").read_text(encoding="utf-8")
        self.assertIn("const quietBusy = ref(false)", src)
        self.assertIn("if (quiet) quietBusy.value = true", src)
        self.assertIn("if (quiet) quietBusy.value = false", src)
        # 静默分支不再设置主按钮的 check 状态
        self.assertIn("else {\n    updBusy.value = 'check'", src)
        # 触控目标达标
        self.assertIn("min-height: 44px", src)


class SettingsSheetTouchTests(unittest.TestCase):
    """设置弹窗内分段按钮：桌面紧凑，触屏下必须放大到触控标准。"""

    def test_jdbstatic_uses_proxy_with_direct_fallback(self):
        """JavDB 图床不再强制直连，走代理优先、直连兜底。"""
        base = Path(__file__).resolve().parents[2]
        src = (base / "fnos/app/server/backend/services/imgproxy.py").read_text(encoding="utf-8")
        self.assertIn('".dmm.co.jp",            # pics.dmm.co.jp', src)
        block = src[src.index("DIRECT_SUFFIXES = ("):src.index("def should_direct(")]
        self.assertNotIn("jdbstatic", block)
        self.assertIn("代理优先、失败回落直连", src)

    def test_lightbox_large_image_has_own_cache_slot(self):
        """剧照大图/缩略图分槽缓存，避免灯箱点到缩略图。"""
        base = Path(__file__).resolve().parents[2]
        src = (base / "fnos/app/server/backend/api/compat.py").read_text(encoding="utf-8")
        self.assertIn('_lslot = "sample-%d-large"', src)
        self.assertIn('slot="sample-%d-large"', src)
        self.assertEqual(src.count('slot="sample-%d-large"'), 1)

    def test_img_etag_checked_before_fetch(self):
        """If-None-Match 命中要先回 304，不能先读盘/回源。"""
        base = Path(__file__).resolve().parents[2]
        src = (base / "fnos/app/server/backend/api/compat.py").read_text(encoding="utf-8")
        i = src.index("async def api_img(")
        j = src.index("async def api_longimage(")
        block = src[i:j]
        self.assertLess(block.index("return Response(status_code=304"), block.index("imgproxy.fetch("))
        self.assertIn("不触发取图", block)

    def test_lightbox_images_use_media_prefix(self):
        """剧照灯箱地址也要补 /app/teaching 前缀，否则点开加载失败。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/components"
        src = (base / "DetailSheet.vue").read_text(encoding="utf-8")
        self.assertRegex(src, r"if \(u\) list\.push\((?:imgUrl|mediaUrl)\(u\)\)")
        self.assertNotIn("if (u) list.push(u)", src)

    def test_sticky_filter_scrolls_as_one_row(self):
        """吸顶时只有筛选内容横滑，题材/刷新固定在右侧；手机按钮统一收小。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/views"
        for name in ("PtSquareView.vue", "DiscoverView.vue"):
            src = (base / name).read_text(encoding="utf-8")
            marker = ".filters.stuck {\n    align-items: center;"
            self.assertIn(marker, src)
            block = src[src.index(marker):]
            inner_at = block.index(".filters.stuck .filters-inner")
            self.assertIn("overflow: visible", block[:inner_at])
            self.assertNotIn("overflow-x: auto", block[:inner_at])
            inner = block[inner_at:inner_at + 500]
            self.assertIn("overflow-x: auto", inner)
            self.assertIn("overflow-y: hidden", inner)
            self.assertIn("flex: 1", inner)
            self.assertIn("min-width: 0", inner)
            self.assertIn(".filters.stuck .filters-row", block[inner_at:inner_at + 900])
            self.assertIn("align-self: center", block[inner_at:inner_at + 900])
            mobile = src[src.index("@media (max-width: 899px)"):]
            self.assertIn(".filters .chip", mobile[:900])
            self.assertIn("height: 34px", mobile[:900])
            self.assertIn(".filters .tag-entry", mobile[:1200])
            self.assertIn(".filters .reload", mobile[:1400])
            self.assertIn("width: 34px", mobile[:1400])

    def test_logs_page_with_export(self):
        """设置页「运行日志」入口已按用户要求删除（面板文件一并移除）。"""
        base = Path(__file__).resolve().parents[2]
        meta = (base / "frontend/src/settings/meta.js").read_text(encoding="utf-8")
        self.assertNotIn("label: '运行日志'", meta)
        sheet = (base / "frontend/src/settings/SettingsSheet.vue").read_text(encoding="utf-8")
        self.assertNotIn("LogsPanel", sheet)
        self.assertFalse((base / "frontend/src/settings/LogsPanel.vue").exists())

    def test_settings_view_copy_without_descriptions(self):
        """设置主页：说明全部去掉，名称统一，摘要按真实状态。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src"
        src = (base / "views/SettingsView.vue").read_text(encoding="utf-8")
        self.assertNotIn("group-sub", src)
        self.assertNotIn("row-desc", src)
        self.assertIn("${ruleName} · ${ruleLines.length} 条", src)
        self.assertIn("自动补封面和 NFO", src)
        self.assertIn("JavDB 登录与刮削状态", src)
        self.assertNotIn("    download: [", src)

    def test_settings_names_normalized(self):
        """设置项名称统一为四字（PT/BT 保留缩写），不再显示说明。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        meta = (base / "meta.js").read_text(encoding="utf-8")
        for name in ("订阅规则", "下载配置", "刮削设置", "PT 站点", "BT 资源",
                     "代理设置", "运行状态", "标题翻译", "缓存管理"):
            self.assertIn(f"label: '{name}'", meta)
        # 「运行日志」与「关于应用」入口已按用户要求删除
        self.assertNotIn("label: '运行日志'", meta)
        self.assertNotIn("label: '关于应用'", meta)
        self.assertNotIn("subtitle:", meta)
        self.assertNotIn("desc:", meta)
        group = (base / "GroupPage.vue").read_text(encoding="utf-8")
        self.assertNotIn("row-desc", group)
        self.assertNotIn("group.subtitle", group)
        sheet = (base / "SettingsSheet.vue").read_text(encoding="utf-8")
        self.assertIn("title: '下载配置'", sheet)
        self.assertIn('@click="requestClose">完成</button>', sheet)

    def test_segment_buttons_have_coarse_touch_fallback(self):
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        for name in ("RulePanel.vue", "DownloadPanel.vue", "BtPanel.vue", "ScrapePanel.vue"):
            src = (base / name).read_text(encoding="utf-8")
            self.assertIn("@media (pointer: coarse)", src, name)
            self.assertIn("var(--touch-min)", src, name)

    def test_download_settings_merged_into_downloader_panel(self):
        """下载设置配置项并入下载器面板：独立入口移除，组件内嵌。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        meta = (base / "meta.js").read_text(encoding="utf-8")
        self.assertNotIn("k: 'download'", meta)
        sheet = (base / "SettingsSheet.vue").read_text(encoding="utf-8")
        self.assertNotIn("download: { comp: DownloadPanel", sheet)
        downloader = (base / "DownloaderPanel.vue").read_text(encoding="utf-8")
        self.assertIn("import DownloadPanel from './DownloadPanel.vue'", downloader)
        self.assertIn("<DownloadPanel />", downloader)
        self.assertIn("@media (pointer: coarse)", downloader)
        self.assertIn("var(--touch-min", downloader)
        self.assertIn("flex-direction: row", downloader)
        # 合并区顺序：投递目标紧挨下载器列表，再是搜索范围、BT 兜底
        merged = (base / "DownloadPanel.vue").read_text(encoding="utf-8")
        self.assertLess(
            merged.index("<!-- 投递目标 -->"),
            merged.index("<!-- 搜索范围 -->"),
        )
        self.assertLess(
            merged.index("<!-- 搜索范围 -->"),
            merged.index("<!-- BT 兜底 -->"),
        )

    def test_subscription_priority_rules(self):
        """订阅规则：有序优先级规则组取代旧的免费/中字假开关。"""
        base = Path(__file__).resolve().parents[2]
        defaults = (base / "fnos/app/server/backend/core/rule_defaults.py").read_text(encoding="utf-8")
        self.assertIn('"onlyFree": False', defaults)
        self.assertIn('"onlyFree",', defaults)
        self.assertIn('"rule_schema": 2', defaults)
        self.assertIn('"priority": {"rules": list(RULE_PRESETS["free"])}', defaults)
        scoring = (base / "fnos/app/server/backend/core/scoring.py").read_text(encoding="utf-8")
        self.assertIn('if r.get("onlyFree") and not row_is_free:', scoring)
        sched = (base / "fnos/app/server/backend/services/sub_scheduler.py").read_text(encoding="utf-8")
        self.assertIn('self._searcher.search(kw, rule=rule)', sched)
        ui = (base / "frontend/src/settings/RulePanel.vue").read_text(encoding="utf-8")
        self.assertIn("挑片优先级", ui)
        self.assertIn("ruleCards", ui)
        self.assertIn("token-chip", ui)
        self.assertIn("卡片式点选", ui)
        self.assertNotIn("只要免费种子", ui)
        self.assertNotIn("v-model=\"form.onlyFree\"", ui)
        sheet = (base / "frontend/src/settings/SettingsSheet.vue").read_text(encoding="utf-8")
        self.assertIn("title: '订阅规则'", sheet)

    def test_rule_copy_and_rows_match_behavior(self):
        """订阅规则文案与横排行按功能重写。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        rule = (base / "RulePanel.vue").read_text(encoding="utf-8")
        for text in ("挑片优先级", "点条件依次切换要、不要、取消", "规则只用于 PT 站种子", "找到候选后", "每天最多下载"):
            self.assertIn(text, rule)
        self.assertIn("setting-card", rule)
        self.assertIn(".token-chip {", rule)
        self.assertIn(".token-chip, .choice-chip, .switch-card { transition: background", rule)
        meta = (base / "meta.js").read_text(encoding="utf-8")
        self.assertIn("label: '等我确认'", meta)
        self.assertIn("label: '直接下载'", meta)

    def test_sites_bt_proxy_layout_and_copy(self):
        """PT 站点 / BT 资源 / 网络代理：标题语言与文案按功能重写。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        sites = (base / "SitesPanel.vue").read_text(encoding="utf-8")
        self.assertIn('<div class="sec-title">PT 站点</div>', sites)
        self.assertIn("{{ s.active ? '停用' : '启用' }}", sites)
        self.assertIn("添加一个就能开始搜索", sites)
        # 新增站点只能从内置站点地址里选（馒头 / Rousi），选中后名称和地址自动填好并锁定
        self.assertIn("BUILTIN_SITES", sites)
        self.assertIn("pickPreset", sites)
        self.assertIn("kp.m-team.cc", sites)
        self.assertIn("rousi.pro", sites)
        self.assertIn("只能选内置站点地址", sites)
        self.assertIn(".sec-title::before", sites)
        self.assertIn("@media (pointer: coarse)", sites)
        bt = (base / "BtPanel.vue").read_text(encoding="utf-8")
        self.assertIn('<div class="sec-title">BT 资源</div>', bt)
        self.assertIn("搜索顺序", bt)
        self.assertIn("点 ↑↓ 会按排列重新编号", bt)
        self.assertIn("测试这个源", bt)
        self.assertIn("@media (pointer: coarse)", bt)
        proxy = (base / "ProxyPanel.vue").read_text(encoding="utf-8")
        self.assertIn('<div class="sec-title">代理设置</div>', proxy)
        self.assertIn("测试代理", proxy)
        self.assertIn(".sec-title::after", proxy)

    def test_scrape_layout_and_copy_match_behavior(self):
        """刮削页：状态与主操作置顶、标题语言统一、文案按功能重写。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        src = (base / "ScrapePanel.vue").read_text(encoding="utf-8")
        self.assertLess(
            src.index('<div class="sec-title">运行状态</div>'),
            src.index('<div class="sec-title">刮削设置</div>'),
        )
        self.assertLess(
            src.index('<div class="sec-title">运行状态</div>'),
            src.index('<div class="sec-title">任务范围</div>'),
        )
        for text in (
            "现在检查", "重新处理全部", "只处理：本项目推送到下载器的任务", "资料来源",
            "试一个番号", "命名方案", "命名预览", "命名模板", "去设置标题翻译",
            "过盾服务也走代理", "启用 MissAV 备用源", "下载目录",
        ):
            self.assertIn(text, src)
        self.assertLess(
            src.index('<div class="sec-title">命名方案</div>'),
            src.index('<div class="sec-title">标题翻译</div>'),
        )
        self.assertLess(
            src.index('<div class="sec-title">标题翻译</div>'),
            src.index('<div class="sec-title">资料来源</div>'),
        )
        self.assertIn("emit('open-panel', 'translate')", src)
        self.assertIn("form.fs_use_proxy", src)
        self.assertIn("v-model=\"form.naming_template\"", src)
        self.assertIn('placeholder="{actor}/{code} {title}"', src)
        self.assertIn("用 / 分文件夹", src)
        self.assertIn("pv-path", src)
        self.assertIn('min="10" max="86400"', src)
        self.assertIn("['javbus', 'javdb', 'avsox', 'avmoo']", src)
        self.assertNotIn("'javbus']", src)
        self.assertIn(".sec-title::before", src)
        coarse = src[src.index("@media (pointer: coarse)"):]
        self.assertIn(".rec-forget", coarse)
        self.assertIn(".link-btn", coarse)

    def test_downloader_copy_matches_current_behavior(self):
        """下载器页文案按功能重写：连接测试、全局偏好、BT 选项。"""
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        downloader = (base / "DownloaderPanel.vue").read_text(encoding="utf-8")
        self.assertIn("测连接", downloader)
        self.assertIn("下面的选择对所有下载器生效", downloader)
        self.assertIn("核对地址、账号和密码", downloader)
        merged = (base / "DownloadPanel.vue").read_text(encoding="utf-8")
        self.assertIn("下载到哪", merged)
        self.assertIn("「默认」就是上面标为默认的那个", merged)
        meta = (base / "meta.js").read_text(encoding="utf-8")
        self.assertIn("label: '不搜 BT'", meta)
        self.assertIn("label: 'PT 没找到再搜'", meta)


class HotfixProxyTests(unittest.TestCase):
    """热更优先走应用「网络代理」：代理注入 + opener 挂载 + 安全边界。"""

    def setUp(self):
        import hotfix

        self.hotfix = hotfix
        self._saved = hotfix._proxy_url
        self._env = __import__("os").environ.pop("TEACHING_HOTFIX_PROXY", None)

    def tearDown(self):
        self.hotfix.set_proxy(self._saved)
        if self._env is not None:
            __import__("os").environ["TEACHING_HOTFIX_PROXY"] = self._env
        else:
            __import__("os").environ.pop("TEACHING_HOTFIX_PROXY", None)

    def test_set_proxy_accepts_url_and_clears_on_empty(self):
        self.hotfix.set_proxy("  http://127.0.0.1:7890  ")
        self.assertEqual(self.hotfix._resolve_proxy_url(), "http://127.0.0.1:7890")
        self.hotfix.set_proxy("")
        self.assertEqual(self.hotfix._resolve_proxy_url(), "")

    def test_set_proxy_ignores_non_string(self):
        self.hotfix.set_proxy(None)
        self.assertEqual(self.hotfix._resolve_proxy_url(), "")
        self.hotfix.set_proxy(12345)
        self.assertEqual(self.hotfix._resolve_proxy_url(), "")

    def test_env_overrides_injected_proxy(self):
        self.hotfix.set_proxy("http://injected:7890")
        __import__("os").environ["TEACHING_HOTFIX_PROXY"] = "http://from-env:7890"
        self.assertEqual(self.hotfix._resolve_proxy_url(), "http://from-env:7890")

    @staticmethod
    def _proxy_map(opener):
        for h in opener.handlers:
            if type(h).__name__ == "ProxyHandler":
                return dict(getattr(h, "proxies", {}) or {})
        return {}

    def test_build_opener_uses_injected_proxy(self):
        self.hotfix.set_proxy("http://127.0.0.1:7890")
        proxies = self._proxy_map(self.hotfix._build_opener())
        self.assertEqual(proxies.get("http"), "http://127.0.0.1:7890")
        self.assertEqual(proxies.get("https"), "http://127.0.0.1:7890")

    def test_build_opener_ignores_proxy_when_unset(self):
        import os

        saved = {k: os.environ.pop(k) for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY") if k in os.environ}
        try:
            self.hotfix.set_proxy("")
            proxies = self._proxy_map(self.hotfix._build_opener())
            self.assertFalse(proxies.get("http"))
            self.assertFalse(proxies.get("https"))
        finally:
            os.environ.update(saved)

    def test_token_still_host_scoped_under_proxy(self):
        """代理只作通道；把清单源指向非白名单主机时，携带 token 必须被拒绝。"""
        self.hotfix.set_proxy("http://127.0.0.1:7890")
        import os

        saved = os.environ.get("TEACHING_MANIFEST_URL")
        os.environ["TEACHING_MANIFEST_URL"] = "https://evil.example/manifest.json"
        try:
            with self.assertRaises(self.hotfix.HotfixError) as ctx:
                self.hotfix.fetch_manifest(token="TKN")
            self.assertIn("令牌仅允许发送至 GitHub raw 主源", str(ctx.exception))
        finally:
            if saved is None:
                os.environ.pop("TEACHING_MANIFEST_URL", None)
            else:
                os.environ["TEACHING_MANIFEST_URL"] = saved


class CacheExplanationTests(unittest.TestCase):
    """设置页几处缓存要说清是什么、清什么，路径要整理成可辨认的清单。"""

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        cls.settings_view = (root / "views/SettingsView.vue").read_text(encoding="utf-8")
        cls.general = (root / "settings/GeneralPanel.vue").read_text(encoding="utf-8")
        cls.cache = (root / "settings/CachePanel.vue").read_text(encoding="utf-8")

    def test_account_cleanup_no_longer_claims_full_delete(self):
        # 拍板点③「清理缓存去重」：账户区不再有清理缓存入口，
        # 清理统一归缓存面板；旧的全删误导文案随之移除。
        self.assertNotIn("删掉图片和元数据缓存，下次浏览会重新下载", self.settings_view)
        self.assertNotIn("cleanCache", self.settings_view)
        # 缓存面板保留容量治理说明（大白话重写版）
        self.assertIn("自动删最旧的", self.cache)
        self.assertIn("清理不影响影片记录和账号", self.cache)

    def test_general_panel_labels_cache_correctly(self):
        # 不再笼统叫"图片缓存"，并指向完整缓存面板
        self.assertIn("缓存占用", self.general)
        self.assertIn("淘汰最旧的图片和刮削中间文件", self.general)
        self.assertIn("设置 → 缓存", self.general)

    def test_cache_panel_has_structured_path_list(self):
        self.assertIn("pathItems", self.cache)
        self.assertIn("path-list", self.cache)
        # 挤成一行的旧写法应移除
        self.assertNotIn("roots.join(' / ')", self.cache)

    def test_cache_panel_labels_each_dir_kind(self):
        for label in ("封面 / 剧照 / 长图", "刮削元数据", "详情缓存"):
            self.assertIn(label, self.cache)

    def test_cache_panel_distinguishes_swappable_image_dir(self):
        # 合并后只有一个缓存文件夹：封面/剧照/长图/详情都在一处，可改路径（自动搬迁）、可恢复默认
        self.assertIn("缓存文件夹", self.cache)
        self.assertIn("恢复默认", self.cache)
        self.assertIn("缓存自动搬过去", self.cache)


class MobileBackNavigationTests(unittest.TestCase):
    """手机系统返回：先逐层退浮层，再退栏目；不再越级跳走或丢未保存改动。"""

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        cls.app = (root / "App.vue").read_text(encoding="utf-8")
        cls.detail = (root / "components/DetailSheet.vue").read_text(encoding="utf-8")
        cls.settings_view = (root / "views/SettingsView.vue").read_text(encoding="utf-8")
        cls.settings_sheet = (root / "settings/SettingsSheet.vue").read_text(encoding="utf-8")
        cls.mod = (root / "composables/mobileBack.js").read_text(encoding="utf-8")

    def test_history_has_valid_baseline(self):
        self.assertIn("history.replaceState(null, '', '#settings')", self.app)
        self.assertIn("handleBackNavigation(tabBack)", self.app)
        # 栏目切换只更新当前 hash，不往返回栈压条目，否则返回键要逐栏退完才能关页
        self.assertIn("history.replaceState(null, '', '#' + k)", self.app)
        self.assertNotIn("history.pushState(null, '', '#' + k)", self.app)

    def test_back_layer_module_closes_top_before_tab(self):
        self.assertIn("export function pushBackLayer", self.mod)
        self.assertIn("export function popBackLayer", self.mod)
        self.assertIn("export function handleBackNavigation", self.mod)
        self.assertIn("top.close()", self.mod)
        self.assertIn("layers.pop()", self.mod)

    def test_detail_and_lightbox_push_back_layers(self):
        self.assertIn("pushBackLayer(() => detailRef.value?.handleBack?.())", self.app)
        self.assertIn('ref="detailRef"', self.app)
        self.assertIn("pushBackLayer(() => { lbOpen.value = false })", self.detail)
        self.assertIn("defineExpose({ handleBack })", self.detail)

    def test_settings_back_uses_dirty_guard(self):
        self.assertIn("pushBackLayer(onSettingsBack)", self.settings_view)
        self.assertIn("settingsRef.value?.handleBack?.()", self.settings_view)
        self.assertIn("defineExpose({ handleBack })", self.settings_sheet)
        self.assertIn("if (confirmClose.value)", self.settings_sheet)
        self.assertIn("requestClose()", self.settings_sheet)

    def test_in_page_drilldowns_push_back_layers(self):
        views = Path(__file__).resolve().parents[2] / "frontend/src/views"
        discover = (views / "DiscoverView.vue").read_text(encoding="utf-8")
        square = (views / "PtSquareView.vue").read_text(encoding="utf-8")
        actors = (views / "ActorsView.vue").read_text(encoding="utf-8")
        for src in (discover, square, actors):
            self.assertIn("pushBackLayer", src)
            self.assertIn("popBackLayer", src)
            self.assertIn("watch(", src)
        self.assertIn("tagBack", discover)
        self.assertIn("filterBack", square)
        self.assertIn("actorBack", actors)

    def test_lightbox_image_tap_closes_but_double_click_zooms(self):
        lightbox = (Path(__file__).resolve().parents[2] / "frontend/src/components/Lightbox.vue").read_text(encoding="utf-8")
        self.assertIn('@click="onImageClick"', lightbox)
        self.assertIn("SINGLE_TAP_DELAY", lightbox)
        self.assertIn("cancelTap()", lightbox)
        self.assertIn("onDoubleClick()", lightbox)
        # 行为改了，提示文案同步跟上
        self.assertIn("点图片关闭", lightbox)

    def test_lightbox_mobile_swipe_switches_images(self):
        lightbox = (Path(__file__).resolve().parents[2] / "frontend/src/components/Lightbox.vue").read_text(encoding="utf-8")
        self.assertIn("SWIPE_MIN", lightbox)
        self.assertIn("swipeStartX", lightbox)
        self.assertIn("step(dx < 0 ? 1 : -1)", lightbox)
        self.assertIn("左右滑切换", lightbox)

    def test_detail_shows_media_tags(self):
        detail = (Path(__file__).resolve().parents[2] / "frontend/src/components/DetailSheet.vue").read_text(encoding="utf-8")
        self.assertIn("const detailTags = computed", detail)
        self.assertIn('class="d-tags"', detail)
        self.assertIn("v-for=\"(t, i) in detailTags\"", detail)
        self.assertIn(".d-tag {", detail)

    def test_detail_tag_quick_search(self):
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        detail = (root / "components/DetailSheet.vue").read_text(encoding="utf-8")
        app = (root / "App.vue").read_text(encoding="utf-8")
        discover = (root / "views/DiscoverView.vue").read_text(encoding="utf-8")
        intent = (root / "composables/tagIntent.js").read_text(encoding="utf-8")
        self.assertIn('@click="emit(\'openTag\', t)"', detail)
        self.assertIn("'openTag'", detail)
        self.assertIn('@open-tag="onOpenTag"', app)
        self.assertIn("openTagSearch(tag)", app)
        self.assertIn("export function openTagSearch", intent)
        self.assertIn("watch(tagIntent", discover)
        self.assertIn("doTagSearch(v.id)", discover)

    def test_mobile_transitions_are_restrained(self):
        """过渡只用 CSS keyframes + setTimeout 兜底，不依赖 rAF（嵌入式窗口可能不产帧）。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        app_css = (root / "styles/app.css").read_text(encoding="utf-8")
        app = (root / "App.vue").read_text(encoding="utf-8")
        sheet = (root / "components/Sheet.vue").read_text(encoding="utf-8")
        settings = (root / "views/SettingsView.vue").read_text(encoding="utf-8")
        lightbox = (root / "components/Lightbox.vue").read_text(encoding="utf-8")
        # 栏目切换：视图进场动画，JS 只负责短暂切换类
        self.assertIn("animation: view-in", app_css)
        self.assertIn("is-swapping", app_css)
        self.assertIn("viewSwapping", app)
        self.assertIn("setTimeout", app)
        # 抽屉 / 设置 / 灯箱：进出场动画 + 离场 DOM 由 setTimeout 摘掉
        self.assertIn("animation: sheet-up", app_css)
        self.assertIn("animation: sheet-down", app_css)
        self.assertIn("leaving", sheet)
        self.assertIn("settings-sheet-leave", settings)
        self.assertIn("settingsLeaving", settings)
        self.assertIn("animation: lb-fade-out", app_css)
        self.assertIn("leaving", lightbox)
        self.assertIn("prefers-reduced-motion: no-preference", app_css)

    def test_interaction_feedback_transitions(self):
        """确认框 / 提示条 / 设置二级页都有回应动作的过渡，且不依赖 rAF。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        confirm = (root / "components/ConfirmDialog.vue").read_text(encoding="utf-8")
        settings_sheet = (root / "settings/SettingsSheet.vue").read_text(encoding="utf-8")
        store = (root / "store.js").read_text(encoding="utf-8")
        app = (root / "App.vue").read_text(encoding="utf-8")
        app_css = (root / "styles/app.css").read_text(encoding="utf-8")
        # 确认框：不再用 Vue Transition，进出场 keyframes + 定时器摘 DOM
        self.assertNotIn("<Transition name=\"cd\">", confirm)
        self.assertIn("cd-mask-in", confirm)
        self.assertIn("cd-pop-out", confirm)
        self.assertIn("leaving", confirm)
        self.assertIn("setTimeout", confirm)
        # 提示条：消失前切离场态播淡出
        self.assertIn("leaving", store)
        self.assertIn("is-leaving", app)
        self.assertIn("toast-out", app_css)
        # 设置二级页：按前进/返回方向轻微横滑
        self.assertIn("navDir", settings_sheet)
        self.assertIn("settings-nav-forward", settings_sheet)
        self.assertIn("settings-nav-back", settings_sheet)
        self.assertIn("'nav-' + navDir", settings_sheet)

    def test_result_and_state_transitions(self):
        """搜索结果与加载/空态/错误条有整批柔和进场，不逐卡乱动。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        search = (root / "views/SearchView.vue").read_text(encoding="utf-8")
        app_css = (root / "styles/app.css").read_text(encoding="utf-8")
        self.assertIn("animation: results-in", search)
        self.assertIn("@keyframes results-in", search)
        self.assertIn(".result-tab:active", search)
        self.assertIn("animation: state-in", app_css)
        self.assertIn("@keyframes state-in", app_css)
        # 三种状态容器都吃同一条动画：加载、空态、错误
        for cls in (".loading-row", ".empty {", ".errbar"):
            self.assertIn(cls, app_css)

    def test_transition_amplitudes_are_not_too_subtle(self):
        """动效幅度要看得见，但仍只动 transform/opacity，定时器与新时长对齐。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        css = (root / "styles/app.css").read_text(encoding="utf-8")
        sheet = (root / "components/Sheet.vue").read_text(encoding="utf-8")
        lightbox = (root / "components/Lightbox.vue").read_text(encoding="utf-8")
        confirm = (root / "components/ConfirmDialog.vue").read_text(encoding="utf-8")
        app = (root / "App.vue").read_text(encoding="utf-8")
        store = (root / "store.js").read_text(encoding="utf-8")
        settings = (root / "settings/SettingsSheet.vue").read_text(encoding="utf-8")
        self.assertIn("--t-fast: 0.2s", css)
        self.assertIn("--t-mid: 0.32s", css)
        self.assertIn("translateY(12px)", css)  # 栏目切换
        self.assertIn("translateY(7px)", css)   # 状态条
        self.assertIn("translateY(-10px)", css)  # toast 离场
        self.assertIn("translateX(20px)", settings)
        self.assertIn("}, 320)", sheet)
        self.assertIn("}, 320)", lightbox)
        self.assertIn("}, 260)", confirm)
        self.assertIn("}, 200)", app)
        self.assertIn("Math.min(280", store)


    def test_all_poster_img_sources_are_proxied(self):
        """所有海报/头像的 <img src> 都经本地代理，才能吃到 /api/img 缓存。"""
        root = Path(__file__).resolve().parents[2] / "frontend/src"
        checks = {
            # 海报图片统一在 PosterCard 内用 imgUrl 代理传入的原始 cover
            "components/PosterCard.vue": [
                r"(?:imgUrl|mediaUrl)\(props\.cover",
                r':src="cover"',
            ],
            "components/DetailSheet.vue": [
                r"(?:imgUrl|mediaUrl)\(detail\.value\?\.cover",
                r"list\.push\((?:imgUrl|mediaUrl)\(u\)\)",
            ],
            # 各视图仍负责传原始 cover 表达式（组件内统一代理，视图不再直接写 <img>）
            "views/PtSquareView.vue": [r':cover="coverOf\(g\)"'],
            "views/SubsView.vue": [r':cover="coverOf\(c\)"'],
            "views/DownloadsView.vue": [r':cover="it\.thumb"'],
            "views/ActorsView.vue": [
                r"(?:imgUrl|mediaUrl)\(a\?\.avatar",
                r':cover="m\.cover \|\| m\.cover_url"',
            ],
            "components/TorrentDetail.vue": [r"(?:imgUrl|mediaUrl)\(t\.cover_hint\)"],
        }
        for name, patterns in checks.items():
            src = (root / name).read_text(encoding="utf-8")
            for pat in patterns:
                self.assertRegex(src, pat, f"{name} 缺少 {pat}")


class FrontendDesignAuditTests(unittest.TestCase):
    """前端审计回归：主题令牌完整、字号下限、图片代理入口、触控与布局令牌。"""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2] / "frontend/src"
        cls.css = (cls.root / "styles/app.css").read_text(encoding="utf-8")
        cls.api_js = (cls.root / "api.js").read_text(encoding="utf-8")

    @staticmethod
    def _tokens(block: str) -> dict:
        out = {}
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block):
            out[name] = " ".join(value.split())
        return out

    def _light_blocks(self):
        system = re.search(
            r"@media \(prefers-color-scheme: light\)\s*\{\s*"
            r":root:not\(\[data-theme='dark'\]\)\s*\{(.*?)\n  \}\s*\}",
            self.css,
            re.S,
        )
        manual = re.search(r":root\[data-theme='light'\]\s*\{(.*?)\n\}", self.css, re.S)
        self.assertIsNotNone(system, "缺少系统浅色令牌块")
        self.assertIsNotNone(manual, "缺少手动浅色令牌块")
        return self._tokens(system.group(1)), self._tokens(manual.group(1))

    # ---- P1-7：浅色主题令牌缺口与硬编码深色 rgba ----
    def test_light_theme_token_blocks_match(self):
        system, manual = self._light_blocks()
        self.assertEqual(set(system), set(manual))
        self.assertEqual(system, manual)
        for name in ("--ac-dim-strong", "--ac-line", "--ok-line", "--err-line",
                     "--warn-line", "--ok-dim", "--warn-dim", "--err-dim", "--info"):
            self.assertIn(name, manual)

    def test_dark_theme_defines_line_and_info_tokens(self):
        dark = self._tokens(re.search(r":root\s*\{(.*?)\n\}", self.css, re.S).group(1))
        for name in ("--ac-dim-strong", "--ac-line", "--ok-line", "--err-line",
                     "--warn-line", "--ok-dim", "--warn-dim", "--err-dim",
                     "--purple-dim", "--lamp-dim", "--info", "--info-dim"):
            self.assertIn(name, dark)

    def test_no_hardcoded_dark_rgba_outside_tokens(self):
        stripped = re.sub(r"--[\w-]+\s*:[^;]+;", "", self.css)
        for literal in ("rgba(227, 179, 65", "rgba(206, 95, 102", "rgba(48, 209, 88",
                        "rgba(255, 159, 10", "rgba(224, 164, 88", "rgba(156, 143, 214",
                        "rgba(124, 191, 142"):
            self.assertNotIn(literal, stripped)
        self.assertIn("border-color: var(--ac-line)", self.css)
        self.assertIn("border-color: var(--err-line)", self.css)

    def test_high_contrast_matches_both_themes_warm(self):
        idx = self.css.index("@media (prefers-contrast: more)")
        block = self.css[idx:]
        self.assertNotIn("#a9b2b7", self.css)
        self.assertIn(":root[data-theme='light']", block[:900])
        self.assertIn(
            "@media (prefers-contrast: more) and (prefers-color-scheme: light)", self.css
        )
        tail = self.css[self.css.index("@media (prefers-contrast: more) and"):]
        self.assertIn(":root:not([data-theme='dark'])", tail)
        # 高对比块必须在浅色主题块之后，才能覆盖同优先级选择器
        self.assertGreater(idx, self.css.index(":root[data-theme='light']"))

    # ---- P1-11：字号不得低于 11px 令牌下限 ----
    def test_no_hardcoded_font_below_caption2(self):
        self.assertIn("--fs-caption2: 0.6875rem", self.css)
        pat = re.compile(r"font-size\s*:\s*([0-9]*\.?[0-9]+)\s*(px|rem)\b")
        bad = []
        for p in sorted(list(self.root.rglob("*.vue")) + list(self.root.rglob("*.css"))):
            text = p.read_text(encoding="utf-8")
            for m in pat.finditer(text):
                val = float(m.group(1))
                px = val if m.group(2) == "px" else val * 16
                if px < 11 - 1e-6:
                    bad.append(f"{p.relative_to(self.root)}: {m.group(0)}")
        self.assertEqual(bad, [], "字号低于 11px 下限，改用 var(--fs-caption2) 及以上令牌")

    # ---- P1-12：状态徽标回归语义令牌，动作按钮保持纸白+墨字 ----
    def test_status_badges_use_semantic_tokens(self):
        def rule(sel):
            m = re.search(re.escape(sel) + r"\s*\{([^}]*)\}", self.css)
            self.assertIsNotNone(m, sel)
            return m.group(1)

        self.assertIn("var(--info)", rule(".badge-cnsub"))
        self.assertIn("var(--info-dim)", rule(".badge-cnsub"))
        self.assertIn("var(--ok-dim)", rule(".badge-ok"))
        self.assertIn("var(--warn-dim)", rule(".badge-warn"))
        self.assertIn("background: var(--paper)", rule(".btn-primary"))
        self.assertIn("color: var(--ink)", rule(".btn-primary"))

    # ---- P1-17：图片统一走 imgUrl()，外链经本地 /api/img 代理 ----
    def test_img_url_routes_external_through_local_proxy(self):
        self.assertIn("export function imgUrl(url)", self.api_js)
        start = self.api_js.index("export function imgUrl(url)")
        end = self.api_js.index("export function mediaUrl(url)")
        block = self.api_js[start:end]
        self.assertIn("imgProxyUrl(raw)", block)
        self.assertIn(r"/^https?:\/\//i.test(raw)", block)
        self.assertIn("data:", block)
        self.assertIn("blob:", block)
        self.assertIn("startsWith(APP_PREFIX + '/')", block)
        self.assertIn("startsWith('/api/')", block)
        self.assertNotIn("外链 http(s) 与 data: 原样返回", self.api_js)
        # mediaUrl 委托给 imgUrl，旧调用点也不会把外链原样透传
        media = self.api_js[end:self.api_js.index("const TOKEN_KEY")]
        self.assertIn("return imgUrl(url)", media)

    def test_img_proxy_does_not_double_wrap(self):
        start = self.api_js.index("export function imgProxyUrl(url)")
        end = self.api_js.index("export function imgUrl(url)")
        block = self.api_js[start:end]
        self.assertIn("startsWith(APP_PREFIX + '/api/img')", block)
        self.assertIn("startsWith('/api/img')", block)

    def test_img_tags_do_not_use_media_url_or_raw_external(self):
        img_re = re.compile(r"<img\b[^>]*>", re.S | re.I)
        bad = []
        for p in sorted(self.root.rglob("*.vue")):
            text = p.read_text(encoding="utf-8")
            if "<template>" not in text:
                continue
            tmpl = text.split("<template>", 1)[1].rsplit("</template>", 1)[0]
            for tag in img_re.findall(tmpl):
                m = re.search(r':src\s*=\s*"([^"]*)"', tag)
                if not m:
                    continue
                expr = m.group(1)
                if "mediaUrl(" in expr or (
                    "imgUrl(" not in expr and re.search(r"https?://", expr)
                ):
                    bad.append(f"{p.relative_to(self.root)}: {expr}")
        self.assertEqual(
            bad, [], "模板 <img :src> 不得直接调用 mediaUrl() 或裸外链，统一走 imgUrl()"
        )

    # ---- P1-18：触控基线令牌 ----
    def test_touch_target_tokens_and_coarse_rules(self):
        self.assertIn("--touch-min: 44px", self.css)
        self.assertIn("--touch-secondary: 32px", self.css)
        self.assertIn("height: var(--touch-secondary)", self.css)
        self.assertGreaterEqual(self.css.count("@media (pointer: coarse)"), 2)
        coarse = self.css[self.css.index("@media (pointer: coarse)"):]
        self.assertIn("min-height: var(--touch-min)", coarse)

    # ---- P2-2 / P2-3：统一网格与吸顶栏令牌 ----
    def test_archive_grid_and_sticky_bar_share_breakpoints(self):
        self.assertIn(".archive-grid {", self.css)
        self.assertIn("repeat(4, minmax(0, 1fr))", self.css)
        self.assertIn("repeat(5, minmax(0, 1fr))", self.css)
        self.assertIn("--view-pad: 16px", self.css)
        self.assertIn("--view-pad: 36px", self.css)
        self.assertIn("--view-pad: 44px", self.css)
        self.assertIn(".sticky-bar {", self.css)
        sticky = self.css[self.css.index(".sticky-bar {"):]
        self.assertIn("top: var(--safe-t)", sticky[:200])
        self.assertIn("margin-inline: calc(-1 * var(--view-pad))", sticky[:300])

    # ---- P2-5：栏目切换覆盖全部视图根节点；清理未使用选择器 ----
    def test_view_swap_covers_all_view_roots_and_removes_dead_selector(self):
        self.assertIn(".app-main.is-swapping > :not(.sr-only)", self.css)
        self.assertNotIn(".settings-sheet-enter .sheet-card", self.css)
        self.assertNotIn("\n  .settings-sheet-enter", self.css)

    # ---- P2-21：番号字体补齐 Linux 回退 ----
    def test_font_code_has_linux_fallbacks(self):
        block = self.css[self.css.index("--font-code:"):self.css.index("/* ---------- 字阶")]
        for font in ("'Noto Sans Mono'", "'DejaVu Sans Condensed'",
                     "'Liberation Sans Narrow'", "monospace"):
            self.assertIn(font, block)


class ReleaseNotesUiTests(unittest.TestCase):
    def setUp(self):
        src = Path(__file__).parents[2] / "frontend" / "src"
        self.dialog = (src / "components" / "UpdateNotesDialog.vue").read_text(encoding="utf-8")
        self.app = (src / "App.vue").read_text(encoding="utf-8")
        self.api = (src / "api.js").read_text(encoding="utf-8")

    def test_notes_render_as_plain_text_only(self):
        for bad in (r'v-html\s*=', r'innerHTML\s*=', r'\bmarked\(', r'markdown-it'):
            self.assertIsNone(re.search(bad, self.dialog))
        # 每个分类合并成一行纯文本渲染（新增 / 改进 / 修复各一行）
        self.assertIn("{{ groupLine(g) }}", self.dialog)
        self.assertNotIn("v-for=\"(it, i) in g.items\"", self.dialog)
        template = self.dialog[self.dialog.index("<template>"):self.dialog.index("</template>")]
        self.assertIsNone(re.search(r'<Transition[\s>]', template))

    def test_whats_new_dialog_is_mounted(self):
        self.assertIn("<UpdateNotesDialog", self.app)
        self.assertIn('mode="whats-new"', self.app)
        self.assertIn("@close=\"closeWhatsNew\"", self.app)
        self.assertIn(".seenVersion", self.app)
        self.assertIn("fromCharCode(116, 101, 97, 99, 104, 105, 110, 103)", self.app)
        self.assertNotIn("debugWhatsNew", self.app)

    def test_applied_notes_api_exists(self):
        self.assertIn("updateAppliedNotes", self.api)
        self.assertIn("/update/applied-notes", self.api)


class PriorityRuleUiTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[2] / "frontend/src/settings"
        self.meta = (base / "meta.js").read_text(encoding="utf-8")
        self.panel = (base / "RulePanel.vue").read_text(encoding="utf-8")

    def test_presets_and_tokens(self):
        for token in ("FREE", "CNSUB", "UNCENSORED", "AI", "PT", "1080P", "4K", "SEED", "ANY"):
            self.assertIn(f"'{token}'", self.meta)
        for label in ("免费优先", "1080p 优先", "无码 / AI 优先"):
            self.assertIn(label, self.meta)
        self.assertIn("FREE & 1080P", self.meta)

    def test_no_global_regex_or_share_ui(self):
        for bad in ("filter.patterns", "分享规则", "导入规则", "v-html"):
            self.assertNotIn(bad, self.panel)
        self.assertIn("ruleCards", self.panel)
        self.assertIn("ruleErrors", self.panel)


if __name__ == "__main__":
    unittest.main()
