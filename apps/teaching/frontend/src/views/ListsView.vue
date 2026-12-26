<script setup>
/**
 * 片单 — 独立页面（不再弹窗）：想看 / 看过 / 最近浏览 + 用户清单
 * + 清单搜索 + 按番号查相关清单。数据来自 javdb-cli，需要登录。
 */
import { ref, computed, watch, nextTick, onMounted, onActivated, onDeactivated, onUnmounted } from 'vue'
import { api } from '../api'
import PosterCard from '../components/PosterCard.vue'
import FilterBar from '../components/FilterBar.vue'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'

const emit = defineEmits(['open'])

const TABS = [
  { k: 'want', l: '想看' },
  { k: 'watched', l: '看过' },
  { k: 'recent', l: '最近浏览' },
  { k: 'lists', l: '我的清单' },
]
const LIST_MODES = [
  { k: 'mine', l: '我的清单' },
  { k: 'search', l: '搜清单' },
  { k: 'related', l: '相关清单' },
]

const tab = ref('want')
const loading = ref(false)
const error = ref('')
const movies = ref([])
let reqSeq = 0

const listMode = ref('mine')
const listQuery = ref('')
const listItems = ref([])
const listMovies = ref([])
const listInfo = ref(null)
const listLoading = ref(false)
const listError = ref('')
const listPage = ref(1)
const listHasMore = ref(false)
const listLoadingMore = ref(false)
let listSeq = 0

const stuck = ref(false)
let scrollEl = null
let scrollBound = false
let lastScrollTop = 0
let lastScrollTs = 0
let scrollTrailTimer = null

const currentTab = computed(() => TABS.find((x) => x.k === tab.value) || TABS[0])
const listModeLabel = computed(() => LIST_MODES.find((x) => x.k === listMode.value)?.l || '我的清单')
const needQuery = computed(() => listMode.value === 'search' || listMode.value === 'related')

function itemLabel(it) {
  if (!it || typeof it !== 'object') return ''
  return String(it.name || it.title || it.label || it.list_name || it.id || '').trim()
}
function itemRef(it) {
  if (!it || typeof it !== 'object') return ''
  const r = it.id || it.ref || it.list_id || it.list_ref || it.slug || it.code || it.url || ''
  return r === undefined || r === null ? '' : String(r).trim()
}
function itemCount(it) {
  if (!it || typeof it !== 'object') return ''
  const n = it.movies_count ?? it.movie_count ?? it.count ?? it.total
  return n === undefined || n === null || n === '' ? '' : String(n)
}
function moviesOf(d) {
  if (!d || typeof d !== 'object') return []
  for (const v of [d.movies, d.items, d.list?.movies, d.list?.items, d.data?.movies]) {
    if (Array.isArray(v)) return v
  }
  return []
}

async function loadMovies() {
  const kind = tab.value
  const seq = ++reqSeq
  loading.value = true
  error.value = ''
  movies.value = []
  try {
    const d = await api.javdbPersonal(kind)
    if (seq !== reqSeq) return
    movies.value = moviesOf(d)
  } catch (e) {
    if (seq !== reqSeq) return
    error.value = e?.message || '读取失败'
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

function switchTab(k) {
  if (tab.value === k) return
  tab.value = k // 请求统一由 watch(tab) 触发，这里不再手动补发，避免重复请求
}

async function loadLists(mode, page = 1, append = false) {
  const seq = ++listSeq
  if (append) listLoadingMore.value = true
  else {
    listLoading.value = true
    listError.value = ''
    listItems.value = []
    listMovies.value = []
    listInfo.value = null
    listPage.value = 1
    listHasMore.value = false
  }
  try {
    const m = mode || listMode.value
    const q = listQuery.value.trim()
    if (m !== 'show' && (m === 'search' || m === 'related') && !q) {
      listLoading.value = false
      listLoadingMore.value = false
      listError.value = m === 'search' ? '请输入清单关键词' : '请输入番号'
      return
    }
    const d =
      m === 'search'
        ? await api.javdbListsSearch(q, page, 20, 'all')
        : m === 'related'
          ? await api.javdbListsRelated(q, page, 20, false)
          : await api.javdbLists(page, 20, '')
    if (seq !== listSeq) return
    const list = Array.isArray(d?.lists) ? d.lists : []
    listItems.value = append ? [...listItems.value, ...list] : list
    listPage.value = Number(d?.page || page) || page
    listHasMore.value = !!d?.has_more
  } catch (e) {
    if (seq !== listSeq) return
    if (append) listError.value = e?.message || '加载更多失败'
    else listError.value = e?.message || '读取失败'
  } finally {
    if (seq === listSeq) {
      listLoading.value = false
      listLoadingMore.value = false
    }
  }
}

function pickListMode(m) {
  if (listMode.value === m && m !== 'show') return
  listMode.value = m
  listInfo.value = null
  listMovies.value = []
  listError.value = ''
  if (m === 'mine') loadLists('mine')
  else {
    listItems.value = []
    listHasMore.value = false
  }
}

function submitListSearch() {
  loadLists(listMode.value, 1, false)
}

async function openList(it) {
  const refName = itemRef(it)
  if (!refName) return
  const seq = ++listSeq
  listMode.value = 'show'
  listLoading.value = true
  listError.value = ''
  listMovies.value = []
  listInfo.value = { ref: refName, label: itemLabel(it) || refName, count: itemCount(it) }
  try {
    const d = await api.javdbListShow(refName)
    if (seq !== listSeq) return
    listInfo.value = {
      ...listInfo.value,
      label: itemLabel(d) || listInfo.value.label,
      count: itemCount(d) || listInfo.value.count,
    }
    listMovies.value = moviesOf(d)
  } catch (e) {
    if (seq !== listSeq) return
    listError.value = e?.message || '清单详情读取失败'
  } finally {
    if (seq === listSeq) listLoading.value = false
  }
}

function backToLists() {
  listMode.value = 'mine'
  listInfo.value = null
  listMovies.value = []
  loadLists('mine')
}

function openMovie(m) {
  if (m) emit('open', m)
}

function reload() {
  if (tab.value === 'lists') {
    if (listMode.value === 'show' && listInfo.value?.ref) openList({ id: listInfo.value.ref, name: listInfo.value.label })
    else loadLists(listMode.value, 1, false)
  } else loadMovies()
}

function applyMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  const top = scrollEl.scrollTop
  if (now - lastScrollTs < 50) {
    if (!scrollTrailTimer) {
      scrollTrailTimer = setTimeout(() => {
        scrollTrailTimer = null
        applyMainScroll()
      }, 50)
    }
    return
  }
  lastScrollTs = now
  const state = resolveStuckState(top)
  if (state !== null) stuck.value = state
  lastScrollTop = top
}
function onMainScroll() {
  applyMainScroll()
}
function bindScroll() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  if (!scrollEl || scrollBound) return
  scrollBound = true
  lastScrollTop = scrollEl.scrollTop
  lastScrollTs = 0
  scrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}
function unbindScroll() {
  clearTimeout(scrollTrailTimer)
  scrollTrailTimer = null
  scrollEl?.removeEventListener('scroll', onMainScroll)
  scrollBound = false
}

function load() {
  if (tab.value === 'lists') {
    // 之前在看某个清单：重载该清单；否则回到我的清单视图（清掉残留的 show 态）
    if (listMode.value === 'show' && listInfo.value?.ref) {
      openList({ id: listInfo.value.ref, name: listInfo.value.label })
    } else {
      if (listMode.value === 'show') {
        listMode.value = 'mine'
        listInfo.value = null
        listMovies.value = []
      }
      loadLists(listMode.value, 1, false)
    }
  } else loadMovies()
}

watch(tab, (k) => {
  if (k === 'lists') load()
  else loadMovies()
})

onMounted(() => {
  bindScroll()
  load() // 首次数据加载只走这里；KeepAlive 失活再激活由 onActivated 接管
})
onActivated(() => {
  bindScroll()
  nextTick(() => {
    syncStuckOnActivate(scrollEl, stuck, (top) => { lastScrollTop = top })
  })
  load()
})
onDeactivated(unbindScroll)
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})
</script>

<template>
  <div class="view">
    <FilterBar :stuck="stuck" :show-reload="false">
      <div class="filters-row" role="tablist" aria-label="片单类型">
        <button
          v-for="x in TABS"
          :key="x.k"
          type="button"
          role="tab"
          class="chip"
          :class="{ active: tab === x.k }"
          :aria-selected="tab === x.k"
          @click="switchTab(x.k)"
        >
          {{ x.l }}
        </button>
      </div>
    </FilterBar>

    <template v-if="tab !== 'lists'">
      <div v-if="loading" class="loading-row" aria-live="polite">
        <span class="spinner"></span>
        <span>读取中…</span>
      </div>
      <div v-else-if="error" class="errbar">{{ error }}</div>
      <div v-else-if="!movies.length" class="empty">
        <p class="empty-title">这里是空的</p>
        <p class="empty-desc">还没有{{ currentTab.l }}的内容，或登录态已失效。</p>
      </div>
      <div v-else class="grid archive-grid">
        <PosterCard
          v-for="m in movies"
          :key="m.id || m.number"
          :movie="m"
          @tap="openMovie"
        />
      </div>
    </template>

    <template v-else>
      <div class="col-tabs" role="tablist" aria-label="清单模式">
        <button
          v-for="x in LIST_MODES"
          :key="x.k"
          type="button"
          role="tab"
          class="chip"
          :class="{ active: listMode === x.k }"
          :aria-selected="listMode === x.k"
          @click="pickListMode(x.k)"
        >
          {{ x.l }}
        </button>
      </div>
      <div v-if="needQuery" class="col-search">
        <input
          v-model="listQuery"
          type="search"
          class="inp"
          :placeholder="listMode === 'search' ? '搜清单名' : '输入番号查相关清单'"
          :aria-label="listModeLabel"
          enterkeyhint="search"
          @keyup.enter="submitListSearch"
        />
        <button class="btn btn-sm" type="button" @click="submitListSearch">查</button>
      </div>

      <div v-if="listLoading" class="loading-row" aria-live="polite">
        <span class="spinner"></span>
        <span>读取中…</span>
      </div>
      <div v-else-if="listError" class="errbar">{{ listError }}</div>

      <template v-else-if="listMode === 'show' && listInfo?.ref">
        <div class="col-head">
          <span class="col-title">{{ listInfo.label }}</span>
          <button class="btn btn-sm btn-ghost" type="button" @click="backToLists">返回清单</button>
        </div>
        <div v-if="!listMovies.length" class="empty">
          <p class="empty-title">清单里还没有影片</p>
        </div>
        <div v-else class="grid archive-grid">
          <PosterCard
            v-for="m in listMovies"
            :key="m.id || m.number"
            :movie="m"
            @tap="openMovie"
          />
        </div>
      </template>

      <template v-else>
        <div v-if="!listItems.length" class="empty">
          <p class="empty-title">没有找到清单</p>
          <p class="empty-desc">可以换个关键词，或先在 JavDB 收藏一些清单。</p>
        </div>
        <button
          v-for="(it, i) in listItems"
          :key="'li-' + i"
          type="button"
          class="chip list-chip"
          @click="openList({ id: itemRef(it), name: itemLabel(it) })"
        >
          <span class="list-chip-text">{{ itemLabel(it) }}{{ itemCount(it) ? ` · ${itemCount(it)}` : '' }}</span>
        </button>
        <div v-if="listHasMore" class="list-more">
          <button
            class="btn btn-ghost"
            type="button"
            :disabled="listLoadingMore"
            @click="loadLists(listMode, listPage + 1, true)"
          >
            {{ listLoadingMore ? '加载中…' : '加载更多' }}
          </button>
        </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.col-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.col-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.col-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.col-search {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.col-search .inp {
  flex: 1;
  min-width: 0;
}
.col-search .btn {
  position: relative;
  flex: none;
  height: var(--input-h);
  min-height: 0;
}
@media (pointer: coarse) {
  .col-search .btn::after {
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
.list-chip {
  max-width: 100%;
  margin: 0 6px 6px 0;
}
.list-chip-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.list-more {
  display: flex;
  justify-content: center;
  padding: 10px 0 4px;
}
</style>
