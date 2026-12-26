/** 纯函数门控，供组件与 Node 验收共用。 */
export const CLICK_GAP_MS = 1000
export const MIN_GAP_MS = 5000
export const DWELL_MS = 1200
export const SESSION_DAILY_CAP = 12
export const CONCURRENCY = 1

export function pageVisible(doc = globalThis.document) {
  return !doc || doc.visibilityState !== 'hidden'
}

export function canPrefetch(state, visible = pageVisible(), now = Date.now(), last = 0) {
  return visible && state.mode !== 'conservative' && !state.blocked && !state.warmup?.active
    && !state.queue_len && !state.in_flight && now - last >= MIN_GAP_MS
}

export function canAutoPage(state, visible, now, last) {
  return visible && state.mode !== 'conservative' && !pagingPaused(state) && now - last >= 3000
}

export function claimClick(clicks, key, now = Date.now(), gap = CLICK_GAP_MS) {
  if (clicks.has(key) && now - clicks.get(key) < gap) return false
  clicks.set(key, now)
  if (clicks.size > 200) clicks.delete(clicks.keys().next().value)
  return true
}

/** 用户翻页与自动翻页共用暂停条件，禁用原因直接展示在按钮上。 */
export function pagingPaused(state) {
  return !!(state.blocked || state.queue_len || state.warmup?.active || state.in_flight)
}
export function pagingPauseText(state) {
  if (state.blocked) return state.reason_text || '网站冷却中，请稍后再试'
  if (state.queue_len) return '请求正在排队，请稍后加载'
  if (state.warmup?.active) return '网站正在恢复，请稍后加载'
  if (state.in_flight) return '正在处理请求，请稍后加载'
  return ''
}
