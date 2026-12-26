"""题材标签清单（tag_list）CLI 优先 + 网页兜底 + 内置兜底回归（全程 mock/假 CLI，不联网）。"""

import json
import os
import stat
import sys
import time
import types
import unittest
from unittest import mock

import _helpers  # noqa: F401 - 先把 server 目录加入 sys.path

# 本地测试机没装 bs4；这里只测纯逻辑，注入最小桩即可
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import backend.clients.javdb as javdb
import backend.clients.javdb_web as javdb_web

CLI_TAGS = {
    "categories": [
        {
            "id": "main",
            "name_en": "Main",
            "name_zh": "基本",
            "tags": [
                {"id": "p", "name_en": "Playable", "name_zh": "可播放"},
                {"id": "x", "name_en": "NoZh", "name_zh": ""},
            ],
        },
        {
            "id": "theme",
            "name_en": "Theme",
            "name_zh": "主題",
            "tags": [
                {"id": "t1", "name_en": "Teacher", "name_zh": "女教師"},
                {"id": "", "name_en": "bad", "name_zh": "坏"},
                {"id": "t2", "name_en": "", "name_zh": ""},
            ],
        },
    ]
}

WEB_TAGS = {
    "tags": [{"id": "c2:158", "name": "女教師", "group": "主題", "hot": True}],
    "source": "web",
}


class TagListCliTests(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self._old_env = {
            k: os.environ.get(k) for k in ("JAVDB_WEB_MODE", "DATA_DIR", "JAVDB_CONFIG_DIR")
        }
        os.environ["DATA_DIR"] = self.tmp
        self.risk_env = mock.patch.dict(os.environ, {"TEACHING_DATA_DIR": self.tmp, "JAVDB_RISK_TEST_MODE": "1"})
        self.risk_env.start()
        self.addCleanup(self.risk_env.stop)
        os.environ["JAVDB_WEB_MODE"] = "0"

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def _client(self, body):
        log = os.path.join(self.tmp, "args.log")
        fake = os.path.join(self.tmp, "javdb")
        script = "#!/bin/sh\n" f'echo "$@" >> "{log}"\n' + body
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        client = javdb.JavDBClient(binary=fake, config_dir=self.tmp, proxy="")
        client._min_interval = 0
        return client, log

    @staticmethod
    def _calls(log):
        if not os.path.exists(log):
            return []
        with open(log, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]

    def _cli_body_for_tags(self):
        fixture = os.path.join(self.tmp, "tags.json")
        with open(fixture, "w", encoding="utf-8") as fh:
            json.dump(CLI_TAGS, fh, ensure_ascii=False)
        return 'if [ "$1" = "tags" ]; then cat "' + fixture + '"; exit 0; fi\nexit 1\n'

    def test_cli_tags_adapted_to_flat_contract_and_cached(self):
        client, log = self._client(self._cli_body_for_tags())
        with mock.patch.object(javdb_web, "tag_list") as web_tags:
            data = client.tag_list(refresh=True)
            self.assertEqual(
                data,
                {
                    "tags": [
                        {"id": "p", "name": "可播放", "group": "基本", "hot": False},
                        {"id": "x", "name": "NoZh", "group": "基本", "hot": False},
                        {"id": "t1", "name": "女教師", "group": "主題", "hot": False},
                    ],
                    "source": "cli",
                },
            )
            # 日常读取统一走校验过的静态目录，不再起子进程。
            local = client.tag_list()
            self.assertTrue(local['available'])
            self.assertEqual(local['source'], 'cli-snapshot')
            self.assertEqual(len(local['tags']), 346)
            web_tags.assert_not_called()
        self.assertEqual(self._calls(log), ["tags --zone censored --json"])

    def test_cli_failure_falls_back_to_web(self):
        client, log = self._client("exit 1\n")
        with mock.patch.object(javdb_web, "tag_list", return_value=WEB_TAGS) as web_tags:
            data = client.tag_list(refresh=True)
        self.assertEqual(data, WEB_TAGS)
        self.assertEqual(data["source"], "web")
        web_tags.assert_called_once_with()
        self.assertEqual(self._calls(log), ["tags --zone censored --json"])

    def test_cli_empty_categories_falls_back_to_web(self):
        fixture = os.path.join(self.tmp, "empty.json")
        with open(fixture, "w", encoding="utf-8") as fh:
            fh.write('{"categories":[]}')
        client, _log = self._client(
            'if [ "$1" = "tags" ]; then cat "' + fixture + '"; exit 0; fi\nexit 1\n'
        )
        with mock.patch.object(javdb_web, "tag_list", return_value=WEB_TAGS):
            data = client.tag_list(refresh=True)
        self.assertEqual(data, WEB_TAGS)

    def test_web_failure_falls_back_to_builtin(self):
        client, _log = self._client("exit 1\n")
        with mock.patch.object(javdb_web, "tag_list", side_effect=RuntimeError("web down")):
            data = client.tag_list(refresh=True)
        self.assertEqual(data["source"], "builtin")
        self.assertEqual(
            [t["id"] for t in data["tags"]],
            [t["id"] for t in javdb_web._HOT_TAGS],
        )

    def test_ban_skips_cli_and_web(self):
        javdb.get_budget().trigger_ban("javdb", "BannedUser", source="test")
        client, log = self._client(self._cli_body_for_tags())
        with mock.patch.object(javdb_web, "tag_list") as web_tags:
            data = client.tag_list(refresh=True)
        self.assertEqual(data["source"], "builtin")
        self.assertEqual(self._calls(log), [])
        web_tags.assert_not_called()

    def test_web_only_mode_prefers_web_not_cli(self):
        os.environ["JAVDB_WEB_MODE"] = "only"
        client, log = self._client(self._cli_body_for_tags())
        with mock.patch.object(javdb_web, "tag_list", return_value=WEB_TAGS) as web_tags:
            data = client.tag_list(refresh=True)
        self.assertEqual(data, WEB_TAGS)
        web_tags.assert_called_once_with()
        self.assertEqual(self._calls(log), [])


if __name__ == "__main__":
    unittest.main()
