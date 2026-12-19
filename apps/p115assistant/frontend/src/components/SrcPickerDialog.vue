<template>
  <div id="srcOverlay" class="qr-overlay" :hidden="!srcPicker.visible" @keydown="onKeydown">
    <div class="qr-card" role="dialog" aria-modal="true" aria-label="选择本地目录" style="text-align:left">
      <button class="qr-close" aria-label="关闭" @click="closeSrcPicker">✕</button>
      <h3 style="text-align:center">选择本地目录</h3>
      <div class="termline" style="margin:0 0 10px">
        <span class="term-prompt">❯</span>
        <span id="srcCrumb" class="term-path">{{ srcPicker.crumb }}</span>
        <span class="grow" style="flex:1"></span>
        <button id="srcUpBtn" class="btn btn-sm" :disabled="srcPicker.upDisabled" @click="srcGoUp">上级</button>
      </div>
      <div class="table-wrap" style="max-height:280px;overflow-y:auto">
        <table id="srcTable" :hidden="!srcPicker.tableVisible">
          <thead><tr><th>目录</th></tr></thead>
          <tbody>
            <tr
              v-for="(it, idx) in srcPicker.items"
              :key="idx"
              style="cursor:pointer"
              tabindex="0"
              role="button"
              @click="srcClick(it)"
              @keydown.enter.prevent="srcClick(it)"
              @keydown.space.prevent="srcClick(it)"
            >
              <td>
                <span class="glyph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>
                <span class="name">{{ it.name }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p id="srcEmpty" class="empty-state" :hidden="!srcPicker.emptyVisible">{{ srcPicker.emptyText }}</p>
      <div class="qr-foot" style="justify-content:space-between">
        <span id="srcSel" class="muted">{{ srcPicker.selText }}</span>
        <span style="display:flex;gap:var(--sp-2)">
          <button class="btn" @click="closeSrcPicker">取消</button>
          <button id="srcConfirmBtn" class="btn primary" :disabled="srcPicker.confirmDisabled" @click="srcConfirm">确定选择</button>
        </span>
      </div>
    </div>
  </div>
</template>

<script setup>
import {
  srcPicker,
  closeSrcPicker,
  srcClick,
  srcGoUp,
  srcConfirm,
} from '../composables/usePickers'


function onKeydown(ev) {
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeSrcPicker()
  }
}
</script>
