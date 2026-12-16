import { ref, computed, onScopeDispose } from 'vue'

/**
 * 所有仍挂载中的面板的「是否有未保存改动」getter。
 * 面板卸载（含被返回栈弹出、整个设置页关闭）时自动注销，
 * 避免离开后残留的脏状态阻塞下次关闭。
 */
const dirtyGetters = new Set()

/** 是否还有面板存在未保存改动（设置页关闭前用它决定要不要二次确认） */
export function hasDirtyPanels() {
  for (const getter of dirtyGetters) {
    try {
      if (getter()) return true
    } catch {
      // 单个 getter 异常不影响整体判断
    }
  }
  return false
}

/**
 * 表单「是否有未保存改动」检测。
 *
 * 用法：
 *   const { dirty, markSaved } = useDirty(() => form.value)
 *   // load() 成功后：markSaved()  → 记下基线
 *   // save() 成功后：markSaved()  → 重设基线
 *   // 模板：:class="{ 'dirty-dock': dirty }"  → 有改动时保存条悬浮固定底部
 *
 * 用 JSON 深比较，覆盖对象/数组（BT 源、刮削源顺序也算改动）。
 * 快照失败（循环引用等）时保守返回 false，不影响保存功能。
 */
export function useDirty(snapshot) {
  const baseline = ref(null)
  const markSaved = () => {
    try {
      baseline.value = JSON.stringify(snapshot())
    } catch {
      baseline.value = null
    }
  }
  const dirty = computed(() => {
    if (baseline.value === null) return false
    try {
      return JSON.stringify(snapshot()) !== baseline.value
    } catch {
      return false
    }
  })

  // 注册到全局脏状态表，供设置页关闭前判断；markSaved 后 dirty 变 false，
  // 这里读的就是同一个 computed，所以保存成功后再关闭不会弹确认。
  const getter = () => dirty.value
  dirtyGetters.add(getter)
  onScopeDispose(() => dirtyGetters.delete(getter))

  return { dirty, markSaved }
}
