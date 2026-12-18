"""更新说明数据与热更清单生成：release-notes.json 校验、清洗、预算与 --check 一致性。"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "gen_runtime_manifest.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_runtime_manifest", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ReleaseNotesManifestTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_generator()
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-notes-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.mod.REPO_ROOT = self._tmp.name
        self.app = self.root / "apps" / "teaching"
        (self.app / "fnos" / "app" / "server").mkdir(parents=True)
        (self.app / "fnos" / "app" / "ui").mkdir(parents=True)
        (self.app / "fnos" / "app" / "server" / "main.py").write_text("print('x')\n", encoding="utf-8")
        (self.app / "fnos" / "app" / "ui" / "index.html").write_text("<html></html>\n", encoding="utf-8")
        (self.app / "VERSION").write_text("1.2.1\n", encoding="utf-8")

    def _write_notes(self, payload):
        (self.app / "release-notes.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _release(self, version, **overrides):
        data = {
            "version": version,
            "date": "2026-12-18",
            "title": "标题",
            "summary": "摘要",
            "items": [{"kind": "fix", "text": "修好了"}],
        }
        data.update(overrides)
        return data

    def _run_main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with mock.patch.object(sys, "argv", ["gen_runtime_manifest.py"] + argv):
                self.mod.main()
        return out.getvalue()

    def test_repo_release_notes_file_valid(self):
        notes = self.mod.parse_release_notes_file(str(REPO_ROOT / "apps" / "teaching" / "release-notes.json"))
        self.assertTrue(notes)
        self.assertIn("1.2.1", [n["version"] for n in notes])
        entry = next(n for n in notes if n["version"] == "1.2.1")
        self.assertTrue(entry.get("summary"))
        self.assertTrue(entry.get("items"))

    def test_manifest_includes_projected_notes(self):
        self._write_notes({
            "schema": 1,
            "releases": [
                self._release("1.2.0"),
                self._release(
                    "1.2.1",
                    extra_field="dropped",
                    items=[{"kind": "new", "text": "新功能", "url": "https://evil.example"}],
                ),
            ],
        })
        manifest = self.mod.build_manifest("1.2.1", "teaching")
        self.assertEqual(manifest["notes_schema"], 1)
        self.assertEqual(
            manifest["notes_url"],
            "https://github.com/LittlePigeno217/fnos-apps/blob/main/apps/teaching/release-notes.json",
        )
        self.assertEqual([n["version"] for n in manifest["notes"]], ["1.2.1", "1.2.0"])
        self.assertNotIn("extra_field", manifest["notes"][0])
        self.assertEqual(manifest["notes"][0]["items"], [{"kind": "new", "text": "新功能"}])
        self.assertNotIn("notes", manifest["files"])
        self.assertNotIn("notes_schema", manifest["files"])

    def test_missing_release_notes_file_skipped(self):
        manifest = self.mod.build_manifest("1.2.1", "teaching")
        self.assertNotIn("notes", manifest)
        self.assertNotIn("notes_schema", manifest)
        self.assertNotIn("notes_url", manifest)

    def test_duplicate_version_rejected(self):
        self._write_notes({"schema": 1, "releases": [self._release("1.2.1"), self._release("1.2.1")]})
        with self.assertRaises(self.mod.ReleaseNotesError) as ctx:
            self.mod.load_release_notes("teaching")
        self.assertIn("重复", str(ctx.exception))

    def test_overlong_text_truncated_and_invalid_kind_normalized(self):
        notes = self.mod.normalize_release_notes({
            "schema": 1,
            "releases": [{
                "version": "1.2.1",
                "title": "标" * 100,
                "summary": "摘" * 300,
                "items": [{"kind": "feature", "text": "条" * 500}],
            }],
        })
        entry = notes[0]
        self.assertEqual(len(entry["title"]), 60)
        self.assertTrue(entry["title"].endswith("…"))
        self.assertEqual(len(entry["summary"]), 160)
        self.assertTrue(entry["summary"].endswith("…"))
        self.assertEqual(len(entry["items"][0]["text"]), 200)
        self.assertTrue(entry["items"][0]["text"].endswith("…"))
        self.assertEqual(entry["items"][0]["kind"], "other")

    def test_items_limited_to_eight(self):
        items = [{"kind": "fix", "text": f"第{i}条"} for i in range(12)]
        notes = self.mod.normalize_release_notes({
            "schema": 1,
            "releases": [self._release("1.2.1", items=items)],
        })
        self.assertEqual(len(notes[0]["items"]), 8)

    def test_secret_forms_redacted(self):
        secret_cases = [
            "token=abc123secret",
            "Bearer abcdef123456",
            "ghp_" + "a" * 30,
            "github_pat_" + "b" * 30,
            "https://user:pass123@example.com/path",
            "password: hunter2",
        ]
        for text in secret_cases:
            notes = self.mod.normalize_release_notes({
                "schema": 1,
                "releases": [self._release("1.2.1", summary=text, items=[])],
            })
            got = notes[0]["summary"]
            self.assertIn("[REDACTED]", got, text)
            for raw in ("abc123secret", "abcdef123456", "a" * 30, "b" * 30, "pass123", "hunter2"):
                self.assertNotIn(raw, got)
        allowed = self.mod.normalize_release_notes({
            "schema": 1,
            "releases": [self._release("1.2.1", summary="修复 token=[REDACTED] 泄露", items=[])],
        })
        self.assertIn("token=[REDACTED]", allowed[0]["summary"])

    def test_control_and_bidi_chars_cleaned(self):
        notes = self.mod.normalize_release_notes({
            "schema": 1,
            "releases": [self._release("1.2.1", summary="a\x00b‮c​   d\n\te", items=[])],
        })
        self.assertEqual(notes[0]["summary"], "a b c d e")

    def test_html_tags_rejected(self):
        for bad in ("<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<b>粗体</b>"):
            with self.assertRaises(self.mod.ReleaseNotesError, msg=bad):
                self.mod.normalize_release_notes({
                    "schema": 1,
                    "releases": [self._release("1.2.1", summary=bad, items=[])],
                })

    def test_structure_errors_rejected(self):
        bad_payloads = [
            {"schema": 2, "releases": [self._release("1.2.1")]},
            {"schema": 1, "releases": []},
            {"schema": 1, "releases": [self._release("1.2")]},
            {"schema": 1, "releases": [self._release("1.2.1", date="2026-13-40")]},
            {"schema": 1, "releases": [{"version": "1.2.1", "items": []}]},
            {"schema": 1, "releases": [self._release("1.2.1", items="bad")]},
            {"schema": 1, "releases": [self._release("1.2.1", items=[{"kind": "fix"}])]},
        ]
        for payload in bad_payloads:
            with self.assertRaises(self.mod.ReleaseNotesError, msg=payload):
                self.mod.normalize_release_notes(payload)

    def test_notes_budget_versions_and_bytes(self):
        small = [self._release(f"1.{m}.{p}") for m in range(3) for p in range(10)][:25]
        notes = self.mod.normalize_release_notes({"schema": 1, "releases": small})
        self.assertEqual(len(notes), 20)
        self.assertEqual(notes[0]["version"], "1.2.4")

        big = [self._release(
            f"1.{m}.{p}",
            summary="长" * 200,
            items=[{"kind": "fix", "text": "说" * 200} for _ in range(8)],
        ) for m in range(3) for p in range(10)]
        notes = self.mod.normalize_release_notes({"schema": 1, "releases": big[:25]})
        self.assertLess(len(notes), 25)
        self.assertGreaterEqual(len(notes), 1)
        self.assertEqual(notes[0]["version"], "1.2.4")
        size = len(json.dumps(notes, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(size, 16 * 1024)
        self.assertLess(size, len(json.dumps(big[:25], ensure_ascii=False)))

    def test_explicit_version_requires_release_note_without_partial_write(self):
        self._write_notes({"schema": 1, "releases": [self._release("1.2.1")]})
        out = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stdout(out):
            with mock.patch.object(sys, "argv", ["gen_runtime_manifest.py", "--app", "teaching", "1.2.2"]):
                self.mod.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("1.2.2", out.getvalue())
        self.assertEqual((self.app / "VERSION").read_text(encoding="utf-8").strip(), "1.2.1")

    def test_check_verifies_notes_consistency_and_current_version(self):
        self._write_notes({"schema": 1, "releases": [self._release("1.2.1")]})
        self._run_main(["--app", "teaching", "1.2.1"])
        manifest_path = self.app / "runtime-manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["notes"][0]["version"], "1.2.1")

        out = self._run_main(["--app", "teaching", "--check"])
        self.assertIn("一致", out)

        manifest["notes"][0]["summary"] = "被改过"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        out = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stdout(out):
            with mock.patch.object(sys, "argv", ["gen_runtime_manifest.py", "--app", "teaching", "--check"]):
                self.mod.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("更新说明", out.getvalue())

        (self.app / "VERSION").write_text("1.2.2\n", encoding="utf-8")
        self.assertNotEqual(self.mod.verify_release_note_for_version("1.2.2", manifest["notes"]), [])


if __name__ == "__main__":
    unittest.main()
