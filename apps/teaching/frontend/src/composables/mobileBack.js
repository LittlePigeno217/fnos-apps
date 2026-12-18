/**
 * 手机系统返回键：给弹层/下钻页面让路。
 *
 * 单页应用只有一个 URL，系统返回原本只会改栏目 hash：详情/设置浮层打开时按返回，
 * 浮层没关掉、底层栏目却先跳走了，甚至有未保存改动被静默丢弃。
 *
 * 做法：弹层打开时往 history 压一条同 URL 记录；系统返回时先关栈顶弹层，
 * 弹层自己关闭时再把这条多余记录退掉。这样"返回"永远是逐层回退，不会越级。
 */
import { watch } from 'vue'

const layers = []
let seq = 0

/**
 * 压一层。close 是系统返回时的回调（如关闭详情、走设置页的关闭确认）。
 * 返回 id，关闭弹层时传给 popBackLayer 抵消历史记录。
 */
export function pushBackLayer(close) {
  const id = `teaching-layer-${++seq}`
  layers.push({ id, close })
  history.pushState({ teachingBackLayer: id }, '', location.href)
  return id
}

/** 弹层由页面按钮/遮罩关闭时调用：退掉压进去的那条历史记录。 */
export function popBackLayer(id) {
  const i = layers.findIndex((l) => l.id === id)
  if (i < 0) return
  layers.splice(i, 1)
  if (history.state?.teachingBackLayer === id) history.back()
}

/**
 * 把页面内的弹层开关（ref<boolean>）接入系统返回层：
 * - 打开时压一层，系统返回先关弹层（默认把 ref 置 false，也可传 onBack 自定义）；
 * - 弹层由页面按钮/遮罩关闭时退掉那条历史记录。
 */
export function useBackLayer(openRef, onBack) {
  let layerId = null
  watch(openRef, (open) => {
    if (open && !layerId) {
      layerId = pushBackLayer(() => {
        layerId = null
        if (onBack) onBack()
        else openRef.value = false
      })
    } else if (!open && layerId) {
      const id = layerId
      layerId = null
      popBackLayer(id)
    }
  })
}

/**
 * 交给 App.vue 的 popstate 统一入口。
 * 有弹层时优先关最上层；没有弹层才把返回当作切换栏目。
 */
export function handleBackNavigation(tabBack) {
  const top = layers[layers.length - 1]
  const stateId = history.state?.teachingBackLayer || ''
  if (top && stateId !== top.id) {
    layers.pop()
    top.close()
    return
  }
  // 前进回到已关闭的弹层记录：忽略，别把幽灵弹层重开
  if (stateId) return
  tabBack()
}
