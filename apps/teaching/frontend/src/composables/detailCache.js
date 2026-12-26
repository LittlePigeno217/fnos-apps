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
 *   · `/api/detail/quick` 与 `/api/detail` 共用单飞表，quick 在途时 full 排在其后；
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
import { riskState, requireVisible } from './riskState.js'
import { canPrefetch, claimClick, pageVisible } from './riskPolicy.js'
import { DETAIL_CACHE_KEY } from './storageKeys.js'
import { onSessionCleared } from './sessionCache.js'

/** 缓存条目：{ data, t, stamp, rank } —— t 是写入时间戳（ms） */
const cache = new Map()
const clickTimes = new Map()
let lastPrefetch = 0
const TTL = 30 * 60 * 1000
const MAX = 60
const RETAIN_MS = 7 * 86400000
const PERSIST_KEY = DETAIL_CACHE_KEY
/** 绑定模块加载时的 localStorage 实例：节流落盘的延迟回调不写错到别的存储上下文。 */
const persistStore = typeof localStorage !== 'undefined' ? localStorage : null
/** FE-08：常规写入节流 500ms 合并落盘；删除/过期/登出同步写 */
const PERSIST_THROTTLE_MS = 500
let persistTimer = null
let persistPending = false
/** FE-15：清空缓存代次；清空前发出的在途请求写回一律丢弃 */
let detailGeneration = 0
let stampSeq = 0

function cancelScheduledPersist() {
  if (persistTimer) {
    clearTimeout(persistTimer)
    persistTimer = null
  }
}

function persistCacheNow() {
  cancelScheduledPersist()
  persistPending = false
  try { localStorage.setItem(PERSIST_KEY, JSON.stringify([...cache.entries()])) } catch { /* 容量不足不影响读取 */ }
}

function persistCache() {
  persistPending = true
  if (persistTimer) return
  persistTimer = setTimeout(() => {
    persistTimer = null
    if (persistPending) persistCacheNow()
  }, PERSIST_THROTTLE_MS)
  if (persistTimer && typeof persistTimer.unref === 'function') persistTimer.unref()
}

function trimCache() {
  while (cache.size > MAX) cache.delete(cache.keys().next().value)
}

/** FE-29：其它标签页写入/删除详情缓存后，按 rank+stamp 合并进本页内存，不整表回写。 */
function onStorageEvent(event) {
  if (!event || event.key !== PERSIST_KEY) return
  if (event.newValue == null) {
    cancelScheduledPersist()
    cache.clear()
    return
  }
  let entries
  try { entries = JSON.parse(event.newValue) } catch { return }
  if (!Array.isArray(entries)) return
  const now = Date.now()
  let changed = false
  for (const [key, entry] of entries) {
    if (!key || !entry?.data || !Number.isFinite(entry.t) || now - entry.t > RETAIN_MS) continue
    const rank = Number.isFinite(entry.rank) ? entry.rank : 0
    const stamp = Number.isFinite(entry.stamp) ? entry.stamp : 0
    const prev = cache.get(key)
    if (prev && (prev.rank > rank || (prev.rank === rank && prev.stamp >= stamp))) continue
    cache.delete(key)
    cache.set(key, { ...entry, rank })
    stampSeq = Math.max(stampSeq, stamp)
    changed = true
  }
  if (changed) trimCache()
}

try {
  const entries = JSON.parse(localStorage.getItem(PERSIST_KEY) || '[]')
  for (const [key, entry] of entries) {
    if (!entry?.data || !Number.isFinite(entry.t) || Date.now() - entry.t > RETAIN_MS) continue
    cache.set(key, { ...entry, rank: Number.isFinite(entry.rank) ? entry.rank : 0 })
    stampSeq = Math.max(stampSeq, entry.stamp || 0)
  }
  trimCache()
  persistCacheNow()
} catch { /* 无痕存储降级为内存 */ }

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', onStorageEvent)
}
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('pagehide', () => { if (persistPending) persistCacheNow() })
}

/** full/quick 共用单飞表；键包含磁力需求，避免只读详情冒充完整结果。 */
const pending = new Map()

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
    if (Date.now() - hit.t > RETAIN_MS) {
      cache.delete(k)
      persistCacheNow()
      return null
    }
    return { ...hit, data: { ...hit.data, stale: true } }
  }
  return hit
}

/**
 * 读缓存。
 *
 * :return: 详情对象；30 分钟后标记 stale，超过 7 天返回 null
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
  if (!hit || hit.data?.stale || hit.rank < 1) return false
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
  const now = Date.now()
  const prev = cache.get(k)
  const expired = !!prev && now - prev.t > TTL
  if (prev && !expired) {
    if (prev.rank > rank) return false
    if (prev.rank === rank && stamp < prev.stamp) return false
  }

  // 已存在先删再插 —— 保证 Map 里的顺序是「最近写入在后」，
  // 这样淘汰时删第一个就是最久没更新的。
  cache.delete(k)
  cache.set(k, { data, t: now, stamp, rank })

  trimCache()
  persistCache()
  return true
}

/** 只有新鲜完整结果或后端明确标记的旧数据可直接复用；本地 TTL 过期需要刷新。 */
function reusableDetail(number, mid, withMagnets) {
  const entry = readEntry(number, mid)
  if (!entry || Date.now() - entry.t > TTL) return null
  const data = entry.data
  if (withMagnets && !Array.isArray(data.magnets)) return null
  return data.stale || isDetailFresh(number, mid) ? data : null
}

/** 请求完整详情；同键 quick 在途时先等它结束，再决定是否回源。 */
export function requestDetail(number, mid = '', withMagnets = true, opts = {}) {
  const k = requestKeyOf(number, mid, withMagnets)
  if (!k) return Promise.reject(new Error('缺少番号'))
  const inflight = pending.get(k)
  if (inflight?.kind === 'full') return inflight.task

  const cached = getDetail(number, mid)
  const reusable = reusableDetail(number, mid, withMagnets)
  if (reusable) return Promise.resolve(reusable)
  if (riskState.blocked) return cached ? Promise.resolve({ ...cached, stale: true }) : Promise.reject(new Error(riskState.reason_text || 'JavDB 冷却中'))
  try { requireVisible() } catch (e) { return cached ? Promise.resolve({ ...cached, stale: true }) : Promise.reject(e) }
  if (!claimClick(clickTimes, k)) return Promise.reject(new Error('点击太快，请稍候再试'))
  const stamp = ++stampSeq
  const gen = detailGeneration
  let task
  task = (inflight ? inflight.task.catch(() => null) : Promise.resolve())
    .then(() => {
      const ready = reusableDetail(number, mid, withMagnets)
      if (ready) return ready
      // 等待 quick 时可能切后台或进入冷却，必须在实际回源前重判。
      requireVisible()
      if (riskState.blocked) throw new Error(riskState.reason_text || 'JavDB 冷却中')
      if (opts.priority === 'prefetch' && !canPrefetch(riskState, pageVisible(), Date.now(), lastPrefetch)) return null
      if (opts.priority === 'prefetch') lastPrefetch = Date.now()
      return api.detail(number, mid, withMagnets, opts.priority || 'user')
    })
    .then((data) => {
      // FE-15：等待期间缓存被清空（登出/清理缓存）则丢弃旧响应写回
      if (gen !== detailGeneration) return data
      if (data && typeof data === 'object') putDetail(number, mid, data, { stamp, rank: 1 })
      return data
    })
    .catch((error) => {
      const fallback = getDetail(number, mid) || cached
      if (fallback) return { ...fallback, stale: true }
      throw error
    })
    .finally(() => {
      if (pending.get(k)?.task === task) pending.delete(k)
    })
  pending.set(k, { kind: 'full', task })
  return task
}

/** 只读 quick；已有 full 时复用其结果，失败统一返回 miss。 */
export function requestDetailQuick(number, mid = '', withMagnets = true) {
  const k = requestKeyOf(number, mid, withMagnets)
  if (!k) return Promise.resolve({ hit: false, data: null, stale: false })
  const inflight = pending.get(k)
  if (inflight?.kind === 'quick') return inflight.task
  if (inflight) return inflight.task
    .then(data => ({ hit: !!data, data, stale: !!data?.stale }))
    .catch(() => ({ hit: false, data: null, stale: false }))
  if (!pageVisible()) return Promise.resolve({ hit: false, data: null, stale: false })
  const stamp = ++stampSeq
  const gen = detailGeneration
  let task
  task = Promise.resolve()
    .then(() => pageVisible() ? api.detailQuick(number, mid, withMagnets) : { hit: false, data: null, stale: false })
    .then((res) => {
      if (res?.hit && res?.data && typeof res.data === 'object') {
        const data = res.stale ? { ...res.data, stale: true } : res.data
        if (gen === detailGeneration) putDetail(number, mid, data, { stamp, rank: 0 })
        return { ...res, data }
      }
      return res
    })
    .catch(() => ({ hit: false, data: null, stale: false }))
    .finally(() => {
      if (pending.get(k)?.task === task) pending.delete(k)
    })
  pending.set(k, { kind: 'quick', task })
  return task
}

/** 首屏只探 quick；本地过期或缺磁力的详情不阻止读取后端缓存。 */
export function prefetchDetailQuick(number, mid = '', withMagnets = true) {
  const entry = readEntry(number, mid)
  if (entry && Date.now() - entry.t <= TTL && (!withMagnets || Array.isArray(entry.data.magnets))) {
    return Promise.resolve({ hit: true, data: entry.data, stale: !!entry.data.stale, local: true })
  }
  return requestDetailQuick(number, mid, withMagnets)
}

/** 完整预热与点击共用请求；过期数据允许刷新，失败仍保留离线兜底。 */
export function prefetchDetail(number, mid = '', withMagnets = true) {
  const cached = reusableDetail(number, mid, withMagnets)
  if (cached) return Promise.resolve(cached)
  const inflight = pending.get(requestKeyOf(number, mid, withMagnets))
  if (inflight?.kind === 'full') return inflight.task
  if (!canPrefetch(riskState, pageVisible(), Date.now(), lastPrefetch)) return Promise.resolve(null)
  return requestDetail(number, mid, withMagnets, { priority: 'prefetch' })
}

/** 删一条（详情页「重新抓取」用）。 */
export function dropDetail(number, mid) {
  const k = keyOf(number, mid)
  if (!k) return
  cache.delete(k)
  clickTimes.delete(`${k}|0`)
  clickTimes.delete(`${k}|1`)
  persistCacheNow()
}

/** 清空（设置页「清理缓存」/登出用）。 */
export function clearDetailCache() {
  detailGeneration += 1
  cache.clear()
  pending.clear()
  clickTimes.clear()
  lastPrefetch = 0
  cancelScheduledPersist()
  persistPending = false
  try { localStorage.removeItem(PERSIST_KEY) } catch { /* 忽略存储异常 */ }
}
onSessionCleared(clearDetailCache)

/** 当前缓存条数（调试用）。 */
export function detailCacheSize() {
  return cache.size
}

/** 点击/下载统一使用同一请求键与冷却。 */
export function requestDetailGuarded(number, mid = '', opts = {}) {
  return requestDetail(number, mid, opts.withMagnets !== false, opts)
}
