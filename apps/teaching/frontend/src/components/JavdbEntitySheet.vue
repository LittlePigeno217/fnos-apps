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

/** 高级筛选（CLI 实体参数：--zone / --sort / --order / --has-magnets；演员维度用独立接口，不显示） */
const ZONES = [
  { v: '', l: '全部' },
  { v: 'censored', l: '有码' },
  { v: 'uncensored', l: '无码' },
  { v: 'western', l: '欧美' },
  { v: 'fc2', l: 'FC2' },
]
const SORTS = [
  { v: '', l: '默认' },
  { v: 'hit', l: '热度' },
  { v: 'release', l: '最新' },
  { v: 'score', l: '评分' },
  { v: 'update', l: '更新' },
  { v: 'want_watch_count', l: '想看' },
  { v: 'watched_count', l: '看过' },
]
const ORDERS = [
  { v: '', l: '默认' },
  { v: 'desc', l: '降序' },
  { v: 'asc', l: '升序' },
]
const zone = ref('')
const sort = ref('')
const order = ref('')
const hasMagnets = ref(false)
const showAdv = computed(() => String(props.kind || '') !== 'actor')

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
        : await api.javdbEntity(kind, refName, {
            page: p,
            limit: 40,
            zone: zone.value,
            sort: sort.value,
            order: order.value,
            has_magnets: hasMagnets.value,
          })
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
    if (open) {
      zone.value = ''
      sort.value = ''
      order.value = ''
      hasMagnets.value = false
      load(1, false)
    } else reqSeq++
  },
  { immediate: true },
)

/** 筛选变化：回第一页重读 */
function applyFilter() {
  if (props.modelValue) load(1, false)
}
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

    <div v-if="showAdv" class="ent-filters" aria-label="筛选">
      <div class="ent-filter-row" role="group" aria-label="分区">
        <span class="ent-dim">分区</span>
        <button
          v-for="z in ZONES"
          :key="'ez-' + z.v"
          type="button"
          class="chip"
          :class="{ active: zone === z.v }"
          :aria-pressed="zone === z.v"
          @click="zone = z.v; applyFilter()"
        >{{ z.l }}</button>
      </div>
      <div class="ent-filter-row" role="group" aria-label="排序">
        <span class="ent-dim">排序</span>
        <button
          v-for="so in SORTS"
          :key="'es-' + so.v"
          type="button"
          class="chip"
          :class="{ active: sort === so.v }"
          :aria-pressed="sort === so.v"
          @click="sort = so.v; applyFilter()"
        >{{ so.l }}</button>
      </div>
      <div class="ent-filter-row" role="group" aria-label="方向与资源">
        <span class="ent-dim">方向</span>
        <button
          v-for="o in ORDERS"
          :key="'eo-' + o.v"
          type="button"
          class="chip"
          :class="{ active: order === o.v }"
          :aria-pressed="order === o.v"
          @click="order = o.v; applyFilter()"
        >{{ o.l }}</button>
        <button
          type="button"
          class="chip"
          :class="{ active: hasMagnets }"
          :aria-pressed="hasMagnets"
          @click="hasMagnets = !hasMagnets; applyFilter()"
        >有磁力</button>
      </div>
    </div>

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
.ent-filters {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;
}
.ent-filter-row {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
}
.ent-filter-row::-webkit-scrollbar { display: none; }
.ent-dim {
  flex: none;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-4);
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
