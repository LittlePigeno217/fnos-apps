"""分类内置固定、不请求源站同步；每个分类独立标记需登录。"""
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import compat
from backend.core import catalog


class FixedCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FastAPI()
        cls.app.include_router(compat.router)
        cls.app.dependency_overrides[compat.require_auth] = lambda: True
        cls.http = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.http.close()

    def test_zone_and_filter_login_flags(self):
        snap = catalog.account_catalog()
        self.assertTrue(snap['available'])
        zones = {z['id']: z for z in snap['zones']}
        self.assertEqual(zones['censored']['need_login'], False)
        self.assertEqual(zones['western']['need_login'], False)
        self.assertEqual(zones['uncensored']['need_login'], True)
        self.assertEqual(zones['fc2']['need_login'], True)
        self.assertEqual(zones['anime']['need_login'], True)
        self.assertEqual([z['id'] for z in snap['zones']],
                         ['censored', 'western', 'uncensored', 'fc2', 'anime'])
        self.assertTrue(all(g['need_login'] for g in snap['groups']))
        self.assertTrue(all(t['need_login'] for t in snap['tags']))
        anon = catalog.anon_catalog()
        self.assertEqual([z['id'] for z in anon['zones']], ['censored', 'western'])
        self.assertTrue(all(not z['need_login'] for z in anon['zones']))

    def test_discover_cli_accepts_anime(self):
        with mock.patch.object(compat.javdb, 'get_client') as client:
            client.return_value.category_latest.return_value = {'movies': [{'id': 'a1'}], 'page': 1}
            r = self.http.get('/api/discover-cli?kind=anime&page=1')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['ok'])
        client.return_value.category_latest.assert_called_once()
        self.assertEqual(client.return_value.category_latest.call_args.kwargs['kind'], 'anime')

    def test_tags_refresh_never_hits_source(self):
        with mock.patch.object(compat.javdb, 'get_client') as client:
            r = self.http.get('/api/tags?refresh=1')
        client.assert_not_called()
        self.assertEqual(r.status_code, 200)
        data = r.json()['data']
        self.assertEqual(data['source'], 'cli-snapshot')
        self.assertEqual(len(data['tags']), 346)


if __name__ == '__main__':
    unittest.main()
