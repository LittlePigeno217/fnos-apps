"""JavDB 快照磁盘层；错误不覆盖成功快照，stale 刷新仍经过站点预算。"""
from concurrent.futures import ThreadPoolExecutor
import contextvars
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

from .site_budget import get_budget, Priority, current_priority, request_timeout

refresh_callback = contextvars.ContextVar('cache_refresh', default=None)
skip_stale = contextvars.ContextVar('cache_skip_stale', default=False)
response_status = contextvars.ContextVar('cache_response_status', default=None)


def root():
    from ..services.cache import configured_root
    return configured_root() / 'javdb'


def path(key):
    return root() / (hashlib.sha256(key.encode()).hexdigest() + '.json')


def load(key):
    try:
        row = json.loads(path(key).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(row, dict):
        return None
    return row if row.get('key') == key else None


def save(key, row):
    try:
        dest = path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = dest.with_name(f'.{dest.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp')
        temp.write_text(json.dumps(dict(row, key=key), ensure_ascii=False), encoding='utf-8')
        os.replace(temp, dest)
    except (OSError, TypeError, ValueError):
        try:
            temp.unlink()
        except (OSError, UnboundLocalError):
            pass


def stale_ttl(key):
    if key.startswith(('detail:', 'category:', 'discover:', 'tag_search:', 'tagsearch:', 'catlatest:')):
        return 7 * 86400
    if key == 'tag_list':
        return float('inf')  # 静态分类快照永不自动回源。
    return 86400


_refreshing = {}
_lock = threading.Lock()
_REFRESH_TIMEOUT = 120.0
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='javdb-cache-refresh')


def revalidate(key):
    callback = refresh_callback.get()
    budget = get_budget()
    snap = budget.snapshot()
    if (not callback or snap['blocked']
            or snap['warmup']['active'] or snap['queue_len'] or snap['in_flight']
            or time.time() - snap['last_request_at'] < 15):
        budget._event('refresh_deferred', key_type=key.split(':')[0], reason=snap['reason'] or 'idle_required')
        return False
    with _lock:
        now = time.time()
        started = _refreshing.get(key)
        if started is not None:
            if now - started < _REFRESH_TIMEOUT:
                return False
            _refreshing.pop(key, None)
        last = getattr(budget, '_last_cache_refresh_at', None)
        if snap['mode'] == 'conservative' and last is not None and now - last < 900:
            budget._event('refresh_deferred', key_type=key.split(':')[0], reason='refresh_interval')
            return False
        _refreshing[key] = now
        budget._last_cache_refresh_at = now

    def run():
        tokens = [(skip_stale, skip_stale.set(True)),
                  (current_priority, current_priority.set(Priority.SCRAPE if snap['mode'] == 'conservative' else Priority.PREFETCH)),
                  (request_timeout, request_timeout.set(0))]
        try:
            callback()
        except Exception:
            budget._event('refresh_deferred', key_type=key.split(':')[0], reason='refresh_failed')
        finally:
            for var, token in reversed(tokens):
                var.reset(token)
            with _lock:
                _refreshing.pop(key, None)
    _executor.submit(run)
    return True
