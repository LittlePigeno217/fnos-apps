"""PT 广场题材稳定键解析 / 缓存键 / 补页过滤。"""
import sys
import types
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.api import compat
from backend.core import catalog
from backend.services import pt_square


class TagResolveTests(unittest.TestCase):
    def test_canonical_legacy_and_bare_id_are_equivalent(self):
        a, err_a = catalog.resolve_pt_square_tag('role:158')
        b, err_b = catalog.resolve_pt_square_tag('c2:158')
        c, err_c = catalog.resolve_pt_square_tag('158')
        self.assertEqual((err_a, err_b, err_c), ('', '', ''))
        for info in (a, b, c):
            self.assertEqual(info['key'], 'role:158')
            self.assertEqual(info['name'], '女教師')
            self.assertEqual(info['group'], '角色')
            self.assertEqual(info['category_id'], 'role')
        self.assertEqual(catalog.resolve_pt_square_tag(''), (None, ''))

    def test_errors(self):
        cases = {
            'role:999999': catalog.PT_TAG_ERR_NOT_FOUND,
            'c2:': catalog.PT_TAG_ERR_FORMAT,
            '中文': catalog.PT_TAG_ERR_FORMAT,
            'role: 158': catalog.PT_TAG_ERR_FORMAT,
            'year:2024': catalog.PT_TAG_ERR_UNSUPPORTED,
            'main:p': catalog.PT_TAG_ERR_UNSUPPORTED,
            'c7:28': catalog.PT_TAG_ERR_UNSUPPORTED,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                info, err = catalog.resolve_pt_square_tag(raw)
                self.assertIsNone(info)
                self.assertEqual(err, expected)

    def test_ambiguous_bare_id(self):
        lookup = catalog.build_tag_lookup([
            {'id': 'dup', 'name': '甲', 'group': '角色', 'category_id': 'role'},
            {'id': 'dup', 'name': '乙', 'group': '主題', 'category_id': 'subject'},
        ])
        with mock.patch.object(catalog, 'tag_lookup', return_value=lookup):
            info, err = catalog.resolve_pt_square_tag('dup')
        self.assertIsNone(info)
        self.assertEqual(err, catalog.PT_TAG_ERR_AMBIGUOUS)

    def test_unavailable_snapshot(self):
        with mock.patch.object(catalog, 'tag_lookup', return_value=None):
            info, err = catalog.resolve_pt_square_tag('role:158')
        self.assertIsNone(info)
        self.assertEqual(err, catalog.PT_TAG_ERR_UNAVAILABLE)

    def test_lookup_cached_between_calls(self):
        catalog._tag_lookup_cache['sig'] = None
        catalog._tag_lookup_cache['lookup'] = None
        with mock.patch.object(catalog, 'account_catalog', wraps=catalog.account_catalog) as snap:
            catalog.resolve_pt_square_tag('role:158')
            catalog.resolve_pt_square_tag('c2:158')
        self.assertEqual(snap.call_count, 1)


class PtSquareApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FastAPI()
        cls.app.include_router(compat.router)
        cls.app.dependency_overrides[compat.require_auth] = lambda: True
        cls.http = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.http.close()

    def _get(self, **params):
        return self.http.get('/api/pt-square', params=params).json()

    def test_tag_variants_normalize_and_never_call_tag_list(self):
        base = {'items': [], 'sites': [], 'total': 0, 'shown': 0, 'page': 1,
                'has_more': False, 'messages': [], 'keyword': ''}
        fake_javdb_web = types.ModuleType('backend.clients.javdb_web')
        fake_javdb_web.tag_list = mock.Mock(side_effect=AssertionError('must not call tag_list'))
        for raw in ('role:158', 'c2:158', '158'):
            with self.subTest(raw=raw):
                with mock.patch.object(compat.pt_square, 'fetch', return_value=dict(base)) as fetch, \
                        mock.patch.object(compat.javdb, 'get_client') as get_client, \
                        mock.patch.dict(sys.modules, {'backend.clients.javdb_web': fake_javdb_web}):
                    res = self._get(tag=raw)
                self.assertTrue(res['ok'])
                get_client.assert_not_called()
                fake_javdb_web.tag_list.assert_not_called()
                kw = fetch.call_args.kwargs
                self.assertEqual(kw['keyword'], '女教師')
                self.assertEqual(kw['tag_key'], 'role:158')
                data = res['data']
                self.assertEqual(data['tag'], 'role:158')
                self.assertEqual(data['tag_name'], '女教師')
                self.assertEqual(data['tag_group'], '角色')
                self.assertEqual(data['tag_mode'], 'title_keyword')

    def test_invalid_tag_rejected_before_fetch(self):
        with mock.patch.object(compat.pt_square, 'fetch') as fetch:
            for raw, msg in (
                ('c2:', '题材标签格式不对（应形如 role:158）'),
                ('role:999999', '题材标签不存在'),
                ('year:2024', '该分类暂不支持广场筛选'),
            ):
                with self.subTest(raw=raw):
                    res = self._get(tag=raw)
                    self.assertFalse(res['ok'])
                    self.assertEqual(res['message'], msg)
                    self.assertEqual(res['data']['items'], [])
                    self.assertEqual(res['data']['tag'], raw)
        fetch.assert_not_called()

    def test_no_tag_keeps_old_contract(self):
        base = {'items': [], 'sites': [], 'total': 0, 'shown': 0, 'page': 1,
                'has_more': False, 'messages': [], 'keyword': ''}
        with mock.patch.object(compat.pt_square, 'fetch', return_value=dict(base)) as fetch:
            res = self._get()
        self.assertTrue(res['ok'])
        self.assertEqual(fetch.call_args.kwargs['tag_key'], '')
        self.assertNotIn('tag', res['data'])
        self.assertNotIn('tag_mode', res['data'])

    def test_unavailable_snapshot_returns_clear_message(self):
        with mock.patch.object(catalog, 'tag_lookup', return_value=None), \
                mock.patch.object(compat.pt_square, 'fetch') as fetch:
            res = self._get(tag='role:158')
        self.assertFalse(res['ok'])
        self.assertEqual(res['message'], '题材分类暂不可用，请稍后重试')
        fetch.assert_not_called()


class CacheAndBackfillTests(unittest.TestCase):
    def setUp(self):
        pt_square._cache.clear()
        pt_square._refreshing.clear()

    def tearDown(self):
        pt_square._cache.clear()
        pt_square._refreshing.clear()

    def test_cache_key_namespace_tag_and_limit(self):
        k1 = pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None)
        self.assertTrue(k1.startswith('pt2:'))
        self.assertNotEqual(
            k1,
            pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None, tag_key='role:158'),
        )
        self.assertNotEqual(
            k1,
            pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None, limit=40),
        )
        self.assertNotEqual(
            pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None, tag_key='role:158'),
            pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None, tag_key='subject:23'),
        )

    def test_fetch_passes_tag_key_limit_and_refresh_kwargs(self):
        with mock.patch.object(pt_square, '_do_fetch', return_value={'items': []}) as do_fetch:
            pt_square.fetch(page=1, keyword='kw', tag_key='role:158', limit=40, fresh=True)
        self.assertEqual(do_fetch.call_args.kwargs['tag_key'], 'role:158')
        self.assertEqual(do_fetch.call_args.kwargs['limit'], 40)

        key = pt_square._cache_key(1, 'all', 'kw', False, False, False, False, None,
                                   tag_key='role:158', limit=40)
        pt_square._cache[key] = ({'items': []}, pt_square.time.time() - 1, pt_square.time.time() - 200)
        with mock.patch.object(pt_square, '_refresh_async') as refresh:
            out = pt_square.fetch(page=1, keyword='kw', tag_key='role:158', limit=40)
        self.assertTrue(out['stale'])
        kwargs = refresh.call_args.args[1]
        self.assertEqual(kwargs['tag_key'], 'role:158')
        self.assertEqual(kwargs['limit'], 40)

    def test_backfill_pages_enabled_by_any_flag(self):
        with mock.patch.object(pt_square, '_do_fetch', return_value={'items': []}) as do_fetch:
            pt_square.fetch(fresh=True)
            pt_square.fetch(fresh=True, cnsub_only=True)
            pt_square.fetch(fresh=True, ai_only=True)
        self.assertEqual(do_fetch.call_args_list[0].kwargs['backfill_pages'], 0)
        self.assertEqual(do_fetch.call_args_list[1].kwargs['backfill_pages'], 2)
        self.assertEqual(do_fetch.call_args_list[2].kwargs['backfill_pages'], 2)

    def test_backfill_groups_use_full_filter_chain(self):
        def torrent(**extra):
            base = {'site_id': 's1', 'torrent_id': 't', 'title': '', 'size': 0,
                    'parsed': {'is_uncensored': False}}
            base.update(extra)
            return base

        good = {'key': 'GOOD', 'number': 'GOOD', 'title': '4K 中字作品',
                'torrents': [torrent(title='4K 中字作品', labels=['中字'], size=13 * 1024 ** 3)]}
        free_only_group = {'key': 'FREE', 'number': 'FREE', 'title': '免费旧命中',
                           'free': True, 'torrents': [torrent(downloadvolumefactor='0')]}
        uncensored_group = {'key': 'UNC', 'number': 'UNC', 'title': '无码 4K 中字',
                            'torrents': [torrent(title='4K 中字', labels=['中字'],
                                                 size=13 * 1024 ** 3,
                                                 parsed={'is_uncensored': True})]}

        def fake_browse(site, **kw):
            return {'rows': [good, free_only_group, uncensored_group]}

        with mock.patch.object(pt_square.browse_client, 'browse_site', side_effect=fake_browse), \
                mock.patch.object(pt_square, '_group_by_number', side_effect=lambda rows, rule: rows), \
                mock.patch.object(pt_square, '_mark_downloaded', return_value=None):
            merged, _messages = pt_square._backfill_filtered(
                page=1, kind='censored', kw='', sites=None,
                ai_only=False, free_only=False, cnsub_only=True, res4k=True,
                groups=[], messages=[],
                max_extra=2, target=10, rule={},
                seen_sites=[{'id': 's1', 'name': '馒头'}],
            )
        keys = [g['key'] for g in merged]
        self.assertEqual(keys, ['GOOD'])


if __name__ == '__main__':
    unittest.main()
