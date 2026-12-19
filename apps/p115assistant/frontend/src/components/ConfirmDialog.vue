<template>
  <div id="uiDialog" class="qr-overlay" :hidden="!phraseDialog.visible" @click.self="closePhraseDialog(false)" @keydown="onKeydown">
    <div
      class="qr-card ui-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="uiDialogTitle"
      aria-describedby="uiDialogDesc"
    >
      <h3 id="uiDialogTitle">{{ phraseDialog.title }}</h3>
      <p id="uiDialogDesc" class="ui-dialog-desc">{{ phraseDialog.desc }}</p>
      <div
        id="uiDialogPreview"
        :hidden="phraseDialog.previewState === 'none'"
        style="margin:var(--sp-2) 0;padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--surface);font-size:12px;max-height:180px;overflow:auto"
      >
        <template v-if="phraseDialog.previewState === 'loading'">
          <div class="muted">正在读取目录内容…</div>
        </template>
        <template v-else-if="phraseDialog.previewState === 'error'">
          <div class="err" style="margin:0">目录内容加载失败：{{ phraseDialog.preview && phraseDialog.preview.error }}。为避免误删，已禁止删除，请关闭后重试。</div>
        </template>
        <template v-else-if="phraseDialog.previewState === 'ok' && phraseDialog.preview">
          <div style="margin-bottom:4px">
            <b>共 {{ phraseDialog.preview.total }} 项</b>：{{ phraseDialog.preview.fileCount }} 个文件 · {{ phraseDialog.preview.dirCount }} 个子目录 · {{ phraseDialog.preview.sizeText }}
          </div>
          <div
            v-for="(row, idx) in phraseDialog.preview.rows"
            :key="idx"
            style="display:flex;gap:6px;align-items:baseline;padding:1px 0"
          >
            <span class="muted" style="flex:none">{{ row.isDir ? '目录' : '文件' }}</span>
            <span
              style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
              :title="row.name"
            >{{ row.name }}</span>
            <span class="muted" style="flex:none">{{ row.size }}</span>
          </div>
          <div v-if="phraseDialog.preview.isEmpty" class="muted">目录为空</div>
          <div v-if="phraseDialog.preview.more > 0" class="muted" style="margin-top:4px">还有 {{ phraseDialog.preview.more }} 项未显示</div>
          <div v-if="phraseDialog.preview.dirWarn > 0" class="warn" style="margin:4px 0 0">含 {{ phraseDialog.preview.dirWarn }} 个子目录，删除会一并删除</div>
        </template>
      </div>
      <label
        id="uiDialogLabel"
        class="muted"
        for="uiDialogInput"
        :hidden="!phraseDialog.needPhrase"
        style="font-size:12px"
      >请输入确认口令</label>
      <input
        id="uiDialogInput"
        :value="phraseDialog.input"
        class="input"
        :hidden="!phraseDialog.needPhrase"
        style="width:100%;margin-top:var(--sp-2)"
        autocomplete="off"
        @input="onInput"
        @keydown.enter.prevent="submitPhraseDialog"
      />
      <p id="uiDialogHint" class="err" :hidden="!phraseDialog.hint">{{ phraseDialog.hint }}</p>
      <div class="ui-dialog-actions">
        <button id="uiDialogCancel" class="btn" :hidden="phraseDialog.hideCancel" @click="closePhraseDialog(false)">取消</button>
        <button id="uiDialogOk" class="btn btn-danger" :disabled="phraseDialog.disabled" @click="submitPhraseDialog">{{ phraseDialog.okText }}</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { watch, nextTick } from 'vue'
import {
  phraseDialog,
  closePhraseDialog,
  submitPhraseDialog,
  syncPhraseState,
} from '../composables/useDialog'

function onInput(ev) {
  phraseDialog.input = ev.target.value
  syncPhraseState()
}

function onKeydown(ev) {
  if (!phraseDialog.visible) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closePhraseDialog(false)
    return
  }
  if (ev.key !== 'Tab') return
  const box = document.getElementById('uiDialog')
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
  () => phraseDialog.visible,
  (v) => {
    if (!v) return
    nextTick(() => {
      const cancel = document.getElementById('uiDialogCancel')
      const ok = document.getElementById('uiDialogOk')
      if (cancel && !cancel.hidden) cancel.focus()
      else if (ok) ok.focus()
    })
  }
)
</script>
