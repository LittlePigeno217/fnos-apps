"""订阅/下载台账只有种子发布名时，按番号补已缓存中文片名。"""
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path


class TorrentTitleHydrationTest(unittest.TestCase):
    def test_release_name_detection(self):
        from backend.api.compat import _looks_like_release_name
        self.assertTrue(_looks_like_release_name('JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam'))
        self.assertTrue(_looks_like_release_name('SSIS-334 2024 4K WEBRip x264 AAC'))
        self.assertTrue(_looks_like_release_name(''))
        self.assertFalse(_looks_like_release_name('城镇露营NTR 妻子在帐篷里被多次中出 三尾惠'))
        self.assertFalse(_looks_like_release_name('町内キャンプNTR テント内で中出しされた妻 三尾めぐ'))

    def test_fill_from_translate_cache(self):
        from backend.api import compat
        from backend.services import title_translate

        rows = [
            {'number': 'JUL-665', 'title': 'JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam'},
            {'number': 'JUR-699', 'title': 'JUR-699 城镇露营NTR 多田空'},
        ]
        orig = title_translate.cache_titles_map
        try:
            title_translate.cache_titles_map = lambda nums: {'JUL665': '城镇露营NTR 妻子在帐篷里被多次射精 三尾惠'}
            compat._fill_torrent_titles(rows)
        finally:
            title_translate.cache_titles_map = orig
        self.assertEqual(rows[0]['title_zh'], '城镇露营NTR 妻子在帐篷里被多次射精 三尾惠')
        self.assertNotIn('title_zh', rows[1])


if __name__ == '__main__':
    unittest.main()
