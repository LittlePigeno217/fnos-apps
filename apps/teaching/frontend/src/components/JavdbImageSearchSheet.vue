<script setup>
import { ref, watch } from 'vue'
import { api } from '../api'
import { confirmDialog } from './confirm'
import PosterCard from './PosterCard.vue'
import Sheet from './Sheet.vue'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue', 'open'])

const PRIVACY_KEY = 'teaching.imageSearch.privacy'
const MAX_BYTES = 6 * 1024 * 1024

const fileInput = ref(null)
const busy = ref(false)
const error = ref('')
const results = ref([])
const searched = ref(false)
const preview = ref('')
const fileName = ref('')

async function ensurePrivacy() {
  try {
    if (localStorage.getItem(PRIVACY_KEY) === '1') return true
  } catch {
    // ignore storage errors and ask again
  }
  const ok = await confirmDialog({
    title: '以图搜片隐私确认',
    message: '选中的图片会上传到第三方以图搜片服务，仅用于查找相同影片。',
    detail: '图片不会保存在应用里，临时文件用完即删。',
    okText: '同意并继续',
    cancelText: '取消',
  })
  if (!ok) return false
  try {
    localStorage.setItem(PRIVACY_KEY, '1')
  } catch {
    // ignore
  }
  return true
}

function pickFile() {
  if (busy.value) return
  fileInput.value?.click()
}

async function onFileChange(ev) {
  const f = ev?.target?.files?.[0]
  if (ev?.target) ev.target.value = ''
  if (!f) return
  if (!/^image\//i.test(f.type || '')) {
    error.value = '请选择图片文件'
    return
  }
  if (f.size > MAX_BYTES) {
    error.value = '图片太大，请选择 6MB 以内的图片'
    return
  }
  const ok = await ensurePrivacy()
  if (!ok) return

  busy.value = true
  error.value = ''
  searched.value = false
  results.value = []
  fileName.value = f.name || ''
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const r = new FileReader()
      r.onload = () => resolve(String(r.result || ''))
      r.onerror = () => reject(new Error('读取图片失败'))
      r.readAsDataURL(f)
    })
    preview.value = dataUrl
    const d = await api.javdbImageSearch(dataUrl, f.name || '')
    results.value = Array.isArray(d?.movies) ? d.movies : []
    searched.value = true
  } catch (e) {
    error.value = e?.message || '以图搜片失败'
  } finally {
    busy.value = false
  }
}

function openMovie(m) {
  if (!m) return
  emit('update:modelValue', false)
  emit('open', m)
}

function resetSearch() {
  results.value = []
  searched.value = false
  preview.value = ''
  fileName.value = ''
  error.value = ''
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open && !busy.value) {
      // keep last result for session, just reset error
      error.value = ''
    }
  },
)
</script>

<template>
  <Sheet
    :model-value="modelValue"
    label="以图搜片"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #head>
      <div class="img-head">
        <span class="img-title">以图搜片</span>
        <span class="img-note">上传图片查找相同影片</span>
      </div>
    </template>

    <input
      ref="fileInput"
      class="img-file"
      type="file"
      accept="image/*"
      tabindex="-1"
      aria-hidden="true"
      @change="onFileChange"
    />

    <div class="img-pickrow">
      <button class="btn btn-primary img-pick" type="button" :disabled="busy" @click="pickFile">
        {{ busy ? '正在搜索…' : '选择图片' }}
      </button>
      <button
        v-if="preview || searched"
        class="btn btn-ghost btn-sm"
        type="button"
        :disabled="busy"
        @click="resetSearch"
      >
        清除
      </button>
    </div>

    <div v-if="preview" class="img-preview">
      <img :src="preview" :alt="fileName || '已选图片'" />
    </div>

    <p v-if="busy" class="loading-row" aria-live="polite">
      <span class="spinner"></span>
      <span>正在识别图片并搜索…</span>
    </p>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="pickFile">重新选择</button>
    </div>

    <div v-else-if="searched && !results.length" class="empty">
      <p class="empty-title">没有匹配的影片</p>
      <p class="empty-desc">换一张更清晰的封面或截图再试。</p>
    </div>

    <div v-else-if="results.length" class="img-results">
      <p class="img-results-note">找到 {{ results.length }} 部影片，点海报看详情。</p>
      <div class="grid archive-grid">
        <PosterCard
          v-for="(m, i) in results"
          :key="m.id || m.number || i"
          :movie="m"
          :show-badges="false"
          :badge-items="posterBadgeItems(m)"
          :promo="posterPromo(m)"
          :eager="i < 6"
          :priority="i === 0"
          @tap="openMovie(m)"
        />
      </div>
    </div>

    <p v-else class="img-hint">
      选一张封面、剧照或截图，系统会在 javdb 查找相同影片。首次使用需要确认隐私说明。
    </p>
  </Sheet>
</template>

<style scoped>
.img-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.img-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.img-note {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
.img-file {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.img-pickrow {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.img-pick {
  position: relative;
  min-height: 44px;
  min-width: 132px;
}
.img-preview {
  margin-bottom: 12px;
  max-width: 180px;
  border-radius: var(--r-m);
  overflow: hidden;
  border: 1px solid var(--bd);
  background: var(--bg-2);
}
.img-preview img {
  display: block;
  width: 100%;
  max-height: 220px;
  object-fit: contain;
}
.img-results-note {
  margin: 0 0 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
.img-hint {
  margin: 4px 0 0;
  font-size: var(--fs-caption1);
  line-height: 1.6;
  color: var(--tx-4);
}
@media (pointer: coarse) {
  .img-pickrow .btn-sm {
    position: relative;
  }
  .img-pickrow .btn-sm::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}
</style>
