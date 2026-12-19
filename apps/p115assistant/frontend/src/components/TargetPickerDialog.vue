<template>
  <div id="targetOverlay" class="qr-overlay" :hidden="!targetPicker.visible" @keydown="onKeydown">
    <div class="qr-card" role="dialog" aria-modal="true" aria-label="选择 115 目录" style="text-align:left">
      <button class="qr-close" aria-label="关闭" @click="closeTargetPicker">✕</button>
      <h3 style="text-align:center">选择 115 目录</h3>
      <div class="termline" style="margin:0 0 10px">
        <span class="term-prompt">❯</span>
        <span id="targetCrumb" class="term-path">{{ targetPicker.crumb }}</span>
        <span class="grow" style="flex:1"></span>
        <button id="targetUpBtn" class="btn btn-sm" :disabled="targetPicker.upDisabled" @click="targetGoUp">上级</button>
      </div>
      <div class="table-wrap" style="max-height:280px;overflow-y:auto">
        <table id="targetTable" :hidden="!targetPicker.tableVisible">
          <thead><tr><th>目录</th></tr></thead>
          <tbody>
            <tr
              v-for="it in targetPicker.items"
              :key="String(it.cid)"
              style="cursor:pointer"
              tabindex="0"
              role="button"
              @click="targetDirClick(it)"
              @keydown.enter.prevent="targetDirClick(it)"
              @keydown.space.prevent="targetDirClick(it)"
            >
              <td>
                <span class="glyph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>
                <span class="name">{{ it.name }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p id="targetEmpty" class="empty-state" :hidden="!targetPicker.emptyVisible">{{ targetPicker.emptyText }}</p>
      <div class="qr-foot" style="justify-content:space-between">
        <span id="targetSel" class="muted">{{ targetPicker.selText }}</span>
        <span style="display:flex;gap:var(--sp-2)">
          <button class="btn" @click="closeTargetPicker">取消</button>
          <button id="targetConfirmBtn" class="btn primary" :disabled="targetPicker.confirmDisabled" @click="targetConfirm">确定选择</button>
        </span>
      </div>
    </div>
  </div>
</template>

<script setup>
import {
  targetPicker,
  closeTargetPicker,
  targetDirClick,
  targetGoUp,
  targetConfirm,
} from '../composables/usePickers'


function onKeydown(ev) {
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeTargetPicker()
  }
}
</script>
