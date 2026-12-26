"""缓存/全通道门控/API 联调：隔离数据目录，仅使用 mock 出站。"""
import asyncio
import json
import sys
import time
import types
from pathlib import Path
from unittest import mock

import _helpers
try:
    import bs4
except ImportError:
    bs4 = types.ModuleType('bs4')
    bs4.BeautifulSoup = object
    sys.modules['bs4'] = bs4

from backend.clients import javdb, javdb_web
from backend.core import site_budget, offline_cache
from backend.api import compat
from fastapi import FastAPI
from fastapi.testclient import TestClient


class OfflineTests(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self.b = site_budget.SiteBudget(state_dir=self.tmp, test_mode=True)
        for mod in (site_budget, javdb, javdb_web, offline_cache, compat):
            patch = mock.patch.object(mod, 'get_budget', return_value=self.b)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = javdb.JavDBClient(binary='/fake/cli')

    def test_fresh_disk_survives_restart_zero_outbound(self):
        key = 'search:cache-only'
        self.client.cache.set(key, {'movies': [{'number': 'LOCAL-001'}]}, 300)
        other = javdb.JavDBClient(binary='/fake/cli')
        with mock.patch.object(other, '_run', side_effect=AssertionError('出站')):
            self.assertEqual(other.search('cache-only')['movies'][0]['number'], 'LOCAL-001')
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)

    def test_stale_ban_and_network_failure_preserve_cache(self):
        key = 'detail:LOCAL-001::0'
        self.client.cache.set(key, {'number': 'LOCAL-001', 'title': '旧详情'}, -10)
        self.b.trigger_ban('javdb', 'BannedUser', source='cli')
        with mock.patch.object(self.client, '_run', side_effect=AssertionError('出站')):
            data = self.client.detail('LOCAL-001')
        self.assertTrue(data['stale'])
        self.assertTrue(data['refresh_deferred'])
        self.assertEqual(data['title'], '旧详情')
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)
        self.assertEqual(self.client.cache.get_stale(key)['title'], '旧详情')

    def test_cold_cache_singleflight_and_swr_budget(self):
        import threading
        result = []
        payload = {'movies': [{'number': 'NEW-001'}]}
        with mock.patch.object(self.client, '_try_web', return_value=True), \
                mock.patch.object(javdb_web, 'search', return_value=payload) as source:
            threads = [threading.Thread(target=lambda: result.append(self.client.search('single'))) for _ in range(4)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(2)
            self.assertEqual(source.call_count, 1)
            self.assertEqual(len(result), 4)
        self.b.configure({'risk_mode': 'balanced'})
        self.client.cache.set('search:swr', {'movies': [{'number': 'OLD-001'}]}, -10)
        refreshed = threading.Event()
        setter = self.client.cache.set
        def write(*args):
            setter(*args)
            refreshed.set()
        with mock.patch.object(self.client, '_try_web', return_value=False), \
                mock.patch.object(self.client, 'cli_available', return_value=True), \
                mock.patch.object(self.client, '_run_locked', return_value=payload) as source, \
                mock.patch.object(self.client.cache, 'set', side_effect=write):
            old = self.client.search('swr')
            self.assertEqual(old['movies'][0]['number'], 'OLD-001')
            self.assertTrue(old['stale'])
            self.assertTrue(refreshed.wait(2))
            self.assertEqual(source.call_count, 1)
            self.assertEqual(self.b.snapshot()['quota']['day']['used'], 1)
        self.assertEqual(self.client.cache.get('search:swr')['movies'][0]['number'], 'NEW-001')

    def test_negative_404_six_hours_and_empty_thirty_minutes(self):
        cache = self.client.cache
        cache.set_negative('detail:missing::0')
        row = offline_cache.load('neg:detail:missing::0')
        self.assertAlmostEqual(row['expire_at'] - time.time(), 21600, delta=2)
        self.assertIsNone(self.client.detail('missing'))
        cache.set('search:empty', {'movies': []}, 300)
        row = offline_cache.load('neg:search:empty')
        self.assertAlmostEqual(row['expire_at'] - time.time(), 1800, delta=2)
        self.assertEqual(self.client.search('empty')['movies'], [])

    def test_snapshot_missing_and_present_never_outbound(self):
        from backend.core import catalog
        with mock.patch.object(self.client, '_run', side_effect=AssertionError('出站')), \
                mock.patch.object(javdb_web, 'tag_list', side_effect=AssertionError('出站')), \
                mock.patch.object(catalog.config, 'DATA_DIR', Path(self.tmp)):
            self.assertEqual(len(self.client.tag_list()['tags']), 346)
            Path(self.tmp, 'javdb_tags_snapshot.json').write_text(json.dumps({'tags': [{'id': 'local', 'name': '本地分类'}]}))
            corrupt = self.client.tag_list()
            self.assertFalse(corrupt['available'])
            self.assertEqual(corrupt['reason'], 'corrupt')
            self.assertEqual(corrupt['tags'], [])
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)

    def test_mixed_cli_web_anonymous_block_before_network(self):
        self.b.trigger_rate_limit('javdb', source='web')
        from backend.scrapers import _gate
        with mock.patch.object(self.client, 'cli_available', return_value=True), \
                mock.patch.object(javdb.subprocess, 'run', side_effect=AssertionError('CLI 出站')), \
                mock.patch.object(javdb_web, '_opener', side_effect=AssertionError('网页出站')):
            self.assertIsNone(self.client._run(['search', 'local', '--json']))
            with self.assertRaises(javdb_web.WebError):
                javdb_web._request('/search')
            with self.assertRaises(site_budget.BudgetBlocked):
                _gate.acquire('https://www.javdb.com/v/local')
            from backend.scrapers import javdb as scraper
            with mock.patch.object(scraper, '_fs_discover', side_effect=AssertionError('后台探测')):
                with self.assertRaises(site_budget.BudgetBlocked):
                    asyncio.run(scraper._fetch_html('https://javdb.com/v/local', None))

    def test_cli_login_exception_keeps_global_ban_and_uses_no_quota(self):
        self.b.trigger_ban('javdb', 'BannedUser')
        response = types.SimpleNamespace(returncode=0, stdout=b'{"ok":true}', stderr=b'')
        with mock.patch.object(self.client, 'cli_available', return_value=True), \
                mock.patch.object(javdb.subprocess, 'run', return_value=response):
            data = self.client._run(['auth', 'login', '--json'])
        self.assertTrue(data['ok'])
        self.assertTrue(self.b.is_blocked())
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)
        self.assertEqual(self.b.snapshot()['in_flight'], 0)

    def test_personal_snapshots_not_shared_across_accounts(self):
        self.client.cache.set('personal:want:0', {'movies': [{'number': 'PRIVATE-001'}]}, 300)
        other = javdb.JavDBClient()
        self.assertIsNone(other.cache.get('personal:want:0'))
        self.assertIsNone(offline_cache.load('personal:want:0'))

    def test_web_429_reports_and_releases_ticket(self):
        import urllib.error
        import io
        opener = mock.MagicMock()
        opener.open.side_effect = urllib.error.HTTPError('https://javdb.com/search', 429, 'limited', {}, io.BytesIO(b'Too Many Requests'))
        with mock.patch.object(javdb_web, '_opener', return_value=opener), mock.patch.object(javdb_web, '_proxy', return_value=''):
            with self.assertRaises(javdb_web.WebError):
                javdb_web._request('/search')
        self.assertEqual(self.b.snapshot()['reason'], 'rate_limited')
        self.assertEqual(self.b.snapshot()['in_flight'], 0)

    def test_web_redirect_each_hop_has_budget_ticket(self):
        import http.server
        import threading
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/first':
                    self.send_response(302)
                    self.send_header('Location', '/second')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'local-response')
            def log_message(self, *_args):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with mock.patch.object(javdb_web, 'ORIGIN', f'http://127.0.0.1:{server.server_port}'), \
                    mock.patch.object(javdb_web, '_proxy', return_value=''):
                response = javdb_web._request('/first')
            self.assertEqual(response.text, 'local-response')
            self.assertEqual(self.b.snapshot()['quota']['day']['used'], 2)
            self.assertEqual(self.b.snapshot()['in_flight'], 0)
        finally:
            server.shutdown()
            server.server_close()
            th.join(2)

    def test_check_scrape_settings_http_end_to_end_local_only(self):
        app = FastAPI()
        app.include_router(compat.router)
        app.dependency_overrides[compat.require_auth] = lambda: {}
        self.b.trigger_ban('javdb', 'BannedUser')
        from backend import runtime
        from backend.services import scrape, title_translate
        fake_db = mock.Mock()
        fake_db.get_setting.return_value = {'proxy': False}
        with mock.patch.object(compat.javdb, 'get_client', return_value=self.client), \
                mock.patch.object(self.client, 'auth_check', side_effect=AssertionError('状态查询出站')), \
                mock.patch.object(compat, '_web_status', return_value={}), \
                mock.patch.object(runtime, 'db', fake_db), \
                mock.patch.object(runtime.scrape_monitor, 'status', return_value={}), \
                mock.patch.object(runtime.scrape_monitor, 'recent', return_value=[]), \
                mock.patch.object(scrape, 'get_conf', return_value={}), \
                mock.patch.object(title_translate, 'ready_info', return_value={}), \
                TestClient(app) as http:
            check = http.get('/api/check').json()['data']['javdb']
            self.assertTrue(check['budget']['blocked'])
            self.assertEqual(check['budget']['mode'], 'conservative')
            scrape_data = http.get('/api/scrape').json()['data']
            self.assertIn('risk_events', scrape_data)
            self.assertIn('gate', scrape_data)
            self.assertTrue(scrape_data['budget']['javdb']['blocked'])
            saved = http.post('/api/javdb/settings', json={'risk_mode': 'balanced'}).json()
            self.assertTrue(saved['success'])
            self.assertEqual(saved['data']['risk_mode'], 'balanced')
            self.assertTrue(self.b.is_blocked())
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)

    def test_image_singleflight_negative_and_main_domain_cooldown(self):
        from backend.services import imgproxy
        import threading
        calls = []
        ready = threading.Event()
        def fetch(*_args):
            calls.append(1)
            ready.wait(1)
            return None, '', 'HTTP 404'
        result = []
        with mock.patch.object(imgproxy, '_fetch_single', side_effect=fetch):
            threads = [threading.Thread(target=lambda: result.append(imgproxy.fetch('https://tp.mllsh.com/test-negative.jpg'))) for _ in range(4)]
            for th in threads:
                th.start()
            time.sleep(.05)
            ready.set()
            for th in threads:
                th.join(2)
            self.assertEqual(len(calls), 1)
            imgproxy.fetch('https://tp.mllsh.com/test-negative.jpg')
            self.assertEqual(len(calls), 1)
        self.b.trigger_ban('javdb', 'BannedUser')
        with mock.patch.object(imgproxy, '_resolve_rejects', return_value=False), \
                mock.patch.object(imgproxy, '_build_opener', return_value=mock.Mock()) as opener:
            data = imgproxy.fetch('https://javdb.com/guarded.jpg')
            self.assertIsNone(data[0])
            opener.return_value.open.assert_not_called()
