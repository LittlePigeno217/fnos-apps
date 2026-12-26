import { reactive } from 'vue'
import { pageVisible } from './riskPolicy.js'

export const riskState = reactive({ mode: 'conservative', blocked: false, left_sec: 0,
  until_text: '', reason: '', reason_text: '', scope: 'site', queue_len: 0, warmup: {}, quota: {}, alerts: [] })
/** FE-17：每次以完整默认态替换再叠加本次预算，避免上一次的 reason/scope 等残留。 */
const RISK_DEFAULTS = {
  blocked: false,
  left_sec: 0,
  until_text: '',
  reason: '',
  reason_text: '',
  scope: 'site',
  queue_len: 0,
  warmup: {},
  quota: {},
  alerts: [],
}
let expiryTimer = null
export function updateRisk(budget) {
  if (!budget) return
  clearTimeout(expiryTimer)
  const next = { ...RISK_DEFAULTS, scope: 'site' }
  for (const [key, value] of Object.entries(budget)) {
    if (key !== 'mode' && value !== undefined) next[key] = value
  }
  if (!Array.isArray(next.alerts)) next.alerts = []
  if (!next.warmup || typeof next.warmup !== 'object') next.warmup = {}
  if (!next.quota || typeof next.quota !== 'object') next.quota = {}
  Object.assign(riskState, next)
  if (budget.left_sec > 0) {
    const deadline = Date.now() + budget.left_sec * 1000
    const tick = () => {
      riskState.left_sec = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
      if (!riskState.left_sec) {
        // 到期只解除本地提示；后台预算器仍是唯一放行者，不自动重试。
        riskState.blocked = false
        if (riskState.scope !== 'site' || ['serial_busy', 'warmup', 'prefetch_disabled'].includes(riskState.reason)) {
          riskState.reason = ''
          riskState.reason_text = ''
        }
      } else {
        expiryTimer = setTimeout(tick, 1000)
        expiryTimer.unref?.()
      }
    }
    expiryTimer = setTimeout(tick, 1000)
    expiryTimer.unref?.()
  }
}
export function riskMessage() {
  if (riskState.blocked) return `${riskState.reason_text || 'JavDB 请求暂缓'}。${riskState.until_text ? `预计 ${riskState.until_text} 恢复；` : ''}期间优先展示本地缓存。`
  if (riskState.queue_len) return `请求已加入队列，当前有 ${riskState.queue_len} 个请求等待。`
  if (riskState.scope !== 'site' || ['serial_busy', 'warmup', 'prefetch_disabled'].includes(riskState.reason)) return riskState.reason_text
  return ''
}
export function requireVisible() {
  if (!pageVisible()) throw new Error('页面已暂停，请回到页面后手动操作')
}
