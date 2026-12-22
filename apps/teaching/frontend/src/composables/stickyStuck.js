/**
 * 吸顶分类栏（FilterBar）滚动状态判定，发现页 / 广场共用。
 *
 * 口径：下滑过顶栏（scrollTop > 60）进入悬浮吸顶，回顶（scrollTop < 20）解除，
 * 中间区间沿用原状态，避免临界抖动。
 *
 * 切 Tab 回来时（KeepAlive）App 会恢复栏目滚动位置，但滚动容器不会自动触发
 * 方向变化足够大的事件，只同步滚动基准不重判会让 stuck 和实际位置对不上，
 * 体感就是「切回来分类栏不吸顶」。激活后要按当前 scrollTop 直接重判一次。
 */
export const STUCK_SCROLL_TOP = 60
export const UNSTUCK_SCROLL_TOP = 20

/** 按当前滚动位置给出目标吸顶状态；处于阈值之间时返回 null 表示沿用原状态 */
export function resolveStuckState(top) {
  if (top > STUCK_SCROLL_TOP) return true
  if (top < UNSTUCK_SCROLL_TOP) return false
  return null
}

/**
 * 切回视图后对齐吸顶状态与滚动基准。
 * App 在 nextTick 里调度滚动位置恢复，而恢复本身在下一帧 rAF 才落地，
 * 所以先同步判一次，再补一个 rAF 判一次，保证位置恢复后状态仍然一致。
 */
export function syncStuckOnActivate(el, stuckRef, setLastScrollTop) {
  const apply = () => {
    if (!el) return
    const top = el.scrollTop
    setLastScrollTop(top)
    const state = resolveStuckState(top)
    if (state !== null) stuckRef.value = state
  }
  apply()
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(apply)
}
