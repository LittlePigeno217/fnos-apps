/**
 * 详情页视口预热 —— 列表卡片滚进屏幕就提前把详情备好，点开即秒显。
 *
 * 为什么需要（2026-12-20 用户反馈「详情页加载还是太慢」）：
 *   · 手机端没有 hover，下载页那套悬停预热在触屏上根本不触发；
 *   · 详情页 full 请求冷番要 4-8 秒（javdb 搜索+详情两次网页请求）；
 *   · 后端详情已落盘，重启后 quick 也能命中 → 优先用零额度的 quick 预热。
 *
 * 额度保护（所有通道共用后端预算，保守档不做完整详情预热）：
 *   1. 进入视口先只探 quick（只读缓存，0 次网页请求）；命中即填前端缓存；
 *   2. 仅均衡/宽松档、预算允许且页面仍可见时考虑 full 预热；
 *   3. 全局并发上限 1，按天封顶 SESSION_DAILY_CAP 部，同一番号只预热一次，
 *      计数写 sessionStorage 跨天自动重置。刷一页不会把当日额度耗光。
 */
import { riskState } from './riskState.js'
import { pageVisible, canPrefetch, CONCURRENCY, DWELL_MS, SESSION_DAILY_CAP } from './riskPolicy.js'
import { usePageVisibility } from './usePageVisibility.js'
import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import {
  getDetail,
  isDetailFresh,
  prefetchDetail,
  prefetchDetailQuick,
} from './detailCache'

let lastFullAt = 0
const queued = new Set()
const SESSION_KEY = 'teaching.detailPrefetch'

function today() {
  const d = new Date()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

function loadState() {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY)
    const s = raw ? JSON.parse(raw) : null
    if (s && s.day === today() && Array.isArray(s.ids) && Number.isFinite(s.count)) {
      return s
    }
  } catch {
    /* 无痕/禁用存储时退化为本次会话内存态 */
  }
  return { day: today(), ids: [], count: 0 }
}

const state = loadState()
const warmed = new Set(state.ids)
const active = ref(0)
const queue = []

function persist() {
  state.ids = [...warmed].slice(-SESSION_DAILY_CAP)
  state.count = warmed.size
  try {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(state))
  } catch {
    /* 忽略存储失败 */
  }
}

function pump() {
  while (active.value < CONCURRENCY && queue.length) {
    const job = queue.shift()
    if (!pageVisible()) { job.cancel(); continue }
    active.value += 1
    job()
      .catch(() => {})
      .finally(() => {
        active.value -= 1
        pump()
      })
  }
}

/**
 * 预热一部片：先 quick（0 额度），均衡/宽松档且预算允许时才 full（限量）。
 */
export function warmDetail(number, mid = '', opts = {}) {
  const num = String(number || '').trim().toUpperCase()
  if (!pageVisible()) return Promise.resolve(false)
  if (state.day !== today()) { state.day = today(); warmed.clear(); persist() }
  if (!num) return Promise.resolve(false)
  const cacheKey = num.toUpperCase()
  if (warmed.has(cacheKey) || queued.has(cacheKey)) return Promise.resolve(false)
  // 前端已有缓存：不占预热额度，也不用再发任何请求
  const cached = getDetail(num, mid)
  if (cached && !cached.stale && isDetailFresh(num, mid) && Array.isArray(cached.magnets)) return Promise.resolve(false)

  return new Promise((resolve) => {
    queued.add(cacheKey)
    const job = async () => {
      try {
        if (!pageVisible() || opts.isActive?.() === false) { resolve(false); return }
        // 第一段只读缓存：命中（含落盘 stale）就不用回源，0 次网页请求
        const quick = await prefetchDetailQuick(num, mid).catch(() => null)
        if (quick?.hit && quick?.data) {
          resolve(true)
          return
        }
        // 冷番才回源，且已受并发/日上限约束
        if (warmed.size >= SESSION_DAILY_CAP || !canPrefetch(riskState, pageVisible(), Date.now(), lastFullAt)
            || opts.isActive?.() === false) { resolve(false); return }
        lastFullAt = Date.now()
        const full = await prefetchDetail(num, mid).catch(() => null)
        // 失败兜底的 stale 不是成功预热，不占每日额度。
        if (full && !full.stale) {
          warmed.add(cacheKey)
          persist()
        }
        resolve(!!full && !full.stale)
      } catch {
        // 同步抛错也要 resolve，避免等待方永久挂起
        resolve(false)
      } finally { queued.delete(cacheKey) }
    }
    job.owner = opts.owner
    job.cancel = () => { queued.delete(cacheKey); resolve(false) }
    queue.push(job)
    pump()
  })
}

/**
 * 在海报根元素上挂视口观察：进入视口并停留 DWELL_MS 才预热。
 * 组件卸载自动断开观察。
 */
function cancelOwned(owner) {
  for (let i = queue.length - 1; i >= 0; i--) {
    if (queue[i].owner === owner) queue.splice(i, 1)[0].cancel()
  }
}

export function useDetailPrefetch(number, mid = '') {
  let el = null
  let observer = null
  let timer = 0
  let deactivated = false
  let observedKey = ''
  const owner = Symbol('detail-card')

  const resolveValue = value => String((typeof value === 'function' ? value()
    : value && value.value !== undefined ? value.value : value) || '').trim()
  const resolveNumber = () => resolveValue(number)
  const resolveMid = () => resolveValue(mid)
  const currentKey = () => `${resolveNumber().toUpperCase()}|${resolveMid()}`
  const stop = () => {
    clearTimeout(timer)
    if (observer && el) observer.unobserve(el)
    cancelOwned(owner)
  }
  const observe = () => {
    if (!observer || !el || deactivated || !pageVisible()) return
    observer.unobserve(el)
    observedKey = currentKey()
    observer.observe(el)
  }
  usePageVisibility(stop, observe)

  // 函数 ref 与番号变化分别重绑，DOM 节点不变也不能漏掉新卡片。
  const prefetchEl = (node) => {
    const next = node || null
    if (next === el && observedKey === currentKey()) return
    stop()
    el = next
    observe()
  }
  watch([resolveNumber, resolveMid], () => { stop(); observe() }, { flush: 'post' })

  onMounted(() => {
    if (typeof IntersectionObserver === 'undefined') return
    observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.target !== el) continue
          clearTimeout(timer)
          if (!entry.isIntersecting) { cancelOwned(owner); continue }
          const key = currentKey()
          timer = window.setTimeout(() => {
            if (!pageVisible() || deactivated || !observer || !el || !el.isConnected || key !== currentKey()) return
            const num = resolveNumber()
            if (!num) return
            warmDetail(num, resolveMid(), { owner,
              isActive: () => !deactivated && pageVisible() && !!el?.isConnected && key === currentKey() }).catch(() => {})
            observer.unobserve(el)
          }, DWELL_MS)
        }
      },
      { rootMargin: '0px', threshold: 0.6 },
    )
    observe()
  })

  onDeactivated(() => { deactivated = true; stop() })
  onActivated(() => { deactivated = false; observe() })
  onBeforeUnmount(() => {
    deactivated = true
    stop()
    if (observer) { observer.disconnect(); observer = null }
    el = null
  })
  return { prefetchEl }
}
