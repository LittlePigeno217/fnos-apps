<script setup>
/**
 * 实体索引抽屉：按片商 / 导演 / 系列 / 番号前缀 / 演员 浏览条目。
 * 数据来自 javdb-cli collections（需要登录）。
 */
import { ref, computed, watch } from 'vue'
import { api } from '../api'
import Sheet from './Sheet.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue', 'entity'])

const KINDS = [
  { k: 'makers', l: '片商', entity: 'maker' },
  { k: 'directors', l: '导演', entity: 'director' },
  { k: 'series', l: '系列', entity: 'series' },
  { k: 'codes', l: '番号', entity: 'code' },
  { k: 'actors', l: '演员', entity: 'actor' },
]

const kind = ref('makers')
const items = ref([])
const loading = ref(false)
const error = ref('')
const filter = ref('')
let reqSeq = 0

const currentKind = computed(() => KINDS.find((x) => x.k === kind.value) || KINDS[0])

function itemLabel(it) {
  if (typeof it === 'string') return it.trim()
  if (!it || typeof it !== 'object') return ''
  return String(
    it.name || it.title || it.label || it.value || it.ref || it.code || it.id || '',
  ).trim()
}
function itemCount(it) {
  if (!it || typeof it !== 'object') return ''
  const n = it.movies_count ?? it.movie_count ?? it.count ?? it.total
  return n === undefined || n === null || n === '' ? '' : String(n)
}

const shown = computed(() => {
  const q = filter.value.trim().toLowerCase()
  const list = items.value
    .map((it) => ({ label: itemLabel(it), count: itemCount(it), raw: it }))
    .filter((x) => x.label)
  if (!q) return list
  return list.filter((x) => x.label.toLowerCase().includes(q))
})

async function load() {
  const seq = ++reqSeq
  loading.value = true
  error.value = ''
  items.value = []
  try {
    const d = await api.javdbCollections(kind.value)
    if (seq !== reqSeq) return
    items.value = Array.isArray(d?.items) ? d.items : []
  } catch (e) {
    if (seq !== reqSeq) return
    error.value = e?.message || '读取失败'
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

function pickKind(k) {
  if (kind.value === k) return
  kind.value = k
  filter.value = ''
  if (props.modelValue) load()
}

function pickItem(item) {
  if (!item?.label) return
  emit('entity', { kind: currentKind.value.entity, ref: item.label })
  emit('update:modelValue', false)
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) load()
    else reqSeq++
  },
  { immediate: true },
)
</script>

<template>
  <Sheet
    :model-value="modelValue"
    label="分类索引"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #head>
      <div class="col-head">
        <span class="col-title">分类索引</span>
        <span v-if="!loading && !error" class="col-count">{{ shown.length }}</span>
      </div>
    </template>

    <div class="col-tabs" role="tablist" aria-label="索引类型">
      <button
        v-for="x in KINDS"
        :key="x.k"
        type="button"
        role="tab"
        class="chip"
        :class="{ active: kind === x.k }"
        :aria-selected="kind === x.k"
        @click="pickKind(x.k)"
      >
        {{ x.l }}
      </button>
    </div>

    <div class="col-search">
      <input
        v-model="filter"
        type="search"
        class="inp"
        :placeholder="'筛选' + currentKind.l"
        :aria-label="'筛选' + currentKind.l"
        enterkeyhint="search"
      />
    </div>

    <div v-if="loading" class="loading-row" aria-live="polite">
      <span class="spinner"></span>
      <span>正在读取{{ currentKind.l }}列表…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="load">重试</button>
    </div>

    <div v-else-if="!shown.length" class="empty">
      <p class="empty-title">{{ filter.trim() ? '没有匹配的条目' : '暂无条目' }}</p>
      <p class="empty-desc">
        {{ filter.trim() ? '换个关键词试试。' : '这个分类暂时没有可浏览的条目。' }}
      </p>
    </div>

    <ul v-else class="col-list">
      <li v-for="(it, i) in shown" :key="it.label + '-' + i">
        <button type="button" class="col-item" @click="pickItem(it)">
          <span class="col-label">{{ it.label }}</span>
          <span v-if="it.count" class="col-num">{{ it.count }}</span>
        </button>
      </li>
    </ul>
  </Sheet>
</template>

<style scoped>
.col-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.col-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.col-count {
  padding: 0 6px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  color: var(--tx-3);
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  line-height: 18px;
}
.col-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.col-tabs .chip {
  position: relative;
  min-height: 34px;
}
.col-search {
  margin-bottom: 12px;
}
.col-search .inp {
  width: 100%;
  min-height: 40px;
  box-sizing: border-box;
}
.col-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.col-item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 4px;
  border: 0;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-body);
  text-align: left;
  cursor: pointer;
}
.col-item:active {
  background: var(--bg-2);
}
.col-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.col-num {
  flex: none;
  color: var(--tx-4);
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
}
@media (pointer: coarse) {
  .col-tabs .chip::after {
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
