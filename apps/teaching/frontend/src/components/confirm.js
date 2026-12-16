/**
 * 应用内确认弹窗的命令式调用。
 *
 * ConfirmDialog 本身是声明式组件（v-model + @confirm），在需要
 * 「先确认再继续」的流程里写起来很啰嗦。这里包一层 Promise：
 *
 *   const ok = await confirmDialog({ title: '退出登录', message: '…', danger: true })
 *   if (!ok) return
 *
 * 弹窗宿主是 ConfirmHost.vue，挂在 App.vue 根部。
 */
import { reactive } from 'vue'

export const confirmState = reactive({
  open: false,
  title: '确认',
  message: '',
  detail: '',
  okText: '确定',
  cancelText: '取消',
  danger: false,
  resolve: null,
})

/**
 * 打开确认框，返回 Promise<boolean>。
 * 用户在弹窗未关时再次调用，会先以 false 结束上一次等待。
 */
export function confirmDialog(opts = {}) {
  if (confirmState.resolve) {
    const prev = confirmState.resolve
    confirmState.resolve = null
    prev(false)
  }
  confirmState.title = opts.title || '确认'
  confirmState.message = opts.message || ''
  confirmState.detail = opts.detail || ''
  confirmState.okText = opts.okText || '确定'
  confirmState.cancelText = opts.cancelText || '取消'
  confirmState.danger = !!opts.danger
  confirmState.open = true

  return new Promise((resolve) => {
    confirmState.resolve = resolve
  })
}

/** 结算当前等待（确认 / 取消 / 关闭都走这里，幂等） */
export function settleConfirm(ok) {
  const r = confirmState.resolve
  confirmState.resolve = null
  confirmState.open = false
  if (r) r(!!ok)
}
