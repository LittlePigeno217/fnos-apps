<template>
  <div
    id="dupDetailDialog"
    class="qr-overlay"
    :hidden="!dup.dialogGroup"
    :inert="dup.dialogInert"
    @pointerdown="onPointerDown"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
    @click="onOverlayClick"
    @keydown="onKeydown"
  >
    <div
      class="qr-card ui-dialog dup-detail-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="dupDetailTitle"
      aria-describedby="dupDetailMetric"
    >
      <h3 id="dupDetailTitle">{{ dupDialogData ? dupDialogData.title : '重复文件' }}</h3>
      <p id="dupDetailMetric" class="ui-dialog-desc">{{ dupDialogData ? dupDialogData.metric : '' }}</p>
      <div id="dupDetailRows" class="dup-dialog-list">
        <DupFileRow
          v-for="row in dupDialogData ? dupDialogData.rows : []"
          :key="row.file.path"
          :file="row.file"
          :result="row.result"
          :group-key="dup.dialogGroup"
        />
      </div>
      <div class="ui-dialog-actions">
        <button id="dupBatchBtn" type="button" class="btn btn-sm" @click="openDupBatchDialog">批量整理</button>
        <button id="dupDetailClose" type="button" class="btn" @click="closeDupGroupDialog(true)">关闭</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { watch, nextTick } from 'vue'
import DupFileRow from './DupFileRow.vue'
import { dup, dupDialogData, dupGroups, closeDupGroupDialog, openDupBatchDialog } from '../../composables/useDup'

let backdropPress = null

function onPointerDown(ev) {
  backdropPress = ev.target === ev.currentTarget
}
function onPointerUp(ev) {
  if (backdropPress !== null) backdropPress = backdropPress && ev.target === ev.currentTarget
}
function onPointerCancel() {
  backdropPress = null
}
function onOverlayClick(ev) {
  const outside = ev.target === ev.currentTarget && backdropPress !== false
  backdropPress = null
  if (outside && !dup.dialogInert) closeDupGroupDialog(true)
}

function onKeydown(ev) {
  if (!dup.dialogGroup || dup.dialogInert) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeDupGroupDialog(true)
    return
  }
  if (ev.key !== 'Tab') return
  const overlay = document.getElementById('dupDetailDialog')
  if (!overlay) return
  const buttons = overlay.querySelectorAll('button:not([disabled]):not([hidden])')
  if (!buttons.length) return
  const first = buttons[0]
  const last = buttons[buttons.length - 1]
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault()
    last.focus()
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault()
    first.focus()
  }
}

watch(
  () => dup.dialogGroup,
  (key) => {
    if (!key) return
    nextTick(() => {
      const btn = document.getElementById('dupDetailClose')
      if (btn) btn.focus()
    })
  }
)

watch(
  () => dupGroups.value,
  (groups) => {
    if (dup.dialogGroup !== null && !groups.some((g) => g.groupKey === dup.dialogGroup)) {
      closeDupGroupDialog(false)
    }
  }
)
</script>
