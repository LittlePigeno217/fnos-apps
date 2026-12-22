/**
 * 媒体库入库状态：批量请求 + 模块级缓存。
 *
 * 设计：
 *   - 所有列表组件共用同一份模块级缓存，切页/翻页不重复请求；
 *   - 多个徽标同帧挂载时自动合并成一次批量请求（不阻塞首屏渲染）；
 *   - statusFor(number) 只读缓存，没拿到状态返回 null（徽标不显示、不占位）。
 */
import { reactive, ref } from 'vue'
import { api } from '../api'

const CAMERA_PREFIXES = new Set([
  'IMG', 'VID', 'VIDEO', 'DSC', 'DSCF', 'DSCN', 'MOV', 'MVI', 'PIC',
  'PHOTO', 'GOPR', 'GH', 'GP', 'DJI', 'PXL', 'SAM', 'SCREEN', 'SHOT',
  'REC', 'CAP', 'CLIP', 'FILE', 'OUTPUT', 'EXPORT', 'DOWNLOAD',
])

function extractCode(input) {
  const s = String(input || '').toUpperCase()
  if (!s) return ''
  let m = s.match(/FC2[-_\s]?(?:PPV)?[-_\s]?(\d{5,7})/)
  if (m) return `FC2-PPV-${m[1]}`
  m = s.match(/\b([A-Z]{2,6})[-_](\d{2,5})\b/)
  if (m && !CAMERA_PREFIXES.has(m[1])) return `${m[1]}-${m[2]}`
  m = s.match(/\b([A-Z]{2,6})(\d{2,5})\b/)
  if (m && !CAMERA_PREFIXES.has(m[1])) return `${m[1]}-${m[2]}`
  m = s.match(/\b(\d{6})[_\-](\d{2,3})\b/)
  if (m) return `${m[1]}_${m[2]}`
  return ''
}

// 与后端归一化逻辑保持同一口径。
export function normalizeNumber(value) {
  const raw = String(value ?? '').trim()
  if (!raw) return ''
  const up = raw.toUpperCase()
  let code = extractCode(up)
  if (!code) code = extractCode(up.replace(/[\s._]+/g, '-'))
  if (!code) {
    const cleaned = up.replace(/[\[\]（）()【】{}]/g, ' ').replace(/[\s._]+/g, '-')
    code = extractCode(cleaned)
  }
  return (code || up).replace(/[^A-Z0-9]/g, '')
}

const statusMap = reactive({})
const inflight = new Set()
const queue = new Set()
let flushTimer = 0
let flushing = false
/** 缓存失效版本号：清空重取后 +1，海报徽标监听它重新登记番号 */
export const statusEpoch = ref(0)

const libraryConfig = ref(null)
let configPromise = null

/**
 * 把当前页可见番号登记进批量队列。
 * 同一 key 已在缓存或请求中则跳过，不产生重复请求。
 * force=true 时忽略本地缓存重新向后端要一次（后端缓存优先，开销小），
 * 用于切回列表页 / 详情页打开时刷新入库状态。
 */
export function ensureNumbers(numbers, force = false) {
  const list = Array.isArray(numbers) ? numbers : [numbers]
  let added = false
  for (const n of list) {
    const raw = String(n ?? '').trim()
    if (!raw) continue
    const key = normalizeNumber(raw)
    if (!key || inflight.has(key)) continue
    if (!force && key in statusMap) continue
    inflight.add(key)
    queue.add(raw)
    added = true
  }
  if (added && !flushTimer) {
    flushTimer = setTimeout(() => {
      flushTimer = 0
      flushQueue()
    }, 0)
  }
}

async function flushQueue() {
  if (flushing || !queue.size) return
  flushing = true
  const raws = [...queue]
  queue.clear()
  try {
    // 单次最多 200 个，超出拆批
    for (let i = 0; i < raws.length; i += 200) {
      const chunk = raws.slice(i, i + 200)
      try {
        const d = await api.libraryStatus(chunk)
        const statuses = d?.statuses || {}
        for (const raw of chunk) {
          const key = normalizeNumber(raw)
          if (!key) continue
          const st = statuses[key] || statuses[raw] || null
          if (st) statusMap[key] = st
          else {
            statusMap[key] = {
              in_library: false,
              provider: '',
              item_id: '',
              poster_url: '',
              path: '',
              matched_by: '',
              title: '',
              updated_at: '',
              open_url: '',
            }
          }
          inflight.delete(key)
        }
      } catch {
        // 失败不写缓存，释放 in-flight 允许下次挂载再试
        for (const raw of chunk) {
          const key = normalizeNumber(raw)
          if (key) inflight.delete(key)
        }
      }
    }
  } finally {
    flushing = false
    if (queue.size) {
      flushTimer = setTimeout(() => {
        flushTimer = 0
        flushQueue()
      }, 0)
    }
  }
}

/** 按番号取缓存状态；未请求过或未入库返回 null / 状态对象（由调用方判断 in_library）。 */
export function statusFor(number) {
  const key = normalizeNumber(number)
  if (!key) return null
  return statusMap[key] || null
}

/** 按番号取媒体库里的片名（已入库时有中文名，未入库返回空）。供海报标题优先显示。 */
export function titleFor(number) {
  const st = statusFor(number)
  return st ? String(st.title || '').trim() : ''
}

/** 强制刷新单个番号状态（详情页 / 手动关联后使用）。 */
export async function refreshStatus(number, refresh = true) {
  const raw = String(number ?? '').trim()
  const key = normalizeNumber(raw)
  if (!key) return null
  // 该番号已在批量队列/请求中时直接让那次请求落缓存，避免同一番号并发两次
  if (inflight.has(key)) return statusMap[key] || null
  try {
    const d = await api.libraryStatus([raw], refresh)
    const statuses = d?.statuses || {}
    const st = statuses[key] || null
    if (st) statusMap[key] = st
    return st
  } catch {
    return null
  }
}

/** 手动关联 / 取消关联成功后直接更新缓存。 */
export function setStatus(number, status) {
  const key = normalizeNumber(number)
  if (!key || !status) return
  statusMap[key] = status
}

/**
 * 清空入库状态与配置缓存（设置页保存媒体库配置后调用）。
 * 已挂载的海报徽标监听 statusEpoch，清空后会自动重新拉一遍。
 */
export function invalidateLibraryBadges() {
  for (const k of Object.keys(statusMap)) delete statusMap[k]
  libraryConfig.value = null
  configPromise = null
  statusEpoch.value += 1
}

/** 读取媒体库配置（含 use_emby_poster），全局只拉一次。 */
export async function loadLibraryConfig(force = false) {
  if (!force && libraryConfig.value) return libraryConfig.value
  if (!force && configPromise) return configPromise
  configPromise = api
    .libraryConfig()
    .then((d) => {
      libraryConfig.value = d?.conf || d || null
      return libraryConfig.value
    })
    .catch(() => {
      if (!libraryConfig.value) libraryConfig.value = null
      return libraryConfig.value
    })
    .finally(() => {
      configPromise = null
    })
  return configPromise
}

export function useLibraryBadges() {
  return {
    statusFor,
    titleFor,
    ensureNumbers,
    refreshStatus,
    setStatus,
    invalidate: invalidateLibraryBadges,
    epoch: statusEpoch,
    config: libraryConfig,
    loadConfig: loadLibraryConfig,
  }
}

export const LIB_PROVIDER_LABELS = {
  emby: 'Emby',
  folder: '网盘媒体库',
  fnos: '飞牛影视',
}
