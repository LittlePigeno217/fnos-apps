"""热更新更新内容（notes）后端逻辑测试：清洗、跨版本筛选、检查返回结构。"""
import asyncio
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "fnos", "app", "server"))

import hotfix  # noqa: E402


MANIFEST = {
    "version": "2.1.2",
    "files": {"server/main.py": {"sha256": "0" * 64, "size": 1}},
    "notes": [
        {"version": "2.1.2", "date": "2026-12-20", "title": "新版本", "summary": "概览",
         "items": [{"kind": "new", "text": "可用更新内容"}, {"kind": "fix", "text": "token=abc 泄漏已修"}]},
        {"version": "2.1.1", "date": "2026-12-19", "title": "中间版本", "summary": "中间",
         "items": [{"kind": "improve", "text": "界面更紧凑"}]},
        {"version": "2.1.0", "date": "2026-12-18", "title": "当前版本", "summary": "当前",
         "items": [{"kind": "new", "text": "全新界面"}]},
    ],
}


def _fake_manifest():
    async def fetch():
        return json.loads(json.dumps(MANIFEST))
    return fetch


def _fake_hash(path):
    return "f" * 64  # 与清单不一致 → 视为待更新


class HotfixNotesTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = hotfix.fetchManifest
        self._orig_local = hotfix._localVersion
        self._orig_hash = hotfix.sha256File
        hotfix.fetchManifest = _fake_manifest()
        hotfix.sha256File = lambda p: asyncio.sleep(0, result="f" * 64)

    def tearDown(self):
        hotfix.fetchManifest = self._orig_fetch
        hotfix._localVersion = self._orig_local
        hotfix.sha256File = self._orig_hash

    def test_sanitize_strips_secrets_and_unknown_kind(self):
        notes = hotfix.sanitizeNotes(MANIFEST["notes"])
        self.assertEqual([n["version"] for n in notes], ["2.1.2", "2.1.1", "2.1.0"])
        item = notes[0]["items"][1]
        self.assertIn("[REDACTED]", item["text"])
        self.assertNotIn("token=abc", item["text"])
        bad = hotfix.sanitizeNotes([{"version": "1.2", "title": "x"}, "junk", {"version": "9.9.9", "items": [{"kind": "x", "text": "  "}]}])
        self.assertEqual(bad, [])
        kind = hotfix.sanitizeNotes([{"version": "9.9.9", "items": [{"kind": "hack", "text": "改"}]}])
        self.assertEqual(kind[0]["items"][0]["kind"], "other")

    def test_notes_between(self):
        notes = hotfix.sanitizeNotes(MANIFEST["notes"])
        sel, between = hotfix._notesBetween(notes, "2.1.0", "2.1.2")
        self.assertEqual([n["version"] for n in sel], ["2.1.2", "2.1.1"])
        self.assertEqual(between, ["2.1.1"])
        self.assertEqual(hotfix._notesBetween(notes, "2.1.2", "2.1.2"), ([], []))

    def test_check_newer_returns_notes_and_relation(self):
        hotfix._localVersion = lambda appDir=None: "2.1.0"
        r = asyncio.run(hotfix.checkHotfix("/nonexistent"))
        self.assertTrue(r["has_update"])
        self.assertEqual(r["relation"], "newer")
        self.assertEqual(r["current_version"], "2.1.0")
        self.assertEqual(r["remote_version"], "2.1.2")
        self.assertEqual([n["version"] for n in r["notes"]], ["2.1.2", "2.1.1"])
        self.assertEqual(r["versions_between"], ["2.1.1"])
        self.assertTrue(r["notes_url"].endswith("/apps/p115assistant/release-notes.json"))

    def test_check_same_returns_current_version_notes(self):
        hotfix._localVersion = lambda appDir=None: "2.1.2"
        r = asyncio.run(hotfix.checkHotfix("/nonexistent"))
        self.assertFalse(r["has_update"])
        self.assertEqual(r["relation"], "same")
        self.assertTrue(r["up_to_date"])
        self.assertEqual([n["version"] for n in r["notes"]], ["2.1.2"])

    def test_check_older_returns_current_version_notes(self):
        hotfix._localVersion = lambda appDir=None: "2.1.3"
        r = asyncio.run(hotfix.checkHotfix("/nonexistent"))
        self.assertFalse(r["has_update"])
        self.assertEqual(r["relation"], "older")
        self.assertEqual(r["notes"], [])


if __name__ == "__main__":
    unittest.main()
