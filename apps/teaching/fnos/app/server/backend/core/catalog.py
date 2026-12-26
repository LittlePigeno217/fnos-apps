"""账号/匿名双轨分类目录：只读静态快照与本地常量，不出站。"""
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from .. import config

MIN_TAGS = 300
MAX_BYTES = 2 * 1024 * 1024
SNAPSHOT_SCHEMA = 1
_ANON_CATALOG = {
    'zones': [{'id': 'censored', 'name': '有码'}, {'id': 'western', 'name': '欧美'}],
    'groups': [
        {'id': 'view', 'name': '视图', 'items': [{'id': 'cover_large', 'name': '大封面', 'kind': 'censored'}]},
        {'id': 'filter', 'name': '筛选', 'items': []},
        {'id': 'sort', 'name': '排序', 'items': []},
    ],
    'options': [],
    'presets': {'censored': 'sort_type=0'},
    'source': 'javdb-anonymous',
    'anonymous': True,
}
#: 匿名通道可直接读取的分区与基础筛选（与 services/anon_source._PRESETS 一致）。
#: 分类固定内置，不请求源站同步；每个分类按此表静态标记「需登录」。
ANON_ZONES = frozenset(('censored', 'western'))
ANON_FILTERS = {'censored': frozenset(('', 'cover_large')), 'western': frozenset(('',))}
_ANON_ZONE_NAMES = {'censored': '有码', 'western': '欧美'}
_LOGIN_ZONE_NAMES = {'uncensored': '无码', 'fc2': 'FC2', 'anime': '动漫'}
_SORTS = (('hit', '热度'), ('release', '最新发行'), ('score', '评分'), ('update', '更新'),
          ('want_watch_count', '想看'), ('watched_count', '看过'))
_MAINS = (('p', '可播放'), ('z', '中字可播放'), ('k', 'LTX破解可播放'), ('m', '可下載'),
          ('c', '含字幕'), ('s', '單體影片'), ('i', '含預覽圖'), ('v', '含預覽視頻'))
HOT_TAGS = tuple({'id': tid, 'name': name} for tid, name in (
    ('c2:158', '女教師'), ('c3:106', '連褲襪'), ('c1:107', '戀腿癖'),
    ('c7:28', '單體作品'), ('c5:61', '足交'), ('c5:197', '騎乗位'), ('c7:390', 'LTX破解')))


def snapshot_path():
    override = os.environ.get('TEACHING_TAG_SNAPSHOT')
    if override:
        return Path(override)
    local = config.DATA_DIR / 'javdb_tags_snapshot.json'
    # 随应用交付的静态 CLI 快照，不是在请求时生成/修复快照。
    return local if local.exists() else Path(__file__).with_name('catalog_seed.json')


def _zone_rows(include_login):
    if include_login:
        return [{'id': z, 'name': _ANON_ZONE_NAMES[z], 'need_login': False} for z in ('censored', 'western')] + \
               [{'id': z, 'name': _LOGIN_ZONE_NAMES[z], 'need_login': True} for z in ('uncensored', 'fc2', 'anime')]
    return [{'id': z, 'name': _ANON_ZONE_NAMES[z], 'need_login': False} for z in ('censored', 'western')]


def anon_catalog():
    """匿名轨道本地常量：每次调用返回独立副本，永不回源。"""
    import copy
    doc = copy.deepcopy(_ANON_CATALOG)
    doc['zones'] = _zone_rows(False)
    return doc


def _read_source(path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('size')
    raw = path.read_bytes()
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('size')
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get('data'), dict) or not isinstance(doc.get('integrity'), dict):
        raise ValueError('shape')
    data, integ = doc['data'], doc['integrity']
    digest = hashlib.sha256(json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    if not hmac.compare_digest(digest, integ.get('data_sha256', '')):
        raise ValueError('digest')
    if doc.get('schema_version') != SNAPSHOT_SCHEMA or not isinstance(data, dict):
        raise ValueError('schema')
    if str(data.get('source', '')) != 'javdb-cli':
        # 兼容早期导出的快照：source/kind 在顶层，data.tags 为完整条目字典。
        # digest 已在上一步校验，因此仅放宽来源标记，不放松完整性校验。
        legacy = (doc.get('kind') == 'javdb_tags_snapshot'
                  and doc.get('source') in ('cli-taxonomy-seed', 'javdb-cli'))
        if not legacy:
            raise ValueError('source')
    tags, cats = [], []
    seen = set()
    seen_cats = set()
    if not isinstance(data.get('categories'), list):
        raise ValueError('categories')
    for cat in data.get('categories') or []:
        if not isinstance(cat, dict) or not isinstance(cat.get('id'), str) or not cat['id'] or cat['id'] == 'month' or cat['id'] in seen_cats:
            raise ValueError('category')
        seen_cats.add(cat['id'])
        if not isinstance(cat.get('tags'), list):
            raise ValueError('tags')
        rows = []
        for t in cat.get('tags') or []:
            if not isinstance(t, dict):
                raise ValueError('tag')
            tid = str(t.get('id') or '').strip()
            name = str(t.get('name_zh') or t.get('name') or '').strip()
            if not tid or not name or (cat['id'], tid) in seen:
                raise ValueError('tag')
            seen.add((cat['id'], tid))
            param = cat['id'] if cat['id'] in ('main', 'year') else 'tag'
            rows.append({'id': tid, 'name': name, 'group': cat.get('name_zh') or cat['id'],
                         'category_id': cat['id'], 'key': cat['id'] + ':' + tid,
                         'param': param, 'value': tid, 'need_login': True})
        if not rows:
            raise ValueError('category')
        tags.extend(rows)
        cats.append({'id': cat['id'], 'name': cat.get('name_zh') or cat['id'], 'tags': rows})
    if len(tags) < MIN_TAGS:
        raise ValueError('too_few')
    raw_tags = data.get('tags')
    if not isinstance(raw_tags, list):
        raise ValueError('mismatch')
    if all(isinstance(x, str) for x in raw_tags):
        if raw_tags != [t['id'] for t in tags]:
            raise ValueError('mismatch')
    elif all(isinstance(x, dict) for x in raw_tags):
        # 早期快照的 data.tags 是完整条目字典；逐项核对身份与名称，防止套用错表
        expected = [{'id': t['id'], 'key': t['key'], 'category_id': t['category_id'], 'name': t['name']}
                    for t in tags]
        actual = [{'id': str(x.get('id') or ''), 'key': str(x.get('key') or ''),
                   'category_id': str(x.get('category_id') or ''), 'name': str(x.get('name') or '')}
                  for x in raw_tags]
        if actual != expected:
            raise ValueError('mismatch')
    else:
        raise ValueError('mismatch')
    return data, tags, cats


def account_catalog(path=None):
    """账号轨道静态快照投影。缺失/损坏返回降级态，不回源、不落盘。"""
    path = path or snapshot_path()
    try:
        data, tags, cats = _read_source(path)
    except FileNotFoundError:
        return {'available': False, 'reason': 'missing', 'reason_text': '分类快照缺失，可改用匿名分类浏览', 'zones': [], 'groups': [], 'categories': [], 'tags': []}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {'available': False, 'reason': 'corrupt', 'reason_text': '分类快照损坏，可改用匿名分类浏览', 'zones': [], 'groups': [], 'categories': [], 'tags': []}
    groups = [{'id': c['id'], 'name': c['name'], 'tags': [t['id'] for t in c['tags']], 'need_login': True} for c in cats]
    return {'available': True, 'reason': '', 'reason_text': '', 'stale': bool(data.get('stale')),
            'zones': _zone_rows(True), 'groups': groups, 'categories': cats, 'tags': tags,
            'sorts': [{'id': f'sort:{sid}', 'name': name, 'param': 'sort', 'value': sid, 'need_login': True} for sid, name in _SORTS],
            'mains': [{'id': mid, 'name': name, 'param': 'main', 'value': mid, 'need_login': True} for mid, name in _MAINS],
            'source': 'cli-snapshot', 'anonymous': False}


# ---------------------------------------------------------------- PT 广场题材解析

#: PT 广场可用的题材分组（快照 category_id），按广场主分类展示顺序排列。
PT_SQUARE_TAG_GROUPS = ('subject', 'role', 'cloth', 'body', 'behavior', 'play_method')
#: 旧版 cN 前缀 ↔ 快照 category_id 静态映射（c8 不存在）。
LEGACY_TAG_CATEGORIES = {
    'c1': 'subject', 'c2': 'role', 'c3': 'cloth', 'c4': 'body',
    'c5': 'behavior', 'c6': 'play_method', 'c7': 'category', 'c9': 'duration',
}
_TAG_KEY_RE = re.compile(r'^[a-z_]{1,24}:[A-Za-z0-9_-]{1,24}$')
_LEGACY_TAG_RE = re.compile(r'^(c\d{1,2}):([A-Za-z0-9_-]{1,24})$')
_BARE_TAG_RE = re.compile(r'^[A-Za-z0-9_-]{1,24}$')
PT_TAG_ERR_FORMAT = '题材标签格式不对（应形如 role:158）'
PT_TAG_ERR_NOT_FOUND = '题材标签不存在'
PT_TAG_ERR_UNSUPPORTED = '该分类暂不支持广场筛选'
PT_TAG_ERR_AMBIGUOUS = '题材标签不唯一，请使用带分组的键（如 role:158）'
PT_TAG_ERR_UNAVAILABLE = '题材分类暂不可用，请稍后重试'
_tag_lookup_cache = {'sig': None, 'lookup': None}


def build_tag_lookup(tags):
    """从快照标签行构建 key / 裸 id 查找表（纯内存，无网络）。"""
    by_key = {}
    by_raw_id = {}
    for t in tags or []:
        if not isinstance(t, dict):
            continue
        cid = str(t.get('category_id') or '')
        tid = str(t.get('id') or '')
        key = str(t.get('key') or '')
        if not key and cid and tid:
            key = cid + ':' + tid
        if not key:
            continue
        by_key[key] = {
            'key': key, 'id': tid, 'name': str(t.get('name') or ''),
            'group': str(t.get('group') or ''), 'category_id': cid,
        }
        if tid:
            by_raw_id.setdefault(tid, []).append(key)
    return {'by_key': by_key, 'by_raw_id': by_raw_id}


def tag_lookup(path=None):
    """读取并缓存快照标签查找表；快照缺失/损坏返回 None。

    只读本地快照，不调用 javdb tag_list / CLI / 网页；文件名 + mtime + size
    未变化时命中进程内缓存，变化才重建。
    """
    path = path or snapshot_path()
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(path), None, None)
    if _tag_lookup_cache['sig'] == sig:
        return _tag_lookup_cache['lookup']
    snap = account_catalog(path)
    lookup = build_tag_lookup(snap.get('tags') or []) if snap.get('available') else None
    _tag_lookup_cache['sig'] = sig
    _tag_lookup_cache['lookup'] = lookup
    return lookup


def resolve_pt_square_tag(raw, path=None):
    """解析广场题材参数 → (info, error_message)。

    支持规范键 ``role:158``、旧 cN 别名 ``c2:158``、唯一裸 id ``158``。
    只接受 6 个题材分组；空值返回 ``(None, '')``。
    """
    value = str(raw or '').strip()
    if not value:
        return None, ''
    lookup = tag_lookup(path)
    if lookup is None:
        return None, PT_TAG_ERR_UNAVAILABLE
    by_key = lookup['by_key']
    by_raw_id = lookup['by_raw_id']

    if ':' in value:
        if _TAG_KEY_RE.fullmatch(value):
            info = by_key.get(value)
            if info is None:
                return None, PT_TAG_ERR_NOT_FOUND
            if info['category_id'] not in PT_SQUARE_TAG_GROUPS:
                return None, PT_TAG_ERR_UNSUPPORTED
            return info, ''
        legacy = _LEGACY_TAG_RE.fullmatch(value)
        if not legacy:
            return None, PT_TAG_ERR_FORMAT
        category_id = LEGACY_TAG_CATEGORIES.get(legacy.group(1))
        if not category_id:
            return None, PT_TAG_ERR_NOT_FOUND
        info = by_key.get(category_id + ':' + legacy.group(2))
        if info is None:
            return None, PT_TAG_ERR_NOT_FOUND
        if info['category_id'] not in PT_SQUARE_TAG_GROUPS:
            return None, PT_TAG_ERR_UNSUPPORTED
        return info, ''

    if not _BARE_TAG_RE.fullmatch(value):
        return None, PT_TAG_ERR_FORMAT
    keys = by_raw_id.get(value) or []
    if not keys:
        return None, PT_TAG_ERR_NOT_FOUND
    if len(keys) > 1:
        return None, PT_TAG_ERR_AMBIGUOUS
    info = by_key.get(keys[0])
    if info is None:
        return None, PT_TAG_ERR_NOT_FOUND
    if info['category_id'] not in PT_SQUARE_TAG_GROUPS:
        return None, PT_TAG_ERR_UNSUPPORTED
    return info, ''
