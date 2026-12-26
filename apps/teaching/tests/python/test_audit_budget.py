"""预算审计回归：隔离状态，不访问第三方站点。"""
import asyncio
import threading
import sys
import types
import time
from pathlib import Path
from unittest import mock

import _helpers
from backend.core import site_budget, offline_cache
# 这些测试不解析 HTML；本机未安装 bs4 时仅补导入接口。
try:
    import bs4
except ImportError:
    bs4 = types.ModuleType('bs4')
    bs4.BeautifulSoup = object
    sys.modules['bs4'] = bs4
from backend.scrapers import _gate, _fsgate
from backend.services import imgproxy


class AuditBudgetTests(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self.b = site_budget.SiteBudget(state_dir=self.tmp, test_mode=True)
        self._real_get_budget = site_budget.get_budget
        self.enterContext(mock.patch.object(site_budget, 'get_budget', return_value=self.b))

    def test_login_exempt_from_rate_and_does_not_extend_cooldown(self):
        self.b.trigger_rate_limit('javdb')
        before = self.b.state.copy()
        with self.assertRaises(site_budget.BudgetBlocked):
            self.b.acquire(timeout=0)
        for status, text in ((429, 'too many requests'), (403, 'just a moment'),
                             (200, 'BannedUser'), (200, 'login ok')):
            ticket = self.b.acquire(count_quota=False, allow_during_ban=True, timeout=0)
            self.b.report(ticket, status=status, text=text, source='login')
            self.assertEqual(self.b.state['rate_until'], before['rate_until'])
            self.assertEqual(self.b.state['rate_streak'], before['rate_streak'])
            self.assertEqual(self.b.state['until'], before['until'])
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 0)
        self.assertEqual(self.b.snapshot()['in_flight'], 0)

    def test_conservative_refresh_uses_scrape_without_enabling_prefetch(self):
        now = [1800000000.0]
        self.b.clock = lambda: now[0]
        self.b.state['last_request_at'] = now[0] - 16
        self.b._save()
        observed = []
        finished = threading.Event()
        def refresh():
            ticket = site_budget.acquire_javdb()
            observed.append((ticket.priority, site_budget.request_timeout.get()))
            site_budget.report_javdb(ticket, status=200)
            finished.set()
        token = offline_cache.refresh_callback.set(refresh)
        self.addCleanup(offline_cache.refresh_callback.reset, token)
        with mock.patch.object(offline_cache, 'get_budget', return_value=self.b), \
                mock.patch.object(offline_cache.time, 'time', side_effect=lambda: now[0]):
            self.assertTrue(offline_cache.revalidate('detail:OLD'))
            self.assertTrue(finished.wait(1))
            self.assertEqual(observed, [(site_budget.Priority.SCRAPE, 0)])
            now[0] += 20
            self.assertFalse(offline_cache.revalidate('detail:OTHER'))
            now[0] += 880
            finished.clear()
            self.assertTrue(offline_cache.revalidate('detail:OTHER'))
            self.assertTrue(finished.wait(1))
            self.assertEqual(len(observed), 2)
            with self.assertRaises(site_budget.BudgetBlocked) as error:
                self.b.acquire(priority=site_budget.Priority.PREFETCH, timeout=0)
            self.assertEqual(error.exception.reason, 'prefetch_disabled')

    def test_flaresolverr_default_is_scrape_and_explicit_priority_is_kept(self):
        from contextlib import asynccontextmanager
        seen = []
        @asynccontextmanager
        async def slot(priority):
            seen.append(priority)
            yield {}
        async def run():
            with mock.patch.object(site_budget, 'async_javdb_slot', side_effect=slot), \
                    mock.patch.object(_fsgate, '_request_one_raw', new=mock.AsyncMock(return_value=('html', 200, '', True, True))):
                await _fsgate._request_one('http://fixture', 'https://javdb.com/v/test', None, None, 10, 10)
                token = site_budget.current_priority.set(site_budget.Priority.DISCOVER)
                try:
                    await _fsgate._request_one('http://fixture', 'https://javdb.com/v/test', None, None, 10, 10)
                finally:
                    site_budget.current_priority.reset(token)
        asyncio.run(run())
        self.assertEqual(seen, [site_budget.Priority.SCRAPE, site_budget.Priority.DISCOVER])

    def test_images_use_prefetch_and_report_only_text_responses(self):
        import urllib.request
        for ctype, expected in (('image/jpeg', ''), ('text/html; charset=utf-8', 'BannedUser'),
                                ('application/xhtml+xml', 'BannedUser')):
            with self.subTest(ctype=ctype):
                response = mock.MagicMock(status=200, headers={'Content-Type': ctype})
                response.read.return_value = b'BannedUser'
                opener = mock.MagicMock()
                opener.open.return_value.__enter__.return_value = response
                with mock.patch.object(imgproxy, 'acquire_javdb', return_value=object()) as acquire, \
                        mock.patch.object(imgproxy, 'report_javdb') as report:
                    with imgproxy._image_open(opener, urllib.request.Request('https://javdb.com/image.jpg'), 1) as r:
                        self.assertEqual(r.read(), b'BannedUser')
                    acquire.assert_called_once_with(priority=site_budget.Priority.PREFETCH, timeout=0)
                    self.assertEqual(report.call_args.kwargs['text'], expected)
                    self.assertEqual(report.call_args.kwargs['source'], 'image')

    def test_blocked_images_keep_cache_or_placeholder_without_request_denial(self):
        url = 'https://javdb.com/audit-image.jpg'
        scope = {}
        token = site_budget.request_denial.set(scope)
        self.addCleanup(site_budget.request_denial.reset, token)
        with mock.patch.object(imgproxy, '_resolve_rejects', return_value=False), \
                mock.patch.object(imgproxy, '_cache_get', return_value=None), \
                mock.patch.object(imgproxy, '_disk_get', return_value=None), \
                mock.patch.object(imgproxy, '_take_token', return_value=0), \
                mock.patch.object(imgproxy, '_build_opener') as opener:
            data, _, error = imgproxy.fetch(url)
            self.assertIsNone(data)
            self.assertTrue(error)
            self.assertEqual(scope, {})
            opener.return_value.open.assert_not_called()
            self.b.trigger_ban('javdb', 'BannedUser')
            data, _, error = imgproxy.fetch(url)
            self.assertIsNone(data)
            self.assertEqual(scope, {})
            opener.return_value.open.assert_not_called()
            with mock.patch.object(imgproxy, '_cache_get', return_value=(b'cached', 'image/jpeg')):
                self.assertEqual(imgproxy.fetch(url), (b'cached', 'image/jpeg', ''))

    def test_other_host_gate_has_bounded_wait(self):
        url = 'https://fixture.example/audit-timeout'
        _gate.acquire(url, interval=0)
        started = time.monotonic()
        try:
            with self.assertRaises(site_budget.BudgetBlocked) as error:
                _gate.acquire(url, interval=0, timeout=.03)
            self.assertEqual(error.exception.reason, 'serial_busy')
            self.assertLess(time.monotonic() - started, .3)
        finally:
            _gate.report(url)

    def test_other_host_slot_finally_releases_after_failure(self):
        url = 'https://finally.example/audit'
        with self.assertRaisesRegex(RuntimeError, 'request failed'):
            with _gate.slot(url, interval=0, timeout=0):
                raise RuntimeError('request failed')
        _gate.acquire(url, interval=0, timeout=0)
        _gate.report(url)
        self.assertFalse(_gate.status()['hosts']['finally.example']['in_flight'])

    def test_async_cancellation_wakes_blocking_acquire_thread(self):
        async def run():
            ticket = self.b.acquire(timeout=0)
            async def request():
                async with site_budget.async_javdb_slot(site_budget.Priority.USER):
                    self.fail('cancelled waiter entered slot')
            task = asyncio.create_task(request())
            try:
                for _ in range(50):
                    if self.b.waiters:
                        break
                    await asyncio.sleep(.01)
                self.assertTrue(self.b.waiters)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                for _ in range(20):
                    if not self.b.waiters:
                        break
                    await asyncio.sleep(.01)
                self.assertFalse(self.b.waiters, 'cancelled thread still waiting for budget')
                self.assertEqual(len(self.b.active), 1)
            finally:
                self.b.report(ticket, status=200)
                await asyncio.sleep(.03)
        asyncio.run(run())
        self.assertFalse(self.b.active)

    def test_budget_rebuild_releases_old_leases_and_reloads_configuration(self):
        from backend import runtime
        import os
        real_get_budget = self._real_get_budget
        fake_db = mock.Mock()
        fake_db.get_setting.side_effect = [{'risk_mode': 'conservative'}, {'risk_mode': 'balanced'}]
        with mock.patch.object(site_budget, '_budget', None), \
                mock.patch.object(runtime, 'db', fake_db), \
                mock.patch.dict(os.environ, {'TEACHING_DATA_DIR': str(Path(self.tmp, 'first'))}):
            old = real_get_budget()
            old_ticket = old.acquire(timeout=0)
            with mock.patch.dict(os.environ, {'TEACHING_DATA_DIR': str(Path(self.tmp, 'second'))}):
                new = real_get_budget()
                new_ticket = new.acquire(timeout=0)
                try:
                    self.assertIsNot(old, new)
                    self.assertFalse(old.active)
                    self.assertTrue(old_ticket.lease.closed)
                    self.assertEqual(new.mode(), 'balanced')
                    site_budget.report_javdb(old_ticket, status=429)
                    self.assertEqual(len(new.active), 1)
                    self.assertEqual(new.snapshot()['reason'], '')
                    with self.assertRaises(site_budget.BudgetBlocked):
                        old.acquire(timeout=0)
                finally:
                    new.report(new_ticket, status=200)
            self.assertEqual(fake_db.get_setting.call_count, 2)

    def test_other_host_expired_lease_recovers_after_lost_holder(self):
        url = 'https://lost-holder.example/audit'
        _gate.acquire(url, interval=0, lease_timeout=.01)
        time.sleep(.03)
        _gate.acquire(url, interval=0, timeout=0)
        _gate.report(url)
        self.assertFalse(_gate.status()['hosts']['lost-holder.example']['in_flight'])

    def test_refresh_requires_idle_no_queue_and_finished_warmup(self):
        token = offline_cache.refresh_callback.set(lambda: self.fail('unexpected refresh'))
        self.addCleanup(offline_cache.refresh_callback.reset, token)
        quiet = dict(blocked=False, mode='conservative', warmup={'active': False},
                     queue_len=0, in_flight=0, last_request_at=time.time() - 16, reason='')
        for change in ({'blocked': True}, {'warmup': {'active': True}}, {'queue_len': 1},
                       {'in_flight': 1}, {'last_request_at': time.time() - 14}):
            with self.subTest(change=change), mock.patch.object(offline_cache, 'get_budget', return_value=self.b), \
                    mock.patch.object(self.b, 'snapshot', return_value=dict(quiet, **change)):
                self.assertFalse(offline_cache.revalidate('detail:idle-check'))

    def test_balanced_image_charges_prefetch_not_user(self):
        import urllib.request
        self.b.configure({'risk_mode': 'balanced'})
        response = mock.MagicMock(status=200, headers={'Content-Type': 'image/jpeg'})
        response.read.return_value = b'BannedUser'
        opener = mock.MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with imgproxy._image_open(opener, urllib.request.Request('https://javdb.com/audit-balanced.jpg'), 1) as r:
            self.assertEqual(r.read(), b'BannedUser')
        self.assertEqual(len(self.b.state['priority_times']['2']), 1)
        self.assertEqual(self.b.state['priority_times']['0'], [])
        self.assertFalse(self.b.snapshot()['blocked'])
        self.assertFalse(self.b.active)

    def test_other_host_slot_actual_local_http_end_to_end(self):
        import urllib.request
        url, stop = _helpers.serve_static_map({'/audit': b'local audit fixture'})
        self.addCleanup(stop)
        with _gate.slot(url + '/audit', interval=0, timeout=0) as outcome:
            with urllib.request.urlopen(url + '/audit', timeout=1) as response:
                outcome['status_code'] = response.status
                self.assertEqual(response.read(), b'local audit fixture')
        self.assertFalse(_gate.status()['hosts']['127.0.0.1']['in_flight'])

    def test_image_http_route_returns_placeholder_not_429(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.api import compat
        app = FastAPI()
        app.include_router(compat.public_router)
        with mock.patch.object(imgproxy, '_resolve_rejects', return_value=False), \
                mock.patch.object(imgproxy, '_cache_get', return_value=None), \
                mock.patch.object(imgproxy, '_disk_get', return_value=None), \
                mock.patch.object(imgproxy, '_take_token', return_value=0), \
                mock.patch.object(imgproxy, '_build_opener') as opener, TestClient(app) as http:
            for reason in ('prefetch_disabled', 'banned', 'rate_limited', 'quota_min'):
                with self.subTest(reason=reason), mock.patch.object(self.b, '_blocked', return_value=site_budget.BudgetBlocked(reason)):
                    response = http.get('/api/img', params={'url': 'https://javdb.com/http-audit.jpg'})
                    self.assertEqual(response.status_code, 204)
                    self.assertEqual(response.content, b'')
                    opener.return_value.open.assert_not_called()
