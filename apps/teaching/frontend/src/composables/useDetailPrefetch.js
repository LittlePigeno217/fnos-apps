/**
 * 详情页视口预热 —— 列表卡片滚进屏幕就提前把详情备好，点开即秒显。
 *
 * 为什么需要（2026-12-20 用户反馈「详情页加载还是太慢」）：
 *   · 手机端没有 hover，下载页那套悬停预热在触屏上根本不触发；
 *   · 详情页 full 请求冷番要 4-8 秒（javdb 搜索+详情两次网页请求）；
 *   · 后端详情已落盘，重启后 quick 也能命中 → 优先用零额度的 quick 预热。
 *
 * 额度保护（JavDB 网页通道每日 300 次，冷番一部要 2 次）：
 *   1. 进入视口先只探 quick（只读缓存，0 次网页请求）；命中即填前端缓存；
 *   2. quick 未命中且卡片在视口里停留够久（用户真在看），才做一次 full 预热；
 *   3. 全局并发上限 2，按天封顶 SESSION_DAILY_CAP 部，同一番号只预热一次，
 *      计数写 sessionStorage 跨天自动重置。刷一页不会把当日额度耗光。
 */
import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import {
  getDetail,
  prefetchDetail,
  prefetchDetailQuick,
} from './detailCache'

const CONCURRENCY = 2
const DWELL_MS = 700
const SESSION_DAILY_CAP = 30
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
 * 预热一部片：先 quick（0 额度），未命中才 full（限量）。
 */
export function warmDetail(number, mid = '') {
  const num = String(number || '').trim()
  if (!num) return Promise.resolve(false)
  const cacheKey = num.toUpperCase()
  if (warmed.has(cacheKey)) return Promise.resolve(false)
  // 前端已有缓存：不占预热额度，也不用再发任何请求
  if (getDetail(num, mid)) return Promise.resolve(false)
  if (warmed.size >= SESSION_DAILY_CAP) return Promise.resolve(false)

  return new Promise((resolve) => {
    warmed.add(cacheKey)
    persist()
    queue.push(async () => {
      try {
        // 第一段只读缓存：命中（含落盘 stale）就不用回源，0 次网页请求
        const quick = await prefetchDetailQuick(num, mid).catch(() => null)
        if (quick?.hit && quick?.data) {
          resolve(true)
          return
        }
        // 冷番才回源，且已受并发/日上限约束
        const full = await prefetchDetail(num, mid).catch(() => null)
        resolve(!!full)
      } catch {
        // 同步抛错也要 resolve，避免等待方永久挂起
        resolve(false)
      }
    })
    pump()
  })
}

/**
 * 在海报根元素上挂视口观察：进入视口并停留 DWELL_MS 才预热。
 * 组件卸载自动断开观察。
 */
export function useDetailPrefetch(number, mid = '') {
  let el = null
  let observer = null
  let timer = 0
  let deactivated = false

  // number 可能是 computed/ref/普通串：进视口时取当前值，兼容列表节点复用
  const resolveNumber = () => {
    const v = typeof number === 'function' ? number() : (number && number.value !== undefined ? number.value : number)
    return String(v || '').trim()
  }
  const resolveMid = () => {
    const v = typeof mid === 'function' ? mid() : (mid && mid.value !== undefined ? mid.value : mid)
    return String(v || '').trim()
  }

  // 模板里的 :ref 会对 ref 对象自动解包成 .value（初始为 null），必须用函数 ref 才能拿到元素；
  // 节点被替换（如动态 tag / 列表复用）时同步改观察目标，避免继续盯着旧节点。
  const prefetchEl = (node) => {
    const next = node || null
    if (next === el) return
    if (observer && el) observer.unobserve(el)
    clearTimeout(timer)
    el = next
    if (observer && el) observer.observe(el)
  }

  onMounted(() => {
    if (!el || typeof IntersectionObserver === 'undefined') return
    observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) {
            clearTimeout(timer)
            continue
          }
          clearTimeout(timer)
          timer = window.setTimeout(() => {
            if (deactivated || !observer || !el || !el.isConnected) return
            // 到点再取当前番号：节点/数据复用后也能预热正确的一部
            const num = resolveNumber()
            if (!num) return
            warmDetail(num, resolveMid()).catch(() => {})
            observer.unobserve(el)
          }, DWELL_MS)
        }
      },
      { rootMargin: '0px', threshold: 0.6 },
    )
    observer.observe(el)
  })

  // KeepAlive 切走时组件不卸载，但元素已离屏；清掉挂起定时器避免后台误触发
  onDeactivated(() => {
    deactivated = true
    clearTimeout(timer)
  })
  onActivated(() => {
    deactivated = false
  })

  onBeforeUnmount(() => {
    clearTimeout(timer)
    if (observer) {
      observer.disconnect()
      observer = null
    }
    el = null
  })

  return { prefetchEl }
}
