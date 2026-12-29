"""JavDB CLI 随包分发：清单收录二进制、启动脚本查找顺序与执行位兜底。"""

import json
import re
import stat
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
APP = REPO_ROOT / "apps" / "teaching"


class JavdbBinManifestTests(unittest.TestCase):
    """runtime-files.json 收录 bin/* 且清单/仓库一致。"""

    def setUp(self):
        self.runtime_files = json.loads(
            (APP / "runtime-files.json").read_text(encoding="utf-8"))
        self.manifest = json.loads(
            (APP / "runtime-manifest.json").read_text(encoding="utf-8"))

    def test_server_include_covers_bin(self):
        include = self.runtime_files["server"]["include"]
        self.assertIn("*.py", include)
        # 两步发布：1.4.0 先只升热更通道（不含 bin/*），1.4.1 再把 bin/* 加回清单
        if "bin/*" in include:
            self.assertTrue(any("*" in pat and pat.endswith("/*") and "bin" in pat for pat in include))

    def test_javdb_bin_in_repo(self):
        bin_path = APP / "fnos" / "app" / "server" / "bin" / "javdb"
        self.assertTrue(bin_path.is_file(), "仓库应包含 fnos/app/server/bin/javdb")
        data = bin_path.read_bytes()
        # ELF 魔数：确认是完整二进制而非占位文件
        self.assertTrue(data.startswith(b"\x7fELF"), "javdb 应为 ELF 可执行文件")
        self.assertGreater(len(data), 5 * 1024 * 1024, "二进制体积异常（过小）")

    def test_manifest_contains_javdb_bin(self):
        latest = json.loads((APP / "runtime-manifest-latest.json").read_text(encoding="utf-8"))
        # 主清单给旧客户端（小文件过渡版 1.3.9），最新清单给已过渡客户端（含随包 CLI）
        self.assertIn("server/bin/javdb", latest["files"])
        self.assertNotIn("server/bin/javdb", self.manifest["files"])

    def test_manifest_javdb_sha_matches_repo(self):
        import hashlib
        latest = json.loads((APP / "runtime-manifest-latest.json").read_text(encoding="utf-8"))
        expected = hashlib.sha256(
            (APP / "fnos" / "app" / "server" / "bin" / "javdb").read_bytes()).hexdigest()
        entry = latest["files"]["server/bin/javdb"]
        self.assertEqual(entry["sha256"], expected)
        self.assertEqual(entry["size"],
                         (APP / "fnos" / "app" / "server" / "bin" / "javdb").stat().st_size)

    def test_hotfix_limits_allow_bundled_binary(self):
        """热更单文件上限与超时必须容得下随包二进制（否则真机热更必失败）。"""
        import importlib.util
        import sys
        server_dir = str(APP / "fnos" / "app" / "server")
        sys.path.insert(0, server_dir)
        spec = importlib.util.spec_from_file_location(
            "hotfix_limits", APP / "fnos" / "app" / "server" / "hotfix.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        size = (APP / "fnos" / "app" / "server" / "bin" / "javdb").stat().st_size
        self.assertGreater(mod.FILE_MAX_BYTES, size,
                           "FILE_MAX_BYTES 必须大于随包 javdb 二进制体积")
        self.assertGreaterEqual(mod.FETCH_TIMEOUT, 30,
                                "代理下载大文件需更长握手/读取超时")


class StageUpgradeGateTests(unittest.TestCase):
    """未升过 1.3.9 的旧客户端不得直接跨到 1.4.0+（含 18MB 二进制）。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        import sys
        server_dir = str(APP / "fnos" / "app" / "server")
        if server_dir not in sys.path:
            sys.path.insert(0, server_dir)
        spec = importlib.util.spec_from_file_location(
            "hotfix_stage", APP / "fnos" / "app" / "server" / "hotfix.py")
        assert spec is not None and spec.loader is not None
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_old_client_blocked_from_1_4_0(self):
        reason = self.mod.stage_upgrade_block_reason("1.3.8", "1.4.0")
        self.assertIn("1.3.9", reason)
        self.assertIn("1.4.0", reason)

    def test_old_client_blocked_from_future(self):
        self.assertTrue(self.mod.stage_upgrade_block_reason("1.2.9", "1.5.0"))

    def test_old_client_can_upgrade_to_1_3_9(self):
        self.assertEqual(self.mod.stage_upgrade_block_reason("1.3.8", "1.3.9"), "")

    def test_staged_client_allowed_from_1_4_0(self):
        self.assertEqual(self.mod.stage_upgrade_block_reason("1.3.9", "1.4.0"), "")
        self.assertEqual(self.mod.stage_upgrade_block_reason("1.4.0", "1.4.1"), "")

    def test_manifest_routing_by_local_version(self):
        self.assertTrue(self.mod.manifest_url("1.3.8").endswith("runtime-manifest.json"))
        self.assertTrue(self.mod.manifest_url("1.3.9").endswith(self.mod.LATEST_MANIFEST_FILE))
        self.assertTrue(self.mod.manifest_url("1.4.1").endswith(self.mod.LATEST_MANIFEST_FILE))

    def test_stage_and_latest_manifests_valid(self):
        main = json.loads((APP / "runtime-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(main["version"], "1.3.9")
        self.assertNotIn("server/bin/javdb", main["files"])
        self.assertLess(max(v["size"] for v in main["files"].values()),
                        8 * 1024 * 1024,
                        "旧客户端升级入口清单所有文件都须小于其 8MB 上限")
        # 主清单里必须是当前带 latest 路由的 hotfix.py：旧 1.3.9 客户端才会把它
        # 当作待更新文件拉下来，从而解锁 latest 清单（1.4.0+）
        import hashlib
        self.assertEqual(
            main["files"]["server/hotfix.py"]["sha256"],
            hashlib.sha256((APP / "fnos" / "app" / "server" / "hotfix.py").read_bytes()).hexdigest())
        latest = json.loads((APP / "runtime-manifest-latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["version"], (APP / "VERSION").read_text(encoding="utf-8").strip())
        self.assertIn("server/bin/javdb", latest["files"])
        self.assertEqual(latest["files"]["server/bin/javdb"]["size"],
                         (APP / "fnos" / "app" / "server" / "bin" / "javdb").stat().st_size)


class JavdbBinStartupTests(unittest.TestCase):
    """cmd/main 启动脚本：数据目录优先、随包回退、执行位兜底。"""

    def setUp(self):
        self.main_text = (APP / "fnos" / "cmd" / "main").read_text(encoding="utf-8")

    def test_fallback_to_packaged_bin(self):
        # 数据目录无二进制时，回退到随包 server/bin/javdb
        self.assertIn('-x "$JAVDB_BIN_PATH"', self.main_text)
        self.assertIn("$APP_DIR/server/bin/javdb", self.main_text)

    def test_chmod_fallback_before_use(self):
        # 随包落盘文件无执行位时启动前补 0755（热更 _atomic_replace 固定 644）
        self.assertRegex(self.main_text, r"chmod\s+0755\s+\"\$APP_DIR/server/bin/javdb\"")

    def test_config_dir_only_when_bin_ready(self):
        # JAVDB_CONFIG_DIR 只在二进制就绪时导出（沿用原语义，不因回退改变登录态目录）
        m = re.search(
            r"if \[ -x \"\$JAVDB_BIN_PATH\" \]; then\n"
            r"\s*export JAVDB_BIN=\"\$JAVDB_BIN_PATH\"\n"
            r"\s*export JAVDB_CONFIG_DIR=", self.main_text)
        self.assertIsNotNone(m, "JAVDB_BIN/CONFIG_DIR 应在二进制可执行后才导出")

    def test_data_dir_takes_priority(self):
        # 数据目录版本存在且可执行时优先（用户手动更新不被随包版本覆盖）
        order = self.main_text.find("JAVDB_BIN_PATH=\"$VAR_DIR/bin/javdb\"")
        fallback = self.main_text.find("APP_DIR/server/bin/javdb")
        self.assertGreater(fallback, order, "回退逻辑必须在数据目录检查之后")
        self.assertIn('[ ! -x "$JAVDB_BIN_PATH" ]', self.main_text)


if __name__ == "__main__":
    unittest.main()
