/**
 * 栏目滚动位置记忆 — 照抄原插件 `frontend/src/composables/sectionScroll.ts`。
 *
 * 为什么需要：`KeepAlive` 只是保留组件实例与数据，**滚动容器的 `scrollTop`
 * 会随着 DOM 被移出文档而丢失**。所以切走前必须记下来，切回来再还回去。
 *
 * 滚动层判定（原插件踩过一遍的坑，不要自创第二套）：
 *   1. 从挂载点往上找最近一个 `overflow-y: auto|scroll` 的祖先；
 *   2. 但它**未必真的能滚**（`scrollHeight > clientHeight` 才算），
 *      宿主没给限高时真正滚的是整页 —— 两种布局都要支持；
 *   3. 被浏览器夹小的 `scrollTop` 用逐帧重试补上（内容高度这一刻可能还没铺满）。
 */

/** 往上找最近一个「自己滚」的祖先；`overflow: hidden` 的中间层跳过。 */
export function findScroller(start) {
  let el = start
  while (el && el !== document.body && el !== document.documentElement) {
    const oy = window.getComputedStyle(el).overflowY
    if (oy === 'auto' || oy === 'scroll' || oy === 'overlay') return el
    el = el.parentElement
  }
  return null
}

/** 此刻真正在滚的那一层：候选容器真的能滚就用它，否则用整页。 */
export function activeScrollTarget(scroller) {
  const winTop = window.scrollY || document.documentElement.scrollTop || 0
  if (scroller && scroller.scrollHeight - scroller.clientHeight > 1) {
    if (scroller.scrollTop > 0 || winTop <= 0) {
      return { el: scroller, top: scroller.scrollTop }
    }
  }
  return { el: window, top: winTop }
}

/** 栏目 key → 上次离开时的位置（模块级：视图卸载后仍保留）。 */
const saved = new Map()

export function saveSectionScroll(key, start) {
  const name = String(key || '')
  if (!name) return
  const { top } = activeScrollTarget(findScroller(start))
  if (top > 0) saved.set(name, top)
  else saved.delete(name)
}

/**
 * 还原滚动位置。内容高度这一刻可能还没铺满（图片与补图之后才长高），
 * 被夹小的 scrollTop 用逐帧重试补上，最多 4 帧，不会无限打转。
 */
export function restoreSectionScroll(key, start, frames = 4) {
  const name = String(key || '')
  const target = saved.get(name)
  if (!target || target <= 0) return

  const apply = (left) => {
    const { el } = activeScrollTarget(findScroller(start))
    if (el === window) window.scrollTo(0, target)
    else el.scrollTop = target
    const now = el === window ? window.scrollY : el.scrollTop
    if (Math.abs(now - target) > 2 && left > 1) {
      window.requestAnimationFrame(() => apply(left - 1))
    }
  }
  window.requestAnimationFrame(() => apply(frames))
}

export function forgetSectionScroll(key) {
  saved.delete(String(key || ''))
}
