"""阶段 1/3 离线 HTTP 验收：拒绝信封、静态分类、缺快照无回源。"""
import asyncio
import json
import os
import sys
import types
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from _helpers import TempDirMixin
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api import compat
from backend.core import site_budget


class GapTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(compat.router)
        app.dependency_overrides[compat.require_auth] = lambda: True
        self.http = TestClient(app)

    def tearDown(self):
        self.http.close()
        super().tearDown()

    def test_swallowed_thread_rejections_have_same_envelope(self):
        for reason in ('serial_busy', 'prefetch_disabled', 'warmup', 'quota_min',
                       'quota_hour', 'quota_day', 'banned', 'rate_limited'):
            with self.subTest(reason=reason):
                def reject(*args, **kw):
                    error = site_budget.BudgetBlocked(reason, 7)
                    site_budget.record_denial(error)
                    return None  # 模拟客户端吞异常、详情回成功空壳
                with mock.patch.object(compat.javdb, 'get_client') as client:
                    client.return_value.category_latest.side_effect = reject
                    r = self.http.get('/api/discover')
                self.assertEqual(r.status_code, 429)
                d = r.json()
                self.assertEqual(set(d), {'ok', 'error', 'success', 'message', 'data'})
                self.assertFalse(d['ok'])
                self.assertEqual(d['error']['message'], d['message'])
                self.assertFalse(d['success'])
                self.assertEqual(d['message'], site_budget.BudgetBlocked(reason).message)
                self.assertEqual(d['data']['reason'], reason)
                self.assertEqual(d['data']['left_sec'], 7)
                self.assertEqual(r.headers['retry-after'], '7')
        # 上一请求的拒绝不可污染纯本地请求
        self.assertEqual(self.http.get('/api/tags-anon').status_code, 200)

    def test_real_queue_and_low_priority_do_not_make_network_calls(self):
        budget = site_budget.get_budget()
        ticket = budget.acquire(timeout=0)
        try:
            with self.assertRaises(site_budget.BudgetBlocked) as cm:
                budget.acquire(timeout=0)
            self.assertEqual(cm.exception.reason, 'serial_busy')
            self.assertGreaterEqual(cm.exception.left_sec, 1)
        finally:
            budget.report(ticket)
        with self.assertRaises(site_budget.BudgetBlocked) as cm:
            budget.acquire(priority=site_budget.Priority.PREFETCH)
        self.assertEqual(cm.exception.reason, 'prefetch_disabled')

    def test_actual_cli_web_scrape_and_anonymous_gates_share_envelope(self):
        # 本机缺 bs4；这里只验 HTTP 门控，解析器不执行。
        with mock.patch.dict(sys.modules, {'bs4': types.SimpleNamespace(BeautifulSoup=object)}):
            from backend.clients import javdb_web
            from backend.scrapers import _gate
        from backend.services import anon_source
        budget = site_budget.get_budget()
        client = compat.javdb.JavDBClient(binary='/fake/cli')
        for channel in ('cli', 'web', 'scrape', 'anonymous'):
            for reason in ('serial_busy', 'prefetch_disabled', 'warmup', 'quota_min',
                           'quota_hour', 'quota_day', 'banned', 'rate_limited'):
                with self.subTest(channel=channel, reason=reason):
                    def read(*args, **kw):
                        try:
                            if channel == 'cli':
                                return client._run(['browse', '--json'])
                            if channel == 'web':
                                return javdb_web._request('/censored')
                            _gate.acquire('https://javdb.com/censored')
                        except Exception:
                            return None
                    async def anonymous(*args, **kw):
                        async with site_budget.async_javdb_slot(site_budget.Priority.DISCOVER):
                            self.fail('不应发起网络请求')
                    with mock.patch.object(budget, '_blocked', return_value=site_budget.BudgetBlocked(reason, 9)), \
                         mock.patch.object(client, 'cli_available', return_value=True), \
                         mock.patch.object(client, '_ban_blocked', return_value=False), \
                         mock.patch.object(client, '_run_locked', side_effect=AssertionError('no process')) as process, \
                         mock.patch.object(javdb_web, '_proxy', return_value=''), \
                         mock.patch.object(javdb_web, '_opener', side_effect=AssertionError('no network')) as network, \
                         mock.patch.object(compat.javdb, 'get_client') as jc, \
                         mock.patch.object(anon_source, 'discover_page', side_effect=anonymous):
                        jc.return_value.category_latest.side_effect = read
                        response = self.http.get('/api/discover-anon' if channel == 'anonymous' else '/api/discover')
                    self.assertEqual(response.status_code, 429)
                    self.assertEqual(response.json()['data']['reason'], reason)
                    self.assertEqual(response.json()['data']['left_sec'], 9)
                    self.assertEqual(response.json()['message'], site_budget.BudgetBlocked(reason).message)
                    process.assert_not_called()
                    network.assert_not_called()
        self.assertEqual(budget.snapshot()['quota']['day']['used'], 0)

    def test_parallel_request_denials_are_isolated(self):
        for _ in range(3):
            barrier = threading.Barrier(2)
            def read(kind, page, *args, **kwargs):
                barrier.wait(timeout=5)
                if page == 1:
                    site_budget.record_denial(site_budget.BudgetBlocked('serial_busy', 4))
                    return None
                return {'movies': [], 'page': page}
            with mock.patch.object(compat.javdb, 'get_client') as client:
                client.return_value.category_latest.side_effect = read
                with ThreadPoolExecutor(max_workers=2) as pool:
                    a = pool.submit(self.http.get, '/api/discover?page=1')
                    b = pool.submit(self.http.get, '/api/discover?page=2')
                    self.assertEqual(a.result().status_code, 429)
                    self.assertEqual(b.result().status_code, 200)

    def test_anonymous_list_uses_only_whitelist_and_its_own_cache(self):
        self.enterContext(mock.patch.dict(sys.modules, {'bs4': types.SimpleNamespace(BeautifulSoup=object)}))
        from backend.scrapers import javdb as scraper
        with mock.patch.object(scraper, '_fetch_html', return_value=('fixture', 200, '')) as fetch, \
             mock.patch.object(scraper, '_parse_list', return_value=[{'code': 'LOCAL-001', 'url': 'https://javdb.com/v/local', 'cover': 'https://static.javdb.com/test.jpg'}]), \
             mock.patch.object(compat.javdb, 'get_client', side_effect=AssertionError('no account')):
            first = self.http.get('/api/discover-anon?filter=cover_large').json()['data']
            second = self.http.get('/api/discover-anon?filter=cover_large').json()['data']
        self.assertTrue(first['anonymous'])
        self.assertEqual(first['movies'][0]['number'], 'LOCAL-001')
        self.assertEqual(first['movies'], second['movies'])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0], 'https://javdb.com/censored?c10=1')
        self.assertTrue(fetch.call_args.kwargs['anonymous'])
        self.assertEqual(fetch.call_args.kwargs['retries'], 0)

    def test_catalogs_are_local_and_seed_has_ten_groups_346_tags(self):
        with mock.patch.object(compat.javdb, 'get_client', side_effect=AssertionError('no client')):
            cli = self.http.get('/api/tags-cli').json()['data']
            anon = self.http.get('/api/tags-anon').json()['data']
            legacy = self.http.get('/api/tags').json()['data']
        self.assertTrue(cli['available'])
        self.assertEqual(len(cli['categories']), 10)
        self.assertEqual(len(cli['tags']), 346)
        self.assertNotIn('月份', json.dumps(cli, ensure_ascii=False))
        self.assertEqual(legacy['source'], 'cli-snapshot')
        self.assertEqual([z['id'] for z in anon['zones']], ['censored', 'western'])
        self.assertNotIn('year', json.dumps(anon).lower())

    def test_snapshot_integrity_failure_does_not_repair_or_use_seed(self):
        from backend.core import catalog
        source = Path(catalog.__file__).with_name('catalog_seed.json')
        doc = json.loads(source.read_text())
        doc['data']['categories'][0]['tags'][0]['name_zh'] = 'tampered'
        target = Path(self.tmp) / 'snapshot.json'
        target.write_text(json.dumps(doc))
        before = target.read_bytes()
        with mock.patch.dict(os.environ, {'TEACHING_TAG_SNAPSHOT': str(target)}), \
             mock.patch.object(compat.javdb, 'get_client', side_effect=AssertionError('no source')):
            self.assertFalse(self.http.get('/api/tags-cli').json()['data']['available'])
            self.assertFalse(self.http.get('/api/discover-cli').json()['success'])
        self.assertEqual(before, target.read_bytes())

    def test_legacy_snapshot_format_loads_without_outbound(self):
        """早期导出的快照：顶层 source/kind，data.tags 为完整字典；完整性仍需通过。"""
        import hashlib
        from backend.core import catalog as catalog_core
        seed = Path(catalog_core.__file__).with_name('catalog_seed.json')
        doc = json.loads(seed.read_text())
        doc['kind'] = 'javdb_tags_snapshot'
        doc['source'] = 'cli-taxonomy-seed'
        doc['data'].pop('source', None)
        rows = []
        for cat in doc['data']['categories']:
            param = cat['id'] if cat['id'] in ('main', 'year') else 'tag'
            for t in cat['tags']:
                rows.append({'id': t['id'], 'key': cat['id'] + ':' + t['id'],
                             'category_id': cat['id'], 'name': t.get('name_zh') or t['id'],
                             'group': cat.get('name_zh') or cat['id'], 'hot': False})
        doc['data']['tags'] = rows
        doc['integrity']['data_sha256'] = hashlib.sha256(
            json.dumps(doc['data'], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        ).hexdigest()
        target = Path(self.tmp) / 'legacy.json'
        target.write_text(json.dumps(doc, ensure_ascii=False))
        with mock.patch.dict(os.environ, {'TEACHING_TAG_SNAPSHOT': str(target)}), \
             mock.patch.object(compat.javdb, 'get_client', side_effect=AssertionError('no outbound')):
            data = self.http.get('/api/tags-cli').json()['data']
        self.assertTrue(data['available'])
        self.assertEqual(len(data['categories']), 10)
        self.assertEqual(len(data['tags']), 346)
        doc['data']['tags'][0]['name'] = 'tampered'
        target.write_text(json.dumps(doc, ensure_ascii=False))
        with mock.patch.dict(os.environ, {'TEACHING_TAG_SNAPSHOT': str(target)}):
            self.assertFalse(self.http.get('/api/tags-cli').json()['data']['available'])

    def test_missing_and_corrupt_snapshots_stop_account_list_without_switch(self):
        path = Path(self.tmp) / 'catalog.json'
        for payload, reason in ((None, 'missing'), ('not-json', 'corrupt'), ('{"tags":[]}', 'corrupt'),
                                ('null', 'corrupt'), ('{"data":[],"integrity":[]}', 'corrupt')):
            with self.subTest(reason=reason):
                if payload is not None:
                    path.write_text(payload)
                with mock.patch.dict(os.environ, {'TEACHING_TAG_SNAPSHOT': str(path)}), \
                     mock.patch.object(compat.javdb, 'get_client', side_effect=AssertionError('no outbound')):
                    catalog = self.http.get('/api/tags-cli').json()['data']
                    r = self.http.get('/api/discover-cli')
                    tags = self.http.get('/api/tags').json()['data']
                    anon = self.http.get('/api/tags-anon').json()['data']
                self.assertFalse(catalog['available'])
                self.assertEqual(catalog['reason'], reason)
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()['success'])
                self.assertFalse(r.json()['data']['anonymous'])
                self.assertEqual(tags['source'], 'builtin')
                self.assertTrue(anon['anonymous'])

    def test_account_query_parameters_do_not_fall_back_to_anonymous(self):
        with mock.patch.object(compat.javdb, 'get_client') as client:
            client.return_value.category_latest.return_value = {'movies': [], 'page': 2}
            r = self.http.get('/api/discover-cli', params=[('page', '2'), ('main', 'p'),
                                 ('main', 'c'), ('tag', '51'), ('sort', 'release')])
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()['data']['anonymous'])
            call = client.return_value.category_latest.call_args
            self.assertEqual(call.kwargs['main'], ['c', 'p'])
            self.assertEqual(call.kwargs['tags'], ['51'])
            for query in ('month=1', 'kind=bad', 'year=bad', 'tag=invalid'):
                self.assertEqual(self.http.get('/api/discover-cli?' + query).status_code, 400)
        for query in ('kind=uncensored', 'filter=c2:158', 'year=2026', 'main=p'):
            self.assertEqual(self.http.get('/api/discover-anon?' + query).status_code, 400)
