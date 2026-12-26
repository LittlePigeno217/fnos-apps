<script setup>
/**
 * 搜索 — javdb-cli 关键词搜索 + 以图搜片。
 *
 * 关键词搜索走 /api/search（CLI search：type / zone / cnsub / hd / min_size / sort / page）；
 * 以图搜片走 CLI 图片搜索（JavdbImageSearchSheet）。
 * 题材入口沿用 CLI tags/tag；分类索引 / 实体 / 我的片单均为 CLI 只读能力。
 */
import { riskState } from '../composables/riskState.js'
import { pageVisible } from '../composables/riskPolicy.js'
import { ref, computed, nextTick, onMounted, onActivated, onDeactivated, onUnmounted, watch } from 'vue'
import { api } from '../api'
import PosterCard from '../components/PosterCard.vue'
import FilterBar from '../components/FilterBar.vue'
import TagFilter from '../components/TagFilter.vue'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import JavdbImageSearchSheet from '../components/JavdbImageSearchSheet.vue'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { ensureNumbers } from '../composables/useLibraryBadges'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'

const emit = defineEmits(['open'])

/**
 * 从别处（订阅卡片「搜索资源」）带过来的番号：对象 + 时间戳。
 * 拿到就回填输入框并立刻搜一次。
 */
const props = defineProps({
  searchSeed: { type: Object, default: null },
})

const keyword = ref('')
/** 最近一次真正发起搜索的关键词（输入框可直接编辑而不影响结果区标题） */
const searchedKeyword = ref('')
// 筛选全部可选；默认全空 = 与旧版搜索行为一致
const ZONES = [
  { v: 'all', l: '全部' },
  { v: 'censored', l: '有码' },
  { v: 'uncensored', l: '无码' },
  { v: 'western', l: '欧美' },
  { v: 'fc2', l: 'FC2' },
]
const TYPES = [
  { v: '', l: '全部' },
  { v: 'movie', l: '影片' },
  { v: 'code', l: '番号' },
  { v: 'series', l: '系列' },
  { v: 'actor', l: '演员' },
  { v: 'maker', l: '片商' },
  { v: 'director', l: '导演' },
  { v: 'list', l: '清单' },
]
const SORTS = [
  { v: '', l: '相关' },
  { v: 'release', l: '最新' },
  { v: 'score', l: '评分' },
  { v: 'update', l: '更新' },
  { v: 'hit', l: '热度' },
]
/** 更多筛选：体积下限（CLI --min-size）+ 中字/高清 */
const MIN_SIZES = [
  { v: '', l: '不限' },
  { v: '2GB', l: '≥2GB' },
  { v: '4GB', l: '≥4GB' },
  { v: '8GB', l: '≥8GB' },
]
function makeFilters() {
  return { type: '', zone: '', cnsub: false, hd: false, min_size: '', sort: '', page: 1 }
}
const filters = ref(makeFilters())
const moreOpen = ref(false)
const moreActive = computed(() => !!(filters.value.cnsub || filters.value.hd || filters.value.min_size))
const resultsPages = ref(0)
const resultsTotal = ref(0)
const loading = ref(false)
const error = ref('')
const results = ref([])
const searched = ref(false)
const searchInput = ref(null)

/** 题材入口（TagFilter 共用模组维护标签清单，本页负责按题材查影片） */
const tagFilterRef = ref(null)
const tagBrowserOpen = ref(false)
const activeTag = ref('')
const activeTagName = ref('')
const tagResults = ref([])
const tagLoading = ref(false)
const tagError = ref('')
let tagToken = 0

function toggleTagBrowser() {
  tagBrowserOpen.value = !tagBrowserOpen.value
}

/** 打开题材云：退出已选题材结果（云里无选中项） */
function onTagOpen() {
  tagToken++
  activeTag.value = ''
  activeTagName.value = ''
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
}

/** 选一个题材：收起题材云，按该题材出影片网格（与搜索结果同款海报卡） */
async function onTagPick(tag) {
  if (!tag || !tag.id) return
  tagBrowserOpen.value = false
  const token = ++tagToken
  activeTag.value = tag.id
  activeTagName.value = tag.name || tag.id
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = true
  try {
    // 区域「全部」不强制降级：tagSearch 的 kind 传空串即按源站默认（全部）
    const z = filters.value.zone && filters.value.zone !== 'all' ? filters.value.zone : ''
    const d = await api.tagSearch(tag.id, 1, z)
    if (token !== tagToken) return
    tagResults.value = d.movies || []
    ensureNumbers(tagResults.value.map((m) => String(m?.number || '').trim()).filter(Boolean))
  } catch (e) {
    if (token !== tagToken) return
    tagError.value = e?.message || '读取失败'
  } finally {
    if (token === tagToken) tagLoading.value = false
  }
}

function clearActiveTag() {
  tagToken++
  activeTag.value = ''
  activeTagName.value = ''
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
}

/** 题材浏览的下钻层：系统返回先退出题材结果，再退栏目（与发现页同款） */
let tagLayerId = null
watch([tagBrowserOpen, activeTag], () => {
  const drilling = tagBrowserOpen.value || !!activeTag.value
  if (drilling && !tagLayerId) {
    tagLayerId = pushBackLayer(() => {
      tagLayerId = null
      if (activeTag.value) clearActiveTag()
      else tagBrowserOpen.value = false
    })
  } else if (!drilling && tagLayerId) {
    const id = tagLayerId
    tagLayerId = null
    popBackLayer(id)
  }
})

/** 请求序号：新搜索/清空时递增，旧请求的响应回来发现序号不对就丢弃 */
let searchToken = 0
/** 当前正在进行的搜索签名（关键词 + 筛选），用于忽略同一条件下的重复触发 */
let activeKw = ''

/** 热门番号：默认固定清单（首屏立即可见），挂载后尝试用真实榜单替换 */
const FALLBACK_HOT = ['SSIS-001', 'IPZZ-236', 'MIDV', 'FC2', 'SSNI', 'ABW', 'STARS']
const HOT = ref([...FALLBACK_HOT])

/** 从榜单接口取真实热门番号；失败静默回退固定清单，不打扰用户 */
async function loadHot() {
  try {
    const d = await api.rankings('week', 'censored')
    const nums = (d.movies || [])
      .map((m) => String(m.number || '').trim())
      .filter((n) => n && !/^FC2/i.test(n)) // 去掉 FC2 系列，番号较长不适合做短 chip
    if (nums.length) HOT.value = nums.slice(0, 7)
  } catch {
    // 榜单不可用，保持固定清单
  }
}

/** 热门题材：取标签清单「主題」组前 8 个（TagFilter 挂载时已读，不额外发请求） */
const hotTags = computed(() => {
  const list = tagFilterRef.value?.state?.tags || []
  return list.filter((t) => t && (t.group || '') === '主題').slice(0, 8)
})

/** 吸顶栏状态：下滑时筛选栏收成单行（与发现页同一套判定） */
const filtersStuck = ref(false)
let scrollEl = null
let scrollBound = false

function onMainScroll() {
  if (!scrollEl) return
  const state = resolveStuckState(scrollEl.scrollTop)
  if (state !== null) filtersStuck.value = state
}
function bindScroll() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  if (!scrollEl || scrollBound) return
  scrollBound = true
  scrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}
function unbindScroll() {
  if (!scrollBound) return
  scrollBound = false
  scrollEl?.removeEventListener('scroll', onMainScroll)
}

onMounted(() => {
  loadHot() // 尝试用真实榜单替换「试试这些」
})

// KeepAlive：搜索结果本身是用户手动搜出的快照，不自动重搜；
// 但海报「已入库」角标重新向后端要一次，避免外部入库后一直显示未入库
onActivated(() => {
  bindScroll()
  nextTick(() => {
    syncStuckOnActivate(scrollEl, filtersStuck)
  })
  // 切走时在途搜索被中止（假完成/假空）：回到本页时补发一次同样的搜索
  if (pendingSearchKw) {
    const kw = pendingSearchKw
    pendingSearchKw = ''
    nextTick(() => doSearch(kw))
    return
  }
  const nums = (activeTag.value ? tagResults.value : results.value)
    .map((m) => String(m?.number || '').trim()).filter(Boolean)
  if (nums.length) ensureNumbers(nums, true)
})
onDeactivated(() => {
  unbindScroll()
  // 在途搜索只中止不置为「已完成」：记录待补搜关键词，切回时重跑
  if (loading.value) {
    pendingSearchKw = keyword.value
    if (searchAbort) { searchAbort.abort(); searchAbort = null }
    searchToken++
    searchTimer && clearTimeout(searchTimer)
    searchTimer = null
    loading.value = false
  } else {
    cancelPendingSearch()
    invalidateSearch()
  }
})
onUnmounted(() => {
  unbindScroll()
  cancelPendingSearch()
  invalidateSearch()
  scrollEl = null
})

const SEARCH_DEBOUNCE_MS = 250
let searchTimer = null
let searchAbort = null
let lastSearchAt = 0
/** 切走时在途搜索的关键词，切回本页时自动补搜（空串=无待补搜） */
let pendingSearchKw = ''

function cancelPendingSearch() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
}

/** 取消在途搜索并让其响应作废（切词/离开页面/清空） */
function invalidateSearch() {
  if (searchAbort) {
    searchAbort.abort()
    searchAbort = null
  }
  searchToken++
  loading.value = false
}

/** 尾随防抖：连续触发只发最后一次；保留旧结果直到新结果返回 */
function scheduleSearch(kw = keyword.value) {
  const k = String(kw ?? '').trim()
  if (!k) return
  cancelPendingSearch()
  invalidateSearch()
  pendingSearchKw = ''
  searchTimer = setTimeout(() => {
    searchTimer = null
    void doSearch(k)
  }, SEARCH_DEBOUNCE_MS)
}

async function doSearch(kw = keyword.value) {
  if (!pageVisible()) return
  if (riskState.blocked) { error.value = riskState.reason_text || 'JavDB 冷却中，当前可查看本地缓存'; return }
  const k = String(kw ?? keyword.value).trim()
  if (!k) return
  // 换关键词回到第 1 页；仅切筛选/翻页则保留当前页码（由 patchFilters 传入）
  if (k !== String(keyword.value || '').trim()) {
    filters.value = { ...filters.value, page: 1 }
  }
  const sig = `${k}|${JSON.stringify(filters.value)}`
  // 同一关键词+筛选且仍在搜索中：忽略重复触发（连点热词 / 连按回车）
  if (sig === activeKw && loading.value) return
  lastSearchAt = Date.now()
  activeKw = sig

  // 切词/新搜索取消上一条在途请求
  if (searchAbort) searchAbort.abort()
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  searchAbort = controller
  const token = ++searchToken
  keyword.value = k
  searchedKeyword.value = k
  loading.value = true
  error.value = ''
  searched.value = true
  clearActiveTag()
  tagBrowserOpen.value = false
  // 保留旧结果直到新结果返回；失败也不清空

  try {
    const d = await api.search(k, { ...filters.value }, controller ? { signal: controller.signal } : {})
    if (token !== searchToken) return
    results.value = d.movies || []
    resultsPages.value = Number(d.pages || d.total_pages || d.totalPages || 0) || 0
    resultsTotal.value = Number(d.total || 0) || 0
    ensureNumbers(
      results.value.map((m) => String(m?.number || '').trim()).filter(Boolean),
    )
  } catch (e) {
    if (token !== searchToken) return
    // 主动取消（切词/离开页面）不算失败
    if (controller?.signal?.aborted || e?.code === 'aborted') return
    error.value = e?.message || '搜索失败'
  } finally {
    if (token === searchToken) {
      loading.value = false
      if (searchAbort === controller) searchAbort = null
    }
  }
}

/** 筛选/翻页只重查 CLI 搜索（同一关键词） */
function patchFilters(patch) {
  const next = { ...filters.value, ...patch }
  if (!('page' in patch)) next.page = 1
  filters.value = next
  scheduleSearch(keyword.value)
}

function setFilter(key, val) {
  patchFilters({ [key]: val })
}

function gotoPage(p) {
  if (p < 1 || loading.value) return
  patchFilters({ page: p })
}

const hasNextPage = computed(() => {
  if (!results.value.length) return false
  if (resultsPages.value > 0) return filters.value.page < resultsPages.value
  return true
})

const resultCount = computed(() => resultsTotal.value || results.value.length)

/** 外部「搜索资源」带来的番号：回填输入框并立刻搜一次（等 doSearch 定义后再挂 watch）。 */
watch(
  () => props.searchSeed,
  (seed) => {
    const kw = String(seed?.kw || '').trim()
    if (!kw) return
    keyword.value = kw
    nextTick(() => doSearch(kw))
  },
  { immediate: true },
)

/** 清空搜索，回到「试试这些」 */
async function reset() {
  cancelPendingSearch()
  invalidateSearch() // 防抖与在途请求都作废
  pendingSearchKw = ''
  clearActiveTag()
  tagBrowserOpen.value = false
  activeKw = ''
  keyword.value = ''
  searchedKeyword.value = ''
  searched.value = false
  loading.value = false
  results.value = []
  filters.value = makeFilters()
  moreOpen.value = false
  resultsPages.value = 0
  resultsTotal.value = 0
  error.value = ''
  await nextTick()
  searchInput.value?.focus()
}

/** 以图搜片抽屉 */
const imageOpen = ref(false)
</script>

<template>
  <div class="view">
    <p v-if="riskState.blocked" class="risk-notice" role="status">{{ riskState.reason_text }}；当前可查看本地缓存。</p>
    <!-- 搜索面板：大搜索框 + 分组热词 -->
    <section class="search-hero" aria-label="搜索影片">
      <form class="searchbar" role="search" @submit.prevent="scheduleSearch()">
        <label class="sr-only" for="search-kw">搜索关键词</label>
        <div class="search-field">
          <svg class="search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-4-4" stroke-linecap="round" />
          </svg>
          <input
            id="search-kw"
            ref="searchInput"
            v-model="keyword"
            class="input input-lg search-input"
            type="search"
            placeholder="输入番号、演员或关键词，如 SSIS-001"
            autocomplete="off"
            enterkeyhint="search"
          />
          <button
            v-if="keyword"
            type="button"
            class="search-clear"
            aria-label="清空搜索"
            @click="reset"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
            </svg>
          </button>
        </div>
        <button class="btn btn-primary search-btn" type="submit" :disabled="loading || !keyword.trim()">
          {{ loading ? '搜索中' : '搜索' }}
        </button>

        <!-- 分组热词：热门番号 + 热门题材（必须 type="button"，否则会触发表单二次提交） -->
        <div v-if="!searched && !loading" class="hot-groups">
          <div class="hot-group">
            <span class="hot-title">热门番号</span>
            <div class="hot-list">
              <button
                v-for="h in HOT"
                :key="h"
                type="button"
                class="chip"
                @click="scheduleSearch(h)"
              >
                {{ h }}
              </button>
            </div>
          </div>
          <div v-if="hotTags.length" class="hot-group">
            <span class="hot-title">热门题材</span>
            <div class="hot-list">
              <button
                v-for="t in hotTags"
                :key="t.id"
                type="button"
                class="chip"
                @click="onTagPick(t)"
              >
                {{ t.name }}
              </button>
            </div>
          </div>
        </div>
      </form>
    </section>

    <!-- 快捷入口：两个入口等宽对齐（分类索引、我的片单在搜索页隐藏） -->
    <div class="search-entries" role="group" aria-label="搜索工具">
      <button
        class="entry-card"
        type="button"
        :class="{ active: tagBrowserOpen || !!activeTag }"
        :aria-expanded="tagBrowserOpen"
        @click="toggleTagBrowser"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L4 14V4h10l6.6 6.6a2 2 0 0 1 0 2.8z" stroke-linecap="round" stroke-linejoin="round" />
          <path d="M9 9h.01" stroke-linecap="round" />
        </svg>
        <span>题材</span>
      </button>
      <button class="entry-card" type="button" @click="imageOpen = true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <rect x="3.5" y="4.5" width="17" height="15" rx="2" />
          <circle cx="9" cy="10" r="1.6" />
          <path d="M4.5 17l5-4.5 3.5 3 2.5-2 4 3.5" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <span>以图搜片</span>
      </button>
    </div>
    <TagFilter
      ref="tagFilterRef"
      v-model:open="tagBrowserOpen"
      :active="activeTag"
      note="按题材浏览"
      back-label="关闭"
      @open="onTagOpen"
      @pick="onTagPick"
    />

    <!-- 搜索筛选：区域/类型/排序常驻；资源（中字/高清）与体积收进右下「更多」 -->
    <FilterBar
      v-if="searched && !activeTag"
      :stuck="filtersStuck"
      :reloading="loading"
      reload-label="刷新搜索"
      :reload-disabled="!keyword.trim()"
      show-more
      :more-open="moreOpen"
      :more-active="moreActive"
      @toggle-more="moreOpen = !moreOpen"
      @reload="scheduleSearch()"
    >
      <div class="filters-row zone-row" role="group" aria-label="搜索区域">
        <span class="dim-tag">区域</span>
        <button
          v-for="z in ZONES"
          :key="'zone-' + z.v"
          type="button"
          class="chip"
          :class="{ active: filters.zone === z.v }"
          :aria-pressed="filters.zone === z.v"
          @click="setFilter('zone', z.v)"
        >
          {{ z.l }}
        </button>
      </div>
      <div class="filters-row type-row" role="group" aria-label="搜索结果类型">
        <span class="dim-tag">类型</span>
        <button
          v-for="t in TYPES"
          :key="'type-' + t.v"
          type="button"
          class="chip"
          :class="{ active: filters.type === t.v }"
          :aria-pressed="filters.type === t.v"
          @click="setFilter('type', t.v)"
        >
          {{ t.l }}
        </button>
      </div>
      <div class="filters-row sort-row" role="group" aria-label="排序方式">
        <span class="dim-tag">排序</span>
        <button
          v-for="s in SORTS"
          :key="'sort-' + s.v"
          type="button"
          class="chip"
          :class="{ active: filters.sort === s.v }"
          :aria-pressed="filters.sort === s.v"
          @click="setFilter('sort', s.v)"
        >
          {{ s.l }}
        </button>
      </div>
      <template #more>
        <div class="filters-row" role="group" aria-label="资源条件">
          <span class="dim-tag">资源</span>
          <button
            type="button"
            class="chip"
            :class="{ active: filters.cnsub }"
            :aria-pressed="filters.cnsub"
            @click="setFilter('cnsub', !filters.cnsub)"
          >
            中字
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: filters.hd }"
            :aria-pressed="filters.hd"
            @click="setFilter('hd', !filters.hd)"
          >
            高清
          </button>
        </div>
        <div class="filters-row" role="group" aria-label="最小体积">
          <span class="dim-tag">体积</span>
          <button
            v-for="m in MIN_SIZES"
            :key="'size-' + m.v"
            type="button"
            class="chip"
            :class="{ active: filters.min_size === m.v }"
            :aria-pressed="filters.min_size === m.v"
            @click="setFilter('min_size', m.v)"
          >
            {{ m.l }}
          </button>
        </div>
      </template>
    </FilterBar>

    <!-- 题材结果（按题材浏览影片；题材云为浮窗，不隐藏搜索区） -->
    <template v-if="activeTag">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" type="button" @click="clearActiveTag">返回</button>
        <p class="view-note">题材：{{ activeTagName }}</p>
      </div>
      <div v-if="tagLoading" class="loading-row" aria-live="polite">
        <span class="spinner"></span>
        <span>正在读取题材影片…</span>
      </div>
      <div v-else-if="tagError" class="errbar">
        <span>{{ tagError }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="onTagPick({ id: activeTag, name: activeTagName })">
          重试
        </button>
      </div>
      <div v-else-if="!tagResults.length" class="empty">
        <p class="empty-title">这个题材暂无影片</p>
        <p class="empty-desc">换个题材看看，或返回按关键词搜索。</p>
      </div>
      <div v-else :key="'tag-' + activeTag" class="grid archive-grid">
        <PosterCard
          v-for="(m, i) in tagResults"
          :key="m.id || m.number"
          :movie="m"
          :show-badges="false"
          :badge-items="posterBadgeItems(m)"
          :promo="posterPromo(m)"
          :eager="i < 6"
          :priority="i === 0"
          @tap="emit('open', m)"
        />
      </div>
    </template>

    <!-- CLI 关键词搜索结果 -->
    <template v-else>
      <!-- 加载 -->
      <div v-if="loading" class="loading-row" aria-live="polite">
        <span class="spinner"></span>
        <span>搜索中…</span>
      </div>

      <!-- 错误 -->
      <div v-else-if="error" class="errbar">
        <span>{{ error }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="scheduleSearch()">
          重试
        </button>
      </div>

      <!-- 无结果 -->
      <div v-else-if="searched && !results.length" class="empty">
        <p class="empty-title">
          没有找到「{{ searchedKeyword }}」
        </p>
        <p class="empty-desc">
          换个关键词再试，番号可写完整编号（如 SSIS-001）；也可以放宽上方筛选条件。
        </p>
        <div class="empty-actions">
          <button class="btn btn-ghost" type="button" @click="reset">清空重搜</button>
        </div>
      </div>

      <!-- 结果：标题摘要 + 影片网格 + 分页 -->
      <template v-else-if="searched && results.length">
        <div class="result-head">
          <div class="result-head-main">
            <p class="result-kw">「{{ searchedKeyword }}」</p>
            <span class="result-count">共 {{ resultCount }} 部</span>
          </div>
          <button
            v-if="filters.page > 1"
            class="chip result-top"
            type="button"
            @click="gotoPage(1)"
          >
            回到第一页
          </button>
        </div>
        <div :key="'search-' + filters.page" class="grid archive-grid">
          <PosterCard
            v-for="(m, i) in results"
            :key="m.id || m.number"
            :movie="m"
            :show-badges="false"
            :badge-items="posterBadgeItems(m)"
            :promo="posterPromo(m)"
            :eager="i < 6"
            :priority="i === 0"
            @tap="emit('open', m)"
          />
        </div>
        <nav
          v-if="filters.page > 1 || hasNextPage"
          class="result-pager"
          aria-label="结果分页"
        >
          <button
            type="button"
            class="btn btn-sm btn-ghost"
            :disabled="filters.page <= 1 || loading"
            @click="gotoPage(filters.page - 1)"
          >
            上一页
          </button>
          <span class="pager-pos">第 {{ filters.page }} 页<template v-if="resultsPages"> / {{ resultsPages }}</template></span>
          <button
            type="button"
            class="btn btn-sm btn-ghost"
            :disabled="!hasNextPage || loading"
            @click="gotoPage(filters.page + 1)"
          >
            下一页
          </button>
        </nav>
      </template>
    </template>

    <JavdbImageSearchSheet v-model="imageOpen" @open="emit('open', $event)" />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* ---------- 搜索面板（页面主角） ---------- */
.search-hero {
  padding: 16px;
  margin-bottom: 18px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
}
.searchbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.search-field {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
}
.search-icon {
  position: absolute;
  left: 13px;
  width: 18px;
  height: 18px;
  color: var(--tx-4);
  pointer-events: none;
}
.search-input {
  flex: 1;
  min-width: 0;
  padding-left: 40px;
}
.search-clear {
  position: absolute;
  right: 8px;
  flex: none;
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-s);
  color: var(--tx-4);
  transition: color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.search-clear::after {
  content: "";
  position: absolute;
  inset: -6px;
}
.search-clear svg {
  width: 14px;
  height: 14px;
}
.search-clear:active {
  color: var(--tx-1);
}
.search-btn {
  flex-shrink: 0;
  /* 与输入框同高，统一走 --input-h */
  height: var(--input-h);
  min-width: 88px;
  padding: 0 18px;
  font-size: var(--fs-caption1);
}

/* ---------- 快捷入口：两个入口等宽对齐 ---------- */
.search-entries {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 14px;
}
.entry-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 64px;
  padding: 8px 4px;
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 500;
  white-space: nowrap;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    background var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.entry-card svg {
  width: 20px;
  height: 20px;
  color: var(--tx-3);
  transition: color var(--t-fast) var(--ease);
}
.entry-card:active {
  transform: scale(0.97);
}
.entry-card.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
}
.entry-card.active svg {
  color: var(--verd);
}
@media (prefers-reduced-motion: reduce) {
  .entry-card,
  .entry-card svg { transition: none; }
  .entry-card:active { transform: none; }
}
.tag-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 2px 0 12px;
}
.view-note {
  margin: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

/* ---------- 分组热词：与搜索栏连成一体的填词建议 ---------- */
.hot-groups {
  flex: 1 0 100%; /* 占满一行，落到搜索框下方 */
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 2px 0 0;
  margin: 0;
}
.hot-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.hot-title {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  font-weight: 600;
  flex: none;
}
.hot-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px; /* 触控目标间距 ≥8px；chip 尺寸/命中区沿用全局 .chip */
}

/* ---------- 筛选区响应式（与发现页同口径） ---------- */
.view :deep(.filters-inner) {
  padding-inline: 13px;
  box-sizing: border-box;
}
@media (min-width: 768px) {
  .view :deep(.filters-row) {
    flex-wrap: wrap;
    overflow-x: visible;
    row-gap: 8px;
  }
}

/* ---------- 结果标题摘要 ---------- */
.result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin: 0 0 12px;
}
.result-head-main {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  min-width: 0;
}
.result-kw {
  margin: 0;
  font-size: var(--fs-headline);
  font-weight: 700;
  color: var(--tx-1);
  word-break: break-word;
}
.result-count {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  font-variant-numeric: tabular-nums;
}
.result-top {
  min-height: 32px;
}

/* ---------- 分页 ---------- */
.result-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin-top: 20px;
}
.result-pager .btn {
  min-width: 84px;
}
.pager-pos {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  font-variant-numeric: tabular-nums;
}

/* ---------- 网格：列数/间距统一用全局 .archive-grid（P2-2）；这里只保留整批进场 ---------- */
@media (prefers-reduced-motion: no-preference) {
  .hot-groups {
    animation: results-in var(--t-fast) var(--ease-out) both;
  }
  .grid {
    /* 整批淡入，不逐卡 stagger：搜索结果是一次动作的结果 */
    animation: results-in var(--t-view) var(--ease-out) both;
  }
}
@keyframes results-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}
</style>
