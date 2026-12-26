"""匿名取页兼容闸门。JavDB 与账号通道共用预算，其余 host 独立限速。"""
import threading
import time
import itertools
from contextlib import contextmanager
from urllib.parse import urlsplit

from ..core.site_budget import (BudgetBlocked, Priority, acquire_javdb,
                                report_javdb, is_javdb_host, request_timeout)

GateBlocked = BudgetBlocked
_local = threading.local()
_cv = threading.Condition()
_hosts = {}
_leases = itertools.count(1)


def host_of(url):
    return (urlsplit(url).hostname or url).lower().rstrip('.')


def acquire(url, interval=2.5, *, priority=Priority.SCRAPE, timeout=None, lease_timeout=60):
    host = host_of(url)
    start = time.time()
    real_start = time.monotonic()
    timeout = request_timeout.get() if timeout is None else timeout
    if is_javdb_host(host):
        _local.ticket = acquire_javdb(priority=priority, timeout=timeout)
        return time.time() - start
    with _cv:
        state = _hosts.setdefault(host, {'last': 0, 'in_flight': False, 'failures': 0})
        while True:
            now = time.monotonic()
            if state['in_flight'] and now >= state.get('lease_until', 0):
                state.update(in_flight=False, last=time.time())
                _cv.notify_all()
            wait = max(0, state['last'] + interval - time.time())
            if not state['in_flight'] and wait <= 0:
                break
            left = timeout - (now - real_start) if timeout is not None else float('inf')
            if left <= 0:
                raise GateBlocked('serial_busy', max(1, wait), message='站点请求排队超时', source=host, scope='request')
            _cv.wait(min(.25, left, max(.01, wait)))
        lease = next(_leases)
        state.update(in_flight=True, lease_id=lease, lease_until=time.monotonic() + max(.01, lease_timeout))
        if not hasattr(_local, 'leases'):
            _local.leases = {}
        _local.leases[host] = lease
    return time.time() - start


def report(host, status_code=None, text='', error=''):
    host = host_of(host)
    if is_javdb_host(host):
        ticket = getattr(_local, 'ticket', None)
        _local.ticket = None
        report_javdb(ticket, status=status_code, text=text, error=error, source='scraper')
        return
    with _cv:
        state = _hosts.setdefault(host, {})
        lease = getattr(_local, 'leases', {}).pop(host, None)
        if state.get('in_flight') and state.get('lease_id') != lease:
            return  # 过期持有者不得释放后来请求的租约。
        state.update(last=time.time(), in_flight=False,
                     failures=state.get('failures', 0) + 1 if error else 0)
        _cv.notify_all()


@contextmanager
def slot(url, interval=2.5, **kwargs):
    """取页调用使用此作用域，异常/取消也会归还主机占位。"""
    acquire(url, interval, **kwargs)
    outcome = dict(status_code=None, text='', error='')
    try:
        yield outcome
    except BaseException as error:
        outcome['error'] = type(error).__name__
        raise
    finally:
        report(url, **outcome)


def status():
    with _cv:
        return {'hosts': {host: dict(state, cooldown_left_sec=0)
                          for host, state in _hosts.items()}}
