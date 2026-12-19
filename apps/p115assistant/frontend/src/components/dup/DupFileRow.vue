<template>
  <div class="dup-member dup-file-row" :class="{ 'dup-row-moved': locallyDeleted }">
    <span class="dup-path" :title="file.path">{{ file.path }}</span>
    <span class="muted dup-file-size">{{ fmtDupSize(file.size) }}</span>
    <span class="muted" :title="when">{{ when }}</span>
    <div class="dup-file-actions">
      <small class="dup-coords" :title="'网盘文件位置是否已记录 ' + (file.hasCoords ? '✓' : '—')"><span>网盘状态</span> {{ file.hasCoords ? '✓' : '—' }}</small>
      <button
        v-if="!locallyDeleted"
        class="btn btn-sm btn-danger"
        type="button"
        :data-path="file.path"
        :data-group="groupKey"
        :disabled="pending"
        :aria-busy="pending ? 'true' : undefined"
        @click="onDelete"
      >{{ result && !result.ok ? '重试' : '删除' }}</button>
    </div>
    <span v-if="feedback.show" :class="feedback.cls" role="status" :data-cloud-path="result && result.ok ? file.path : undefined">{{ feedback.text }}</span>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { fmtDupSize, fmtDupTime, dupLocallyDeleted, dupCloudFeedback } from '../../utils/format'
import { runDupFileDelete } from '../../composables/useDup'

const props = defineProps({
  file: { type: Object, required: true },
  result: { type: Object, default: null },
  groupKey: { type: String, required: true },
})

const pending = ref(false)
const locallyDeleted = computed(() => dupLocallyDeleted(props.result))
const when = computed(() => fmtDupTime(props.file.mtime))

const feedback = computed(() => {
  const result = props.result
  if (!result) return { show: false, cls: '', text: '' }
  if (!result.ok) {
    return {
      show: true,
      cls: 'dup-row-status err',
      text: (result.localDeleted ? '部分失败：' : '失败：') + (result.reason || '文件未删除'),
    }
  }
  const cloud = dupCloudFeedback(result.cloud, result.reason)
  return {
    show: true,
    cls: 'dup-row-status muted',
    text: '已删除' + (cloud ? ' · ' + cloud : ''),
  }
})

async function onDelete() {
  if (pending.value) return
  pending.value = true
  try {
    await runDupFileDelete(props.file.path, props.groupKey)
  } finally {
    pending.value = false
  }
}
</script>
