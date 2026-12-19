<template>
  <div id="settingsSaveBar" class="settings-savebar" :hidden="dirtySummary.count === 0">
    <span id="settingsDirtyHint" class="muted">{{ dirtySummary.hint }}</span>
    <span class="grow"></span>
    <button
      id="saveAllBtn"
      class="btn primary"
      type="button"
      :disabled="dirtySummary.count === 0 || saveAllBusy"
      :aria-busy="saveAllBusy ? 'true' : undefined"
      @click="saveAllCfg"
    >{{ saveAllBusy ? '正在保存…' : dirtySummary.saveLabel }}</button>
  </div>
</template>

<script setup>
import { watch } from 'vue'
import { dirtySummary, saveAllBusy } from '../composables/useDirty'
import { saveAllCfg } from '../composables/useSettings'

watch(
  () => dirtySummary.value.count,
  (n) => {
    if (typeof document !== 'undefined' && document.body) {
      document.body.classList.toggle('has-savebar', n > 0)
    }
  },
  { immediate: true }
)
</script>
