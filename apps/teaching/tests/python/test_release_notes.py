"""热更更新说明：清洗、跨版本筛选、离线已应用说明、兼容旧清单。"""

import json
import os
import tempfile
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
import hotfix
import version


def _release(v, summary="说明", items=None):
    return {
        "version": v,
        "date": "2026-12-18",
        "title": "标题 " + v,
        "summary": summary,
        "items": items if items is not None else [{"kind": "fix", "text": "修复 " + v}],
    }


class SanitizeNotesTests(unittest.TestCase):
    def test_old_manifest_without_notes_is_empty(self):
        self.assertEqual(hotfix.sanitize_notes(None), [])
        self.assertEqual(hotfix.sanitize_notes("bad"), [])

    def test_notes_sorted_desc_and_bad_entries_dropped(self):
        raw = [
            _release("1.2.1"),
            {"version": "broken"},
            _release("1.2.3"),
            _release("1.2.3", summary="重复"),
            "not a dict",
        ]
        notes = hotfix.sanitize_notes(raw)
        self.assertEqual([n["version"] for n in notes], ["1.2.3", "1.2.1"])

    def test_malicious_text_is_sanitized_as_plain_text(self):
        raw = [_release(
            "1.2.1",
            summary="<script>alert(1)</script> a\x00b\u202ec\u200b  d\n\te",
            items=[{"kind": "bad", "text": "token=" + "A" * 36}],
        )]
        note = hotfix.sanitize_notes(raw)[0]
        self.assertNotIn("\x00", note["summary"])
        self.assertNotIn("\u202e", note["summary"])
        self.assertNotIn("\u200b", note["summary"])
        self.assertIn("a b c d e", note["summary"])
        self.assertEqual(note["items"][0]["kind"], "other")
        self.assertIn("[REDACTED]", note["items"][0]["text"])

    def test_overlong_text_truncated(self):
        raw = [_release("1.2.1", summary="x" * 1000, items=[{"kind": "new", "text": "y" * 1000}])]
        note = hotfix.sanitize_notes(raw)[0]
        self.assertLessEqual(len(note["summary"]), hotfix.NOTES_MAX_SUMMARY)
        self.assertLessEqual(len(note["items"][0]["text"]), hotfix.NOTES_MAX_ITEM_TEXT)

    def test_between_versions(self):
        notes = [{"version": v, "summary": v} for v in ("1.2.3", "1.2.2", "1.2.1", "1.2.0")]
        selected, between = hotfix._notes_between(notes, "1.2.0", "1.2.3")
        self.assertEqual([n["version"] for n in selected], ["1.2.3", "1.2.2", "1.2.1"])
        self.assertEqual(between, ["1.2.1", "1.2.2"])

    def test_relation_older_returns_no_notes(self):
        self.assertEqual(hotfix._relation("1.2.3", "1.2.0"), "older")
        self.assertEqual(hotfix._notes_between([{"version": "1.2.3"}], "1.2.3", "1.2.0"), ([], []))


class AppliedNotesTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.data_dir = self.tmp

    def test_missing_or_broken_manifest_never_raises(self):
        self.assertFalse(hotfix.applied_notes(self.data_dir)["available"])
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            fh.write("{broken")
        self.assertFalse(hotfix.applied_notes(self.data_dir)["available"])

    def test_version_mismatch_is_unavailable(self):
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "0.0.1", "notes": [_release("0.0.1")]}, fh)
        self.assertFalse(hotfix.applied_notes(self.data_dir)["available"])

    def test_current_version_notes_are_read_offline(self):
        notes = hotfix.sanitize_notes([_release(version.VERSION)])
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": version.VERSION, "notes": notes}, fh)
        data = hotfix.applied_notes(self.data_dir)
        self.assertTrue(data["available"])
        self.assertEqual(data["notes"][0]["version"], version.VERSION)


class CheckCompatibilityTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.data_dir = self.tmp
        with open(os.path.join(self.data_dir, "runtime-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "1.2.0", "files": {}}, fh)

    def test_old_manifest_without_notes_still_checks(self):
        manifest = {"version": "1.2.0", "files": {}}
        with mock.patch.object(hotfix, "fetch_manifest", return_value=manifest):
            result = hotfix.check_hotfix(self.tmp, self.data_dir)
        self.assertEqual(result["notes"], [])
        self.assertEqual(result["versions_between"], [])
        self.assertEqual(result["relation"], "same")

    def test_new_manifest_exposes_notes(self):
        manifest = {
            "version": "1.2.3",
            "files": {},
            "notes": [_release("1.2.3"), _release("1.2.1")],
        }
        with mock.patch.object(hotfix, "fetch_manifest", return_value=manifest), \
             mock.patch.object(hotfix, "_diff", return_value=[{"rel": "server/version.py"}]):
            result = hotfix.check_hotfix(self.tmp, self.data_dir)
        self.assertEqual(result["relation"], "newer")
        self.assertEqual([n["version"] for n in result["notes"]], ["1.2.3", "1.2.1"])
        self.assertEqual(result["versions_between"], ["1.2.1"])


if __name__ == "__main__":
    unittest.main()
