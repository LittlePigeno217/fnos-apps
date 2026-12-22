<script setup>
/**
 * 搜索 — javdb-cli 关键词搜索 + 以图搜片。
 *
 * 关键词搜索走 /api/search（CLI search：type / zone / cnsub / hd / min_size / sort / page）；
 * 以图搜片走 CLI 图片搜索（JavdbImageSearchSheet）。
 * 题材入口沿用 CLI tags/tag；分类索引 / 实体 / 我的片单均为 CLI 只读能力。
 */
import { ref, computed, nextTick, onMounted, onActivated, onDeactivated, onUnmounted, watch } from 'vue'
import { api } from '../api'
import PosterCard from '../components/PosterCard.vue'
import FilterBar from '../components/FilterBar.vue'
import TagEntry from '../components/TagEntry.vue'
import TagFilter from '../components/TagFilter.vue'
import JavdbCollectionsSheet from '../components/JavdbCollectionsSheet.vue'
import JavdbEntitySheet from '../components/JavdbEntitySheet.vue'
import JavdbImageSearchSheet from '../components/JavdbImageSearchSheet.vue'
import JavdbMyListsSheet from '../components/JavdbMyListsSheet.vue'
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
    const z = filters.value.zone && filters.value.zone !== 'all' ? filters.value.zone : 'censored'
    const d = await api.tagSearch(tag.id, 1, z)
    if (token !== tagToken) return
    tagResults.value = d.movies || []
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
  const nums = results.value.map((m) => String(m?.number || '').trim()).filter(Boolean)
  if (nums.length) ensureNumbers(nums, true)
})
onDeactivated(unbindScroll)
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})

async function doSearch(kw = keyword.value) {
  const k = String(kw ?? keyword.value).trim()
  if (!k) return
  // 换关键词回到第 1 页；仅切筛选/翻页则保留当前页码（由 patchFilters 传入）
  if (k !== String(keyword.value || '').trim()) {
    filters.value = { ...filters.value, page: 1 }
  }
  const sig = `${k}|${JSON.stringify(filters.value)}`
  // 同一关键词+筛选且仍在搜索中：忽略重复触发（连点热词 / 连按回车）
  if (sig === activeKw && loading.value) return
  activeKw = sig

  const token = ++searchToken
  keyword.value = k
  searchedKeyword.value = k
  loading.value = true
  error.value = ''
  searched.value = true
  clearActiveTag()
  tagBrowserOpen.value = false
  results.value = []
  resultsPages.value = 0
  resultsTotal.value = 0

  try {
    const d = await api.search(k, { ...filters.value })
    if (token !== searchToken) return
    results.value = d.movies || []
    resultsPages.value = Number(d.pages || d.total_pages || d.totalPages || 0) || 0
    resultsTotal.value = Number(d.total || 0) || 0
    ensureNumbers(
      results.value.map((m) => String(m?.number || '').trim()).filter(Boolean),
    )
  } catch (e) {
    if (token !== searchToken) return
    error.value = e.message
  } finally {
    if (token === searchToken) loading.value = false
  }
}

/** 筛选/翻页只重查 CLI 搜索（同一关键词） */
function patchFilters(patch) {
  const next = { ...filters.value, ...patch }
  if (!('page' in patch)) next.page = 1
  filters.value = next
  doSearch(keyword.value)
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
  searchToken++ // 让在途请求的响应作废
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

/** 分类索引 / 实体影片 / 以图搜片抽屉 */
const collectionsOpen = ref(false)
const entityOpen = ref(false)
const entityKind = ref('code')
const entityRef = ref('')
const imageOpen = ref(false)
const myListsOpen = ref(false)

function openCollections() {
  collectionsOpen.value = true
}

function onCollectionEntity(e) {
  if (!e?.kind || !e?.ref) return
  entityKind.value = e.kind
  entityRef.value = e.ref
  entityOpen.value = true
}
</script>

<template>
  <div class="view">
    <!-- 搜索面板：页面主角，搜索框与热门番号收在一张卡里 -->
    <section class="search-hero" aria-label="搜索影片">
      <form class="searchbar" role="search" @submit.prevent="doSearch()">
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

        <!-- 试试这些：嵌在搜索栏内，与搜索框连成一体；点热词直接发起搜索（必须 type="button"，否则会触发表单二次提交） -->
        <div v-if="!searched && !loading" class="hot">
          <span class="hot-title">试试这些</span>
          <div class="hot-list">
            <button
              v-for="h in HOT"
              :key="h"
              type="button"
              class="chip"
              @click="doSearch(h)"
            >
              {{ h }}
            </button>
          </div>
        </div>
      </form>
    </section>

    <!-- 题材入口：与发现页/广场同一套 TagEntry + TagFilter 共用模组 -->
    <div class="tag-bar">
      <TagEntry
        :open="tagBrowserOpen"
        :active="!!activeTag"
        :state="tagFilterRef?.state"
        @toggle="toggleTagBrowser"
      />
      <div class="tag-actions">
        <button class="chip tool-chip" type="button" @click="openCollections">
          分类索引
        </button>
        <button class="chip tool-chip" type="button" @click="imageOpen = true">
          以图搜片
        </button>
        <button class="chip tool-chip" type="button" @click="myListsOpen = true">
          我的片单
        </button>
      </div>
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
      @reload="doSearch()"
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
        <button class="btn btn-sm btn-ghost" type="button" @click="doSearch()">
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

    <JavdbCollectionsSheet v-model="collectionsOpen" @entity="onCollectionEntity" />
    <JavdbEntitySheet
      v-model="entityOpen"
      :kind="entityKind"
      :ref-name="entityRef"
      @open="emit('open', $event)"
    />
    <JavdbImageSearchSheet v-model="imageOpen" @open="emit('open', $event)" />
    <JavdbMyListsSheet v-model="myListsOpen" @open="emit('open', $event)" />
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
  padding: 14px 14px 12px;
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
  height: 48px;
  min-width: 88px;
  padding: 0 22px;
  font-size: var(--fs-subhead);
}

/* ---------- 题材入口行 ---------- */
.tag-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.tag-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}
.tool-chip {
  position: relative;
  min-height: 34px;
  white-space: nowrap;
}
@media (pointer: coarse) {
  .tool-chip::after {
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

/* ---------- 试试这些：与搜索栏连成一体的填词建议 ---------- */
.hot {
  flex: 1 0 100%; /* 占满一行，落到搜索框下方 */
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  padding: 2px 0 0;
  margin: 0;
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
  gap: 8px; /* 触控目标间距 ≥8px */
}
/* 空态操作区 */
.empty-actions {
  margin-top: 14px;
  display: flex;
  gap: 8px;
}
/* 番号建议 chip 缩小（比分类胶囊小一号），按下微缩反馈 */
.hot-list .chip {
  height: 22px;
  min-height: 22px;
  padding: 0 9px;
  font-size: var(--fs-caption2);
  transition: color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease),
    background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.hot-list .chip:active {
  transform: scale(0.95);
}
@media (pointer: coarse) {
  .hot-list .chip {
    position: relative;
    min-height: 32px;
  }
  .hot-list .chip::after {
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
@media (prefers-reduced-motion: reduce) {
  .hot-list .chip { transition: none; }
  .hot-list .chip:active { transform: none; }
}

/* ---------- 筛选区响应式（与发现页同口径） ---------- */
.view :deep(.filters-inner) {
  padding-inline: 13px;
  box-sizing: border-box;
}
@media (min-width: 900px) {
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
  .hot {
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
