/**
 * 海报「已订阅」状态：模块级缓存，一次拉 /subs 后所有海报共用。
 *
 * 订阅本身按 keyword（番号）记，订阅快照命中影片的番号也算已订阅。
 */
import { reactive, ref } from 'vue'
import { api } from '../api'
import { normalizeNumber } from './useLibraryBadges'

const subMap = reactive({})
const loaded = ref(false)
let inflight = null
let seq = 0

/**
 * 拉一次订阅列表（成功一次后缓存；强制刷新传 true）。
 * 订阅/取消订阅后调用方要传 true，否则其它页海报角标会一直停在旧状态。
 */
export function ensureSubBadges(force = false) {
  if (loaded.value && !force) return Promise.resolve()
  if (inflight && !force) return inflight
  const token = ++seq
  const p = (async () => {
    try {
      const d = await api.listSubs()
      if (token !== seq) return
      const subs = Array.isArray(d?.subs) ? d.subs : Array.isArray(d) ? d : []
      for (const k of Object.keys(subMap)) delete subMap[k]
      for (const s of subs) {
        const kw = String(s?.keyword || '').trim()
        if (!kw) continue
        const info = {
          keyword: kw,
          downloaded: !!s.downloaded,
          in_library: !!s.in_library,
        }
        const key = normalizeNumber(kw)
        if (key) subMap[key] = info
        for (const it of s?.items || []) {
          const n = String(it?.number || '').trim()
          if (!n) continue
          const k2 = normalizeNumber(n)
          if (k2) {
            subMap[k2] = it.in_library ? { ...info, in_library: true } : info
          }
        }
      }
      loaded.value = true
    } catch {
      /* 拉不到就不显示订阅角标，不影响海报 */
    } finally {
      if (inflight === p) inflight = null
    }
  })()
  inflight = p
  return p
}

export function subFor(number) {
  const key = normalizeNumber(number)
  return key ? subMap[key] || null : null
}
