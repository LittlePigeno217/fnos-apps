<script setup>
/**
 * 分类实体影片抽屉：番号前缀 / 系列 / 片商 / 导演 / 演员 / 清单。
 * 数据来自 javdb-cli 的实体维度命令（只读）。
 */
import { ref, computed, watch } from 'vue'
import { api } from '../api'
import PosterCard from './PosterCard.vue'
import Sheet from './Sheet.vue'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  kind: { type: String, default: 'code' },
  refName: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'open'])

const KIND_LABELS = {
  code: '番号前缀',
  series: '系列',
  maker: '片商',
  director: '导演',
  actor: '演员',
  list: '清单',
}
const title = computed(() => KIND_LABELS[props.kind] || '分类')

const items = ref([])
const page = ref(1)
const hasMore = ref(false)
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
let reqSeq = 0

async function load(p, append = false) {
  const kind = String(props.kind || '').trim()
  const refName = String(props.refName || '').trim()
  if (!kind || !refName) return
  const seq = ++reqSeq
  if (append) loadingMore.value = true
  else {
    loading.value = true
    error.value = ''
    items.value = []
    page.value = 1
    hasMore.value = false
  }
  try {
    const d =
      kind === 'actor'
        ? await api.actor(refName, p, 40)
        : await api.javdbEntity(kind, refName, { page: p, limit: 40 })
    if (seq !== reqSeq) return
    const list = Array.isArray(d?.movies) ? d.movies : []
    items.value = append ? [...items.value, ...list] : list
    page.value = p
    hasMore.value = d?.has_more ?? list.length >= 40
  } catch (e) {
    if (seq !== reqSeq) return
    if (!append) error.value = e?.message || '读取失败'
  } finally {
    if (seq === reqSeq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

watch(
  () => [props.modelValue, props.kind, props.refName],
  ([open]) => {
    if (open) load(1, false)
    else reqSeq++
  },
  { immediate: true },
)
</script>

<template>
  <Sheet
    :model-value="modelValue"
    :label="title + ' ' + refName"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #head>
      <div class="ent-head">
        <span class="ent-title">{{ title }}：{{ refName }}</span>
        <span v-if="items.length" class="ent-count">{{ items.length }}</span>
      </div>
    </template>

    <div v-if="loading" class="loading-row" aria-live="polite">
      <span class="spinner"></span>
      <span>正在读取{{ title }}影片…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="load(1, false)">重试</button>
    </div>

    <div v-else-if="!items.length" class="empty">
      <p class="empty-title">暂无影片</p>
      <p class="empty-desc">这个{{ title }}下还没有影片。</p>
    </div>

    <div v-else class="grid archive-grid">
      <PosterCard
        v-for="(m, i) in items"
        :key="m.id || m.number || i"
        :movie="m"
        :show-badges="false"
        :badge-items="posterBadgeItems(m)"
        :promo="posterPromo(m)"
        :eager="i < 6"
        :priority="i === 0"
        @tap="emit('open', m)"
      />
    </div>

    <div v-if="hasMore && !loading" class="ent-more">
      <button
        class="btn btn-sm btn-ghost"
        type="button"
        :disabled="loadingMore"
        @click="load(page + 1, true)"
      >
        {{ loadingMore ? '加载中…' : '加载更多' }}
      </button>
    </div>
  </Sheet>
</template>

<style scoped>
.ent-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.ent-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ent-count {
  flex: none;
  padding: 0 6px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  color: var(--tx-3);
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  line-height: 18px;
}
.ent-more {
  display: flex;
  justify-content: center;
  padding: 16px 0 8px;
}
.ent-more .btn {
  position: relative;
  min-height: 34px;
}
@media (pointer: coarse) {
  .ent-more .btn::after {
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
