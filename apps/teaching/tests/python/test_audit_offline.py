"""全方位审计 P1-6/7/9：匿名风险态、目录读取和离线保留。"""
import json
import os
import sys
import time
import types
from pathlib import Path
from unittest import mock

from _helpers import TempDirMixin
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api import compat
from backend.clients import javdb
from backend.core import catalog, offline_cache, site_budget
from backend.services import anon_source, cache


class OfflineAuditTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        self.app.include_router(compat.router)
        self.app.dependency_overrides[compat.require_auth] = lambda: True
        self.http = self.enterContext(TestClient(self.app))

    def test_success_and_failure_share_primary_envelope_with_legacy_aliases(self):
        success = compat.ok({'number': 'LOCAL'})
        self.assertTrue(success['ok'])
        self.assertTrue(success['success'])
        failed = compat.fail('fixture rejected')
        self.assertFalse(failed['ok'])
        self.assertEqual(failed['error']['message'], failed['message'])
        self.assertFalse(failed['success'])

    def test_anonymous_budget_denial_with_old_rows_returns_risk_metadata(self):
        self.enterContext(mock.patch.dict(sys.modules, {'bs4': types.SimpleNamespace(BeautifulSoup=object)}))
        from backend.scrapers import javdb as scraper
        key = 'discover:anon:censored::1'
        offline_cache.save(key, {'at': time.time() - 2000, 'data': {'movies': [], 'page': 1}})
        budget = site_budget.get_budget()
        budget.trigger_rate_limit('javdb')
        async def blocked(*args, **kwargs):
            raise site_budget.record_denial(site_budget.BudgetBlocked('rate_limited', 60))
        with mock.patch.object(scraper, '_fetch_html', side_effect=blocked):
            response = self.http.get('/api/discover-anon')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertTrue(data['stale'])
        self.assertEqual(data['reason'], 'rate_limited')
        self.assertTrue(data['budget']['blocked'])

    def test_anonymous_budget_denial_without_rows_is_429(self):
        self.enterContext(mock.patch.dict(sys.modules, {'bs4': types.SimpleNamespace(BeautifulSoup=object)}))
        from backend.scrapers import javdb as scraper
        with mock.patch.object(scraper, '_fetch_html', side_effect=site_budget.BudgetBlocked('quota_day', 600)):
            response = self.http.get('/api/discover-anon')
        self.assertEqual(response.status_code, 429)
        self.assertFalse(response.json()['ok'])
        self.assertEqual(response.json()['error']['code'], 'rate_limited')
        self.assertEqual(response.json()['data']['reason'], 'quota_day')
        self.assertIn('budget', response.json()['data'])

    def test_anonymous_upstream_429_with_old_rows_syncs_new_cooldown(self):
        self.enterContext(mock.patch.dict(sys.modules, {'bs4': types.SimpleNamespace(BeautifulSoup=object)}))
        from backend.scrapers import javdb as scraper
        offline_cache.save('discover:anon:censored::1',
                           {'at': time.time() - 2000, 'data': {'movies': [], 'page': 1}})
        async def limited(*args, **kwargs):
            site_budget.get_budget().trigger_rate_limit('javdb')
            return '', 429, 'HTTP 429'
        with mock.patch.object(scraper, '_fetch_html', side_effect=limited):
            response = self.http.get('/api/discover-anon')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['data']['budget']['blocked'])
        self.assertEqual(response.json()['data']['reason'], 'rate_limited')

    def test_tag_reader_missing_local_snapshot_uses_validated_seed(self):
        with mock.patch.object(catalog.config, 'DATA_DIR', Path(self.tmp)), \
                mock.patch.object(javdb.JavDBClient, '_run', side_effect=AssertionError('outbound')):
            data = javdb.JavDBClient(binary='/not-used').tag_list()
        self.assertTrue(data['available'])
        self.assertEqual(len(data['tags']), 346)
        self.assertEqual(data['source'], 'cli-snapshot')

    def test_tag_reader_rejects_corrupt_override(self):
        target = Path(self.tmp) / 'tags.json'
        target.write_text('{"tags":[{"id":"unverified"}]}')
        with mock.patch.dict(os.environ, {'TEACHING_TAG_SNAPSHOT': str(target)}):
            data = javdb.JavDBClient(binary='/not-used').tag_list()
        self.assertFalse(data['available'])
        self.assertEqual(data['reason'], 'corrupt')
        self.assertEqual(data['tags'], [])

    def test_local_tag_reader_never_bypasses_validation_via_memory_cache(self):
        client = javdb.JavDBClient(binary='/not-used')
        client.cache.set('tag_list', {'tags': [{'id': 'unverified'}]}, 300)
        with mock.patch.object(catalog.config, 'DATA_DIR', Path(self.tmp)):
            self.assertEqual(len(client.tag_list()['tags']), 346)

    def test_manual_purge_preserves_offline_snapshots(self):
        key = 'detail:KEEP'
        offline_cache.save(key, {'at': time.time(), 'data': {'number': 'KEEP'}})
        picture = cache.image_root() / 'old.jpg'
        picture.parent.mkdir(parents=True, exist_ok=True)
        picture.write_bytes(b'image')
        result = cache.purge()
        self.assertTrue(offline_cache.path(key).exists())
        self.assertFalse(picture.exists())
        self.assertEqual(result['files'], 1)

    def test_capacity_eviction_preserves_offline_and_removes_images_first(self):
        key = 'detail:KEEP'
        offline_cache.save(key, {'at': time.time(), 'data': {'number': 'KEEP'}})
        picture = cache.image_root() / 'new.jpg'
        metadata = cache.configured_root() / 'meta' / 'old.json'
        for target in (picture, metadata):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'xxxxx')
        os.utime(metadata, (1, 1))
        with mock.patch.object(cache, 'limit_bytes', return_value=5):
            cache.job_clean()
        self.assertTrue(offline_cache.path(key).exists())
        self.assertFalse(picture.exists())
        self.assertTrue(metadata.exists())


if __name__ == '__main__':
    import unittest
    unittest.main()
