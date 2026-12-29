"""原版后端移植层：runtime 单例、契约路由挂载、认证豁免、后台任务生命周期。

全部离线：compat 路由只做路由存在性与认证检查，不触发真实站点/下载器请求。
"""

import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main
from test_audit_auth import UnixGateway

PREFIX = "/app/teaching"
UI = {"X-Teaching-UI": "1"}
GATEWAY = {"x-trim-userid": "1000"}


class LegacyBackendTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui, exist_ok=True)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(UnixGateway(self.app))
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            self.token = fh.read().strip()

    def test_runtime_data_dir_follows_app_data_dir(self):
        import backend.config as legacy_config
        import backend.runtime as legacy_runtime

        self.assertEqual(os.environ["TEACHING_DATA_DIR"], os.path.abspath(self.data))
        self.assertEqual(
            os.path.abspath(str(legacy_config.DATA_DIR)), os.path.abspath(self.data)
        )
        self.assertEqual(
            os.path.abspath(str(legacy_runtime.db.db_path)),
            os.path.abspath(os.path.join(self.data, "teaching.db")),
        )

    def test_no_second_fastapi_app_in_legacy_main(self):
        """原版 main.py 只作参考（_orig_main.py），不得被当作模块加载。"""
        import backend

        self.assertFalse(hasattr(backend, "main"))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(backend.__file__), "main.py")))

    def test_compat_routes_mounted(self):
        import backend.api.compat as compat

        paths = {getattr(r, "path", "") for r in compat.router.routes}
        self.assertIn("/api/bootstrap", paths)
        self.assertIn("/api/sites", paths)
        self.assertIn("/api/downloads", paths)
        # 静态 catch-all 必须排在 compat 之后，否则 /api/* 会被它吃掉。
        # FastAPI 0.133 起 include_router 以 _IncludedRouter 包装挂载（original_router），
        # 旧版直接展开为扁平 app.routes；两种形态都要能按顺序展开检查。
        def flatten(routes):
            out = []
            for r in routes:
                if hasattr(r, "original_router"):
                    out.extend(flatten(getattr(r.original_router, "routes", [])))
                elif hasattr(r, "routes"):
                    out.extend(flatten(r.routes))
                else:
                    out.append(getattr(r, "path", ""))
            return out

        route_paths = flatten(self.app.routes)
        self.assertLess(
            route_paths.index("/api/bootstrap"), route_paths.index("/{full_path:path}")
        )

    def test_compat_requires_auth(self):
        resp = self.client.get(f"{PREFIX}/api/bootstrap")
        self.assertEqual(resp.status_code, 401)

    def test_compat_accepts_gateway_identity(self):
        resp = self.client.get(f"{PREFIX}/api/sites", headers=GATEWAY)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("success", resp.json())

    def test_compat_accepts_same_origin_ui_header(self):
        resp = self.client.get(
            f"{PREFIX}/api/sites",
            headers={**UI, "Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(resp.status_code, 200)

    def test_compat_accepts_cross_site_ui_header(self):
        # 只读兼容内嵌浏览器的 cross-site 标记，UI 头不证明写请求身份。
        resp = self.client.get(
            f"{PREFIX}/api/sites",
            headers={**UI, "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(resp.status_code, 200)

    def test_compat_accepts_bearer_token(self):
        resp = self.client.get(
            f"{PREFIX}/api/sites", headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp.status_code, 200)

    def test_ui_header_waives_native_gate(self):
        resp = self.client.get(f"{PREFIX}/api/config", headers={**UI, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(resp.status_code, 200)
        resp_embedded = self.client.get(f"{PREFIX}/api/config", headers={**UI, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(resp_embedded.status_code, 200)

    def test_native_routes_still_present(self):
        for path in (
            "/api/health",
            "/api/config",
            "/api/update/check",
            "/api/download/tasks",
        ):
            methods = {getattr(r, "path", "") for r in self.app.routes}
            self.assertIn(path, methods, path)

    def test_lifespan_starts_and_stops_background(self):
        import backend.runtime as legacy_runtime

        calls = []
        original_start, original_stop = legacy_runtime.start_background, legacy_runtime.stop_background
        legacy_runtime.start_background = lambda: calls.append("start")
        legacy_runtime.stop_background = lambda: calls.append("stop")
        try:
            with TestClient(self.app):
                self.assertEqual(calls, ["start"])
        finally:
            legacy_runtime.start_background = original_start
            legacy_runtime.stop_background = original_stop
        self.assertEqual(calls, ["start", "stop"])

    def test_background_objects_expose_start_stop(self):
        import backend.runtime as legacy_runtime

        for name in ("push_queue", "sub_scheduler", "scrape_monitor"):
            obj = getattr(legacy_runtime, name)
            self.assertTrue(callable(getattr(obj, "start", None)), name)
            self.assertTrue(callable(getattr(obj, "stop", None)), name)


class LegacyAuthTokenTests(TempDirMixin):
    def test_token_file_prefers_auth_token(self):
        import backend.auth as legacy_auth
        import backend.config as legacy_config

        with open(os.path.join(self.tmp, "auth_token"), "w", encoding="utf-8") as fh:
            fh.write("primary-token\n")
        with open(os.path.join(self.tmp, "auth_token.txt"), "w", encoding="utf-8") as fh:
            fh.write("legacy-token\n")
        original = legacy_config.DATA_DIR
        try:
            from pathlib import Path

            legacy_config.DATA_DIR = Path(self.tmp)
            self.assertEqual(legacy_auth.get_token(), "primary-token")
            os.remove(os.path.join(self.tmp, "auth_token"))
            self.assertEqual(legacy_auth.get_token(), "legacy-token")
        finally:
            legacy_config.DATA_DIR = original


if __name__ == "__main__":
    unittest.main()
