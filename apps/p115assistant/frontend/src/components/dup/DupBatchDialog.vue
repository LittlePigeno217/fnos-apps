<template>
  <div id="dupBatchDialog" class="qr-overlay" :hidden="!dupBatch.visible" @keydown="onKeydown">
    <div class="qr-card ui-dialog dup-batch-dialog" role="dialog" aria-modal="true" aria-labelledby="dupBatchTitle">
      <h3 id="dupBatchTitle">批量整理</h3>
      <p id="dupBatchMetric" class="ui-dialog-desc">{{ dupBatchMetric }}</p>
      <label class="muted" for="dupBatchStrategy" style="font-size:12px">保留策略</label>
      <select id="dupBatchStrategy" class="input" :value="dupBatch.strategy" @change="onStrategyChange">
        <option v-for="it in dupBatchStrategies" :key="it[0]" :value="it[0]">{{ it[1] }}</option>
      </select>
      <div id="dupBatchRows" class="dup-dialog-list">
        <p v-if="dupBatch.resultLines" class="muted" style="padding:var(--sp-2) 0">{{ dupBatch.resultLines.join('\n') }}</p>
        <template v-else>
          <label v-for="row in dupBatchRows" :key="row.path" class="dup-member dup-file-row">
            <input
              type="checkbox"
              :data-dup-batch-path="row.path"
              :checked="row.checked"
              @change="onToggle(row.path, $event.target.checked)"
            />
            <span class="dup-path" :title="row.path">{{ row.path }}</span>
            <span class="muted dup-file-size">{{ row.size }}</span>
            <span class="muted">{{ row.variant }}</span>
            <span class="muted" style="font-size:12px">{{ row.reason }}</span>
          </label>
        </template>
      </div>
      <div class="dup-batch-scope">
        <label>
          <input
            type="radio"
            name="dupBatchScope"
            value="local"
            :checked="dupBatch.scope === 'local'"
            @change="onScopeChange('local')"
          />
          仅删本地（网盘文件保留）
        </label>
        <label id="dupBatchCloudLabel">
          <input
            type="radio"
            name="dupBatchScope"
            value="cloud"
            :disabled="!dupBatch.reverseOn"
            :checked="dupBatch.scope === 'cloud'"
            @change="onScopeChange('cloud')"
          />
          本地和网盘都删（联动删网盘）
        </label>
        <p id="dupBatchCloudNote" class="muted" :hidden="dupBatch.reverseOn" style="font-size:12px">当前未开启联动删网盘，无法连带删除网盘</p>
      </div>
      <label class="muted" for="dupBatchPhrase" style="font-size:12px">请输入「确认删除」以继续</label>
      <input
        id="dupBatchPhrase"
        class="input"
        style="width:100%;margin-top:var(--sp-2)"
        autocomplete="off"
        :value="dupBatch.phrase"
        @input="onPhraseInput"
      />
      <p id="dupBatchHint" class="err" :hidden="!batchHint">{{ batchHint }}</p>
      <div class="ui-dialog-actions">
        <button id="dupBatchCancel" class="btn" @click="closeDupBatchDialog">取消</button>
        <button id="dupBatchOk" class="btn btn-danger" :disabled="dupBatch.busy || !!dupBatchValidateMsg" @click="onExecute">删除</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'
import {
  dupBatch,
  dupBatchStrategies,
  dupBatchRows,
  dupBatchMetric,
  dupBatchValidateMsg,
  dupBatchRecompute,
  dupBatchToggle,
  closeDupBatchDialog,
  dupBatchExecute,
} from '../../composables/useDup'

const batchHint = computed(() => dupBatch.hint || dupBatchValidateMsg.value)
const busy = ref(false)

function onStrategyChange(ev) {
  dupBatch.strategy = ev.target.value || 'resolution'
  dupBatch.hint = ''
  dupBatchRecompute()
}
function onToggle(path, checked) {
  dupBatch.hint = ''
  dupBatchToggle(path, checked)
}
function onScopeChange(value) {
  dupBatch.scope = value
  dupBatch.hint = ''
}
function onPhraseInput(ev) {
  dupBatch.phrase = ev.target.value
  dupBatch.hint = ''
}
function onKeydown(ev) {
  if (!dupBatch.visible) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeDupBatchDialog()
  }
}

async function onExecute() {
  if (busy.value) return
  busy.value = true
  try {
    await dupBatchExecute()
  } finally {
    busy.value = false
  }
}

watch(
  () => dupBatch.visible,
  (v) => {
    if (!v) return
    nextTick(() => {
      const btn = document.getElementById('dupBatchCancel')
      if (btn) btn.focus()
    })
  }
)
</script>
