/**
 * 全站吸顶兜底指令 v-sticky-fallback。
 *
 * 背景：部分 fnOS 手机 WebView 的高度链异常，真实滚动落在 body/文档层，
 * `position: sticky` 找不到正确滚动容器而失效。原生 sticky 正常的浏览器里
 * 本指令不接管（元素已钉在钉点，不触发 transform），零副作用。
 *
 * 做法：用 transform 把「已滚过钉点」的吸顶元素视觉平移回钉点，
 * 元素仍留在原文档流中——不插入占位、不改 flex/grid 布局、不改横向对齐。
 * 支持 top / bottom 两类吸顶，滚动监听器用 capture 捕获任意后代的滚动，
 * 并辅以低频轮询覆盖外层 iframe 滚动（不触发内层 scroll 事件的场景）。
 */
const registry = new Set()
let started = false
let pollTimer = null

function num(value) {
  const n = parseFloat(value)
  return Number.isFinite(n) ? n : 0
}

function viewport(root) {
  if (!root || root === document.scrollingElement || root === document.documentElement || root === document.body) {
    return { top: 0, bottom: window.innerHeight }
  }
  const r = root.getBoundingClientRect()
  return { top: r.top, bottom: r.bottom }
}

function scrollRootOf(el) {
  let p = el.parentElement
  while (p && p !== document.documentElement) {
    const cs = getComputedStyle(p)
    if (/(auto|scroll)/.test(cs.overflowY) && p.scrollHeight > p.clientHeight + 2) return p
    p = p.parentElement
  }
  return document.scrollingElement || document.documentElement
}

function makeState(el) {
  return { el, root: null, lastRootCheck: 0, active: false, dy: 0, origTransform: '', origPosition: '' }
}

function detach(state) {
  const { el } = state
  if (state.active) {
    el.style.transform = state.origTransform
    if (state.origPosition === '') el.style.removeProperty('position')
    else el.style.position = state.origPosition
    el.removeAttribute('data-sticky-fallback')
  }
  state.active = false
  state.dy = 0
}

function applyTransform(state, dy) {
  const { el } = state
  if (!state.active) {
    state.origTransform = el.style.transform || ''
    const cs = getComputedStyle(el)
    state.origPosition = el.style.position || ''
    if (cs.position === 'static') el.style.position = 'relative'
    el.setAttribute('data-sticky-fallback', '1')
    state.active = true
  }
  state.dy = dy
  el.style.transform = Math.abs(dy) < 0.5
    ? state.origTransform
    : `${state.origTransform ? state.origTransform + ' ' : ''}translateY(${Math.round(dy * 10) / 10}px)`
}

function tickState(state, now) {
  const { el } = state
  if (!el.isConnected) return
  // 滚动根周期性重查：面板/弹窗切换会改变最近的可滚动祖先
  if (!state.root || now - state.lastRootCheck > 400) {
    state.root = scrollRootOf(el)
    state.lastRootCheck = now
  }
  const root = state.root
  const cs = getComputedStyle(el)
  // 只有仍带 sticky 定位（或被本指令接管）的元素才参与；[data-savebar] 未 dirty 时 position=static
  if (cs.position !== 'sticky' && !(state.active && (cs.position === 'relative' || cs.position === 'sticky'))) {
    if (state.active) detach(state)
    return
  }
  const parent = el.parentElement
  if (!parent) return
  const vp = viewport(root)
  const par = parent.getBoundingClientRect()
  const rect = el.getBoundingClientRect()
  const naturalTop = rect.top - state.dy
  const naturalBottom = rect.bottom - state.dy

  const bottomMode = cs.top === 'auto' && cs.bottom !== 'auto'
  let dy = 0
  if (bottomMode) {
    const pinBottom = vp.bottom - num(cs.bottom)
    const shouldPin = naturalBottom > pinBottom + 4 && par.top < pinBottom - 2
    if (shouldPin) dy = pinBottom - naturalBottom
  } else {
    const pinTop = vp.top + num(cs.top)
    const shouldPin = naturalTop < pinTop - 4 && par.bottom > pinTop + 2
    if (shouldPin) dy = pinTop - naturalTop
  }
  if (Math.abs(dy) > 0.5) applyTransform(state, dy)
  else if (state.active) detach(state)
}

function tick() {
  if (!registry.size) return
  const now = Date.now()
  for (const state of registry) tickState(state, now)
}

function start() {
  if (started) return
  started = true
  // scroll 不冒泡但会被祖先捕获，capture=true 可覆盖内层面板的滚动
  window.addEventListener('scroll', tick, true)
  window.addEventListener('resize', tick, true)
  window.addEventListener('orientationchange', tick, true)
  pollTimer = window.setInterval(() => {
    if (registry.size) tick()
  }, 350)
}

export const stickyFallback = {
  mounted(el) {
    registry.add(makeState(el))
    start()
    requestAnimationFrame(tick)
  },
  updated() {
    requestAnimationFrame(tick)
  },
  unmounted(el) {
    for (const state of registry) {
      if (state.el === el) {
        detach(state)
        registry.delete(state)
      }
    }
  },
}

export function installStickyFallback(app) {
  app.directive('sticky-fallback', stickyFallback)
}

export function stopStickyFallback() {
  if (!started) return
  started = false
  window.removeEventListener('scroll', tick, true)
  window.removeEventListener('resize', tick, true)
  window.removeEventListener('orientationchange', tick, true)
  if (pollTimer) window.clearInterval(pollTimer)
  pollTimer = null
  for (const state of registry) detach(state)
  registry.clear()
}
