"""统一记录模型与日志文件测试（对齐 record-model.js / logs.js 行为）。"""

import json
import os
import tempfile
import unittest

import _helpers  # noqa: F401
import logs
import record_model


def base_record(**overrides):
    rec = {
        "id": "1764812345678-1",
        "seq": 1,
        "ver": 1,
        "ts": "2026-12-04T03:38:20.123Z",
        "tz": "+08:00",
        "level": "INFO",
        "source": "SYNC",
        "event": "SYNC_DONE",
        "status": "ok",
        "taskId": None,
        "mappingId": None,
        "counts": record_model.zero_counts(),
        "durationMs": None,
        "error": None,
        "paths": [],
        "message": "STRM 同步完成",
        "originId": None,
        "legacy": False,
    }
    for k, v in overrides.items():
        if k == "counts":
            rec["counts"] = record_model.zero_counts()
            rec["counts"].update(v)
        else:
            rec[k] = v
    return rec


class RecordModelTests(unittest.TestCase):
    def test_fields_and_validation(self):
        self.assertEqual(len(record_model.FIELDS), 18)
        self.assertEqual(len(record_model.REQUIRED_FIELDS), 16)
        self.assertTrue(record_model.validate_record(base_record())["valid"])
        for field in record_model.REQUIRED_FIELDS:
            bad = base_record()
            del bad[field]
            res = record_model.validate_record(bad)
            self.assertFalse(res["valid"])
            self.assertTrue(any(e["code"] == "MISSING_FIELD" and e["field"] == field for e in res["errors"]))

    def test_invalid_level_source_event_not_rewritten(self):
        for field, value, code in [
            ("level", "TRACE", "INVALID_LEVEL"),
            ("source", "SHADOW", "INVALID_SOURCE"),
            ("event", "NOT_AN_EVENT", "INVALID_EVENT"),
        ]:
            rec = base_record(**{field: value})
            snap = json.dumps(rec, sort_keys=True)
            res = record_model.validate_record(rec)
            self.assertFalse(res["valid"])
            self.assertTrue(any(e["code"] == code for e in res["errors"]))
            self.assertEqual(json.dumps(rec, sort_keys=True), snap)

    def test_render_templates_and_counts(self):
        self.assertEqual(record_model.render_message(base_record(event="UPLOAD_SCAN_STARTED", paths=["演示映射"])),
                         "开始上传扫描：演示映射")
        self.assertEqual(record_model.render_message(base_record(event="SYNC_ABORTED")), "STRM 同步中止（未完成）")
        self.assertEqual(record_model.render_message(base_record(event="UPLOAD_SCAN_STARTED", paths=[])),
                         "开始上传扫描")
        msg = record_model.render_message(base_record(counts={"added": 2, "removed": 1}, durationMs=15))
        self.assertEqual(msg, "STRM 同步完成（新增 2，更新 0，删除 1，跳过 0，错误 0；耗时 15 ms）")

    def test_to_legacy(self):
        leg = record_model.to_legacy(base_record(status="failed", level="WARN"))
        self.assertFalse(leg["ok"])
        self.assertEqual(leg["title"], "同步完成")
        self.assertEqual(leg["type"], "strm")
        self.assertEqual(leg["y"], "STRM")
        self.assertEqual(leg["t"], "11:38:20")  # +08:00 的本地时分秒
        self.assertEqual(leg["ts"], 1796355500123)

    def test_sink_invalid_and_valid(self):
        with tempfile.TemporaryDirectory(prefix="p115-rec-") as d:
            sink = record_model.RecordsSink({"dir": d, "max": 2000})
            bad = sink.record(base_record(level="TRACE"))
            self.assertFalse(bad["written"])
            self.assertEqual(bad["reason"], "invalid")
            self.assertEqual(sink.invalidCount, 1)
            self.assertFalse(os.path.exists(os.path.join(d, "records.ndjson")))
            good = sink.record(base_record())
            self.assertTrue(good["written"])
            path = os.path.join(d, "records.ndjson")
            lines = open(path, encoding="utf-8").read().strip().split("\n")
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["event"], "SYNC_DONE")

    def test_migration_idempotent_and_marker(self):
        with tempfile.TemporaryDirectory(prefix="p115-mig-") as d:
            hist = [
                {"ts": 1764812345678, "type": "strm", "title": "STRM 生成", "detail": "新增 2", "ok": True},
                {"ts": 1764812300000, "type": "upload", "title": "上传", "detail": "失败", "ok": False},
            ]
            hpath = os.path.join(d, "history.json")
            lpath = os.path.join(d, "run-log.ndjson")
            json.dump(hist, open(hpath, "w", encoding="utf-8"))
            with open(lpath, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": "10:00:00", "l": "INFO", "y": "UPLOAD", "x": "开始"}) + "\n")
            r1 = record_model.migrate_legacy({"dir": d, "historyPath": hpath, "runLogPath": lpath})
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["fromHistory"], 2)
            self.assertEqual(r1["fromLog"], 1)
            self.assertTrue(os.path.exists(record_model.records_marker_path(d)))
            # 再跑幂等
            r2 = record_model.migrate_legacy({"dir": d, "historyPath": hpath, "runLogPath": lpath})
            self.assertTrue(r2["skipped"])
            self.assertEqual(len(record_model.read_records({"dir": d})), 3)


class LogsTests(unittest.TestCase):
    def test_format_parse_roundtrip(self):
        entry = {"time": 1764812345678, "level": "warn", "source": "upload", "message": "第一行\n第二行"}
        line = logs.format_line(entry)
        parsed = logs.parse_line(line.rstrip("\n"))
        self.assertEqual(parsed["level"], "WARN")
        self.assertEqual(parsed["source"], "UPLOAD")
        self.assertEqual(parsed["message"], "第一行\n第二行")

    def test_merge_dedupe(self):
        rows = [
            {"time": 1000, "level": "INFO", "source": "SYSTEM", "message": "[UPLOAD] hello"},
            {"time": 1500, "level": "INFO", "source": "SYSTEM", "message": "hello"},
            {"time": 5000, "level": "INFO", "source": "SYSTEM", "message": "hello"},
        ]
        out = logs.merge_and_dedupe(rows)
        self.assertEqual(len(out), 2)

    def test_log_store_push_list_clear(self):
        with tempfile.TemporaryDirectory(prefix="p115-logs-") as d:
            ls = logs.LogStore(d)
            ls.init()
            ls.push("INFO", "SYSTEM", "one")
            ls.push("ERROR", "UPLOAD", "two")
            items = ls.list(since=0, limit=10)
            self.assertEqual([x["message"] for x in items], ["one", "two"])
            self.assertEqual(len(ls.list(level="ERROR")), 1)
            self.assertEqual(len(ls.list(q="ONE")), 1)
            self.assertEqual(ls.latest_id(), 2)
            ls.clear()
            self.assertEqual(ls.entries, [])
            self.assertEqual(open(os.path.join(d, "logs", "app.log"), encoding="utf-8").read(), "")


if __name__ == "__main__":
    unittest.main()
