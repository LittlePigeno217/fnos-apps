/**
 * 影片详情的**模块级**缓存 —— 跨组件卸载存活。
 *
 * ⚠️ 为什么需要（2026-12-08 用户反馈「原插件打开详情页很丝滑」）
 * ------------------------------------------------------------
 * 我们的详情抽屉每次打开都 `detail.value = null` 然后等 /api/detail，
 * 而 javdb 冷查询实测 5~6 秒（热门片命中 javdb 缓存也要 0.6~1 秒）。
 * 用户重复打开同一部片，每次都要重新等 —— 这就是「不丝滑」的来源。
 *
 * 2026-12-19 分段加载改造：
 *   · 缓存优先，先画首屏；
 *   · `/api/detail/quick` 与 `/api/detail` 可并发，谁先到先画；
 *   · 同一番号的完整详情请求在模块级合并（下载页悬停预热和详情页共用同一个 Promise）；
 *   · 写入带请求序号 + 来源优先级：旧的慢响应 / 只读缓存的 quick 不会覆盖新拉回的完整详情。
 *
 * 缓存策略：
 *   · TTL 30 分钟 —— 详情基本不变，但太久了演员/评分会过时
 *   · 容量上限 60 条 —— 防止翻一晚上片子把内存吃满（LRU 淘汰）
 *   · 只缓存成功结果 —— 失败不缓存，否则一次网络抖动会让这部片
 *     半小时内反复命中错误
 */
import { api } from '../api'

/** 缓存条目：{ data, t, stamp, rank } —— t 是写入时间戳（ms） */
const cache = new Map()

/** 完整详情在途请求：requestKey -> Promise */
const pending = new Map()

/** 只读缓存详情（/detail/quick）在途请求：requestKey -> Promise */
const pendingQuick = new Map()

/** 请求/写入序号：越晚发起的请求序号越大，用来丢弃乱序返回的旧响应。 */
let stampSeq = 0

/** 缓存有效期（ms）。30 分钟：详情变化很慢，但也不能永久。 */
const TTL = 30 * 60 * 1000

/** 容量上限。超出后淘汰最旧的（Map 保持插入顺序，取第一个即可）。 */
const MAX = 60

/** 缓存键：番号优先，没番号才用 javdb 内部 id。 */
function keyOf(number, mid) {
  const n = String(number || '').trim().toUpperCase()
  if (n) return `n:${n}`
  const m = String(mid || '').trim()
  if (m) return `m:${m}`
  return ''
}

/** 在途请求键：与缓存键一致，再区分是否带磁力。 */
function requestKeyOf(number, mid, withMagnets) {
  const k = keyOf(number, mid)
  return k ? `${k}|${withMagnets ? 1 : 0}` : ''
}

function readEntry(number, mid) {
  const k = keyOf(number, mid)
  if (!k) return null
  const hit = cache.get(k)
  if (!hit) return null
  if (Date.now() - hit.t > TTL) {
    cache.delete(k)
    return null
  }
  return hit
}

/**
 * 读缓存。
 *
 * :return: 详情对象；没有或已过期返回 null
 */
export function getDetail(number, mid) {
  return readEntry(number, mid)?.data || null
}

/**
 * 完整详情是否刚拉过（用于避免「预热刚结束，点开又立刻重复请求」）。
 * 只把完整请求写入的结果算作新鲜；quick 只读缓存的结果仍允许后台刷新。
 */
export function isDetailFresh(number, mid, maxAgeMs = 30000) {
  const hit = readEntry(number, mid)
  if (!hit || hit.rank < 1) return false
  return Date.now() - hit.t <= maxAgeMs
}

/**
 * 写缓存（只存成功结果）。
 *
 * 防覆盖规则：
 *   1. 已有完整详情（rank=1）时，quick 缓存（rank=0）不覆盖；
 *   2. 同来源下，较早发起的请求晚返回时不覆盖较新请求的结果。
 *
 * 顺手做 LRU：超容量就删最早插入的那条。
 */
export function putDetail(number, mid, data, opts = {}) {
  const k = keyOf(number, mid)
  if (!k || !data || typeof data !== 'object') return false

  const stamp = Number.isFinite(opts.stamp) ? opts.stamp : ++stampSeq
  const rank = Number.isFinite(opts.rank) ? opts.rank : 1
  const prev = cache.get(k)
  if (prev) {
    if (prev.rank > rank) return false
    if (prev.rank === rank && stamp < prev.stamp) return false
  }

  // 已存在先删再插 —— 保证 Map 里的顺序是「最近写入在后」，
  // 这样淘汰时删第一个就是最久没更新的。
  cache.delete(k)
  cache.set(k, { data, t: Date.now(), stamp, rank })

  while (cache.size > MAX) {
    const oldest = cache.keys().next().value
    cache.delete(oldest)
  }
  return true
}

/**
 * 请求完整详情，同一番号的在途请求在模块级合并。
 * 下载页悬停预热与详情页共用这个函数，不会重复打 /api/detail。
 */
export function requestDetail(number, mid = '', withMagnets = true) {
  const k = requestKeyOf(number, mid, withMagnets)
  if (!k) return Promise.reject(new Error('缺少番号'))
  const inflight = pending.get(k)
  if (inflight) return inflight

  const stamp = ++stampSeq
  let task
  task = api
    .detail(number, mid, withMagnets)
    .then((data) => {
      if (data && typeof data === 'object') {
        putDetail(number, mid, data, { stamp, rank: 1 })
      }
      return data
    })
    .finally(() => {
      if (pending.get(k) === task) pending.delete(k)
    })
  pending.set(k, task)
  return task
}

/**
 * 请求 `/api/detail/quick`（只读后端内存缓存，不触发网络）。
 * 同样合并在途请求；返回结果里的 hit/data/stale 原样透传。
 */
export function requestDetailQuick(number, mid = '', withMagnets = true) {
  const k = requestKeyOf(number, mid, withMagnets)
  if (!k) return Promise.reject(new Error('缺少番号'))
  const inflight = pendingQuick.get(k)
  if (inflight) return inflight

  const stamp = ++stampSeq
  let task
  task = api
    .detailQuick(number, mid, withMagnets)
    .then((res) => {
      if (res?.hit && res?.data && typeof res.data === 'object') {
        putDetail(number, mid, res.data, { stamp, rank: 0 })
      }
      return res
    })
    .finally(() => {
      if (pendingQuick.get(k) === task) pendingQuick.delete(k)
    })
  pendingQuick.set(k, task)
  return task
}

/** 预热首屏：只探 quick（不触发 javdb 网络）；已有缓存或完整请求在途就直接复用。 */
export function prefetchDetailQuick(number, mid = '', withMagnets = true) {
  const cached = getDetail(number, mid)
  if (cached) {
    return Promise.resolve({ hit: true, data: cached, stale: false, local: true })
  }
  const full = pending.get(requestKeyOf(number, mid, withMagnets))
  if (full) {
    return full
      .then((data) => ({ hit: !!data, data: data || null, stale: false, local: false }))
      .catch(() => ({ hit: false, data: null, stale: false, local: false }))
  }
  return requestDetailQuick(number, mid, withMagnets)
}

/** 预热完整详情（悬停/聚焦时用）；与详情页共用同一个在途 Promise。 */
export function prefetchDetail(number, mid = '', withMagnets = true) {
  const cached = getDetail(number, mid)
  if (cached) return Promise.resolve(cached)
  return requestDetail(number, mid, withMagnets)
}

/** 删一条（详情页「重新抓取」用）。 */
export function dropDetail(number, mid) {
  const k = keyOf(number, mid)
  if (k) cache.delete(k)
}

/** 清空（设置页「清理缓存」用）。 */
export function clearDetailCache() {
  cache.clear()
  pending.clear()
  pendingQuick.clear()
}

/** 当前缓存条数（调试用）。 */
export function detailCacheSize() {
  return cache.size
}
