"""业务域关键回归（由 Node 测试重点断言迁移）：配置、配对护栏、查重、清理安全阀、
签到账本、记录清空、日志轮转、取链签名、上传失败重试、台账写状态等。"""

import base64
import datetime as dt
import json
import os
import tempfile
import unittest

import _helpers  # noqa: F401
from server import Server
import server as server_module
from store import Store
import record_model
from checkin_ledger import CheckinLedger
from logs import LogStore


def mk_server(patch=None, records_sink=None):
    d = tempfile.mkdtemp(prefix="p115-dom-")
    s = Store(d)
    if patch:
        s.updateConfig(patch)
    srv = Server(s)
    return d, s, srv


class ConfigAndMappingTests(unittest.IsolatedAsyncioTestCase):
    def test_config_whitelist_defaults_persist(self):
        d, s, srv = mk_server()
        c = s.getConfig()
        self.assertIs(c["strm_shadow_ledger"], True)
        self.assertEqual(c["strm_shadow_interval_seconds"], 3600)
        self.assertEqual(c["strm_shadow_max_items"], 20000)
        s.updateConfig({"strm_shadow_ledger": False, "strm_shadow_interval_seconds": 120, "strm_shadow_max_items": 5000})
        c2 = Store(d).getConfig()
        self.assertIs(c2["strm_shadow_ledger"], False)
        self.assertEqual(c2["strm_shadow_interval_seconds"], 120)
        self.assertEqual(c2["strm_shadow_max_items"], 5000)

    async def test_save_config_through_server(self):
        d, s, srv = mk_server()
        res = await srv.saveConfig({
            "strm_shadow_ledger": False,
            "strm_shadow_interval_seconds": 0,
            "strm_shadow_max_items": 3000,
        })
        self.assertTrue(res["success"])
        cfg = Store(d).getConfig()
        self.assertIs(cfg["strm_shadow_ledger"], False)
        self.assertEqual(cfg["strm_shadow_interval_seconds"], 0)
        self.assertEqual(cfg["strm_shadow_max_items"], 3000)
        self.assertIsNone(srv._shadowTimer)

    async def test_save_config_readonly_fields_validation(self):
        d, s, srv = mk_server()
        # 全部不认识的键：报错且不写任何值
        r = await srv.saveConfig({"nope_key": 1})
        self.assertFalse(r["success"])
        self.assertIn("不认识", r["message"])
        # relay_port 非法
        r2 = await srv.saveConfig({"relay_port": "abc"})
        self.assertFalse(r2["success"])
        self.assertIn("1-65535", r2["message"])
        # relay_port 空恢复 3667
        r3 = await srv.saveConfig({"relay_port": ""})
        self.assertTrue(r3["success"])
        self.assertEqual(s.getConfig()["relay_port"], 3667)
        # feishu_webhook 空保持现值
        s.updateConfig({"feishu_webhook": "https://open.feishu.cn/hook/keep"})
        r4 = await srv.saveConfig({"feishu_webhook": "   "})
        self.assertTrue(r4["success"])
        self.assertEqual(s.getConfig()["feishu_webhook"], "https://open.feishu.cn/hook/keep")

    async def test_strm_config_save_and_readback_roundtrip(self):
        d, s, srv = mk_server()
        payload = {
            "strm_base_url": "http://10.10.10.3",
            "strm_incremental": False,
            "strm_copy_sidecar": False,
            "upload_generate_strm": True,
            "upload_delete_source": False,
        }
        r = await srv.saveConfig(payload)
        self.assertTrue(r["success"])
        cfg = Store(d).getConfig()
        for key, value in payload.items():
            self.assertEqual(cfg[key], value)
        # 固定值必须与启动迁移/默认值一致（60 秒），不能被保存接口改回 10 秒
        self.assertEqual(cfg["strm_delete_poll_seconds"], 60)
        self.assertEqual(cfg["strm_intent_retention_days"], 90)
        data = srv.getConfig()["data"]
        for key, value in payload.items():
            self.assertEqual(data[key], value)
        # 只改开关（联动删网盘）同样不得把检查间隔改成 10
        r2 = await srv.saveConfig({"strm_reverse_delete": True, "strm_auto_delete": True})
        self.assertTrue(r2["success"])
        cfg2 = Store(d).getConfig()
        self.assertIs(cfg2["strm_reverse_delete"], True)
        self.assertIs(cfg2["strm_auto_delete"], True)
        self.assertEqual(cfg2["strm_delete_poll_seconds"], 60)
        self.assertEqual(cfg2["strm_intent_retention_days"], 90)
        # 清空播放地址保存后，读回仍为空（自动推导），不会被自动地址覆盖
        r3 = await srv.saveConfig({"strm_base_url": ""})
        self.assertTrue(r3["success"])
        cfg3 = Store(d).getConfig()
        self.assertEqual(cfg3["strm_base_url"], "")
        self.assertEqual(srv.getConfig()["data"]["strm_base_url"], "")
        status = srv.strmStatus()["data"]
        self.assertEqual(status["manual_base_url"], "")
        self.assertIs(status["auto_base_url"], True)

    def test_get_config_masks_secrets(self):
        d, s, srv = mk_server()
        s.updateConfig({
            "cookie": "UID=secret_cookie_value",
            "tokens": {"access_token": "tk-1234567890"},
            "feishu_webhook": "https://open.feishu.cn/hook/supersecretvalue",
            "fnos_username": "u",
            "fnos_password": "pw",
        })
        res = srv.getConfig()
        data = res["data"]
        self.assertNotIn("cookie", data)
        self.assertNotIn("tokens", data)
        self.assertNotIn("fnos_password", data)
        self.assertTrue(data["fnos_configured"])
        self.assertIn("****", data["feishu_webhook"])

    def test_strm_mapping_overlap_guards(self):
        d, s, srv = mk_server()
        out_a = os.path.join(d, "lib"); out_b = os.path.join(d, "lib2")
        os.makedirs(out_a); os.makedirs(out_b)
        r1 = srv.saveStrmMapping({"source_name": "/媒体库/t", "name": "A", "source_cid": "1", "target_dir": out_a})
        self.assertTrue(r1["success"])
        r2 = srv.saveStrmMapping({"source_name": "/媒体库/t", "name": "B", "source_cid": "2", "target_dir": out_a})
        self.assertFalse(r2["success"])
        self.assertRegex(r2["message"], r"同一个目录|同一目录")
        sub = os.path.join(out_a, "sub"); os.makedirs(sub)
        r3 = srv.saveStrmMapping({"source_name": "/媒体库/t", "name": "C", "source_cid": "3", "target_dir": sub})
        self.assertFalse(r3["success"])
        self.assertEqual(len(s.getConfig()["strm_mappings"]), 1)
        # 存量冲突编辑放行
        mid = r1["data"]["id"]
        cfg = s.getConfig()
        cfg["strm_mappings"].append({"id": "old-b", "name": "B", "source_cid": "2", "target_dir": out_a, "enabled": True})
        s.updateConfig(cfg)
        edit = srv.saveStrmMapping({"source_name": "/媒体库/t", "id": mid, "name": "A2", "source_cid": "9", "target_dir": out_a})
        self.assertTrue(edit["success"])
        after = s.getConfig()["strm_mappings"]
        self.assertEqual(len(after), 2)
        self.assertTrue(any(m["id"] == mid and m["name"] == "A2" for m in after))
        # 启动告警只记 WARN 不改配置
        logs = []
        orig = srv.recordLog
        srv.recordLog = lambda msg, level="INFO", *a, **kw: logs.append((level, msg))
        n = srv._warnMappingTargetOverlaps()
        srv.recordLog = orig
        self.assertEqual(n, 1)
        self.assertEqual(logs[0][0], "WARN")
        self.assertIn("指向同一输出目录", logs[0][1])
        self.assertEqual(len(s.getConfig()["strm_mappings"]), 2)

    def test_upload_failure_retry_and_dismiss(self):
        d = tempfile.mkdtemp(prefix="p115-retry-")
        s = Store(d)
        s.updateConfig({"upload_mappings": [
            {"id": "outer", "name": "总库", "source": "/vol1/media"},
            {"id": "inner", "name": "电影", "source": "/vol1/media/movies"},
        ]})
        p = "/vol1/media/movies/a.mkv"
        s.saveUploadFailures({p: {"name": "a.mkv", "ts": 1000, "error": "x"}})
        srv = Server(s)
        submitted = []
        class W:
            def submit(self, mid): submitted.append(mid)
        srv._uploadWorker = W()
        srv.recordLog = lambda *a, **k: None
        res = srv.retryUploadFailure({"filePath": p})
        self.assertTrue(res["success"])
        self.assertEqual(submitted, ["inner"])
        # retry 会先移除失败项；重新加入后验证忽略
        s.saveUploadFailures({p: {"name": "a.mkv", "ts": 1000, "error": "x"}})
        res2 = srv.dismissUploadFailure({"filePath": p})
        self.assertTrue(res2["success"])
        self.assertNotIn(p, s.getUploadFailures())
        # 匹配不到
        p2 = "/vol1/other/b.mkv"
        s.saveUploadFailures({p2: {"name": "b.mkv", "ts": 1001, "error": "x"}})
        res3 = srv.retryUploadFailure({"filePath": p2})
        self.assertFalse(res3["success"])
        self.assertIn("不在任何配对的源目录内", res3["message"])
        self.assertIn("忽略", res3["message"])


class DupAndCleanupTests(unittest.IsolatedAsyncioTestCase):
    def _dup_fixture(self):
        d = tempfile.mkdtemp(prefix="p115-dupfix-")
        s = Store(d)
        media = os.path.join(d, "media"); os.makedirs(media)
        paths = {n: os.path.join(media, n) for n in ("same.strm", "copy1.strm", "copy2.strm")}
        open(paths["same.strm"], "w").write("x")
        open(paths["copy1.strm"], "w").write("https://x/p?pickcode=pc1&sign=111&t=111")
        open(paths["copy2.strm"], "w").write("https://x/p?pickcode=pc1&sign=222&t=222")
        def rec(p, pc):
            return {"path": p, "pickcode": pc, "size": os.stat(p).st_size, "mtime": os.stat(p).st_mtime * 1000}
        s.saveStrmRecords({
            "a": rec(paths["same.strm"], "same1"),
            "b": rec(paths["same.strm"], "same2"),
            "c": rec(paths["copy1.strm"], "pc1"),
            "d": rec(paths["copy2.strm"], "pc1"),
        })
        s.updateConfig({"enabled": True, "strm_mappings": [{"id": "m1", "target_dir": media, "enabled": True}]})
        return d, s, Server(s), media

    async def test_dup_scan_groups(self):
        d, s, srv, media = self._dup_fixture()
        res = await srv.dupScan()
        self.assertTrue(res["success"], res.get("message"))
        data = res["data"]
        self.assertEqual(data["schemaVersion"], 2)
        groups = data["groups"]
        same = [g for g in groups if any(f["path"].endswith("same.strm") for f in g["files"])]
        self.assertEqual(len(same), 1)
        self.assertEqual(len(same[0]["files"]), 1)
        self.assertIn("路径重复入库", same[0]["note"])
        self.assertEqual(set(same[0].keys()), {"files", "groupKey", "note", "totalBytes"})
        self.assertEqual(set(same[0]["files"][0].keys()), {"hasCoords", "mtime", "path", "size", "variant"})
        both = [g for g in groups if any(f["path"].endswith("copy1.strm") for f in g["files"])]
        self.assertEqual(len(both), 1)
        self.assertEqual(len(both[0]["files"]), 2)
        # 未启用查重/未启用总开关
        s2 = Store(tempfile.mkdtemp()); s2.updateConfig({"dup_enabled": False})
        r2 = await Server(s2).dupScan()
        self.assertFalse(r2["success"])

    def test_cleanup_guard_valves(self):
        d0 = tempfile.mkdtemp(prefix="p115-guard-")
        d, s, srv = mk_server({"strm_mappings": [{"id": "m1", "name": "m1", "enabled": True, "source_cid": "1", "target_dir": d0}]})
        v = srv._cleanupGuard("m1", {"candidateCount": 2, "expectedCount": 0, "errors": 0})
        self.assertFalse(v["trip"])
        v = srv._cleanupGuard("m1", {"candidateCount": 60, "expectedCount": 2940, "errors": 0})
        self.assertFalse(v["trip"])
        v = srv._cleanupGuard("m1", {"candidateCount": 61, "expectedCount": 2940, "errors": 0})
        self.assertTrue(v["trip"])
        self.assertEqual(v["reason"], "ratio")
        d2, s2, srv2 = mk_server({"strm_mappings": [{"id": "m1", "name": "m1", "enabled": True, "source_cid": "1", "target_dir": d0}]})
        v = srv2._cleanupGuard("m1", {"candidateCount": 2, "expectedCount": 3000, "errors": 1})
        self.assertTrue(v["trip"])
        self.assertEqual(v["reason"], "fail_writes")
        srv2._cleanupGuard("m1", {"candidateCount": 0, "expectedCount": 3013, "errors": 0})
        srv2._cleanupGuard("m1", {"candidateCount": 0, "expectedCount": 3013, "errors": 0})
        v = srv2._cleanupGuard("m1", {"candidateCount": 5, "expectedCount": 3013, "errors": 0})
        self.assertFalse(v["trip"])
        v = srv2._cleanupGuard("m1", {"candidateCount": 300, "expectedCount": 3000, "errors": 0, "force": True})
        self.assertFalse(v["trip"])
        self.assertEqual(v["reason"], "ratio")
        self.assertTrue(v["forced"])
        st = srv2._cleanupGuardStatus()
        self.assertEqual(st["mappings"]["m1"]["last_verdict"], "forced_ratio")
        self.assertEqual(st["mappings"]["m1"]["forced_count_24h"], 1)


class LedgerRecordsLogsTests(unittest.IsolatedAsyncioTestCase):
    def test_checkin_ledger_migration_and_dedupe(self):
        d = tempfile.mkdtemp(prefix="p115-ck-")
        def rec(ts, typ, detail, id_):
            return record_model.fromLegacyHistory({"ts": ts, "type": typ, "title": "每日签到", "detail": detail, "ok": True}, {"id": id_})
        with open(os.path.join(d, "records.ndjson"), "w", encoding="utf-8") as fh:
            for r in [rec(1000, "checkin", "a", "a1"), rec(2000, "upload", "b", "b1"), rec(3000, "checkin", "c", "a2")]:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        led = CheckinLedger({"dir": d})
        res = led.migrate_from_records(os.path.join(d, "records.ndjson"))
        self.assertEqual(res["seen"], 2)
        self.assertEqual(res["migrated"], 2)
        self.assertEqual(led.size(), 2)
        second = led.migrate_from_records(os.path.join(d, "records.ndjson"))
        self.assertEqual(second["migrated"], 0)
        self.assertEqual(CheckinLedger({"dir": d}).size(), 2)
        d2 = tempfile.mkdtemp()
        led2 = CheckinLedger({"dir": d2})
        one = rec(5000, "checkin", "x", "x1")
        self.assertTrue(led2.append(one))
        self.assertFalse(led2.append(one))
        self.assertEqual(led2.size(), 1)

    def test_records_clear_keeps_today_checkin(self):
        d = tempfile.mkdtemp(prefix="p115-rec-")
        now = dt.datetime.now().astimezone()
        today = now.replace(hour=0, minute=5, second=0, microsecond=0)
        yesterday = today - dt.timedelta(days=1)
        def make(id_, ts, source, event, status="ok"):
            return {
                "id": id_, "ver": 1,
                "ts": dt.datetime.fromtimestamp(ts.timestamp(), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z",
                "tz": "+00:00", "level": "INFO", "source": source, "event": event,
                "status": status, "taskId": None, "mappingId": None,
                "counts": record_model.zero_counts(), "durationMs": None, "error": None,
                "paths": [], "message": "m", "originId": "o-" + id_, "legacy": True,
            }
        recs = [
            make("task-1", now, "UPLOAD", "UPLOAD_SCAN_DONE"),
            make("task-2", now, "SYNC", "SYNC_DONE"),
            make("log-1", now, "SYSTEM", "SYSTEM_CONSOLE"),
            make("log-2", now, "SYSTEM", "SYSTEM_CONSOLE"),
            make("checkin-today", today, "CHECKIN", "CHECKIN_DONE"),
            make("checkin-yesterday", yesterday, "CHECKIN", "CHECKIN_DONE"),
        ]
        with open(os.path.join(d, "records.ndjson"), "w", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        with open(record_model.records_marker_path(d), "w", encoding="utf-8") as fh:
            json.dump({"ver": 1, "migrated_at": "2026-01-01T00:00:00.000Z", "from_history": 0, "from_log": 0, "total": len(recs)}, fh)
        old = os.environ.get("P115_RECORDS_SINK")
        os.environ["P115_RECORDS_SINK"] = "1"
        try:
            srv = Server(Store(d))
        finally:
            if old is None:
                os.environ.pop("P115_RECORDS_SINK", None)
            else:
                os.environ["P115_RECORDS_SINK"] = old
        # scope=task
        r = srv.recordsClear({"scope": "task"})
        self.assertTrue(r["success"])
        self.assertEqual(r["data"]["cleared"], 3)  # 2 task + 昨日签到
        self.assertEqual(r["data"]["kept"], 1)
        tasks = [x["id"] for x in srv.records({"scope": "task", "limit": 2000})["data"]["items"]]
        logs = [x["id"] for x in srv.records({"scope": "log", "limit": 2000})["data"]["items"]]
        self.assertEqual(tasks, ["checkin-today"])
        self.assertEqual(sorted(logs), ["log-1", "log-2"])
        # scope 非法
        self.assertFalse(srv.recordsClear({"scope": "bad"})["success"])
        # scope=log 清日志
        r2 = srv.recordsClear({"scope": "log"})
        self.assertTrue(r2["success"])
        self.assertEqual(r2["data"]["cleared"], 2)
        self.assertEqual([x["id"] for x in srv.records({"scope": "task", "limit": 2000})["data"]["items"]], ["checkin-today"])

    def test_log_tail_and_logs_v2(self):
        d, s, srv = mk_server()
        srv.recordLog("hello 日志", "INFO", "SYSTEM")
        srv.recordLog("bad 事件", "WARN", "UPLOAD")
        tail = srv.logTail()
        self.assertTrue(tail["success"])
        self.assertGreaterEqual(len(tail["data"]["lines"]), 2)
        listed = srv.logsList({})
        self.assertTrue(listed["success"])
        self.assertGreaterEqual(len(listed["data"]["items"]), 2)
        self.assertEqual(listed["data"]["items"][-1]["message"], "bad 事件")
        r = srv.logsClear({"from": "测试"})
        self.assertTrue(r["success"])
        after = srv.logsList({})
        # 清空后审计写一条
        self.assertEqual(len(after["data"]["items"]), 1)
        self.assertIn("日志已清空", after["data"]["items"][0]["message"])

    def test_redirect_signatures(self):
        d, s, srv = mk_server()
        pc = "a1234567890"
        now = int(__import__("time").time() * 1000)
        v1 = srv.buildRedirectSignature(pc, None)
        exp = now + 3600 * 1000
        v2 = srv.buildRedirectSignature(pc, exp)
        self.assertEqual(srv.verifyRedirectSignature(pc, v1), False)
        self.assertTrue(srv.verifyRedirectSignature(pc, v2, exp))
        old = int(__import__("time").time()) - 10
        old_sig = srv.buildRedirectSignature(pc, old)
        self.assertFalse(srv.verifyRedirectSignature(pc, old_sig, old))
        s.updateConfig({"redirect_allow_v1": True})
        self.assertTrue(srv.verifyRedirectSignature(pc, v1))
        self.assertFalse(srv.verifyRedirectSignature("other", v2, exp))
        # 大小写归一
        self.assertTrue(srv.verifyRedirectSignature(pc.upper(), srv.buildRedirectSignature(pc.lower(), exp), exp))

    def test_strm_records_cache(self):
        d = tempfile.mkdtemp(prefix="p115-cache-")
        file = os.path.join(d, "p115assistant_strm_records.json")
        open(file, "w").write(json.dumps({"a": {"path": "/a.strm"}}))
        s = Store(d)
        one = s.getStrmRecords(); two = s.getStrmRecords()
        self.assertEqual(one, two)
        self.assertEqual(s.strmCacheStats()["hits"], 1)
        self.assertEqual(s.strmCacheStats()["misses"], 1)
        open(file, "w").write(json.dumps({"a": 1, "b": 2, "c": 3}))
        again = s.getStrmRecords()
        self.assertEqual(sorted(again.keys()), ["a", "b", "c"])
        self.assertEqual(s.strmCacheStats()["misses"], 2)

    def test_journal_and_ledger_status(self):
        d, s, srv = mk_server()
        logs = []
        srv.recordLog = lambda msg, level="INFO", *a, **k: logs.append((level, str(msg)))
        self.assertTrue(srv._journalBegin("x", {"file": "/m/x"}).get("ok"))
        view = srv.retransferJournal()
        self.assertTrue(view["success"])
        self.assertIs(view["data"]["enabled"], False)
        # 台账写失败可见
        orig = s.saveStrmRecords
        def boom(_):
            raise RuntimeError("磁盘满了")
        s.saveStrmRecords = boom
        res = srv._saveStrmRecords({})
        self.assertFalse(res)
        st = srv._ledgerWriteStatus()
        self.assertEqual(st["failures"], 1)
        self.assertIn("磁盘满了", st["last_error"])
        self.assertTrue(st["last_at"])
        self.assertTrue(any(lv == "ERROR" and "记录写入失败" in m for lv, m in logs))
        s.saveStrmRecords = orig


if __name__ == "__main__":
    unittest.main()
