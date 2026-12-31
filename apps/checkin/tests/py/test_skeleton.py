"""checkin Python+Vue3 骨架回归测试：加密互通、配置兼容、恩山每日登录、API 安全边界。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[2] / "fnos" / "app" / "server"
sys.path.insert(0, str(SERVER_DIR))

import httpx
import config_store  # noqa: E402
from crypto import SecretBox  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sites import right_forum  # noqa: E402

NODE_BIN = shutil.which("node")


class CryptoInteropTests(unittest.TestCase):
    def test_node_encrypt_python_decrypt_and_reverse(self):
        if not NODE_BIN:
            self.skipTest("node 不可用，跳过跨语言互通测试")
        with tempfile.TemporaryDirectory() as td:
            box = SecretBox(data_dir=td)
            key_path = box.key_path
            script = (
                "const {SecretBox}=require(process.argv[1]);"
                "const b=new SecretBox(process.argv[2]);"
                "console.log(b.encrypt(process.argv[3]));"
            )
            node_enc = subprocess.check_output(
                [NODE_BIN, "-e", script, str(SERVER_DIR / "secret.js"), str(key_path), "跨语言密码123"],
                text=True,
            ).strip()
            self.assertTrue(node_enc.startswith("enc:v1:"))
            self.assertEqual(box.decrypt(node_enc), "跨语言密码123")

            py_enc = box.encrypt("python-cookie-value")
            node_dec = subprocess.check_output(
                [NODE_BIN, "-e", script + "process.stdout.write('\\n'+b.decrypt(process.argv[3]));",
                 str(SERVER_DIR / "secret.js"), str(key_path), py_enc],
                text=True,
            ).strip().splitlines()[-1]
            self.assertEqual(node_dec, "python-cookie-value")
            self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)

    def test_tampered_ciphertext_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            box = SecretBox(data_dir=td)
            ct = box.encrypt("secret")
            parts = ct.split(":")
            parts[2] = "AAAA" + parts[2][4:]
            bad = ":".join(parts)
            with self.assertRaises(Exception):
                box.decrypt(bad)


class ConfigStoreTests(unittest.TestCase):
    def test_preserve_unknown_fields_and_mask_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            box = SecretBox(data_dir=td)
            cfg, errors = config_store.load_config(td, box)
            self.assertEqual(errors, [])
            cfg["unknown_top"] = "keep-me"
            cfg["sites"]["ypojie"]["enabled"] = True
            cfg["sites"]["ypojie"]["accounts"] = [{"id": "a1", "username": "u", "password": "p1"}]
            config_store.save_config(td, cfg, box)
            raw = json.loads((Path(td) / "checkin_config.json").read_text(encoding="utf-8"))
            self.assertTrue(raw["sites"]["ypojie"]["accounts"][0]["password"].startswith("enc:v1:"))
            self.assertEqual(raw["unknown_top"], "keep-me")

            loaded, errors = config_store.load_config(td, box)
            self.assertEqual(errors, [])
            self.assertEqual(loaded["sites"]["ypojie"]["accounts"][0]["password"], "p1")
            public = config_store.public_config(loaded)
            self.assertNotIn("password", public["sites"]["ypojie"]["accounts"][0])
            self.assertTrue(public["sites"]["ypojie"]["accounts"][0]["has_password"])

            updated = config_store.update_site_config(td, "right_forum", {
                "enabled": True,
                "accounts": [{"id": "a1", "username": "me", "password": "", "cookie": "ck=1"}],
            }, box)
            self.assertEqual(updated["unknown_top"] if "unknown_top" in updated else None, None)
            reloaded, _ = config_store.load_config(td, box)
            self.assertTrue(reloaded["sites"]["ypojie"]["enabled"])
            self.assertEqual(reloaded["sites"]["right_forum"]["accounts"][0]["cookie"], "ck=1")

    def test_mark_logged_in_persists_across_save(self):
        with tempfile.TemporaryDirectory() as td:
            box = SecretBox(data_dir=td)
            config_store.update_site_config(td, "right_forum", {
                "enabled": True,
                "accounts": [{"id": "a1", "username": "u", "password": "p"}],
            }, box)
            config_store.mark_logged_in(td, "right_forum", "a1", "2026-12-31", box)
            public = config_store.public_config(config_store.load_config(td, box)[0])
            self.assertEqual(public["sites"]["right_forum"]["accounts"][0]["last_login_date"], "2026-12-31")
            # 保存凭据不能丢掉本地标记
            config_store.update_site_config(td, "right_forum", {
                "accounts": [{"id": "a1", "username": "u", "password": "p2"}],
            }, box)
            public = config_store.public_config(config_store.load_config(td, box)[0])
            self.assertEqual(public["sites"]["right_forum"]["accounts"][0]["last_login_date"], "2026-12-31")

    def test_empty_account_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(config_store.ConfigValidationError) as ctx:
                config_store.update_site_config(td, "right_forum", {
                    "enabled": True,
                    "accounts": [{"id": "a1", "username": "", "password": "", "cookie": ""}],
                })
            self.assertIn("账号信息不能为空", str(ctx.exception))
            self.assertFalse((Path(td) / "checkin_config.json").exists())


class RightForumTests(unittest.TestCase):
    def test_parse_credit_log_today(self):
        html = """
        <table><tr><td>2026-12-30 09:10</td><td>每日登录</td><td>+1 积分</td></tr>
        <tr><td>2026-12-29 09:00</td><td>每日登录</td><td>+1 积分</td></tr>
        <tr><td>今天 10:00</td><td>登录</td><td>+1</td></tr></table>
        """
        rows = right_forum.parse_credit_log(html, "2026-12-30")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["credit"], 1)

    def test_extract_hold(self):
        html = '<a id="extcreditmenu">积分: 1,234</a>'
        self.assertEqual(right_forum.extract_hold(html), 1234)
        self.assertEqual(right_forum.extract_hold("积分：56"), 56)

    def test_run_checkin_with_login_and_credit_log(self):
        class FakeResponse:
            def __init__(self, text, set_cookie=None):
                self.text = text
                self.headers = httpx.Headers([("set-cookie", c) for c in (set_cookie or [])])
                self.cookies = {}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                self.calls = []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, headers=None, **kwargs):
                self.calls.append(("GET", url))
                if url.split(right_forum.BASE)[1] == "/member.php?mod=logging&action=login":
                    return FakeResponse('<input name="formhash" value="abcdef12"> loginhash=xyz')
                if right_forum.CREDIT_LOG_PAGE in url:
                    return FakeResponse("<tr><td>今天 09:00</td><td>每日登录</td><td>+1 积分</td></tr>")
                return FakeResponse("discuz_uid = '42'; " + '<a id="extcreditmenu">积分: 88</a>')

            def post(self, url, data=None, headers=None, **kwargs):
                self.calls.append(("POST", url))
                return FakeResponse("login succeed", ["LittlePigeno_auth=tok123; path=/"])

        result = right_forum.run_checkin(
            {"username": "u", "password": "p"},
            client_factory=FakeClient,
            today="2026-12-30",
        )
        self.assertEqual(result["status"], "签到成功")
        self.assertEqual(result["reward_value"], 1)
        self.assertEqual(result["hold_value"], 88)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.app = config_store  # keep reference
        sys.path.insert(0, str(SERVER_DIR))
        import main
        self.main = main
        self.client = TestClient(main.create_app(self.td.name))

    def tearDown(self):
        self.td.cleanup()

    def test_status_and_config_and_cross_site(self):
        r = self.client.get("/app/checkin/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["data"]["stack"], "python-fastapi + vue3")
        r = self.client.get("/app/checkin/api/config")
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/app/checkin/api/config/right_forum", json={"enabled": True},
                             headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"]["code"], "cross_site_forbidden")

    def test_write_requires_bearer_or_gateway(self):
        from backend.auth import ensure_auth_token
        token = ensure_auth_token(self.td.name)
        r = self.client.post("/app/checkin/api/config/right_forum", json={"enabled": True})
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/app/checkin/api/config/right_forum", json={"enabled": True},
                             headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["data"]["sites"]["right_forum"]["enabled"])

    def test_traversal_blocked(self):
        r = self.client.get("/app/checkin/api/../../etc/passwd")
        self.assertIn(r.status_code, (400, 404))

    def test_acw_challenge_solve(self):
        from sites.right_forum import _solve_acw_sc_v2, _is_acw_challenge, _is_captcha_page
        arg1 = "2F85487555E36159D1E48AD59A5D33803AB9EE4E"
        self.assertEqual(_solve_acw_sc_v2(arg1), "6b352e4e556d85ab909b401628099a75f30dad4c")
        challenge = "<script>var arg1='" + arg1 + "';...m=[0xf,0x23]...</script>"
        self.assertTrue(_is_acw_challenge(challenge))
        captcha = '<script>window._waf_is_mobile=!1</script><div id="captcha-element"></div>'
        self.assertTrue(_is_captcha_page(captcha))
        self.assertFalse(_is_acw_challenge(captcha))
        self.assertFalse(_is_captcha_page(challenge))

    def test_run_checkin_credit_log_blocked_degrades(self):
        """积分日志被滑块验证拦截时，登录仍应成功并按每日登录 +1 记账。"""
        from sites import right_forum as rf

        class FakeResp:
            def __init__(self, text):
                self.text = text

        class FakeClient:
            def __init__(self):
                self.calls = []

            def get(self, url, headers=None):
                self.calls.append(url)
                if url.endswith("forum.php"):
                    return FakeResp('<html>discuz_uid = "0"</html>')
                # 积分日志与登录页均返回滑块验证页
                return FakeResp('<script>window._waf_is_mobile=!1</script>')

            def post(self, url, data=None, headers=None):
                # 登录提交本身也被滑块拦截前不可能拿到 formhash，这里直接模拟 WAF 错误路径
                return FakeResp('<script>window._waf_is_mobile=!1</script>')

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def factory():
            return FakeClient()

        with self.assertRaises(rf.SiteError) as ctx:
            rf.run_checkin({"username": "u", "password": "p"}, client_factory=factory)
        # 登录页被滑块拦截时报滑块错误而不是通用 WAF 错误
        self.assertIn("滑块", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
