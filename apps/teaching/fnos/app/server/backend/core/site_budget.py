"""所有 JavDB 出站共用的预算、串行队列与熔断；等待释放条件锁。"""
from __future__ import annotations

import contextvars
import asyncio
from contextlib import asynccontextmanager
import fcntl
import json
import logging
import math
import os
import random
import re
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from pathlib import Path

logger = logging.getLogger(__name__)
TZ = timezone(timedelta(hours=8))
current_priority = contextvars.ContextVar('site_priority', default=0)
request_timeout = contextvars.ContextVar('site_timeout', default=30.0)
# Mutable request scope is deliberately shared with asyncio.to_thread copies.
# No singleton last-error: concurrent HTTP requests must never share denials.
request_denial = contextvars.ContextVar('site_denial', default=None)


def record_denial(error):
    scope = request_denial.get()
    if scope is not None:
        scope.setdefault('error', error)
    return error
MODES = {
    'conservative': dict(min_interval=4.0, per_min=6, per_hour=60, per_day=100, burst=2),
    'balanced': dict(min_interval=2.5, per_min=10, per_hour=120, per_day=200, burst=3),
    'relaxed': dict(min_interval=1.5, per_min=18, per_hour=240, per_day=400, burst=4),
}
MAX_FIVE_MIN = {'conservative': 20, 'balanced': 40, 'relaxed': 60}
SUB = [(0, 4, 40, 70, 2), (6, 3, 30, 50, 1), (10, 2, 15, 20, 1),
       (20, 1, 12, 30, 1), (30, 1, 6, 15, 1)]
BAN_WORDS = ('帳號已被臨時停用', '账号已被临时停用', '臨時停用', '临时停用',
             '異常採集行為', '异常采集行为', '瀏覽速度遠超正常用戶', '浏览速度远超正常用户',
             'banneduser', 'temporarily suspended', 'browsing far faster than a normal user', 'abnormal data scraping')


class Priority(IntEnum):
    USER = 0
    DISCOVER = 1
    PREFETCH = 2
    SCRAPE = 3
    BATCH = 4


def is_javdb_host(host):
    host = (host or '').lower().strip('.')
    return host == 'javdb.com' or host.endswith('.javdb.com')


def is_ban_text(text):
    return any(w in str(text).lower() for w in BAN_WORDS)


def parse_unlock_at(text, now=None):
    """英文优先 DD/MM，兼容明确的 MM/DD；支持中文日期与全角冒号。"""
    now = time.time() if now is None else now
    text = str(text).replace('：', ':')
    tz_match = re.search(r'UTC\s*([+-])(\d{1,2}):(\d{2})', text, re.I)
    tz = TZ
    try:
        if tz_match:
            sign, hours, minutes = tz_match.groups()
            tz = timezone(timedelta(minutes=(int(hours) * 60 + int(minutes)) * (1 if sign == '+' else -1)))
        m = re.search(r'(?:將於|将于)\s*(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})', text)
        if m:
            return datetime(*map(int, m.groups()), tzinfo=tz).timestamp()
        m = re.search(r'restored automatically at\s+(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})', text, re.I)
        if m:
            day, mo, year, hh, mm = map(int, m.groups())
            if mo > 12:  # 老 CLI 的 MM/DD 格式，只有无歧义时交换。
                day, mo = mo, day
            return datetime(year, mo, day, hh, mm, tzinfo=tz).timestamp()
    except (ValueError, OverflowError):
        pass
    return now + 1800


@dataclass(frozen=True)
class BudgetTicket:
    site: str
    priority: int
    granted_at: float
    ticket_id: int
    count_quota: bool
    lease: object = field(default=None, repr=False, compare=False)
    owner: object = field(default=None, repr=False, compare=False)


class BudgetBlocked(Exception):
    def __init__(self, reason, left_sec=0, message='', source='', scope=None):
        self.reason = reason
        self.left_sec = max(0, math.ceil(left_sec))
        self.source = source
        self.scope = scope or ('request' if reason in ('warmup', 'prefetch_disabled', 'serial_busy') else 'site')
        self.message = message or {
            'banned': 'JavDB 账号封禁冷却中，所有读取通道已暂停；期间优先展示本地缓存',
            'rate_limited': 'JavDB 暂时限制访问，已暂停自动请求',
            'quota_min': '本分钟 JavDB 请求额度已用完',
            'quota_hour': '本小时 JavDB 请求额度已用完',
            'quota_day': '今日 JavDB 请求额度已用完，当前可查看本地缓存',
            'warmup': 'JavDB 正在慢启动，后台请求已暂停',
            'prefetch_disabled': '保守模式只读取本地缓存，不预取完整详情',
            'serial_busy': 'JavDB 请求排队中，请稍后再试',
        }.get(reason, 'JavDB 请求暂缓')
        super().__init__(self.message)

    def to_dict(self):
        until = time.time() + self.left_sec
        return dict(reason=self.reason, left_sec=self.left_sec, until=until,
                    until_text=datetime.fromtimestamp(until, TZ).strftime('%m-%d %H:%M') if self.left_sec else '',
                    message=self.message, source=self.source, scope=self.scope)


def default_risk_alerts(mode=None):
    """各档默认告警阈值：均衡/宽松档逐级放宽日提醒与 5 分钟后台上限。"""
    m = mode if mode in MODES else 'conservative'
    return dict(day_warn=80 if m == 'conservative' else 150 if m == 'balanced' else 300,
                day_block=100 if m == 'conservative' else 200 if m == 'balanced' else 400,
                five_min_warn=MAX_FIVE_MIN[m], consecutive_403=2)


class SiteBudget:
    def __init__(self, *, state_dir=None, clock=time.time, test_mode=None):
        self.root = Path(state_dir or os.environ.get('TEACHING_DATA_DIR') or os.environ.get('DATA_DIR', '/app/data'))
        self.clock = clock
        self.test_mode = (os.environ.get('JAVDB_RISK_TEST_MODE') == '1') if test_mode is None else test_mode
        self.cv = threading.Condition(threading.RLock())
        self.waiters = []
        self.seq = 0
        self.active = {}
        self.closed = False
        self.events = deque(maxlen=50)
        self.config = {}
        self.state = {}
        self._loaded_sig = None
        self._loaded_day = None
        self._last_saved_payload = None
        self._save_lock = threading.Lock()
        self._load(force=True)

    def configure(self, cfg):
        with self.cv:
            clean = dict(cfg or {})
            risk = clean.get('risk_alerts')
            clean['risk_alerts'] = dict(risk) if isinstance(risk, dict) else {}
            self.config = clean
            self.cv.notify_all()

    def _risk_alerts(self):
        raw = self.config.get('risk_alerts')
        return raw if isinstance(raw, dict) else {}

    def _risk_num(self, key, default):
        raw = self._risk_alerts().get(key, default)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return default
        return int(value) if math.isfinite(value) else default

    @staticmethod
    def _safe_float(value, default=0.0):
        if isinstance(value, bool):
            return default
        try:
            num = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return num if math.isfinite(num) else default

    @staticmethod
    def _safe_int(value, default=0):
        if isinstance(value, bool):
            return default
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if math.isfinite(value) else default
        try:
            return int(str(value).strip())
        except (TypeError, ValueError, OverflowError):
            return default

    def _disk_sig(self):
        try:
            st = (self.root / 'javdb_ban.json').stat()
            return (st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_size)
        except OSError:
            return None

    def _disk_changed(self):
        today = datetime.fromtimestamp(self.clock(), TZ).strftime('%Y-%m-%d')
        return self._disk_sig() != self._loaded_sig or self._loaded_day != today

    def _apply_time_transitions(self, now):
        d = self.state
        end = max(d.get('until', 0), d.get('rate_until', 0))
        if end and end <= now and d.get('warmup_from', 0) < end:
            d['warmup_from'] = end
            d['warmup_kind'] = 'ban' if d.get('until', 0) >= d.get('rate_until', 0) else 'rate'

    def close(self):
        """预算根目录更换时释放旧票据，并唤醒旧实例的等待者。"""
        with self.cv:
            self.closed = True
            for ticket in self.active.values():
                ticket.lease.close()
            self.active.clear()
            self.cv.notify_all()

    def mode(self):
        mode = os.environ.get('TEACHING_RISK_MODE') or self.config.get('risk_mode', 'conservative')
        return mode if mode in MODES else 'conservative'

    def _event(self, event, **fields):
        row = dict(ts=self.clock(), event=event, **fields)
        self.events.append(row)
        critical = event in ('ban_detected', 'rate_limited') or (event == 'quota_hit' and fields.get('window') == 'day') or (event == 'alert' and fields.get('kind') == 'day_block')
        log = logger.error if critical else logger.warning if event in ('blocked', 'quota_hit', 'alert') else logger.debug
        log('[site_budget] %s', ' '.join(f'{k}={v}' for k, v in row.items()))

    def _load(self, force=False):
        now = self.clock()
        today = datetime.fromtimestamp(now, TZ).strftime('%Y-%m-%d')
        sig = self._disk_sig()
        if not force and sig == self._loaded_sig and self._loaded_day == today:
            self._apply_time_transitions(now)
            return
        try:
            raw = json.loads((self.root / 'javdb_ban.json').read_text())
            d = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError, TypeError):
            d = self.state.copy() if isinstance(self.state, dict) else {}
        if not isinstance(d.get('site_day'), str):
            d['site_day'] = today
        # 跨天先清零：旧版状态文件没有 version 字段，若先做旧文件合并会把昨天的
        # site_day_count 带上今天（javdb-web-state.json 会把 site_day 改写成今天）。
        if d.get('site_day') != today:
            d['site_day_count'] = 0
            d['site_day'] = today
        if d.get('version') != 2:
            for name in ('javdb-web-state.json', 'scrape_gate.json'):
                try:
                    old = json.loads((self.root / name).read_text())
                    if not isinstance(old, dict):
                        continue
                    if name.startswith('javdb-web'):
                        entries = [old]
                    else:
                        src = old.get('hosts', old)
                        if not isinstance(src, dict):
                            continue
                        entries = [dict(v, host=k) for k, v in src.items()
                                   if isinstance(k, str) and isinstance(v, dict) and is_javdb_host(k)]
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        host = entry.get('host', 'javdb.com')
                        if name == 'scrape_gate.json' and not is_javdb_host(host if isinstance(host, str) else ''):
                            continue
                        if entry.get('day', entry.get('site_day')) == today:
                            d['site_day_count'] = max(
                                self._safe_int(d.get('site_day_count', 0)),
                                self._safe_int(entry.get('count', entry.get('day_count', 0))),
                            )
                            d['site_day'] = today
                        d['until'] = max(self._safe_float(d.get('until', 0)), self._safe_float(entry.get('until', 0)))
                except (OSError, ValueError, AttributeError, TypeError):
                    pass
        d['version'] = 2
        raw_times = d.get('times')
        times = []
        if isinstance(raw_times, (list, tuple)):
            for item in raw_times:
                value = self._safe_float(item, float('nan'))
                if math.isfinite(value) and now - 86400 < value <= now:
                    times.append(value)
        d['times'] = times[-500:]
        raw_pt = d.get('priority_times')
        priority_times = {}
        for p in range(5):
            raw_p = raw_pt.get(str(p)) if isinstance(raw_pt, dict) else None
            items = []
            if isinstance(raw_p, (list, tuple)):
                for item in raw_p:
                    value = self._safe_float(item, float('nan'))
                    if math.isfinite(value) and now - 86400 < value <= now:
                        items.append(value)
            priority_times[str(p)] = items[-500:]
        d['priority_times'] = priority_times
        if not isinstance(d.get('site_day'), str):
            d['site_day'] = today
        if d.get('site_day') != today:
            d['site_day_count'] = 0
            d['site_day'] = today
        d['site_day_count'] = max(self._safe_int(d.get('site_day_count', 0)), sum(datetime.fromtimestamp(t, TZ).strftime('%Y-%m-%d') == today for t in d['times']))
        for key in ('until', 'unlock_at', 'rate_until', 'warmup_from', 'last_done_at', 'last_request_at', 'last_rate_at', 'tokens_at', 'last_user_at'):
            d[key] = max(0.0, self._safe_float(d.get(key), 0.0))
        for key in ('rate_streak', 'last_status', 'consecutive_403', 'failures'):
            d[key] = max(0, self._safe_int(d.get(key), 0))
        if 'tokens' in d:
            value = d.get('tokens')
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                d.pop('tokens', None)
            else:
                d['tokens'] = max(0.0, float(value))
        for key in ('warmup_kind', 'reason', 'source'):
            if not isinstance(d.get(key), str):
                d[key] = ''
        # Re-open / manual reset warmup stair; restart keeps original start.
        self.state = d
        self._apply_time_transitions(now)
        self._loaded_sig = sig
        self._loaded_day = today

    def _save(self):
        try:
            with self._save_lock:
                canonical = json.dumps({k: v for k, v in self.state.items() if k != 'updated_at'}, sort_keys=True)
                if canonical == self._last_saved_payload:
                    return
                self.root.mkdir(parents=True, exist_ok=True)
                self.state.update(site='javdb', updated_at=self.clock())
                payload = json.dumps(self.state, ensure_ascii=False)
                fd, tmp_name = tempfile.mkstemp(prefix='javdb_ban.', suffix='.tmp', dir=str(self.root))
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8') as f:
                        f.write(payload)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_name, self.root / 'javdb_ban.json')
                    try:
                        dir_fd = os.open(self.root, os.O_RDONLY)
                        try:
                            os.fsync(dir_fd)
                        finally:
                            os.close(dir_fd)
                    except OSError:
                        pass
                except BaseException:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise
                self._last_saved_payload = canonical
                self._loaded_sig = self._disk_sig()
        except OSError:
            logger.warning('[site_budget] event=persist_failed')

    def _state_lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        f = (self.root / 'site_budget.state.lock').open('a')
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    def _limits(self, now):
        limits = MODES[self.mode()].copy()
        try:
            limits['min_interval'] = max(limits['min_interval'], float(os.environ.get('JAVDB_MIN_INTERVAL', 0)))
        except ValueError:
            pass
        elapsed = now - self.state['warmup_from']
        stage = 0
        left = 0
        if self.state['warmup_from'] and elapsed >= 0:
            if self.state.get('warmup_kind') == 'rate':
                if elapsed < 600:
                    stage, left = 1, 600 - elapsed
            elif elapsed < 3600:
                stage = 1 if elapsed < 600 else 2 if elapsed < 1800 else 3
                left = (600 if stage == 1 else 1800 if stage == 2 else 3600) - elapsed
        if stage:
            if not any(e.get('event') == 'warmup' and e.get('stage') == stage for e in self.events):
                self._event('warmup', stage=stage, max_per_min=(4, 5, 6)[stage - 1], min_interval=(12, 10, 8)[stage - 1])
            limits.update(per_min=min(limits['per_min'], (4, 5, 6)[stage - 1]),
                          min_interval=max(limits['min_interval'], (12, 10, 8)[stage - 1]), burst=1 if stage < 3 else 2)
        if self.mode() == 'conservative':
            limits['per_day'] = min(limits['per_day'], self._risk_num('day_block', 100))
        return limits, dict(active=bool(stage), stage=stage, left_sec=math.ceil(left))

    def _five_min_cap(self):
        """5 分钟后台窗口上限：保守 20 / 均衡 40 / 宽松 60。"""
        default = MAX_FIVE_MIN[self.mode()]
        return max(1, min(default, self._risk_num('five_min_warn', default)))

    def _blocked(self, now, priority=0, count=True, allow_ban=False):
        s = self.state
        if s['until'] > now and not allow_ban:
            return BudgetBlocked('banned', s['until'] - now, source=s.get('source', ''))
        if s['rate_until'] > now and not allow_ban:
            return BudgetBlocked('rate_limited', s['rate_until'] - now, source=s.get('source', ''))
        limits, warm = self._limits(now)
        if not count:
            return None
        if priority in (2, 4) and self.mode() == 'conservative':
            return BudgetBlocked('prefetch_disabled')
        if warm['active'] and (priority >= 3 or (priority == 2 and warm['stage'] < 3)):
            return BudgetBlocked('warmup', warm['left_sec'])
        for seconds, name, maximum in ((86400, 'day', limits['per_day']), (3600, 'hour', limits['per_hour']), (60, 'min', limits['per_min'])):
            ts = [t for t in s['times'] if now - seconds < t]
            used = max(len(ts), s['site_day_count']) if name == 'day' else len(ts)
            if used >= maximum:
                left = ts[0] + seconds - now if len(ts) >= maximum else (datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp() - now
                return BudgetBlocked('quota_' + name, left)
        sub = SUB[priority]
        factor = (MODES[self.mode()]['per_min'] / 6) * (limits['per_min'] / MODES[self.mode()]['per_min'])
        ts = s['priority_times'][str(priority)]
        for seconds, name, maximum in ((60, 'min', sub[1]), (3600, 'hour', sub[2]), (86400, 'day', sub[3])):
            within = [t for t in ts if now - seconds < t]
            if len(within) >= max(1, int(maximum * factor)):
                return BudgetBlocked('quota_' + name, within[0] + seconds - now, scope='priority')
        five = sum(t > now - 300 for t in s['times'])
        if priority >= 2 and five >= self._five_min_cap():
            return BudgetBlocked('quota_min', 300, scope='priority')
        return None

    def acquire(self, site='javdb', *, priority=None, timeout=None, count_quota=True, allow_during_ban=False, cancel_event=None):
        if site != 'javdb':
            raise ValueError('unsupported site')
        priority = int(current_priority.get() if priority is None else priority)
        if priority not in range(5):
            priority = 0
        timeout = request_timeout.get() if timeout is None else timeout
        started, real_started = self.clock(), time.monotonic()
        jitter = random.uniform(0, 1.2) if not self.test_mode and os.environ.get('JAVDB_RISK_TEST_MODE') != '1' else 0
        with self._state_lock():
            self._load()
        with self.cv:
            self.seq += 1
            seq = self.seq
            if any(w[0] > priority for w in self.waiters):
                self._event('preempted', priority=priority, queue_len=len(self.waiters))
            self.waiters.append((priority, seq, started))
            self._event('queued', priority=priority, queue_len=len(self.waiters))
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    if self.closed:
                        raise record_denial(BudgetBlocked('serial_busy', message='站点预算已重载，请重试'))
                    now = self.clock()
                    with self._state_lock():
                        if self._disk_changed():
                            self._load(force=True)
                        blocked = self._blocked(now, priority, count_quota, allow_during_ban)
                        if blocked:
                            self._event('blocked', reason=blocked.reason, left_sec=blocked.left_sec, priority=priority)
                            if blocked.reason.startswith('quota_'):
                                self._event('quota_hit', window=blocked.reason[6:], priority=priority)
                            raise record_denial(blocked)
                        head = min(self.waiters, key=lambda w: (max(0, w[0] - int((now - w[2]) / 30)), w[1]))
                        limits, _ = self._limits(now)
                        sub = SUB[priority]
                        prev = self.state['priority_times'][str(priority)]
                        sub_gap = sub[0] * (0.5 if self.mode() == 'relaxed' else 1.0)
                        user_gap = 3 if self.mode() == 'relaxed' else 6
                        tokens = 0
                        if count_quota:
                            wait = max(0, max(self.state['last_done_at'], self.state['last_request_at']) + limits['min_interval'] + jitter - now,
                                       (prev[-1] + sub_gap - now) if prev else 0,
                                       self.state['last_user_at'] + user_gap - now if priority >= 2 else 0)
                            tokens = min(limits['burst'], self.state.get('tokens', limits['burst']) + max(0, now - self.state['tokens_at']) * limits['per_min'] / 60)
                            wait = max(wait, (1 - tokens) * 60 / limits['per_min'])
                        else:
                            wait = 0
                        if self.test_mode:
                            wait = 0  # 仅测试：跳过时间等待，不跳过滑窗/配额/串行/熔断。
                        lease_busy = False
                        if head[1] == seq and not self.active and wait <= 1e-8:
                            lease = (self.root / 'site_budget.lock').open('a')
                            try:
                                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                lease_busy = True
                                lease.close()
                            else:
                                t = BudgetTicket(site, priority, now, seq, count_quota, lease, self)
                                self.active[seq] = t
                                if count_quota:
                                    self.state['last_request_at'] = now
                                    self.state['tokens'], self.state['tokens_at'] = max(0, tokens - 1), now
                                    self.state['times'].append(now)
                                    self.state['priority_times'][str(priority)].append(now)
                                    self.state['site_day_count'] += 1
                                    if priority < 2:
                                        self.state['last_user_at'] = now
                                self._save()
                                self._event('acquire_ok', site=site, priority=priority, wait_ms=int((now - started) * 1000), used_min=sum(t > now - 60 for t in self.state['times']), used_hour=sum(t > now - 3600 for t in self.state['times']), used_day=self.state['site_day_count'], mode=self.mode())
                                return t
                    if timeout is not None and time.monotonic() - real_started >= timeout:
                        raise record_denial(BudgetBlocked('serial_busy', max(1, wait)))
                    floor = .05 if lease_busy else .01
                    delay = min(.25, max(floor, wait))
                    if not self.test_mode and (wait > 0 or lease_busy):
                        delay += random.uniform(0, .05)
                    self.cv.wait(delay)
            finally:
                self.waiters = [w for w in self.waiters if w[1] != seq]
                self.cv.notify_all()

    def report(self, ticket=None, *, site='javdb', status=None, text='', error='', count_quota=None, source=''):
        with self.cv:
            try:
                if self.closed:
                    return
                with self._state_lock():
                    self._load()
                    now = self.clock()
                    read = ticket.count_quota if ticket else count_quota is not False
                    if read:
                        self.state['last_done_at'] = now
                    self.state['last_status'] = status or 0
                    from .offline_cache import response_status
                    response_status.set(status)
                    low = (str(text) + ' ' + str(error)).lower()
                    if not read:
                        # 登录/验证码不驱动读取通道的封禁、冷却与恢复阶梯。
                        pass
                    elif is_ban_text(low):
                        self._ban(low, source)
                    else:
                        if status == 403 and read:
                            self.state['consecutive_403'] += 1
                        else:
                            self.state['consecutive_403'] = 0
                        rate = status == 429 or bool(re.search(r'\b(?:429\s+too many requests|too many requests|http\s+429)\b', low))
                        cf = any(w in low for w in ('just a moment', 'cf-mitigated', 'checking your browser', 'attention required'))
                        rate |= (cf and read) or (status == 403 and self.state['consecutive_403'] >= self._risk_num('consecutive_403', 2))
                        if rate:
                            self._rate(status or 403, source)
                        elif status == 200 and not error:
                            self.state.update(rate_streak=0, failures=0, consecutive_403=0, last_status=0)
                        elif error or (status and status >= 400):
                            self.state['failures'] += 1
                    self._save()
            finally:
                if ticket and self.active.get(ticket.ticket_id) is ticket:
                    self.active.pop(ticket.ticket_id)
                    ticket.lease.close()
                self.cv.notify_all()

    def _ban(self, text, source):
        now = self.clock()
        unlock = parse_unlock_at(text, now)
        if unlock <= now:
            unlock = now + 1800
        self.state.update(unlock_at=unlock, until=max(self.state['until'], unlock + 300), warmup_from=0,
                          reason='banned', source=source)
        self._event('ban_detected', source=source, unlock_at=unlock, until=self.state['until'], day_count=self.state['site_day_count'])

    def _rate(self, status, source):
        now = self.clock()
        streak = self.state['rate_streak'] if now - self.state['last_rate_at'] <= 3600 else 0
        streak += 1
        self.state.update(rate_streak=streak, last_rate_at=now, rate_until=now + (60, 180, 540, 1800)[min(streak, 4) - 1],
                          last_status=status, reason='rate_limited', source=source, warmup_from=0)
        self._event('rate_limited', status=status, source=source, streak=streak, rate_until=self.state['rate_until'])

    def trigger_ban(self, site, text, *, source=''):
        with self.cv, self._state_lock():
            self._load()
            self._ban(text, source)
            self._save()
            self.cv.notify_all()

    def trigger_rate_limit(self, site, *, status=429, source='', text=''):
        with self.cv, self._state_lock():
            self._load()
            self._rate(status, source)
            self._save()
            self.cv.notify_all()

    def reset(self, site='javdb', *, clear_warmup=False):
        with self.cv, self._state_lock():
            self._load()
            self.state.update(until=0, rate_until=0, rate_streak=0, reason='', warmup_from=0 if clear_warmup else self.clock(), warmup_kind='ban')
            self._save()
            self.cv.notify_all()

    def snapshot(self, site='javdb'):
        with self.cv:
            self._load()
            now = self.clock()
            limits, warm = self._limits(now)
            # 全局状态不套 USER 子配额；各优先级仍在 acquire 中严格检查。
            blocked = self._blocked(now, count=False)
            quota = {name: dict(used=sum(t > now - seconds for t in self.state['times']), max=limits['per_' + name])
                     for name, seconds in (('min', 60), ('hour', 3600), ('day', 86400))}
            quota['day']['used'] = max(quota['day']['used'], self.state['site_day_count'])
            if not blocked:
                for name in ('day', 'hour', 'min'):
                    if quota[name]['used'] >= quota[name]['max']:
                        seconds = {'day': 86400, 'hour': 3600, 'min': 60}[name]
                        times = [t for t in self.state['times'] if t > now - seconds]
                        left = times[0] + seconds - now if len(times) >= quota[name]['max'] else (datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp() - now
                        blocked = BudgetBlocked('quota_' + name, left)
                        break
            until = max(self.state['until'], self.state['rate_until'], now + blocked.left_sec if blocked else 0)
            alerts = []
            day_warn = self._risk_num('day_warn', default_risk_alerts(self.mode())['day_warn'])
            for kind, value, threshold in [('day_warn', quota['day']['used'], day_warn),
                                           ('day_block', quota['day']['used'], limits['per_day']),
                                           ('five_min_warn', sum(t > now - 300 for t in self.state['times']), self._five_min_cap())]:
                if value >= threshold:
                    alerts.append(dict(kind=kind, value=value, threshold=threshold))
                    if not any(e.get('kind') == kind and e.get('value') == value for e in self.events):
                        self._event('alert', kind=kind, value=value, threshold=threshold)
            left = blocked.left_sec if blocked else 0
            return dict(site=site, mode=self.mode(), blocked=bool(blocked), reason=blocked.reason if blocked else '',
                        reason_text=blocked.message if blocked else '', left_sec=left, left_text=f'{math.ceil(left / 60)} 分钟',
                        until=until, unlock_at=self.state['unlock_at'], until_text=datetime.fromtimestamp(until, TZ).strftime('%m-%d %H:%M') if until > now else '',
                        in_flight=len(self.active), queue_len=len(self.waiters), warmup=warm, quota=quota,
                        min_interval=limits['min_interval'], last_status=self.state['last_status'], last_request_at=self.state['last_request_at'], alerts=alerts)

    def is_blocked(self, site='javdb'):
        return self.snapshot(site)['blocked']

    def cooldown_left(self, site='javdb'):
        return self.snapshot(site)['left_sec']


_budget = None
_singleton_lock = threading.Lock()


def get_budget():
    global _budget
    root = Path(os.environ.get('TEACHING_DATA_DIR') or os.environ.get('DATA_DIR', '/app/data'))
    with _singleton_lock:
        if _budget is None or _budget.root != root:
            if _budget is not None:
                _budget.close()
            _budget = SiteBudget(state_dir=root)
            try:
                from ..runtime import db
                _budget.configure(db.get_setting('javdb') or {})
            except Exception:
                pass
        return _budget


def acquire_javdb(priority=None, **kw):
    return get_budget().acquire('javdb', priority=priority, **kw)


def report_javdb(ticket=None, **kw):
    budget = ticket.owner if ticket is not None and ticket.owner is not None else get_budget()
    return budget.report(ticket, **kw)


def javdb_budget_snapshot():
    return get_budget().snapshot()


@asynccontextmanager
async def async_javdb_slot(priority=None):
    """取消请求时也归还串行票据，防止线程池等待留下悬挂的 in-flight。"""
    budget = get_budget()
    cancelled = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(budget.acquire, priority=priority, cancel_event=cancelled))
    try:
        ticket = await asyncio.shield(task)
    except BudgetBlocked as e:
        raise record_denial(e)
    except asyncio.CancelledError:
        cancelled.set()
        with budget.cv:
            budget.cv.notify_all()
        def release(done):
            if not done.cancelled() and done.exception() is None:
                budget.report(done.result(), error='cancelled', source='scraper')
        task.add_done_callback(release)
        raise
    result = dict(status=None, text='', error='', source='scraper')
    try:
        yield result
    except BaseException as e:
        result['error'] = type(e).__name__
        raise
    finally:
        budget.report(ticket, **result)
