"""订阅分类与订阅管理（批量/更新）接口测试。"""
import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path


class SubCategoryTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        import main

        self.client = TestClient(main.create_app(self.tmp, self.tmp))
        self.prefix = "/app/teaching/api"
        with open(os.path.join(self.tmp, "auth_token"), encoding="utf-8") as fh:
            self.h = {"Authorization": f"Bearer {fh.read().strip()}"}

    def _post(self, path, body):
        return self.client.post(f"{self.prefix}{path}", headers=self.h, json=body).json()

    def _subs(self):
        return self.client.get(f"{self.prefix}/subs", headers=self.h).json()["data"]

    def test_add_with_category_and_dedupe(self):
        a = self._post("/subs/add", {"keyword": "ABC-123", "category": "学习"})
        self.assertTrue(a["success"])
        self.assertFalse(a["data"]["existed"])
        self.assertEqual(a["data"]["sub"]["category"], "学习")
        # 同关键词重复添加：返回 existed，不改分类
        b = self._post("/subs/add", {"keyword": "ABC-123", "category": "收藏"})
        self.assertTrue(b["data"]["existed"])
        self.assertEqual(b["data"]["sub"]["category"], "学习")
        d = self._subs()
        self.assertEqual(d["categories"], ["学习"])
        self.assertEqual(len(d["subs"]), 1)

    def test_category_crud(self):
        self.assertTrue(self._post("/subs/category/add", {"name": "学习"})["success"])
        self.assertTrue(self._post("/subs/category/add", {"name": "收藏"})["success"])
        # 重名新建是幂等（不重复添加，也不报错）
        dup = self.client.post(f"{self.prefix}/subs/category/add", headers=self.h, json={"name": "学习"})
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(self._subs()["categories"], ["学习", "收藏"])
        # 改名到已存在的名字要拒绝
        clash = self.client.post(
            f"{self.prefix}/subs/category/rename",
            headers=self.h,
            json={"name": "学习", "new_name": "收藏"},
        )
        self.assertEqual(clash.status_code, 400)
        # 正常改名
        self.assertTrue(self._post("/subs/category/rename", {"name": "学习", "new_name": "必修"})["success"])
        self.assertEqual(self._subs()["categories"], ["必修", "收藏"])
        # 删除
        self.assertTrue(self._post("/subs/category/del", {"name": "必修"})["success"])
        self.assertEqual(self._subs()["categories"], ["收藏"])

    def test_update_and_batch(self):
        s = self._post("/subs/add", {"keyword": "XYZ-9"})["data"]["sub"]
        sid = s["id"]
        self.assertTrue(self._post("/subs/update", {"id": sid, "note": "等中字", "category": "学习"})["success"])
        row = [x for x in self._subs()["subs"] if x["id"] == sid][0]
        self.assertEqual(row["note"], "等中字")
        self.assertEqual(row["category"], "学习")
        # 批量移动分类
        r = self._post("/subs/batch", {"ids": [sid], "action": "category", "category": "收藏"})
        self.assertEqual(r["data"]["affected"], 1)
        row = [x for x in self._subs()["subs"] if x["id"] == sid][0]
        self.assertEqual(row["category"], "收藏")
        # 批量关定时
        self._post("/subs/batch", {"ids": [sid], "action": "auto", "auto": False})
        row = [x for x in self._subs()["subs"] if x["id"] == sid][0]
        self.assertEqual(int(row["auto_check"]), 0)
        # 批量删除（含不存在 id -> failed）
        r = self._post("/subs/batch", {"ids": [sid, "not-exist"], "action": "delete"})
        self.assertEqual(r["data"]["affected"], 1)
        self.assertEqual(r["data"]["failed"], 1)
        self.assertEqual(self._subs()["subs"], [])

    def test_delete_category_moves_subs_to_uncategorized(self):
        self._post("/subs/add", {"keyword": "KK-1", "category": "学习"})
        self._post("/subs/category/del", {"name": "学习"})
        d = self._subs()
        self.assertEqual(d["categories"], [])
        self.assertEqual(d["subs"][0]["category"], "")

    def test_batch_ids_limit(self):
        r = self.client.post(
            f"{self.prefix}/subs/batch",
            headers=self.h,
            json={"ids": [str(i) for i in range(501)], "action": "delete"},
        )
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
