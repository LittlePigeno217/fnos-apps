<script setup>
/**
 * 我的片单抽屉（严格只读）：想看 / 看过 / 最近浏览 + 用户清单
 * + 清单搜索 + 按番号查相关清单。数据来自 javdb-cli，需要登录。
 */
import { ref, computed, watch } from 'vue'
import { api } from '../api'
import PosterCard from './PosterCard.vue'
import Sheet from './Sheet.vue'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue', 'open'])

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
  tab.value = k
  if (!props.modelValue) return
  if (k === 'lists') {
    if (listMode.value === 'show' || listMode.value === 'mine') loadLists('mine')
  } else {
    loadMovies()
  }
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
  if (!m) return
  emit('update:modelValue', false)
  emit('open', m)
}

function reload() {
  if (tab.value === 'lists') {
    if (listMode.value === 'show' && listInfo.value?.ref) openList({ id: listInfo.value.ref, name: listInfo.value.label })
    else loadLists(listMode.value, 1, false)
  } else loadMovies()
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      if (tab.value === 'lists') {
        if (listMode.value === 'show' && listInfo.value?.ref) {
          openList({ id: listInfo.value.ref, name: listInfo.value.label })
        } else loadLists(listMode.value === 'show' ? 'mine' : listMode.value, 1, false)
      } else loadMovies()
    } else {
      reqSeq++
      listSeq++
    }
  },
  { immediate: true },
)
</script>


<template>
  <Sheet
    :model-value="modelValue"
    label="我的片单"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #head>
      <div class="col-head">
        <span class="col-title">我的片单</span>
        <span v-if="!loading && !error && tab !== 'lists'" class="col-count">{{ movies.length }}</span>
      </div>
    </template>

    <div class="col-tabs" role="tablist" aria-label="片单类型">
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
          @open="emit('open', $event)"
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
            @open="emit('open', $event)"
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
          {{ itemLabel(it) }}{{ itemCount(it) ? ` · ${itemCount(it)}` : '' }}
        </button>
      </template>
    </template>
  </Sheet>
</template>

