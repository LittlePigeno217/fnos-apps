"""HTTP 入口/信封/安全校验/静态托管/契约路由测试（对齐 main.js）。"""

import json
import os
import tempfile
import unittest

import httpx

import _helpers  # noqa: F401
import main as m


class _ASGI:
    def __init__(self, app):
        self.transport = httpx.ASGITransport(app=app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url="http://localhost")

    async def __aenter__(self):
        return self.client

    async def __aexit__(self, *a):
        await self.client.aclose()


class HttpContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p115-http-")
        self.data = os.path.join(self.tmp.name, "data")
        self.ui = os.path.join(self.tmp.name, "ui")
        os.makedirs(self.data)
        os.makedirs(self.ui)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><title>115网盘助手</title><div id='app'></div>")
        with open(os.path.join(self.ui, "app.js"), "w", encoding="utf-8") as fh:
            fh.write("console.log(1)")
        self.app = m.create_app(self.data, self.ui)
        self.api = self.app.state.api

    def tearDown(self):
        self.tmp.cleanup()

    async def test_contract_matrix_exact(self):
        with open(
            os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "..", "docs", "migration", "p115-action-contract.json"),
            encoding="utf-8",
        ) as fh:
            contract = json.load(fh)
        expect = {a["action"]: (a["http"], a["method"]) for a in contract["actions"]}
        self.assertEqual(m.ACTIONS, expect)
        self.assertEqual(len(m.ACTIONS), len(expect))

    async def test_static_and_prefix_strip(self):
        async with _ASGI(self.app) as c:
            r = await c.get("/")
            self.assertEqual(r.status_code, 200)
            self.assertIn("115网盘助手", r.text)
            self.assertEqual(r.headers.get("cache-control"), "no-store")
            r2 = await c.get("/app/p115assistant/")
            self.assertEqual(r2.status_code, 200)
            r3 = await c.get("/app/p115assistant/static/app.js")
            self.assertEqual(r3.status_code, 200)
            self.assertIn("application/javascript", r3.headers.get("content-type"))
            r4 = await c.get("/static/missing.js")
            self.assertEqual(r4.status_code, 404)
            self.assertEqual(r4.json(), {"success": False, "message": "资源不存在", "data": {}})

    async def test_unknown_action_and_method(self):
        async with _ASGI(self.app) as c:
            r = await c.get("/action/nope")
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json()["message"], "未知动作")
            r2 = await c.post("/action/status", json={})
            self.assertEqual(r2.status_code, 405)
            self.assertEqual(r2.json()["message"], "方法不允许")

    async def test_post_security_headers_and_csrf(self):
        async with _ASGI(self.app) as c:
            r = await c.post("/action/save_config", json={"enabled": False})
            self.assertEqual(r.status_code, 403)
            self.assertIn("写操作仅允许经 fnOS 网关访问", r.json()["message"])
            # 同源 + 用户头通过
            r2 = await c.post(
                "/action/save_config",
                json={"enabled": False},
                headers={
                    "x-trim-userid": "user-1",
                    "origin": "http://localhost",
                    "host": "localhost",
                },
            )
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()["success"])
            self.assertEqual(r2.headers.get("x-trim-userid"), "user-1")
            # 跨站拒绝
            r3 = await c.post(
                "/action/save_config",
                json={"enabled": False},
                headers={
                    "x-trim-userid": "user-1",
                    "origin": "http://evil.example",
                    "host": "localhost",
                },
            )
            self.assertEqual(r3.status_code, 403)
            self.assertIn("evil.example", r3.json()["message"])
            # 官方隧道域放行
            r4 = await c.post(
                "/action/save_config",
                json={"enabled": False},
                headers={
                    "x-trim-userid": "user-1",
                    "origin": "https://abc.fnconnect.net",
                    "host": "localhost",
                },
            )
            self.assertEqual(r4.status_code, 200)

    async def test_post_body_parsing(self):
        h = {"x-trim-userid": "u1"}
        async with _ASGI(self.app) as c:
            r = await c.post("/action/save_config", content=b"{bad", headers=h)
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["message"], "请求体不是 JSON")
            r2 = await c.post("/action/save_config", content=b"[1,2]", headers=h)
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()["success"])

    async def test_get_query_passing(self):
        async with _ASGI(self.app) as c:
            r = await c.get("/action/disk_list?cid=")  # 无认证会走网络前先校验配置？仅检查信封
            self.assertEqual(r.status_code, 200)
            self.assertIn("success", r.json())

    async def test_action_unknown_ignored_keys_message(self):
        async with _ASGI(self.app) as c:
            r = await c.post(
                "/action/save_config",
                json={"not_a_key": 1},
                headers={"x-trim-userid": "u1"},
            )
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertFalse(body["success"])
            self.assertIn("不认识", body["message"])

    async def test_redirect_anonymous_path(self):
        async def fake_redirect(pickcode, sign, file_name, ua, expires):
            return {"code": 302, "url": "https://cdn.example/a b/中文.mp4?x=1"}

        self.api.redirectTarget = fake_redirect
        async with _ASGI(self.app) as c:
            r = await c.get(
                "/action/redirect",
                params={"pickcode": "abc123", "sign": "s", "file_name": "中文.mp4"},
            )
            self.assertEqual(r.status_code, 302)
            loc = r.headers.get("location")
            self.assertIn("%20", loc)
            self.assertIn("%E4%B8%AD%E6%96%87", loc)
            self.assertEqual(r.json(), {"status": "redirecting", "url": "https://cdn.example/a b/中文.mp4?x=1"})
            r_head = await c.head("/redirect", params={"pickcode": "abc123", "sign": "s"})
            self.assertEqual(r_head.status_code, 302)
            self.assertEqual(r_head.content, b"")
            r_bad = await c.post("/redirect")
            self.assertEqual(r_bad.status_code, 405)

    async def test_stream_path_mock(self):
        async def fake_stream(pickcode, sign, file_name, ua, expires, range_header, is_head):
            return {
                "code": 200,
                "status": 206,
                "headers": {"content-type": "video/mp4", "content-range": "bytes 0-3/10"},
                "body": b"abcd",
            }

        self.api.streamProxy = fake_stream
        async with _ASGI(self.app) as c:
            r = await c.get("/stream", params={"pickcode": "p", "sign": "s"})
            self.assertEqual(r.status_code, 206)
            self.assertEqual(r.content, b"abcd")
            self.assertEqual(r.headers.get("content-range"), "bytes 0-3/10")


if __name__ == "__main__":
    unittest.main()
