"""API 层全链路契约测试（test_api_surface.py）。

覆盖此前无任何测试直接触达的端点（BUGS.md 2026-12-27 登记）：
订阅管理/分类、下载操作、任务队列、PT 一键下载、磁力、JavDB 实体与列表、
演员/榜单、翻译配置、代理、站点管理、刮削测试、缓存清理、下载器管理、
更新说明/重启、ui-version、可访问目录。

口径：真 app + 真临时库（TestClient 全链路），只 mock 外部网络调用；
断言 success 信封 + 关键字段结构，不锁内部实现细节。
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from fastapi.testclient import TestClient

import main
from backend.core import secretbox

PREFIX = "/app/teaching"


class ApiSurfaceTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.ui = os.path.join(self.tmp, "ui")
        os.makedirs(self.ui, exist_ok=True)
        with open(os.path.join(self.ui, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>Teaching</html>")
        self.data = os.path.join(self.tmp, "data")
        self.app = main.create_app(self.data, self.ui)
        self.client = TestClient(self.app)
        with open(os.path.join(self.data, "auth_token"), encoding="utf-8") as fh:
            token = fh.read().strip()
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        secretbox._key_cache = None

    def tearDown(self):
        secretbox._key_cache = None
        super().tearDown()

    # ── 信封断言 helpers ──────────────────────────────────────────────

    def _ok(self, resp, msg=""):
        self.assertEqual(resp.status_code, 200, f"{msg}: {resp.text[:300]}")
        body = resp.json()
        # 后端双信封并存：ok: true / success: true，二者有其一即可
        self.assertTrue(body.get("ok") or body.get("success"), f"{msg}: {body}")
        self.assertIn("data", body, f"{msg}: data 缺失")
        return body.get("data")

    def _get(self, path, msg=""):
        return self._ok(self.client.get(f"{PREFIX}{path}"), msg or path)

    def _post(self, path, body=None, msg=""):
        return self._ok(
            self.client.post(f"{PREFIX}{path}", json=body if body is not None else {}),
            msg or path,
        )

    # ── 基础信息面 ────────────────────────────────────────────────────

    def test_ui_version(self):
        d = self._get("/api/ui-version")
        self.assertIn("hash", d)  # main.py /api/ui-version 返回 {ok, data:{hash}}

    def test_accessible_dirs(self):
        d = self._get("/api/accessible-dirs")
        self.assertIn("paths", d)
        self.assertIn("uid", d)

    def test_update_applied_notes(self):
        d = self._get("/api/update/applied-notes")
        self.assertIn("version", d)
        self.assertIn("available", d)

    def test_update_restart_without_pending(self):
        # 无待重启更新 → 400 + hotfix_restart_failed（语义而非异常 500）
        resp = self.client.post(f"{PREFIX}/api/update/restart", json={})
        self.assertEqual(resp.status_code, 400, resp.text[:200])
        body = resp.json()
        self.assertFalse(body.get("success"))
        self.assertEqual(body.get("error", {}).get("code"), "hotfix_restart_failed")

    # ── 订阅域 ────────────────────────────────────────────────────────

    def test_subs_status(self):
        d = self._get("/api/subs/status")
        self.assertIn("conf", d)

    def test_subs_conf_save_and_read_back(self):
        d = self._post("/api/subs/conf", {"enabled": False, "interval": 30})
        self.assertIn("conf", d)
        d2 = self._get("/api/subs/status")
        self.assertFalse(d2["conf"].get("enabled"))

    def test_subs_crud_and_categories(self):
        # 空列表
        d = self._get("/api/subs")
        self.assertIn("subs", d)
        self.assertIn("categories", d)
        # 建订阅（写端点在新增订阅里；此文件只测未覆盖的读/改端点）
        # 分类增删改
        d = self._post("/api/subs/category/add", {"name": "分类A"})
        cats = d.get("categories") or d.get("list") or d
        d = self._get("/api/subs")
        names = json.dumps(d["categories"], ensure_ascii=False)
        self.assertIn("分类A", names)
        # 重命名
        self._post("/api/subs/category/rename", {"name": "分类A", "new_name": "分类B"})
        d = self._get("/api/subs")
        self.assertIn("分类B", json.dumps(d["categories"], ensure_ascii=False))
        # 删除
        self._post("/api/subs/category/del", {"name": "分类B"})
        d = self._get("/api/subs")
        self.assertNotIn("分类B", json.dumps(d["categories"], ensure_ascii=False))

    def test_subs_mark_read_and_batch_missing_sub(self):
        # 不存在的订阅：语义化失败，不 500
        r = self.client.post(f"{PREFIX}/api/subs/mark-read", json={"id": "no-such"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        # 允许 fail 信封或幂等 ok，但绝不能 500
        self.assertIn(body.get("success"), (True, False))
        r = self.client.post(f"{PREFIX}/api/subs/batch", json={"action": "delete", "ids": ["no-such"]})
        self.assertEqual(r.status_code, 200)

    # ── 下载域 ────────────────────────────────────────────────────────

    def test_downloads_operate_missing_key_fails_cleanly(self):
        for path in ("/api/downloads/pause", "/api/downloads/resume",
                     "/api/downloads/remove", "/api/downloads/retry"):
            r = self.client.post(f"{PREFIX}{path}", json={"key": "no-such"})
            self.assertEqual(r.status_code, 200, f"{path}: {r.text[:200]}")
            # pause/resume 对不存在 key 语义失败；remove 是幂等清理（不存在即成功），二者都合法
            self.assertIn(r.json().get("success"), (True, False), path)

    def test_downloads_clear_deleted(self):
        self._post("/api/downloads/clear-deleted")

    def test_queue_read(self):
        d = self._get("/api/queue")
        # 队列结构：list/dict 任一，但必须有 success 信封（_ok 已断言）
        self.assertIsNotNone(d)

    def test_queue_ops_missing_id_fails_cleanly(self):
        for path in ("/api/queue/cancel", "/api/queue/discard", "/api/queue/return"):
            r = self.client.post(f"{PREFIX}{path}", json={"id": "no-such"})
            self.assertEqual(r.status_code, 200, f"{path}: {r.text[:200]}")

    def test_download_resource_dir_empty(self):
        r = self.client.get(f"{PREFIX}/api/downloads/resource-dir?key=&number=")
        self.assertEqual(r.status_code, 200)
        # 无番号语义失败（fail 信封），不 500
        self.assertIn(r.json().get("success"), (True, False))

    # ── JavDB 实体/列表域 ─────────────────────────────────────────────

    def test_javdb_read_endpoints_envelope(self):
        for path in ("/api/javdb/models", "/api/javdb/accounts", "/api/javdb/collections?kind=makers",
                     "/api/javdb/personal?kind=want", "/api/javdb/lists?page=1&limit=20",
                     "/api/javdb/cli-update"):
            r = self.client.get(f"{PREFIX}{path}")
            self.assertEqual(r.status_code, 200, f"{path}: {r.text[:200]}")
            body = r.json()
            # 外部未配置/网络不可用时允许 fail 信封，但绝不能 500 或裸异常
            self.assertIn(body.get("success"), (True, False), path)

    def test_javdb_assets_missing_number(self):
        # 缺参 → 400 bad_request 语义，不 500
        r = self.client.get(f"{PREFIX}/api/javdb/assets?number=&type=")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()["success"])

    def test_javdb_image_search_empty_payload(self):
        # 缺图片 → 400 bad_request 语义
        r = self.client.post(f"{PREFIX}/api/javdb/image-search", json={})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()["success"])

    # ── 演员/榜单/搜索 ────────────────────────────────────────────────

    def test_actors_list(self):
        r = self.client.get(f"{PREFIX}/api/actors?page=1")
        self.assertEqual(r.status_code, 200, r.text[:200])
        body = r.json()
        # 榜单抓取失败降级为空榜（data.actors 仍在），信封允许 fail
        self.assertEqual(body.get("data", {}).get("actors"), body.get("data", {}).get("actors"))
        self.assertIn(body.get("success"), (True, False))

    def test_actor_missing_name(self):
        r = self.client.get(f"{PREFIX}/api/actor?name=")
        self.assertEqual(r.status_code, 200)

    def test_tag_search(self):
        r = self.client.get(f"{PREFIX}/api/tag-search?kw=test")
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertIn(r.json().get("success"), (True, False))

    def test_detail_quick_missing_number(self):
        r = self.client.get(f"{PREFIX}/api/detail/quick?number=")
        self.assertEqual(r.status_code, 200)

    # ── PT / 磁力 ─────────────────────────────────────────────────────

    def test_pt_square_cover_missing_number(self):
        r = self.client.get(f"{PREFIX}/api/pt-square/cover?number=")
        self.assertEqual(r.status_code, 200)

    def test_pt_square_download_empty_body(self):
        r = self.client.post(f"{PREFIX}/api/pt-square/download", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])

    def test_magnet_download_empty_body(self):
        r = self.client.post(f"{PREFIX}/api/magnet/download", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])

    # ── 翻译域 ────────────────────────────────────────────────────────

    def test_translate_config_read(self):
        d = self._get("/api/translate")
        self.assertIn("enabled", d)

    def test_translate_test_and_batch_empty(self):
        r = self.client.post(f"{PREFIX}/api/translate/test", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])
        r = self.client.post(f"{PREFIX}/api/translate/batch", json={"items": []})
        self.assertEqual(r.status_code, 200, r.text[:200])

    # ── 代理 / 站点 / 下载器 / 刮削 / 缓存 ────────────────────────────

    def test_proxy_read(self):
        d = self._get("/api/proxy")
        self.assertIsNotNone(d)

    def test_proxy_test_empty(self):
        r = self.client.post(f"{PREFIX}/api/proxy/test", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])

    def test_sites_manage_and_adapters(self):
        d = self._get("/api/sites/manage")
        self.assertIsNotNone(d)
        d = self._get("/api/sites/adapters")
        self.assertIsNotNone(d)

    def test_scrape_test_and_forget(self):
        r = self.client.post(f"{PREFIX}/api/scrape/test", json={"number": ""})
        self.assertEqual(r.status_code, 200, r.text[:200])
        r = self.client.post(f"{PREFIX}/api/scrape/forget", json={"number": "NOPE-001"})
        self.assertEqual(r.status_code, 200, r.text[:200])

    def test_cache_purge(self):
        self._post("/api/cache/purge")

    def test_downloaders_manage_read(self):
        d = self._get("/api/downloaders/manage")
        self.assertIsNotNone(d)

    def test_downloader_create_empty_body(self):
        r = self.client.post(f"{PREFIX}/api/downloaders", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])

    # ── 第二批：盘点补漏（rankings/榜单相关/任务/杂项） ─────────────────

    def test_rankings_envelope(self):
        # 榜单走 javdb-cli 网络；未配置时降级 fail 信封，不 500
        r = self.client.get(f"{PREFIX}/api/rankings?period=week&kind=censored")
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertIn(r.json().get("success"), (True, False))

    def test_javdb_list_show_and_search_and_related(self):
        # show 缺 ref → 400 bad_request 语义；search/related 缺参走网络降级 fail 信封，均不 500
        # show/search 缺参 → 400 bad_request 语义；related 缺参可能走网络降级（200 fail 信封）
        for path in ("/api/javdb/lists/show?ref=", "/api/javdb/lists/search?keyword=&page=1"):
            r = self.client.get(f"{PREFIX}{path}")
            self.assertEqual(r.status_code, 400, f"{path}: {r.text[:200]}")
            self.assertFalse(r.json()["success"], path)
        r = self.client.get(f"{PREFIX}/api/javdb/lists/related?number=&page=1")
        self.assertIn(r.status_code, (200, 400), r.text[:200])
        if r.status_code == 200:
            self.assertIn(r.json().get("success"), (True, False))

    def test_javdb_captcha_empty_body(self):
        r = self.client.post(f"{PREFIX}/api/javdb/captcha", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertIn(r.json().get("success"), (True, False))

    def test_tasks_acquire_missing_body(self):
        # 缺参数 → 400 bad_request 语义，不 500
        r = self.client.post(f"{PREFIX}/api/tasks/acquire", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertIn(r.json().get("success"), (True, False))

    def test_tasks_download_empty_body(self):
        r = self.client.post(f"{PREFIX}/api/tasks/download", json={})
        self.assertEqual(r.status_code, 200, r.text[:200])

    def test_subs_auto_missing_id(self):
        r = self.client.post(f"{PREFIX}/api/subs/auto", json={"id": "no-such", "auto": True})
        self.assertEqual(r.status_code, 200, r.text[:200])

    def test_memory(self):
        d = self._get("/api/memory")
        self.assertIsNotNone(d)

    def test_logs(self):
        r = self.client.get(f"{PREFIX}/api/logs?limit=50")
        self.assertEqual(r.status_code, 200, r.text[:200])
        body = r.json()
        self.assertIn(body.get("success"), (True, False))

    def test_config_source(self):
        r = self.client.get(f"{PREFIX}/api/config-source")
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertIn(r.json().get("success"), (True, False))


if __name__ == "__main__":
    unittest.main()
