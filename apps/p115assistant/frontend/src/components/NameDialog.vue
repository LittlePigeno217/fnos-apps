<template>
  <div id="nameDialog" class="qr-overlay" :hidden="!nameDialog.visible" @click.self="closeNameDialog(null)" @keydown="onKeydown">
    <div
      class="qr-card ui-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="nameDialogTitle"
      aria-describedby="nameDialogDesc"
    >
      <h3 id="nameDialogTitle">{{ nameDialog.title }}</h3>
      <p id="nameDialogDesc" class="ui-dialog-desc">{{ nameDialog.desc }}</p>
      <label id="nameDialogLabel" class="muted" for="nameDialogInput" style="font-size:12px">{{ nameDialog.label }}</label>
      <input
        id="nameDialogInput"
        :value="nameDialog.value"
        class="input"
        style="width:100%;margin-top:var(--sp-2)"
        autocomplete="off"
        maxlength="200"
        @input="nameDialog.value = $event.target.value"
        @keydown.enter.prevent="submit"
      />
      <p id="nameDialogHint" class="err" :hidden="!nameDialog.hint">{{ nameDialog.hint }}</p>
      <div class="ui-dialog-actions">
        <button id="nameDialogCancel" class="btn" @click="closeNameDialog(null)">取消</button>
        <button id="nameDialogOk" class="btn primary" @click="submit">{{ nameDialog.okText }}</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { watch, nextTick } from 'vue'
import { nameDialog, closeNameDialog, showNameError } from '../composables/useDialog'
import { validateDiskName } from '../utils/format'

function submit() {
  const checked = validateDiskName(nameDialog.value)
  if (!checked.ok) {
    showNameError(checked.msg)
    return
  }
  closeNameDialog(checked.value)
}

function onKeydown(ev) {
  if (!nameDialog.visible) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeNameDialog(null)
    return
  }
  if (ev.key !== 'Tab') return
  const box = document.getElementById('nameDialog')
  if (!box) return
  const items = box.querySelectorAll('button:not([hidden]), input:not([hidden])')
  if (!items.length) return
  const first = items[0]
  const last = items[items.length - 1]
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault()
    last.focus()
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault()
    first.focus()
  }
}

watch(
  () => nameDialog.visible,
  (v) => {
    if (!v) return
    nextTick(() => {
      const input = document.getElementById('nameDialogInput')
      if (input) {
        input.focus({ preventScroll: true })
        try {
          input.setSelectionRange(0, String(input.value).length)
        } catch (e) {}
      }
    })
  }
)
</script>
