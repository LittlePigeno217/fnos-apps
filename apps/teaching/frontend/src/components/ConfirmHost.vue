<script setup>
/**
 * 命令式确认弹窗的宿主：把 confirmState 绑到 ConfirmDialog 上。
 * 由 App.vue 根部挂载一次，业务代码用 confirmDialog() 调起。
 */
import ConfirmDialog from './ConfirmDialog.vue'
import { confirmState, settleConfirm } from './confirm'

function onVisible(v) {
  // 用户点取消 / 点遮罩 / 按 Esc 关掉：视为未确认
  if (!v && confirmState.open) settleConfirm(false)
}
</script>

<template>
  <ConfirmDialog
    :model-value="confirmState.open"
    :title="confirmState.title"
    :message="confirmState.message"
    :detail="confirmState.detail"
    :confirm-text="confirmState.okText"
    :cancel-text="confirmState.cancelText"
    :danger="confirmState.danger"
    @update:model-value="onVisible"
    @confirm="settleConfirm(true)"
  />
</template>
