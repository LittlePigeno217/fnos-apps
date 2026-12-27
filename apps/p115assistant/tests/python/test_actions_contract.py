"""契约与入参校验测试：74 个 action 路由、方法校验、POST 防线、常见非法入参。"""

import asyncio
import json
import os
import tempfile
import unittest

import httpx

import _helpers  # noqa: F401
import main as m
from server import Server
from store import Store


def _mk_env():
    tmp = tempfile.mkdtemp(prefix="p115-act-")
    data = os.path.join(tmp, "data")
    ui = os.path.join(tmp, "ui")
    os.makedirs(data)
    os.makedirs(ui)
    open(os.path.join(ui, "index.html"), "w").write("<div id='app'>115网盘助手</div>")
    app = m.create_app(data, ui)
    api = app.state.api

    class Fake:
        cookie = ""
        tokens = {}
        clientType = ""
        def isAuthenticated(self): return False
        async def generateQrcode(self, ct): return {"success": False, "message": "未生成"}
        async def checkLogin(self): return {"success": False, "message": "未生成"}
        async def getDirList(self, cid): return []
        async def getItem(self, p): return None
        async def getItemById(self, i): return None
        async def ensureRemoteDir(self, p): return {"fileid": "0"}
        async def uploadFile(self, a, b): return {"success": False, "message": "skip"}
        async def getDownloadUrl(self, *a): return ""
        async def deleteFile(self, *a): return True
        async def renameItem(self, *a): return True
        async def createChildDir(self, *a): return {"fileid": "1"}
        async def checkin(self): return {"already": True, "continuous_day": 1, "points_num": 0, "message": "ok"}
        def newAccessLimitState(self): return {}
        async def runWithAccessLimitState(self, s, fn):
            r = fn()
            return await r if asyncio.iscoroutine(r) else r

    api._getClient = lambda: Fake()

    class FN:
        async def test(self): return {"ok": True, "message": "ok"}
        async def notify(self, *a, **k): return None

    api._notifier = FN()

    async def fake_check_hotfix(*a, **k):
        return {"success": True, "message": "", "data": {"version": "2.1.0", "has_update": False}}

    async def fake_apply_hotfix(*a, **k):
        return {"success": True, "message": "noop", "data": {}}

    api.checkHotfix = fake_check_hotfix
    api.applyHotfix = fake_apply_hotfix
    return app, api, tmp


class ActionsContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app, self.api, self.tmp = _mk_env()
        self.transport = httpx.ASGITransport(app=self.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url="http://localhost")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_contract_file_exact(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "..", "..", "docs", "migration", "p115-action-contract.json",
        )
        path = os.path.normpath(path)
        with open(path, encoding="utf-8") as fh:
            contract = json.load(fh)
        self.assertEqual(len(contract["actions"]), len(m.ACTIONS))
        for a in contract["actions"]:
            self.assertEqual(m.ACTIONS[a["action"]], (a["http"], a["method"]))
            self.assertTrue(callable(getattr(self.api, a["method"], None)), a["method"])

    async def test_all_actions_method_enforcement(self):
        for action, (method, _handler) in m.ACTIONS.items():
            wrong = "POST" if method == "GET" else "GET"
            if wrong == "POST":
                r = await self.client.post(f"/action/{action}", json={})
            else:
                r = await self.client.get(f"/action/{action}")
            self.assertEqual(r.status_code, 405, action)
            self.assertEqual(r.json()["message"], "方法不允许")

    async def test_all_post_actions_require_gateway_header(self):
        for action, (method, _handler) in m.ACTIONS.items():
            if method != "POST":
                continue
            r = await self.client.post(f"/action/{action}", json={})
            self.assertEqual(r.status_code, 403, action)
            self.assertIn("写操作仅允许经 fnOS 网关访问", r.json()["message"])

    async def test_all_actions_reachable_without_500(self):
        hdr = {"x-trim-userid": "u1", "origin": "http://localhost", "host": "localhost"}
        for action, (method, _handler) in m.ACTIONS.items():
            if method == "GET":
                r = await self.client.get(f"/action/{action}", timeout=15)
            else:
                r = await self.client.post(f"/action/{action}", json={}, headers=hdr, timeout=15)
            self.assertEqual(r.status_code, 200, f"{action}: {r.status_code} {r.text[:200]}")
            body = r.json()
            self.assertIsInstance(body, dict, action)
            self.assertIn("success", body, action)
            self.assertIsInstance(body["success"], bool, action)

    async def test_basic_input_validation(self):
        hdr = {"x-trim-userid": "u1"}
        c = self.client
        # diskMkdir
        r = await c.post("/action/disk_mkdir", json={}, headers=hdr)
        self.assertFalse(r.json()["success"])
        self.assertIn("目录名不能为空", r.json()["message"])
        r = await c.post("/action/disk_mkdir", json={"name": "a/b", "cid": "1"}, headers=hdr)
        self.assertFalse(r.json()["success"])
        r = await c.post("/action/disk_mkdir", json={"name": "ok"}, headers=hdr)
        self.assertFalse(r.json()["success"])
        self.assertIn("请先选定", r.json()["message"])
        # diskRename
        r = await c.post("/action/disk_rename", json={}, headers=hdr)
        self.assertIn("请先选择要重命名的文件", r.json()["message"])
        r = await c.post("/action/disk_rename", json={"file_id": "1"}, headers=hdr)
        self.assertIn("新名字不能为空", r.json()["message"])
        # strm_mapping 校验
        r = await c.post("/action/save_strm_mapping", json={}, headers=hdr)
        self.assertFalse(r.json()["success"])
        # upload mapping 校验
        r = await c.post("/action/save_upload_mapping", json={}, headers=hdr)
        self.assertIn("配对名称不能为空", r.json()["message"])
        # dup execute 旧契约拒绝
        r = await c.post("/action/dup_execute", json={"dryRun": True}, headers=hdr)
        self.assertFalse(r.json()["success"])
        # records 非法 scope
        r = await c.get("/action/records?scope=bad")
        self.assertFalse(r.json()["success"])
        r = await c.post("/action/records_clear", json={"scope": "bad"}, headers=hdr)
        self.assertFalse(r.json()["success"])
        # strm_mapping_stats 缺 id
        r = await c.get("/action/strm_mapping_stats")
        self.assertFalse(r.json()["success"])
        # upload_failures_retry 缺路径
        r = await c.post("/action/upload_failures_retry", json={}, headers=hdr)
        self.assertFalse(r.json()["success"])


if __name__ == "__main__":
    unittest.main()
