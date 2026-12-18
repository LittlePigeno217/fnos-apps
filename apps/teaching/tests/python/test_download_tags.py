"""下载标签（downloadTags）→ qBittorrent tags 的透传与规则默认值。"""

import unittest
import urllib.parse

from _helpers import SERVER_DIR  # noqa: F401 - 确保 server 目录进 sys.path

from backend.clients import qbittorrent  # noqa: E402
from backend.core import rule_defaults  # noqa: E402
from backend.services.download import DownloadService, _qb_tags  # noqa: E402


class DownloadTagsRuleTests(unittest.TestCase):
    def test_rule_default_has_empty_download_tags(self):
        rule = rule_defaults.normalize_rule({})
        self.assertEqual(rule["downloadTags"], "")

    def test_rule_keeps_trimmed_download_tags(self):
        rule = rule_defaults.normalize_rule({"downloadTags": "  教材管理,已下载  "})
        self.assertEqual(rule["downloadTags"], "教材管理,已下载")

    def test_qb_tags_split_dedupe_and_normalize(self):
        self.assertEqual(_qb_tags(" 教材管理，已下载, 教材管理 ; 中字 "), "教材管理,已下载,中字")
        self.assertEqual(_qb_tags(""), "")
        self.assertEqual(_qb_tags(None), "")
        self.assertEqual(_qb_tags(["a", " b ", "a"]), "a,b")


class _FakeQB:
    def __init__(self):
        self.calls = []

    def create_category(self, name, save_path=""):
        return True, ""

    def add_torrent_url(self, url, save_path="", category="", paused=False, tags=""):
        self.calls.append({"url": url, "save_path": save_path, "category": category, "paused": paused, "tags": tags})
        return True, ""


class DownloadTagsWiringTests(unittest.TestCase):
    def test_external_download_passes_tags_to_qb(self):
        svc = DownloadService(None)
        qb = _FakeQB()
        svc._get_qb = lambda: (qb, "")
        res = svc._download_external(
            "javdb",
            "magnet:?xt=urn:btih:" + "a" * 40,
            title="TEST-001",
            tags="教材管理,已下载",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(qb.calls[0]["tags"], "教材管理,已下载")
        self.assertEqual(res["tags"], "教材管理,已下载")

    def test_qb_url_add_sends_tags_field(self):
        q = qbittorrent.QBClient("http://127.0.0.1:8080")
        seen = {}

        def fake_req(path, method="GET", params=None, data=None, headers=None, raw=False):
            seen["path"] = path
            seen["data"] = data
            return "Ok.", ""

        q._req = fake_req  # type: ignore[method-assign]
        ok, err = q.add_torrent_url("magnet:?xt=urn:btih:abc", tags="教材管理,已下载")
        self.assertTrue(ok, err)
        self.assertEqual(seen["path"], "torrents/add")
        fields = urllib.parse.parse_qs(seen["data"].decode())
        self.assertEqual(fields["tags"], ["教材管理,已下载"])

    def test_pt_download_passes_tags_to_add_torrent(self):
        import inspect

        src = inspect.getsource(DownloadService.download)
        self.assertIn("_qb_tags(rule.get(\"downloadTags\") or \"\")", src)
        self.assertIn("tags=tags", src)


if __name__ == "__main__":
    unittest.main()
