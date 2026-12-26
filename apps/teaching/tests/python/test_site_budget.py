"""统一预算器；只用隔离状态与假时钟，不访问源站。"""
import json
import threading
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock
import _helpers
from backend.core.site_budget import SiteBudget, BudgetBlocked, Priority, parse_unlock_at


class BudgetTests(_helpers.TempDirMixin):
    def setUp(self):
        super().setUp()
        self.now = [datetime(2026, 12, 23, 22, 54, tzinfo=timezone(timedelta(hours=8))).timestamp()]
        self.b = SiteBudget(state_dir=self.tmp, clock=lambda: self.now[0], test_mode=True)

    def test_traditional_ban_and_margin(self):
        text = '帳號已被臨時停用：瀏覽速度遠超正常用戶。將於 2026-12-24 01:54（UTC+08:00）自動恢復。'
        self.b.trigger_ban('javdb', text, source='cli')
        s = self.b.snapshot()
        self.assertEqual(s['until_text'], '12-24 01:59')
        self.assertEqual(s['until'] - s['unlock_at'], 300)
        with self.assertRaises(BudgetBlocked):
            self.b.acquire()
        restored = SiteBudget(state_dir=self.tmp, clock=lambda: self.now[0], test_mode=True)
        self.assertEqual(restored.snapshot()['until'], s['until'])

    def test_formats(self):
        expected = datetime(2026, 12, 24, 1, 54, tzinfo=timezone(timedelta(hours=8))).timestamp()
        for text in ('将于 2026年12月24日 01：54 自动恢复', '將於 2026/12/24 01:54 自動恢復',
                     'restored automatically at 12/24/2026 01:54 (UTC+08:00)'):
            self.assertEqual(parse_unlock_at(text, self.now[0]), expected)
        self.assertEqual(parse_unlock_at('BannedUser', self.now[0]), self.now[0] + 1800)

    def test_rate_steps_and_reset(self):
        for seconds in (60, 180, 540, 1800, 1800):
            self.b.trigger_rate_limit('javdb')
            self.assertEqual(self.b.cooldown_left(), seconds)
            self.now[0] += seconds
        self.now[0] += 3601
        self.b.trigger_rate_limit('javdb')
        self.assertEqual(self.b.cooldown_left(), 60)

    def test_plain_number_and_login_403(self):
        t = self.b.acquire(count_quota=False)
        self.b.report(t, status=403, text='invalid password; item 429')
        self.assertFalse(self.b.is_blocked())
        for _ in range(2):
            t = self.b.acquire()
            self.b.report(t, status=403)
        self.assertEqual(self.b.snapshot()['reason'], 'rate_limited')

    def test_quota_shared_and_test_no_sleep(self):
        for _ in range(4):
            t = self.b.acquire()
            self.b.report(t, status=200)
        with self.assertRaises(BudgetBlocked) as cm:
            self.b.acquire()
        self.assertEqual(cm.exception.reason, 'quota_min')
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], 4)
        self.now[0] += 3601
        self.b.state['site_day_count'] = 100
        self.b._save()
        with self.assertRaises(BudgetBlocked) as cm:
            self.b.acquire()
        self.assertEqual(cm.exception.reason, 'quota_day')

    def test_serial_and_priority_fifo(self):
        first = self.b.acquire()
        order = []
        def request(label, priority):
            t = self.b.acquire(priority=priority, timeout=2)
            order.append(label)
            self.b.report(t, status=200)
        threads = []
        for label, p in [('discover1', Priority.DISCOVER), ('discover2', Priority.DISCOVER), ('user', Priority.USER)]:
            th = threading.Thread(target=request, args=(label, p))
            th.start()
            threads.append(th)
            time.sleep(.02)
        self.assertEqual(self.b.snapshot()['in_flight'], 1)
        self.b.report(first, status=200)
        for th in threads:
            th.join(3)
        self.assertEqual(order, ['user', 'discover1', 'discover2'])

    def test_timeout_and_prefetch_disabled(self):
        t = self.b.acquire()
        with self.assertRaises(BudgetBlocked):
            self.b.acquire(timeout=0)
        self.b.report(t)
        with self.assertRaises(BudgetBlocked):
            self.b.acquire(priority=Priority.PREFETCH)

    def test_migration_and_warmup(self):
        Path(self.tmp, 'javdb_ban.json').write_text(json.dumps({'until': self.now[0] + 10, 'site_day': '2026-12-23', 'site_day_count': 114}))
        Path(self.tmp, 'javdb-web-state.json').write_text(json.dumps({'day': '2026-12-23', 'count': 120}))
        b = SiteBudget(state_dir=self.tmp, clock=lambda: self.now[0], test_mode=True)
        self.assertEqual(b.snapshot()['quota']['day']['used'], 120)
        self.now[0] += 11
        self.assertEqual(b.snapshot()['warmup']['stage'], 1)
        for offset, stage in ((601, 2), (1801, 3), (3601, 0)):
            self.now[0] = b.state['warmup_from'] + offset
            self.assertEqual(b.snapshot()['warmup']['stage'], stage)

    def test_all_channels_blocked(self):
        from backend.clients import javdb
        from backend.scrapers import _gate
        self.b.trigger_ban('javdb', 'BannedUser', source='web')
        with mock.patch('backend.core.site_budget.get_budget', return_value=self.b), mock.patch('backend.clients.javdb.get_budget', return_value=self.b):
            self.assertTrue(javdb.is_banned())
            with self.assertRaises(BudgetBlocked):
                _gate.acquire('https://javdb.com/v/abc')
            # 登录只豁免封禁，不豁免全局限流。
            t = self.b.acquire(count_quota=False, allow_during_ban=True)
            self.b.report(t, status=200)
            self.assertTrue(self.b.is_blocked())

    def test_global_windows_and_hour_quota(self):
        for seconds, count, reason in ((1, 6, 'quota_min'), (300, 60, 'quota_hour')):
            with self.subTest(reason=reason):
                self.b.state['times'] = [self.now[0] - seconds] * count
                self.b.state['site_day_count'] = count
                self.b._save()
                with self.assertRaises(BudgetBlocked) as cm:
                    self.b.acquire()
                self.assertEqual(cm.exception.reason, reason)

    def test_threads_share_global_minute_quota(self):
        outcomes = []
        def run(p):
            try:
                t = self.b.acquire(priority=p, timeout=1)
                outcomes.append(t)
                self.b.report(t, status=200)
            except BudgetBlocked:
                pass
        threads = [threading.Thread(target=run, args=(p,)) for p in [0] * 8 + [1] * 6]
        for th in threads:
            th.start()
        for th in threads:
            th.join(2)
        self.assertEqual(len(outcomes), 6)
        self.assertEqual(self.b.snapshot()['quota']['min']['used'], 6)
        self.assertEqual(self.b.snapshot()['in_flight'], 0)

    def test_two_instances_file_lease_serializes(self):
        other = SiteBudget(state_dir=self.tmp, clock=lambda: self.now[0], test_mode=True)
        ticket = self.b.acquire()
        with self.assertRaises(BudgetBlocked):
            other.acquire(timeout=0)
        self.b.report(ticket, status=200)
        t = other.acquire(timeout=0)
        other.report(t, status=200)
        self.assertEqual(other.snapshot()['quota']['day']['used'], 2)

    def test_en_simplified_timezone_and_normal_success(self):
        expected = datetime(2026, 12, 24, 1, 54, tzinfo=timezone(timedelta(hours=8))).timestamp()
        self.assertEqual(parse_unlock_at('restored automatically at 24/12/2026 01:54', self.now[0]), expected)
        self.assertEqual(parse_unlock_at('账号已被临时停用，将于 2026-12-24 01:54 UTC+08:00', self.now[0]), expected)
        t = self.b.acquire()
        self.b.report(t, status=200, text='正文数字 429 403 仍是正常内容')
        self.assertFalse(self.b.is_blocked())
        self.assertEqual(self.b.state['rate_streak'], 0)

    def test_rate_expiry_and_manual_reset_warmup(self):
        self.b.trigger_rate_limit('javdb')
        self.now[0] += 61
        self.assertEqual(self.b.snapshot()['warmup']['stage'], 1)
        self.now[0] += 601
        self.assertFalse(self.b.snapshot()['warmup']['active'])
        count = self.b.snapshot()['quota']['day']['used']
        self.b.reset()
        self.assertEqual(self.b.snapshot()['warmup']['stage'], 1)
        self.assertEqual(self.b.snapshot()['quota']['day']['used'], count)

    def test_minimum_interval_and_tokens_with_injected_clock(self):
        self.b.test_mode = False
        t = self.b.acquire(timeout=0)
        self.b.report(t, status=200)
        with self.assertRaises(BudgetBlocked):
            self.b.acquire(timeout=0)
        self.now[0] += 4
        t = self.b.acquire(timeout=0)
        self.b.report(t, status=200)
        self.now[0] += 4
        with self.assertRaises(BudgetBlocked):  # 突发桶尚未补够一个令牌。
            self.b.acquire(timeout=0)
        self.now[0] += 2
        t = self.b.acquire(timeout=0)
        self.b.report(t, status=200)

    def test_balanced_relaxes_five_min_cap_and_user_gap(self):
        self.b.configure({'risk_mode': 'balanced'})
        self.assertFalse(self.b.snapshot()['warmup']['active'])
        # 均衡档 5 分钟后台上限 40：第 39 次仍放行，第 40 次拦截
        self.b.state['times'] = [self.now[0] - 60] * 39
        self.b.state['site_day_count'] = 39
        self.b._save()
        t = self.b.acquire(priority=Priority.PREFETCH, timeout=0)
        self.b.report(t, status=200)
        self.b.state['times'] = [self.now[0] - 60] * 40
        self.b._save()
        with self.assertRaises(BudgetBlocked) as cm:
            self.b.acquire(priority=Priority.PREFETCH, timeout=0)
        self.assertEqual(cm.exception.reason, 'quota_min')
        self.assertEqual(self.b._five_min_cap(), 40)
        self.assertEqual(self.b.snapshot()['alerts'][0]['threshold'], 40)

        # 均衡档用户点击后后台等待 6 秒
        self.b.test_mode = False
        self.b.state['times'] = []
        self.b.state['site_day_count'] = 0
        self.now[0] += 301
        with mock.patch('backend.core.site_budget.random.uniform', return_value=0):
            t = self.b.acquire(priority=Priority.USER, timeout=0)
            self.b.report(t, status=200)
            with self.assertRaises(BudgetBlocked):
                self.b.acquire(priority=Priority.SCRAPE, timeout=0)
            self.now[0] += 6
            t = self.b.acquire(priority=Priority.SCRAPE, timeout=0)
            self.b.report(t, status=200)

    def test_cross_day_reset_before_legacy_migration(self):
        tz = timezone(timedelta(hours=8))
        today = datetime.fromtimestamp(self.now[0], tz)
        yesterday = (today - timedelta(days=1)).strftime('%Y-%m-%d')
        Path(self.tmp, 'javdb_ban.json').write_text(json.dumps({
            'until': 0, 'site_day': yesterday, 'site_day_count': 114,
        }))
        Path(self.tmp, 'javdb-web-state.json').write_text(json.dumps({
            'day': today.strftime('%Y-%m-%d'), 'count': 2,
        }))
        b = SiteBudget(state_dir=self.tmp, clock=lambda: self.now[0], test_mode=True)
        # 昨天的 114 不可被旧文件合并带进今天
        self.assertEqual(b.snapshot()['quota']['day']['used'], 2)

    def test_conservative_keeps_twenty_five_min_cap(self):
        self.b.configure({'risk_mode': 'conservative'})
        self.assertEqual(self.b._five_min_cap(), 20)
        self.b.state['times'] = [self.now[0] - 60] * 20
        self.b._save()
        with self.assertRaises(BudgetBlocked) as cm:
            self.b.acquire(priority=Priority.SCRAPE, timeout=0)
        self.assertEqual(cm.exception.reason, 'quota_min')

    def test_risk_alerts_maxima_relaxed_in_settings(self):
        import asyncio
        from backend import runtime
        from backend.api import compat

        store = {}
        db = mock.Mock()
        db.get_setting.side_effect = lambda k: store.get(k)
        db.set_setting.side_effect = lambda k, v: store.__setitem__(k, v)
        with mock.patch.object(runtime, 'db', db), mock.patch.object(compat.javdb, 'reset_client'):
            ok = asyncio.run(compat.api_javdb_save_settings({
                'risk_mode': 'balanced',
                'risk_alerts': {'day_warn': 150, 'day_block': 200, 'five_min_warn': 40, 'consecutive_403': 2},
            }))
            self.assertTrue(ok['success'])
            self.assertEqual(ok['data']['risk_alerts']['five_min_warn'], 40)
            bad = asyncio.run(compat.api_javdb_save_settings({'risk_alerts': {'five_min_warn': 61}}))
            self.assertFalse(bad['success'])
            bad2 = asyncio.run(compat.api_javdb_save_settings({'risk_alerts': {'day_warn': 401}}))
            self.assertFalse(bad2['success'])

    def test_relaxed_mode_limits_and_settings(self):
        import asyncio
        from backend import runtime
        from backend.core.site_budget import MODES, default_risk_alerts
        from backend.api import compat

        self.assertEqual(MODES['relaxed'], dict(min_interval=1.5, per_min=18, per_hour=240, per_day=400, burst=4))
        self.assertEqual(default_risk_alerts('relaxed'),
                         dict(day_warn=300, day_block=400, five_min_warn=60, consecutive_403=2))
        self.b.configure({'risk_mode': 'relaxed'})
        self.assertEqual(self.b.snapshot()['quota']['min']['max'], 18)
        self.assertEqual(self.b.snapshot()['quota']['hour']['max'], 240)
        self.assertEqual(self.b.snapshot()['quota']['day']['max'], 400)
        self.assertEqual(self.b.snapshot()['min_interval'], 1.5)
        self.assertEqual(self.b._five_min_cap(), 60)
        # 宽松档 5 分钟后台上限 60：第 60 次仍放行，第 61 次拦截
        self.b.state['times'] = [self.now[0] - 60] * 59
        self.b.state['site_day_count'] = 59
        self.b._save()
        t = self.b.acquire(priority=Priority.PREFETCH, timeout=0)
        self.b.report(t, status=200)
        self.b.state['times'] = [self.now[0] - 60] * 60
        self.b._save()
        with self.assertRaises(BudgetBlocked) as cm:
            self.b.acquire(priority=Priority.PREFETCH, timeout=0)
        self.assertEqual(cm.exception.reason, 'quota_min')

        # 宽松档用户点击后后台等待 3 秒
        self.b.test_mode = False
        self.b.state['times'] = []
        self.b.state['site_day_count'] = 0
        self.now[0] += 301
        with mock.patch('backend.core.site_budget.random.uniform', return_value=0):
            t = self.b.acquire(priority=Priority.USER, timeout=0)
            self.b.report(t, status=200)
            with self.assertRaises(BudgetBlocked):
                self.b.acquire(priority=Priority.SCRAPE, timeout=0)
            self.now[0] += 3
            t = self.b.acquire(priority=Priority.SCRAPE, timeout=0)
            self.b.report(t, status=200)

        # 设置页接受三档与上限 400 / 60，拒绝未知档与越界阈值
        store = {}
        db = mock.Mock()
        db.get_setting.side_effect = lambda k: store.get(k)
        db.set_setting.side_effect = lambda k, v: store.__setitem__(k, v)
        with mock.patch.object(runtime, 'db', db), mock.patch.object(compat.javdb, 'reset_client'):
            ok = asyncio.run(compat.api_javdb_save_settings({
                'risk_mode': 'relaxed',
                'risk_alerts': {'day_warn': 300, 'day_block': 400, 'five_min_warn': 60, 'consecutive_403': 2},
            }))
            self.assertTrue(ok['success'])
            self.assertEqual(ok['data']['risk_mode'], 'relaxed')
            self.assertFalse(asyncio.run(compat.api_javdb_save_settings({'risk_mode': 'unlimited'}))['success'])
            self.assertFalse(asyncio.run(compat.api_javdb_save_settings({'risk_alerts': {'five_min_warn': 61}}))['success'])
            self.assertFalse(asyncio.run(compat.api_javdb_save_settings({'risk_alerts': {'day_block': 401}}))['success'])
