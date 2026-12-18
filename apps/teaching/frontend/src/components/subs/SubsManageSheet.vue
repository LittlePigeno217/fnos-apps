<script setup>
/**
 * 订阅管理 Sheet：一个 Sheet 内两个视图 —— 列表 / 订阅详情。
 *
 * 数据只读 props.subs，动作全部 emit 给上层 useSubs 处理；
 * 本地只保存搜索、筛选、排序、选择模式、视图与行内编辑状态。
 * 列表按下载状态分「订阅中 / 已订阅」两组；弹层都压系统返回层。
 */
import { ref, computed, watch, onUnmounted } from 'vue'
import { confirmDialog } from '../confirm'
import { pushBackLayer, popBackLayer, useBackLayer } from '../../composables/mobileBack'
import Sheet from '../Sheet.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  subs: { type: Array, default: () => [] },
  busy: { type: Boolean, default: false },
  checking: { type: Boolean, default: false },
  checkingIds: { type: Object, default: () => new Set() },
  enabled: { type: Boolean, default: false },
  openSubId: { type: String, default: '' },
})

const emit = defineEmits([
  'update:modelValue',
  'update:openSubId',
  'check-one',
  'toggle-auto',
  'update-note',
  'delete-sub',
  'batch',
  'view-on-wall',
  'go-settings',
])

const FILTERS = [
  { key: 'all', label: '全部' },
  { key: 'new', label: '有新资源' },
  { key: 'never', label: '没查过' },
  { key: 'stopped', label: '已停定时' },
]

const SORTS = [
  { key: 'recent', label: '最近添加' },
  { key: 'check', label: '最近检查' },
  { key: 'number', label: '按番号' },
]

function fmtTime(v) {
  if (!v) return '从未'
  try {
    const d = new Date(String(v).replace(' ', 'T'))
    if (isNaN(d.getTime())) return String(v).slice(0, 16)
    const p = (n) => String(n).padStart(2, '0')
    return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
  } catch {
    return String(v).slice(0, 16)
  }
}

function ts(v) {
  if (!v) return 0
  const t = Date.parse(String(v).replace(' ', 'T'))
  return Number.isFinite(t) ? t : 0
}

function resultCount(s) {
  return Array.isArray(s?.items) ? s.items.length : 0
}

/* ---------------- 视图与返回层 ---------------- */

const view = ref('list')
const detailId = ref('')

const openRef = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})
useBackLayer(openRef)

const detailSub = computed(() => props.subs.find((s) => s.id === detailId.value) || null)

const sheetTitle = computed(() => {
  if (view.value === 'detail') return '订阅详情'
  return '订阅管理'
})

/* ---------------- 列表状态 ---------------- */

const query = ref('')
const filterKey = ref('all')
const sortKey = ref('recent')
const selectMode = ref(false)
const selectedIds = ref(new Set())

/* ---------------- 详情编辑状态 ---------------- */

const noteDraft = ref('')

function backToList() {
  view.value = 'list'
  detailId.value = ''
}

/** 视图栈返回层：详情打开时压一层，返回先回列表。 */
const wantViewLayer = computed(() => props.modelValue && view.value !== 'list')
let viewLayerId = null
watch(wantViewLayer, (want) => {
  if (want && !viewLayerId) {
    viewLayerId = pushBackLayer(() => {
      viewLayerId = null
      backToList()
    })
  } else if (!want && viewLayerId) {
    const id = viewLayerId
    viewLayerId = null
    popBackLayer(id)
  }
})

/** 关闭整个 Sheet：若还在子视图，先退回列表（弹掉视图层）再关闭。 */
let closingAfterPop = false
let closeDone = null
let closeTimer = null

function onSheetUpdate(v) {
  if (v) {
    emit('update:modelValue', true)
    return
  }
  if (view.value !== 'list') {
    closingAfterPop = true
    const done = () => {
      if (!closingAfterPop) return
      closingAfterPop = false
      if (closeDone) {
        window.removeEventListener('popstate', closeDone)
        closeDone = null
      }
      if (closeTimer) {
        clearTimeout(closeTimer)
        closeTimer = null
      }
      emit('update:modelValue', false)
    }
    closeDone = done
    window.addEventListener('popstate', done)
    closeTimer = setTimeout(done, 160)
    backToList()
    return
  }
  emit('update:modelValue', false)
}

onUnmounted(() => {
  if (closeDone) window.removeEventListener('popstate', closeDone)
  if (closeTimer) clearTimeout(closeTimer)
})

function resetListState() {
  view.value = 'list'
  detailId.value = ''
  query.value = ''
  filterKey.value = 'all'
  sortKey.value = 'recent'
  selectMode.value = false
  selectedIds.value = new Set()
}

function openDetailById(id) {
  const s = props.subs.find((x) => x.id === id)
  if (!s) return false
  query.value = ''
  filterKey.value = 'all'
  selectMode.value = false
  selectedIds.value = new Set()
  detailId.value = s.id
  noteDraft.value = s.note || ''
  view.value = 'detail'
  return true
}

let wasOpen = false
watch(
  () => [props.modelValue, props.openSubId],
  ([open, openId]) => {
    if (!open) {
      wasOpen = false
      return
    }
    const justOpened = !wasOpen
    wasOpen = true
    if (!justOpened && !openId) return
    if (justOpened) resetListState()
    if (openId) {
      openDetailById(openId)
      emit('update:openSubId', '')
    }
  },
)

watch(detailSub, (s) => {
  if (view.value === 'detail' && !s) backToList()
})

// 搜索 / 筛选变化：退出选择状态并清空已选
watch([query, filterKey], () => {
  if (selectMode.value || selectedIds.value.size) {
    selectMode.value = false
    selectedIds.value = new Set()
  }
})

/* ---------------- 列表计算 ---------------- */

function matchesFilter(s, key) {
  if (key === 'new') return Number(s.new_count || 0) > 0
  if (key === 'never') return !s.last_check
  if (key === 'stopped') return !Number(s.auto_check)
  return true
}

const visibleSubs = computed(() => {
  const q = query.value.trim().toLowerCase()
  return props.subs.filter((s) => {
    if (!matchesFilter(s, filterKey.value)) return false
    if (!q) return true
    if (String(s.keyword || '').toLowerCase().includes(q)) return true
    if (String(s.note || '').toLowerCase().includes(q)) return true
    const items = Array.isArray(s.items) ? s.items : []
    return items.some(
      (it) =>
        String(it?.number || '').toLowerCase().includes(q) ||
        String(it?.title || '').toLowerCase().includes(q),
    )
  })
})

const sortedSubs = computed(() => {
  const arr = [...visibleSubs.value]
  if (sortKey.value === 'check') {
    arr.sort((a, b) => ts(b.last_check) - ts(a.last_check))
  } else if (sortKey.value === 'number') {
    arr.sort((a, b) =>
      String(a.keyword || '').localeCompare(String(b.keyword || ''), undefined, {
        numeric: true,
        sensitivity: 'base',
      }),
    )
  } else {
    arr.sort((a, b) => ts(b.created_at) - ts(a.created_at))
  }
  return arr
})

/** 按下载状态分组：订阅中在前，已订阅在后；只显示有内容的组。 */
const groups = computed(() => {
  const active = []
  const done = []
  for (const s of sortedSubs.value) {
    if (s?.downloaded) done.push(s)
    else active.push(s)
  }
  const out = []
  if (active.length) {
    out.push({ key: 'active', label: `订阅中 ${active.length} 个`, items: active })
  }
  if (done.length) {
    out.push({ key: 'done', label: `已订阅 ${done.length} 个`, items: done })
  }
  return out
})

function rowSummary(s) {
  if (!s.last_check) return '还没检查过'
  const n = Number(s.check_count || 0)
  const m = resultCount(s)
  const time = fmtTime(s.last_check)
  return m > 0
    ? `${m} 条结果 · 查过 ${n} 次 · 上次 ${time}`
    : `暂未找到结果 · 查过 ${n} 次 · 上次 ${time}`
}

function detailSummary(s) {
  if (!s.last_check) return '还没检查过'
  const n = Number(s.check_count || 0)
  const m = resultCount(s)
  return `上次检查 ${fmtTime(s.last_check)} · 找到 ${m} 条 · 查过 ${n} 次`
}

const detailHasResult = computed(() => resultCount(detailSub.value) > 0)

function viewOnWall(s) {
  if (!s) return
  emit('view-on-wall', String(s.keyword || ''))
}

function goSettings() {
  emit('go-settings')
}

/* ---------------- 选择模式 ---------------- */

function isSelected(id) {
  return selectedIds.value.has(id)
}

function toggleSelected(id) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

function toggleSelectMode() {
  if (selectMode.value) exitSelect()
  else {
    selectMode.value = true
    selectedIds.value = new Set()
  }
}

function exitSelect() {
  selectMode.value = false
  selectedIds.value = new Set()
}

const visibleIds = computed(() => visibleSubs.value.map((s) => s.id))
const allSelected = computed(
  () => visibleIds.value.length > 0 && visibleIds.value.every((id) => selectedIds.value.has(id)),
)
const selectedList = computed(() => props.subs.filter((s) => selectedIds.value.has(s.id)))
const selectedCount = computed(() => selectedList.value.length)

function toggleSelectAll() {
  if (allSelected.value) selectedIds.value = new Set()
  else selectedIds.value = new Set(visibleIds.value)
}

function clearFilters() {
  query.value = ''
  filterKey.value = 'all'
}

function isChecking(id) {
  return !!(props.checkingIds && typeof props.checkingIds.has === 'function'
    ? props.checkingIds.has(id)
    : false)
}

/* ---------------- 行 / 详情动作 ---------------- */

function onRowClick(s) {
  if (selectMode.value) {
    toggleSelected(s.id)
    return
  }
  openDetail(s)
}

function openDetail(s) {
  if (!s) return
  detailId.value = s.id
  noteDraft.value = s.note || ''
  view.value = 'detail'
}

const noteDirty = computed(() => {
  const s = detailSub.value
  if (!s) return false
  return noteDraft.value.trim() !== String(s.note || '')
})

function saveNote() {
  const s = detailSub.value
  if (!s || !noteDirty.value || props.busy) return
  emit('update-note', s, noteDraft.value.trim())
}

async function askDeleteSub() {
  const s = detailSub.value
  if (!s || props.busy) return
  const ok = await confirmDialog({
    title: '删除订阅',
    message: `确定删除订阅「${s.keyword || ''}」？`,
    detail: '只删订阅记录，已下载的文件不受影响',
    okText: '删除',
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return
  emit('delete-sub', s)
  backToList()
}

/* ---------------- 批量动作 ---------------- */

function batchAuto(on) {
  const ids = selectedList.value.map((s) => s.id)
  if (!ids.length) return
  emit('batch', ids, 'auto', { auto: !!on })
  exitSelect()
}

async function batchDelete() {
  const ids = selectedList.value.map((s) => s.id)
  if (!ids.length) return
  const n = ids.length
  const ok = await confirmDialog({
    title: `删除 ${n} 个订阅`,
    message: `确定删除选中的 ${n} 个订阅？`,
    detail: '只删订阅记录，已下载的文件不受影响',
    okText: `删除 ${n} 个`,
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return
  emit('batch', ids, 'delete', {})
  exitSelect()
}
</script>

<template>
  <Sheet
    :model-value="modelValue"
    :title="sheetTitle"
    @update:model-value="onSheetUpdate"
  >
    <template #head>
      <button
        v-if="view !== 'list'"
        class="mng-head-btn"
        type="button"
        @click="backToList"
      >
        返回订阅管理
      </button>
    </template>

    <!-- ============ 列表视图 ============ -->
    <div v-if="view === 'list'" class="mng-view">
      <div v-if="!subs.length" class="empty mng-empty">
        <p class="empty-title">还没有订阅</p>
        <p class="empty-desc">先在订阅页添加番号或关键词。</p>
      </div>

      <template v-else>
        <div v-if="!enabled" class="mng-warn" role="status">
          <span class="mng-warn-text">定时检查总开关关着，下面打开的定时暂时不会运行。</span>
          <button class="btn btn-sm mng-warn-btn" type="button" @click="goSettings">去开启</button>
        </div>

        <div class="mng-toolbar">
          <input
            v-model="query"
            class="input mng-search"
            type="text"
            placeholder="搜索关键词、备注或命中番号"
            aria-label="搜索订阅"
            autocomplete="off"
          />
          <button
            class="btn btn-sm btn-ghost mng-select-btn"
            type="button"
            :aria-pressed="selectMode"
            @click="toggleSelectMode"
          >
            {{ selectMode ? '取消批量' : '批量管理' }}
          </button>
        </div>

        <div class="mng-filters">
          <div class="mng-chips" role="group" aria-label="筛选订阅">
            <button
              v-for="f in FILTERS"
              :key="f.key"
              class="chip"
              :class="{ active: filterKey === f.key }"
              type="button"
              :aria-pressed="filterKey === f.key"
              @click="filterKey = f.key"
            >
              {{ f.label }}
            </button>
          </div>
          <label class="mng-sort">
            <span class="sr-only">排序</span>
            <select v-model="sortKey" class="mng-sort-sel" aria-label="排序">
              <option v-for="o in SORTS" :key="o.key" :value="o.key">{{ o.label }}</option>
            </select>
          </label>
        </div>

        <div v-if="!sortedSubs.length" class="empty mng-empty">
          <p class="empty-title">没有匹配的订阅</p>
          <p class="empty-desc">换个关键词，或清空搜索和筛选。</p>
          <button class="btn btn-sm btn-ghost" type="button" @click="clearFilters">清空条件</button>
        </div>

        <div v-else class="mng-groups" :class="{ selecting: selectMode }">
          <section v-for="g in groups" :key="g.key" class="mng-group">
            <h3 class="mng-group-title">{{ g.label }}</h3>
            <ul class="mng-list">
              <li
                v-for="s in g.items"
                :key="s.id"
                class="mng-row"
                :class="{ selected: selectMode && isSelected(s.id) }"
              >
                <button
                  class="mng-main"
                  type="button"
                  :role="selectMode ? 'checkbox' : null"
                  :aria-checked="selectMode ? isSelected(s.id) : null"
                  @click="onRowClick(s)"
                >
                  <span v-if="selectMode" class="mng-check" aria-hidden="true">
                    {{ isSelected(s.id) ? '✓' : '' }}
                  </span>
                  <span class="mng-lines">
                    <span class="mng-kw">{{ s.keyword }}</span>
                    <span v-if="s.note" class="mng-note">{{ s.note }}</span>
                    <span class="mng-sum">{{ rowSummary(s) }}</span>
                  </span>
                </button>

                <div v-if="!selectMode" class="mng-right">
                  <label
                    class="auto-toggle"
                    :title="s.auto_check ? '参与定时检查' : '不参与定时检查'"
                  >
                    <input
                      type="checkbox"
                      class="sw"
                      :checked="!!s.auto_check"
                      :disabled="busy"
                      :aria-label="`定时检查 ${s.keyword}`"
                      @change="emit('toggle-auto', s)"
                    />
                    <span class="auto-label">定时</span>
                  </label>
                  <button
                    class="btn btn-sm btn-ghost mng-check-btn"
                    type="button"
                    :disabled="busy || checking"
                    @click="emit('check-one', s)"
                  >
                    <span v-if="isChecking(s.id)" class="spinner spinner-sm" />
                    检查
                  </button>
                </div>
              </li>
            </ul>
          </section>
        </div>

        <div v-if="selectMode" class="mng-batch-bar">
          <div class="mng-batch-top">
            <span class="mng-batch-count">已选 {{ selectedCount }} 个</span>
            <button class="btn btn-sm btn-ghost" type="button" @click="toggleSelectAll">
              {{ allSelected ? '取消全选' : '全选' }}
            </button>
          </div>
          <div class="mng-batch-actions">
            <button
              class="btn btn-sm"
              type="button"
              :disabled="!selectedCount || busy"
              @click="batchAuto(true)"
            >
              开启定时
            </button>
            <button
              class="btn btn-sm"
              type="button"
              :disabled="!selectedCount || busy"
              @click="batchAuto(false)"
            >
              关闭定时
            </button>
            <button
              class="btn btn-sm btn-danger"
              type="button"
              :disabled="!selectedCount || busy"
              @click="batchDelete"
            >
              删除
            </button>
          </div>
        </div>
      </template>
    </div>

    <!-- ============ 订阅详情视图 ============ -->
    <div v-else-if="view === 'detail' && detailSub" class="mng-view mng-detail">
      <p class="dt-kw">{{ detailSub.keyword }}</p>

      <form class="dt-field dt-note" @submit.prevent="saveNote">
        <label class="dt-label" for="mng-detail-note">备注</label>
        <input
          id="mng-detail-note"
          v-model="noteDraft"
          class="input"
          type="text"
          placeholder="比如：等中字、朋友推荐"
          autocomplete="off"
        />
        <button class="btn btn-primary btn-block" type="submit" :disabled="!noteDirty || busy">
          {{ busy ? '保存中' : '保存备注' }}
        </button>
      </form>

      <div class="dt-field dt-auto-row">
        <div class="dt-auto-text">
          <p class="dt-label">参与定时检查</p>
          <p v-if="detailSub.auto_check && !enabled" class="dt-hint dt-hint-warn">
            定时检查总开关关着，这个定时暂时不会运行。可在右上角『订阅设置』里开启。
          </p>
          <p v-else class="dt-hint">开启后按右上角『订阅设置』里的规则自动检查。</p>
        </div>
        <label class="auto-toggle dt-auto-sw">
          <input
            type="checkbox"
            class="sw"
            :checked="!!detailSub.auto_check"
            :disabled="busy"
            aria-label="参与定时检查"
            @change="emit('toggle-auto', detailSub)"
          />
        </label>
      </div>

      <div class="dt-record-row">
        <p class="dt-record">{{ detailSummary(detailSub) }}</p>
        <button
          v-if="detailHasResult"
          class="btn btn-sm btn-ghost dt-wall-btn"
          type="button"
          @click="viewOnWall(detailSub)"
        >
          在墙上查看
        </button>
      </div>

      <div class="dt-actions">
        <button
          class="btn btn-ghost dt-check"
          type="button"
          :disabled="busy || checking"
          @click="emit('check-one', detailSub)"
        >
          <span v-if="isChecking(detailSub.id)" class="spinner spinner-sm" />
          {{ isChecking(detailSub.id) ? '检查中' : '立即检查' }}
        </button>
        <button class="btn btn-danger dt-del" type="button" :disabled="busy" @click="askDeleteSub">
          删除订阅
        </button>
      </div>
    </div>

  </Sheet>
</template>

<style scoped>
.mng-view {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
@media (prefers-reduced-motion: no-preference) {
  .mng-view {
    animation: mng-list-in var(--t-fast) var(--ease-out) both;
  }
  .mng-view.mng-detail {
    animation-name: mng-detail-in;
  }
  .mng-batch-bar {
    animation: mng-batch-in var(--t-fast) var(--ease-out) both;
  }
}
@keyframes mng-list-in {
  from { opacity: 0; transform: translateX(-10px); }
  to { opacity: 1; transform: translateX(0); }
}
@keyframes mng-detail-in {
  from { opacity: 0; transform: translateX(10px); }
  to { opacity: 1; transform: translateX(0); }
}
@keyframes mng-batch-in {
  from { opacity: 0; transform: translateY(10px); }
  to { opacity: 1; transform: translateY(0); }
}

.mng-head-btn {
  position: relative;
  flex: none;
  height: var(--touch-secondary);
  padding: 0 10px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.mng-head-btn::after {
  content: "";
  position: absolute;
  inset: -6px;
}
.mng-head-btn:active {
  background: var(--bg-2);
}
.mng-head-btn:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
.mng-head-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

/* ---------- 列表 ---------- */
.mng-warn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--warn-line);
  border-radius: var(--r-m);
  background: var(--warn-dim);
  font-size: var(--fs-caption1);
  color: var(--tx-1);
  line-height: 1.5;
}
.mng-warn-text {
  flex: 1 1 180px;
  min-width: 0;
}
.mng-warn-btn {
  flex: none;
}

.mng-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mng-search {
  flex: 1;
  min-width: 0;
}
.mng-select-btn {
  flex: none;
}

.mng-filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.mng-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1 1 auto;
  min-width: 0;
}
.mng-sort {
  flex: none;
}
.mng-sort-sel {
  height: var(--touch-secondary);
  padding: 0 6px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: var(--bg-2);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
}
.mng-sort-sel:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
@media (pointer: coarse) {
  .mng-sort-sel {
    height: var(--touch-min);
  }
}

.mng-empty {
  padding: 36px 12px;
}

.mng-groups {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.mng-group-title {
  margin: 0 0 6px;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-3);
}
.mng-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
}
.mng-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  flex-wrap: wrap;
  transition: background var(--t-fast) var(--ease);
}
.mng-row + .mng-row {
  border-top: 1px solid var(--bd);
}
.mng-row.selected {
  background: var(--ac-dim);
}
.mng-main {
  flex: 1 1 150px;
  min-width: 0;
  min-height: var(--touch-min);
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}
.mng-main:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
  border-radius: var(--r-s);
}
.mng-lines {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}
.mng-kw {
  font-family: var(--font-code);
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
  word-break: break-all;
}
.mng-note {
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  word-break: break-word;
}
.mng-sum {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.5;
}
.mng-check {
  flex: none;
  width: 18px;
  height: 18px;
  margin-top: 2px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: var(--ink);
  line-height: 1;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.mng-row.selected .mng-check {
  background: var(--verd);
  border-color: var(--verd);
}

.mng-right {
  flex: none;
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.auto-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--touch-secondary);
  padding: 0 2px;
  cursor: pointer;
  user-select: none;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.auto-label {
  line-height: 1;
}
.auto-toggle .sw:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
@media (pointer: coarse) {
  .auto-toggle {
    min-height: var(--touch-min);
  }
}

.mng-batch-bar {
  position: sticky;
  bottom: calc(-1 * (20px + var(--safe-b)));
  z-index: 5;
  margin: 4px -16px calc(-20px - var(--safe-b));
  padding: 10px 16px calc(10px + var(--safe-b));
  background: var(--bg-1);
  border-top: 1px solid var(--bd-2);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mng-batch-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mng-batch-count {
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
  font-variant-numeric: tabular-nums;
}
.mng-batch-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.mng-batch-actions .btn {
  flex: 1 1 auto;
  padding: 0 10px;
}

/* ---------- 详情 ---------- */
.mng-detail {
  gap: 14px;
}
.dt-kw {
  margin: 0;
  font-family: var(--font-code);
  font-size: var(--fs-title2);
  font-weight: 700;
  color: var(--tx-1);
  word-break: break-all;
}
.dt-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.dt-label {
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-2);
}
.dt-note {
  gap: 8px;
}
.dt-auto-row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
}
.dt-auto-text {
  min-width: 0;
}
.dt-auto-text .dt-label {
  margin: 0;
  font-size: var(--fs-footnote);
}
.dt-hint {
  margin-top: 4px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.5;
}
.dt-hint-warn {
  color: var(--warn);
}
.dt-auto-sw {
  flex: none;
}
.dt-record-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.dt-record {
  margin: 0;
  padding: 0 2px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.55;
}
.dt-record-row .dt-record {
  flex: 1 1 160px;
  min-width: 0;
}
.dt-wall-btn {
  flex: none;
}
.dt-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.dt-actions .btn {
  width: 100%;
}

@media (prefers-reduced-motion: reduce) {
  .mng-head-btn,
  .btn,
  .chip,
  .auto-toggle .sw,
  .auto-toggle .sw::after {
    transition: none;
  }
}
</style>
