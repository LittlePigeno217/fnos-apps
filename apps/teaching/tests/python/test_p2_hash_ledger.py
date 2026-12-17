"""审计 P2-9 修复回归：种子 hash 台账。

P2-9 三件事：
  1) 优先从 .torrent 字节算 infohash（本地、即时），不靠轮询 qB；
  2) 同一番号换种子重复下载时，旧 hash 进 hash_history 别丢；
  3) sync_states 按「当前 hash 或 history 任一」认种子，limit 两处统一。

全部离线，使用临时 sqlite 与 mock qB。无真实凭据。
"""

import hashlib
import os
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.db.conn import Database
from backend.services import download as dl


def _torrent_bytes(info_body: bytes, announce: bytes = b"http://x/announce") -> bytes:
    """构造一个最小合法 .torrent：d<announce><info>e。"""
    info = b"d" + info_body + b"e"
    return (
        b"d8:announce" + str(len(announce)).encode() + b":" + announce
        + b"4:info" + info + b"e"
    )


class InfohashTests(unittest.TestCase):
    def test_infohash_matches_sha1_of_info_slice(self):
        info_body = b"6:lengthi1000e4:name3:foo"
        torrent = _torrent_bytes(info_body, b"http://x/a")
        # 真实的 info 段字节：d + info_body + e
        info_slice = b"d" + info_body + b"e"
        expected = hashlib.sha1(info_slice).hexdigest()
        self.assertEqual(dl._infohash_from_bytes(torrent), expected)

    def test_infohash_empty_on_garbage(self):
        self.assertEqual(dl._infohash_from_bytes(b"not a torrent"), "")

    def test_infohash_normalizes_to_qb_lowercase(self):
        # qB 返回的 hash 是小写；sha1 hexdigest 本身就是小写，直接可比
        h = dl._infohash_from_bytes(_torrent_bytes(b"4:name1:x"))
        self.assertEqual(h, h.lower())
        self.assertEqual(len(h), 40)


class HashLedgerTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.db = Database(os.path.join(self.tmp, "t.db"))
        self.svc = dl.DownloadService(self.db)

    def _insert(self, key, h):
        self.db.execute(
            """INSERT INTO downloads
               (key, number, title, hash, hash_history, state, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                 hash = excluded.hash,
                 hash_history = CASE
                   WHEN excluded.hash != '' AND downloads.hash != ''
                        AND downloads.hash != excluded.hash
                   THEN TRIM(
                        downloads.hash ||
                        REPLACE(
                            REPLACE(',' || COALESCE(downloads.hash_history,'') || ',',
                                    ',' || excluded.hash || ',', ','),
                            ',' || downloads.hash || ',', ','),
                        ',')
                   ELSE COALESCE(downloads.hash_history, '')
                 END,
                 state=excluded.state, updated_at=excluded.updated_at""",
            (key, "N1", "T", h, "", "downloading", "now", "now"),
        )

    def test_conflict_keeps_old_hash_in_history(self):
        self._insert("k", "AAAA")
        self._insert("k", "BBBB")
        row = self.db.query_one("SELECT hash, hash_history FROM downloads WHERE key='k'")
        self.assertEqual(row["hash"], "BBBB")
        self.assertEqual(row["hash_history"], "AAAA")

    def test_history_accumulates_without_duplicates(self):
        self._insert("k", "AAAA")
        self._insert("k", "BBBB")
        self._insert("k", "CCCC")
        self._insert("k", "BBBB")  # 回到旧 hash，不应重复加
        row = self.db.query_one("SELECT hash, hash_history FROM downloads WHERE key='k'")
        self.assertEqual(row["hash"], "BBBB")
        self.assertEqual(set(row["hash_history"].split(",")), {"AAAA", "CCCC"})

    def test_sync_states_matches_via_history_and_corrects_hash(self):
        # 台账当前 hash=OLD（qB 里已无），history=NEW（qB 里有，进度 50%）
        self.db.execute(
            """INSERT INTO downloads
               (key, number, title, hash, hash_history, state, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            ("k", "N1", "T", "oldhash", "newhash", "downloading", "now", "now"),
        )
        fake_qb = mock.Mock()
        fake_qb.torrents_info.return_value = (
            [{"hash": "newhash", "name": "T", "progress": 0.5, "state": "downloading"}],
            "",
        )
        with mock.patch.object(self.svc, "_get_qb", return_value=(fake_qb, "")):
            result = self.svc.sync_states()

        row = self.db.query_one("SELECT hash, state, miss FROM downloads WHERE key='k'")
        # history 命中 → hash 纠正为 newhash，不误判 deleted，状态仍 downloading
        self.assertEqual(row["hash"], "newhash")
        self.assertNotIn(row["state"], ("deleted", "completed"))
        self.assertEqual(row["miss"], 0)
        fake_qb.torrents_info.assert_called_once_with(limit=dl.DownloadService.QB_LIST_LIMIT)

    def test_find_hash_uses_same_limit_constant(self):
        fake_qb = mock.Mock()
        # 第一次就命中，避免真的 sleep 6 轮
        fake_qb.torrents_info.return_value = (
            [{"hash": "HASH1", "name": "N1"}], ""
        )
        h = self.svc._find_hash(fake_qb, "TITLE", "N1")
        self.assertEqual(h, "HASH1")
        fake_qb.torrents_info.assert_called_with(limit=dl.DownloadService.QB_LIST_LIMIT)


class ClearDeletedTests(TempDirMixin):
    """「已删除」记录批量清空：只删台账行，不动其它状态。"""

    def setUp(self):
        super().setUp()
        self.db = Database(os.path.join(self.tmp, "t.db"))
        self.svc = dl.DownloadService(self.db)

    def _row(self, key, state):
        self.db.execute(
            """INSERT INTO downloads
               (key, number, title, hash, hash_history, state, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (key, "N1", "T", "", "", state, "now", "now"),
        )

    def test_clear_deleted_removes_only_deleted_rows(self):
        self._row("d1", "deleted")
        self._row("d2", "deleted")
        self._row("c1", "completed")
        res = self.svc.clear_deleted()
        self.assertEqual(res["cleared"], 2)
        left = [r["key"] for r in self.db.query("SELECT key FROM downloads")]
        self.assertEqual(left, ["c1"])

    def test_clear_deleted_noop_without_deleted(self):
        self._row("c1", "completed")
        res = self.svc.clear_deleted()
        self.assertEqual(res["cleared"], 0)
        self.assertIn("没有", res["message"])


if __name__ == "__main__":
    unittest.main()
