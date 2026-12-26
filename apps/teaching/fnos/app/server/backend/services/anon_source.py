"""发现页匿名白名单。目录本地常量，列表只请求精确验证过的 URL。"""
import asyncio
from urllib.parse import urlencode

from ..core import catalog, offline_cache
from ..core.site_budget import Priority, BudgetBlocked, get_budget, request_denial

_DISCOVER_LOCK = asyncio.Lock()
_PRESETS = {
    'censored': {'': {'sort_type': '0'}, 'cover_large': {'c10': '1'}},
    'western': {'': {'c10': '1'}},
}


def discover_catalog():
    return catalog.anon_catalog()


def discover_url(kind='censored', page=1, filter=''):
    if kind not in _PRESETS or filter not in _PRESETS[kind] or page < 1:
        raise ValueError('invalid anonymous preset')
    params = dict(_PRESETS[kind][filter])
    if page > 1:
        params['page'] = str(page)
    return 'https://javdb.com/' + kind + '?' + urlencode(params)


async def discover_page(kind='censored', page=1, filter=''):
    url = discover_url(kind, page, filter)
    key = f'discover:anon:{kind}:{filter}:{page}'
    import time
    async with _DISCOVER_LOCK:
        row = offline_cache.load(key)
        budget = get_budget().snapshot()
        if row and time.time() - row['at'] < 1800:
            if budget['blocked']:
                return dict(row['data'], stale=True, reason=budget['reason'],
                            left_sec=budget['left_sec'], budget=budget)
            return row['data']
        # 延迟导入，目录读取不需要 bs4、客户端、CLI 或网络依赖。
        from ..scrapers import javdb
        from .. import config
        from . import siteconfig
        proxy = (siteconfig.global_proxy() or {}).get('url') or config.HTTP_PROXY or None
        try:
            html, status, error = await javdb._fetch_html(
                url, proxy, retries=0,
                priority=Priority.DISCOVER, anonymous=True)
        except BudgetBlocked as error:
            # 有离线数据时保留 200 并同步风险态；没有旧数据仍走统一 429。
            if row and time.time() - row['at'] < 7 * 86400:
                scope = request_denial.get()
                if scope and scope.get('error') is error:
                    scope.pop('error')
                return dict(row['data'], stale=True, **error.to_dict(), budget=get_budget().snapshot())
            raise
        except Exception:
            # 普通网络失败回退旧数据，不静默切换账号/匿名轨道。
            if row and time.time() - row['at'] < 7 * 86400:
                return dict(row['data'], stale=True)
            raise
        if error or status != 200:
            budget = get_budget().snapshot()
            if row and time.time() - row['at'] < 7 * 86400:
                if budget['blocked']:
                    return dict(row['data'], stale=True, reason=budget['reason'],
                                left_sec=budget['left_sec'], budget=budget)
                return dict(row['data'], stale=True)
            if budget['blocked']:
                raise BudgetBlocked(budget['reason'], budget['left_sec'])
            return None
        items = javdb._parse_list(html)
        movies = [dict(m, number=m.get('code', ''), id=m.get('url', '').rsplit('/', 1)[-1],
                       cover_url=m.get('cover', ''), thumb_url=m.get('cover_thumb') or m.get('cover', ''),
                       anonymous=True) for m in items]
        data = {'movies': movies, 'page': page, 'kind': kind, 'filter': filter,
                'has_more': len(movies) >= 40, 'total_pages': page + int(len(movies) >= 40),
                'anonymous': True}
        offline_cache.save(key, {'at': time.time(), 'data': data})
        return data
