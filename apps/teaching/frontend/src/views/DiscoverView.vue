<script setup>
/**
 * 发现 — 分类最新（javdb 分类列表，按源站翻页）。
 *
 * 数据：/api/discover（javdb 官网 /tags?c10=1，每页约 40 部，支持 page 翻页）。
 * 旧版是榜单（/api/rankings，源站固定 60 部无翻页），按用户选择改为可分页的分类列表。
 * 布局：海报网格；列数统一走全局 .archive-grid（手机 2–3 列 / 平板 3–4 列 / 桌面 4–5 列封顶）
 */
import { riskState } from '../composables/riskState.js'
import { pageVisible, canAutoPage, pagingPaused, pagingPauseText } from '../composables/riskPolicy.js'
import { usePageVisibility } from '../composables/usePageVisibility.js'
import { ref, computed, watch, nextTick, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { api } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { tagIntent } from '../composables/tagIntent'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { posterTitle } from '../composables/posterTitle'
import { toast, store } from '../store'
import PosterCard from '../components/PosterCard.vue'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'
import FilterBar from '../components/FilterBar.vue'
import TagFilter from '../components/TagFilter.vue'
import PickDialog from '../components/PickDialog.vue'
import JavdbCollectionsSheet from '../components/JavdbCollectionsSheet.vue'
import JavdbEntitySheet from '../components/JavdbEntitySheet.vue'
import { dlDisabled, dlRevision } from '../dlState'
import { ensureNumbers } from '../composables/useLibraryBadges'

const emit = defineEmits(['open'])
const pagingDisabled = computed(() => pagingPaused(riskState))
const pagingHint = computed(() => pagingPauseText(riskState))
const anonMode = ref(false)
const loggedIn = computed(() => !!store.javdb?.auth?.ok)
/** 分类内置固定，不请求源站；每个分类按匿名白名单独立标记「需登录」。 */
const ANON_ZONES = new Set(['censored', 'western'])
const ANON_FILTERS = { censored: new Set(['', 'cover_large']), western: new Set(['']) }
function needLoginZone(k) { return !ANON_ZONES.has(k) }
function needLoginFilter(k, f = '') { return needLoginZone(k) || !(ANON_FILTERS[k]?.has(f)) }
function promptLogin() { toast('该分类需登录账号后浏览', 'warn', 2500) }
function lockedZone(k) { return !anonMode.value && !loggedIn.value && needLoginZone(k) }
function lockedPeriod(k) { return !anonMode.value && !loggedIn.value && k !== 'latest' }
function lockedFilters(k, f) { return !anonMode.value && !loggedIn.value && needLoginFilter(k, f) }
const catalog = ref(null)
const catalogLoading = ref(false)
const catalogError = ref('')
const anonFilter = ref('')
const zones = computed(() => anonMode.value ? (catalog.value?.zones || []) : ZONES.map(z => ({ id: z.v, name: z.l })))
const anonGroups = computed(() => catalog.value?.groups || [])
let catalogSeq = 0
let catalogFlight = null
async function loadCatalog(force = false) {
  if (catalogFlight && !force) return catalogFlight
  const token = ++catalogSeq
  catalogLoading.value = true
  catalogError.value = ''
  const task = (async () => {
    try {
      const data = anonMode.value ? await api.tagsAnon() : await api.catalogCli()
      if (token !== catalogSeq) return false
      catalog.value = data
      if (!anonMode.value && !data?.available) catalogError.value = data?.reason_text || '账号分类暂不可用'
      return anonMode.value || !!data?.available
    } catch (e) {
      if (token === catalogSeq) catalogError.value = e.message || '分类读取失败'
      return false
    } finally {
      if (token === catalogSeq) {
        catalogLoading.value = false
        catalogFlight = null
      }
    }
  })()
  catalogFlight = task
  return task
}
function setAnonMode(value) {
  if (anonMode.value === value) return
  anonMode.value = value
  ++seq
  ++tagSeq
  ++catalogSeq
  catalogFlight = null
  catalog.value = null
  catalogError.value = ''
  loading.value = loadingMore.value = false
  tagLoading.value = tagLoadingMore.value = false
  movies.value = []
  tagResults.value = []
  activeTag.value = ''
  catPopOpen.value = ''
  tagBrowserOpen.value = false
  moreOpen.value = false
  kind.value = 'censored'
  period.value = 'latest'
  filters.value = makeFilters()
  anonFilter.value = ''
  cache.clear()
  rankCache.clear()
  void ensure()
}
function setAnonFilter(id) {
  anonFilter.value = anonFilter.value === id ? '' : id
  void fetchPage(kind.value, 1, false)
}

const period = ref('latest') // 'latest' 分类最新（可分页）；'day'/'week'/'month'/'top250' 榜单
/** 我的片单（只读）：想看/看过/最近浏览 + 用户清单 */
/** 分类索引 / 实体影片抽屉（CLI collections / code|series|maker|director|actor） */
const collectionsOpen = ref(false)
const entityOpen = ref(false)
const entityKind = ref('code')
const entityRef = ref('')
/** 分区（CLI --zone）：有码 / 无码 / 欧美 / FC2，默认有码 */
const ZONES = [
  { v: 'censored', l: '有码' },
  { v: 'uncensored', l: '无码' },
  { v: 'western', l: '欧美' },
  { v: 'fc2', l: 'FC2' },
  { v: 'anime', l: '动漫' },
]
const kind = ref('censored')
const movies = ref([])
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
const page = ref(1)
const hasMore = ref(false)
const reloading = ref(false)
const filtersStuck = ref(false) // 滑动时悬浮吸顶状态
/** 更多筛选抽屉：低频筛选（资源/方向）收进抽屉，常驻留浏览/分区/排序/分类分组 */
const moreOpen = ref(false)
const moreActive = computed(() => !!(filters.value.has_magnets || filters.value.order))
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0
let scrollTrailTimer = null

/** 题材筛选共用模组（标签云 / 标签读取状态 / 题材入口） */
const tagFilterRef = ref(null)
/** 标签云浮层是否打开（TagFilter 弹窗，按 tagGroup 过滤分组） */
const tagBrowserOpen = ref(false)
/** 标签浮层当前分组过滤（空串=全部分组） */
const tagGroup = ref('')
/** 分类 chip 的悬浮选项面板：当前展开的分组名（空串=收起） */
const catPopOpen = ref('')
const catPopStyle = ref({})
/** 当前标签浏览态：非空时页面显示该标签的影片网格，优先于标签云 */
const activeTag = ref('')
const tagPage = ref(1)
const tagLoading = ref(false)
const tagError = ref('')
const tagResults = ref([])


const tagHasMore = ref(true)

/** 打开标签云：重置标签浏览态（云可见需先退出已选题材内容） */
function onTagOpen() {
  tagSeq += 1
  activeTag.value = ''
  tagPage.value = 1
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
  tagLoadingMore.value = false
  scrollToTop()
}

/** 按题材按钮：展开标签云 / 收起只关云（不清已选题材的结果） */
function toggleTagBrowser() {
  // 收起：只关掉题材云；已选中的题材（activeTag）内容保留
  if (!tagBrowserOpen.value) tagGroup.value = ''
  tagBrowserOpen.value = !tagBrowserOpen.value
}

/** CLI 标签分组（按 /api/tags 返回顺序去重，用于顶部分组导航） */
const tagGroups = computed(() => {
  const list = tagFilterRef.value?.state?.tags || []
  const out = []
  const idx = new Map()
  for (const t of list) {
    const name = t?.group || '其他'
    // CLI v0.9.1 的「月份」分组数据异常，官网 /tags 也无月份筛选，跳过该组
    if (name === '月份') continue
    if (!idx.has(name)) {
      idx.set(name, out.length)
      out.push({ name, count: 0, needLogin: true })
    }
    out[idx.get(name)].count += 1
  }
  return out
})

/** 点分组 chip：打开标签浮层并只显示该分组标签；浮层跟随按钮位置（点子分类时才判登录） */
function openTagGroup(name, ev) {
  // 悬浮选项面板：再点同一分组收起；换分组直接切换内容
  if (catPopOpen.value === name) {
    catPopOpen.value = ''
    return
  }
  const rect = ev?.currentTarget?.getBoundingClientRect?.()
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1024
  const vh = typeof window !== 'undefined' ? window.innerHeight : 768
  if (rect) {
    const w = Math.min(420, vw - 24)
    const h = Math.min(vh * 0.6, 360)
    const left = Math.max(8, Math.min(rect.left, vw - w - 8))
    let top = rect.bottom + 6
    if (top + h > vh - 8) top = Math.max(8, rect.top - h - 6)
    catPopStyle.value = { left: `${left}px`, top: `${top}px`, width: `${w}px` }
  } else {
    catPopStyle.value = {}
  }
  catPopOpen.value = name
  tagGroup.value = name
  if (!tagFilterRef.value?.state?.tagsLoaded) void tagFilterRef.value?.loadTags?.()
}


/** 分组 chip 的选中回显文案：该组已有选择时显示所选内容 */
function groupSelectedLabel(group) {
  if (group === '年份') return filters.value.year || ''
  if (group === '基本') {
    if (!filters.value.main.length) return ''
    const map = { p: '可播放', z: '中字可播放', k: 'LTX破解可播放', m: '可下載', c: '含字幕', s: '單體影片', i: '含預覽圖', v: '含預覽視頻' }
    return filters.value.main.map((v) => map[v] || v).join('+')
  }
  // 内容标签组：本组已选标签名（多选拼接，最多 2 个 + 计数）
  const picked = (filters.value.tag || [])
    .map((id) => (tagFilterRef.value?.state?.tags || []).find((x) => x.id === id))
    .filter((t) => t && (t.group || '其他') === group)
  if (!picked.length) return ''
  const names = picked.map((t) => t.name)
  return names.length <= 2 ? names.join('+') : `${names[0]}+${names[1]} 等${names.length}个`
}

/** 悬浮面板点选：复用 onTagPick 路由，然后收起面板 */
function onCatPick(t) {
  if (lockedFilters(kind.value, 'tag')) { promptLogin(); return }
  onTagPick(t)
  catPopOpen.value = ''
}

let tagSeq = 0
const tagLoadingMore = ref(false)

/** 滑过的页面换题材后回到最顶部，并清掉吸顶态 */
function scrollToTop() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  filtersStuck.value = false
  lastScrollTop = 0
  lastScrollTs = 0
  if (scrollEl) scrollEl.scrollTop = 0
}

/** 关闭标签云：回列表 */
function closeTagBrowser() {
  tagBrowserOpen.value = false
}

/** 点标签：退出分类列表，进入该题材的影片浏览态 */
async function doTagSearch(tagId, page = 1) {
  if (!tagId) return
  if (lockedFilters(kind.value, 'tag')) { promptLogin(); return }
  if (anonMode.value || (!catalog.value && !await loadCatalog()) || !catalog.value?.available) return
  const token = ++tagSeq
  const first = page === 1
  if (tagId !== activeTag.value || first) tagResults.value = []
  activeTag.value = tagId
  tagPage.value = page
  if (first) {
    scrollToTop()
    tagLoading.value = true
    tagLoadingMore.value = false
  } else {
    tagLoadingMore.value = true
  }
  tagError.value = ''
  try {
    // 题材标签列表跟随当前分区（--zone），默认有码
    const d = await api.tagSearch(tagId, page, kind.value)
    if (token !== tagSeq) return
    const movies = d.movies || []
    tagResults.value = first ? movies : tagResults.value.concat(movies)
    // 标签列表每页约 40 部：不满一页视为已到底（滚动自动加载的停止条件）
    tagHasMore.value = movies.length >= 40
  } catch (e) {
    if (token !== tagSeq) return
    tagError.value = e.message
  } finally {
    if (token === tagSeq) {
      tagLoading.value = false
      tagLoadingMore.value = false
    }
  }
}

/** 标签结果加载下一页 */
function moreTag() {
  if (!pageVisible() || pagingDisabled.value) return
  if (!activeTag.value || tagLoading.value || tagLoadingMore.value) return
  void doTagSearch(activeTag.value, tagPage.value + 1)
}

/** 回到上一级：从影片浏览态回标签云；若标签云未开则回列表 */
function backToRank() {
  tagSeq += 1
  activeTag.value = ''
  tagPage.value = 1
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
  tagLoadingMore.value = false
  scrollToTop()
}

/** 题材浏览的下钻层：系统返回先退到标签云/列表，再退栏目 */
let tagLayerId = null
function tagBack() {
  tagLayerId = null
  if (activeTag.value) backToRank()
  else if (tagBrowserOpen.value) closeTagBrowser()
  nextTick(() => {
    if ((activeTag.value || tagBrowserOpen.value) && !tagLayerId) {
      tagLayerId = pushBackLayer(tagBack)
    }
  })
}
// 详情页点标签进来：直接进该题材的影片浏览态
watch(tagIntent, (v) => {
  if (!v?.id) return
  tagBrowserOpen.value = false
  doTagSearch(v.id)
  tagIntent.value = null
}, { immediate: true })

watch([tagBrowserOpen, activeTag], () => {
  const drilling = tagBrowserOpen.value || !!activeTag.value
  if (drilling && !tagLayerId) tagLayerId = pushBackLayer(tagBack)
  else if (!drilling && tagLayerId) {
    const id = tagLayerId
    tagLayerId = null
    popBackLayer(id)
  }
})

const activeTagName = computed(
  () =>
    (tagFilterRef.value?.state?.tags || []).find((t) => t.id === activeTag.value)?.name ||
    activeTag.value,
)

function onMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) {
    // 节流窗口内的滚动不能丢：惯性滚动最后一条常被节流吞掉，安排一次尾随补判
    if (!scrollTrailTimer) {
      scrollTrailTimer = setTimeout(() => {
        scrollTrailTimer = null
        applyMainScroll()
      }, 50)
    }
    return
  }
  lastScrollTs = now
  applyMainScroll()
}

function applyMainScroll() {
  if (!scrollEl) return
  const top = scrollEl.scrollTop
  // 吸顶按当前位置重判（和切页同步同一口径）：过顶吸顶、回顶解除、中间保持
  const state = resolveStuckState(top)
  if (state !== null) filtersStuck.value = state
  lastScrollTop = top
  clearTimeout(autoPageTimer)
  // 均衡/宽松档在页面可见、无排队/预热/在途请求时自动翻页；保守档仅手动翻页。
  if (scrollEl.scrollHeight - top - scrollEl.clientHeight < 240
      && canAutoPage(riskState, pageVisible(), Date.now(), lastAutoPage)) {
    autoPageTimer = setTimeout(() => {
      if (!canAutoPage(riskState, pageVisible(), Date.now(), lastAutoPage)) return
      if (!scrollBound || !scrollEl || scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight >= 240) return
      lastAutoPage = Date.now()
      if (activeTag.value) { if (tagHasMore.value) moreTag() }
      else if (!tagBrowserOpen.value) loadMore()
    }, 1200)
  }
}

/**
 * 滚动监听只在视图激活时挂到 .app-main 上：
 * KeepAlive 下切走栏目不会 unmount，若在 onMounted 绑定，
 * 隐藏的发现页会在别的页面滚到底时偷偷自动翻页。
 */
let autoPageTimer = null
let lastAutoPage = 0
usePageVisibility(() => {
  clearTimeout(autoPageTimer)
  clearTimeout(scrollTrailTimer)
  scrollTrailTimer = null
})
let scrollBound = false
let viewActive = false
function bindScroll() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  if (!scrollEl || scrollBound) return
  scrollBound = true
  lastScrollTop = scrollEl.scrollTop
  lastScrollTs = 0
  scrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}
function unbindScroll() {
  clearTimeout(autoPageTimer)
  if (!scrollBound) return
  scrollBound = false
  scrollEl?.removeEventListener('scroll', onMainScroll)
  if (scrollTrailTimer) {
    clearTimeout(scrollTrailTimer)
    scrollTrailTimer = null
  }
}

const goListsPage = () => window.dispatchEvent(new CustomEvent('teaching:go-lists'))

onMounted(() => {
  ensure()
})
onActivated(() => {
  viewActive = true
  bindScroll()
  // App 在 nextTick 里恢复栏目的滚动位置（rAF 落地）：同步基准并按当前位置重判吸顶态
  nextTick(() => {
    syncStuckOnActivate(scrollEl, filtersStuck, (top) => {
      lastScrollTop = top
    })
  })
  // 切回来时刷新入库角标 + 下载状态（不动列表、页码和滚动位置）
  ensureNumbers(
    movies.value.map((m) => m.number).filter(Boolean),
    true,
  )
  void refreshStatesQuiet()
})
onDeactivated(() => {
  viewActive = false
  unbindScroll()
})
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})

/** 浏览区：最新（分类列表，可分页）/ 日榜·周榜·月榜（榜单，源站固定 60 部无翻页）/ TOP250（登录态） */
const PERIODS = [
  { k: 'latest', label: '最新' },
  { k: 'day', label: '日榜' },
  { k: 'week', label: '周榜' },
  { k: 'month', label: '月榜' },
  { k: 'top250', label: 'TOP250' },
]

const isRank = computed(() => period.value !== 'latest')

/** 发现页筛选（仅「最新」分类列表生效）：默认全空，请求与旧版完全一致 */
const BROWSE_SORTS = [
  { v: '', l: '默认' },
  { v: 'hit', l: '热度' },
  { v: 'release', l: '最新发行' },
  { v: 'score', l: '评分' },
  { v: 'update', l: '更新' },
  { v: 'want_watch_count', l: '想看' },
  { v: 'watched_count', l: '看过' },
]
const BROWSE_ORDERS = [
  { v: '', l: '默认' },
  { v: 'desc', l: '降序' },
  { v: 'asc', l: '升序' },
]
function makeFilters() {
  return { year: '', month: 0, has_magnets: false, sort: '', main: [], order: '', tag: [] }
}
const filters = ref(makeFilters())
function filterSig(f = filters.value) {
  const main = [...(f.main || [])].sort().join(',')
  const tag = [...(f.tag || [])].sort().join(',')
  return `${f.year || ''}:${Number(f.month) || 0}:${f.has_magnets ? 1 : 0}:${f.sort || ''}:${main}:${f.order || ''}:${tag}`
}
function cacheKeyFor(k, f = filters.value) {
  return `${anonMode.value ? 'anon' : 'account'}|${k}|${anonMode.value ? anonFilter.value : filterSig(f)}`
}

function toggleMultiFilter(key, val) {
  const cur = Array.isArray(filters.value[key]) ? filters.value[key] : []
  const next = cur.includes(val) ? cur.filter((x) => x !== val) : [...cur, val]
  patchFilters({ [key]: next })
}

/** 榜单缓存：key `${period}:${kind}`（源站不分页，一次 60 部） */
const rankCache = new Map()

const cache = new Map() // `kind|筛选签名` -> { items, page, hasMore } 分类最新首屏缓存

let seq = 0

/**
 * 榜单（javdb /api/rankings）：日/周/月 × 类型，源站固定 60 部、无下一页。
 * 命中本地缓存秒切；force=true 重新抓一次。
 */
async function fetchRank(targetPeriod, targetKind, force = false) {
  if (anonMode.value || !catalog.value?.available) return
  if (lockedPeriod(targetPeriod)) { promptLogin(); return }
  const key = `${targetPeriod}:${targetKind}`
  if (!force && rankCache.has(key)) {
    const hit = rankCache.get(key) || {}
    movies.value = Array.isArray(hit) ? hit.slice() : (hit.items || []).slice()
    page.value = hit.page || 1
    hasMore.value = !!hit.hasMore
    error.value = ''
    return
  }
  const token = ++seq
  loading.value = true
  loadingMore.value = false
  hasMore.value = false
  error.value = ''
  try {
    const d =
      targetPeriod === 'top250'
        ? await api.javdbTop250({ page: 1, limit: 40, zone: targetKind })
        : await api.rankings(targetPeriod, targetKind)
    if (token !== seq) return
    movies.value = d.movies || []
    page.value = 1
    // 日/周/月榜源站固定 60 部无下一页；TOP250 可翻页
    hasMore.value = targetPeriod === 'top250' ? !!d.has_more : false
    rankCache.set(key, { items: movies.value.slice(), page: page.value, hasMore: hasMore.value })
  } catch (e) {
    if (token !== seq) return
    error.value = e.message
  } finally {
    if (token === seq) loading.value = false
  }
}

/**
 * 取源站某一页（javdb 分类列表，40 部/页）。
 * append=true 时并入现有列表（番号去重）；切分类/刷新则整页替换。
 */
async function fetchPage(targetKind, targetPage, append) {
  if (lockedZone(targetKind)) { promptLogin(); return }
  if (!catalog.value && !await loadCatalog()) return
  if (!anonMode.value && !catalog.value?.available) return
  const token = ++seq
  const f = { ...filters.value }
  const ck = cacheKeyFor(targetKind, f)
  if (append) loadingMore.value = true
  else loading.value = true
  if (!append) error.value = ''

  try {
    const d = anonMode.value
      ? await api.discoverAnon(targetKind, targetPage, anonFilter.value)
      : await api.discoverCli(targetKind, targetPage, f)
    if (token !== seq) return

    const list = d.movies || []
    if (append) {
      const seen = new Set(movies.value.map((m) => m.id || m.number))
      movies.value = movies.value.concat(list.filter((m) => !seen.has(m.id || m.number)))
    } else {
      movies.value = list
    }
    page.value = Number(d.page) || targetPage
    hasMore.value = !!d.has_more
    cache.set(ck, { items: movies.value.slice(), page: page.value, hasMore: hasMore.value })
  } catch (e) {
    if (token !== seq) return
    if (append) {
      toast('加载下一页失败：' + e.message, 'warn', 2500)
      return
    }
    error.value = e.message
  } finally {
    if (token === seq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

/**
 * 切回栏目时的静默刷新：只把第一页最新的下载状态合并回现有卡片。
 * 不替换列表、不改页码、不打断滚动位置；新片仍由刷新按钮主动拉。
 * 下载页暂停/重试/删除后切回来，卡片角标才能跟着变。
 */
let stateRefreshAt = 0
async function refreshStatesQuiet() {
  if (anonMode.value || !catalog.value?.available) return
  if (!movies.value.length || loading.value || loadingMore.value || reloading.value) return
  if (Date.now() - stateRefreshAt < 1500) return
  stateRefreshAt = Date.now()
  const targetPeriod = period.value
  const targetKind = kind.value
  const f = { ...filters.value }
  const targetSig = filterSig(f)
  const ck = cacheKeyFor(targetKind, f)
  const rank = targetPeriod !== 'latest'
  try {
    const d = rank
      ? targetPeriod === 'top250'
        ? await api.javdbTop250({ page: 1, limit: 40, zone: targetKind })
        : await api.rankings(targetPeriod, targetKind)
      : await api.discoverCli(targetKind, 1, f)
    if (
      period.value !== targetPeriod ||
      kind.value !== targetKind ||
      filterSig() !== targetSig
    ) {
      return
    }
    const list = d.movies || []
    if (!list.length) return

    const byKey = new Map()
    for (const m of list) {
      if (m.id) byKey.set(String(m.id), m)
      if (m.number) byKey.set(String(m.number), m)
    }
    const merged = movies.value.map((m) => {
      const f = byKey.get(String(m.id || '')) || byKey.get(String(m.number || ''))
      if (!f) return m
      return { ...m, dl_state: f.dl_state || '', downloaded: !!f.downloaded }
    })
    movies.value = merged

    // 同步清掉这些番号的前端临时态（busy 提交中除外），让后端台账态生效
    const freshNums = new Set(list.map((m) => String(m.number || '')).filter(Boolean))
    const nextLocal = { ...dlState.value }
    let changed = false
    for (const k of Object.keys(nextLocal)) {
      if (nextLocal[k] === 'busy' || !freshNums.has(k)) continue
      delete nextLocal[k]
      changed = true
    }
    if (changed) dlState.value = nextLocal

    if (rank) {
      const rk = `${targetPeriod}:${targetKind}`
      const prev = rankCache.get(rk)
      rankCache.set(rk, {
        items: merged,
        page: (prev && !Array.isArray(prev) && prev.page) || 1,
        hasMore: !!(prev && !Array.isArray(prev) && prev.hasMore),
      })
    } else {
      const hit = cache.get(ck)
      if (hit) {
        const freshByNum = new Map(merged.map((m) => [String(m.number || ''), m]))
        cache.set(ck, {
          ...hit,
          items: hit.items.map((m) => freshByNum.get(String(m.number || '')) || m),
        })
      }
    }
  } catch {
    /* 静默刷新失败不影响已有列表 */
  }
}

// 详情页弹层压在本页上时不会触发 onActivated，推完下载后据此静默合并状态
watch(dlRevision, () => {
  if (viewActive) void refreshStatesQuiet()
})

/** 首次进入：有数据就什么都不做 */
async function ensure() {
  if (movies.value.length || loading.value) return
  if (!catalog.value && !await loadCatalog()) return
  void fetchPage(kind.value, 1, false)
}

/** 切回「最新」：有缓存秒回，没有就抓第一页 */
function restoreLatest() {
  error.value = ''
  const hit = cache.get(cacheKeyFor(kind.value))
  if (hit) {
    movies.value = hit.items.slice()
    page.value = hit.page
    hasMore.value = hit.hasMore
  } else {
    movies.value = []
    page.value = 1
    hasMore.value = false
    void fetchPage(kind.value, 1, false)
  }
}

function switchPeriod(p) {
  if (period.value === p) return
  if (lockedPeriod(p)) { promptLogin(); return }
  period.value = p
  if (isRank.value) {
    void fetchRank(p, kind.value)
  } else restoreLatest()
}

/** 切分区（CLI --zone）：当前态按同一分区刷新；榜单与标签浏览态同步切换 */
function setKind(k) {
  if (kind.value === k) return
  if (lockedZone(k)) { promptLogin(); return }
  kind.value = k
  anonFilter.value = ''
  catPopOpen.value = ''
  if (activeTag.value) {
    void doTagSearch(activeTag.value, 1)
    return
  }
  if (isRank.value) void fetchRank(period.value, kind.value)
  else restoreLatest()
}

/** 分类分组浮层清除本组选择 */
function clearGroup(name) {
  if (name === '年份') routeFilterPatch({ year: '' })
  else if (name === '基本') routeFilterPatch({ main: [] })
  else {
    const ids = new Set(
      (tagFilterRef.value?.state?.tags || [])
        .filter((t) => (t.group || '其他') === name)
        .map((t) => t.id),
    )
    routeFilterPatch({ tag: filters.value.tag.filter((id) => !ids.has(id)) })
  }
  catPopOpen.value = ''
}

function openCollectionEntity(e) {
  if (!e?.kind || !e?.ref) return
  entityKind.value = e.kind
  entityRef.value = e.ref
  entityOpen.value = true
}

/** 改筛选：回到第 1 页重新加载（筛选仅作用于「最新」分类列表） */
function patchFilters(patch) {
  if (anonMode.value || !catalog.value?.available) return
  filters.value = { ...filters.value, ...patch }
  if (isRank.value) return
  scrollToTop()
  void fetchPage(kind.value, 1, false)
}

function setFilter(key, val) {
  if (!loggedIn.value) { promptLogin(); return }
  patchFilters({ [key]: val })
}

/** 排序方向仅「最新发行」下实测部分生效；切到其它排序时清掉方向 */
function setSort(v) {
  if (!loggedIn.value) { promptLogin(); return }
  patchFilters(v === 'release' ? { sort: v } : { sort: v, order: '' })
}

/** 「基本」组可映射到 CLI --main 白名单的标签 id（与源站 8 个标签一致，含 z/k） */
const MAIN_PICK_IDS = new Set(['p', 'z', 'k', 'm', 'c', 's', 'i', 'v'])

/** 年份/基本组标签统一落到 filters 筛选：关闭浮层、切回最新（榜单不带筛选）、刷新列表 */
function routeFilterPatch(patch) {
  tagBrowserOpen.value = false
  if (isRank.value) period.value = 'latest'
  patchFilters(patch)
}

/** 「基本」组标签 toggle 进 main 多选；返回 false 表示该标签无 CLI 参数对应 */
function toggleMainTag(id) {
  if (!MAIN_PICK_IDS.has(id)) return false
  const cur = Array.isArray(filters.value.main) ? filters.value.main : []
  const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]
  routeFilterPatch({ main: next })
  return true
}

/** 标签浮层点选路由：年份/基本走筛选参数，其它组仍走题材浏览（--tag） */
function onTagPick(t) {
  const id = String(t?.id || '')
  const name = String(t?.name || '').trim()
  const group = t?.group || tagGroup.value || '其他'
  // 官网 /tags 与 CLI --month 均无月份筛选，旧月份组数据不再路由
  if (group === '月份') return
  if (group === '年份') {
    if (/^\d{4}$/.test(name)) {
      routeFilterPatch({ year: String(filters.value.year || '') === name ? '' : name })
    } else {
      tagBrowserOpen.value = false
    }
    return
  }
  if (group === '基本') {
    if (!toggleMainTag(id)) tagBrowserOpen.value = false
    return
  }
  // 内容标签组：多选 toggle（与主分类一致），列表随筛选刷新
  toggleMultiFilter('tag', id)
  catPopOpen.value = ''
}

/** TOP250 下一页（CLI top250 --page），并入当前列表 */
async function fetchTop250More() {
  if (loading.value || loadingMore.value || period.value !== 'top250') return
  const token = ++seq
  loadingMore.value = true
  try {
    const next = page.value + 1
    const d = await api.javdbTop250({ page: next, limit: 40, zone: kind.value })
    if (token !== seq) return
    const seen = new Set(movies.value.map((m) => m.id || m.number))
    const more = (d.movies || []).filter((m) => !seen.has(m.id || m.number))
    movies.value = movies.value.concat(more)
    page.value = next
    hasMore.value = !!d.has_more
    rankCache.set(`top250:${kind.value}`, {
      items: movies.value.slice(),
      page: page.value,
      hasMore: hasMore.value,
    })
  } catch (e) {
    if (token !== seq) return
    toast('加载下一页失败：' + e.message, 'warn', 2500)
  } finally {
    if (token === seq) loadingMore.value = false
  }
}

function loadMore() {
  if (!pageVisible() || pagingDisabled.value) return
  if (loading.value || loadingMore.value) return
  if (period.value === 'top250') {
    if (hasMore.value) void fetchTop250More()
    return
  }
  if (isRank.value || !hasMore.value) return
  void fetchPage(kind.value, page.value + 1, true)
}

function retry() {
  if (isRank.value) void fetchRank(period.value, kind.value)
  else void fetchPage(kind.value, 1, false)
}

async function reload() {
  if (reloading.value) return
  const before = new Set(movies.value.map((m) => String(m.number || '')))

  reloading.value = true
  toast('正在刷新…', 'info', 1600)
  try {
    if (isRank.value) await fetchRank(period.value, kind.value, true)
    else await fetchPage(kind.value, 1, false)
    if (error.value) return
    // 明确告诉用户有没有新内容 —— 刷新后数据没变不等于按钮坏了
    const fresh = movies.value.filter((m) => !before.has(String(m.number || ''))).length
    if (fresh > 0) {
      toast(`已更新，新增 ${fresh} 部`, 'ok', 2000)
    } else if (movies.value.length) {
      toast('已是最新，暂无新片', 'ok', 2000)
    } else {
      toast('没有取到数据，换个分类或稍后再试', 'warn', 2400)
    }
  } finally {
    reloading.value = false
  }
}

/* ------------------------------------------------------------------ *
 * 卡片下载
 * ------------------------------------------------------------------ *
 * 列表接口只给「磁力数量」，没有真实磁力链接。
 * 点下载时才去 /api/detail?with_magnets=true 取真实磁力列表。
 *
 *   磁力 >= 2 条 → 弹 PickDialog 让用户挑版本
 *   只有 1 条     → 直接推下载器
 *   0 条         → 提示没有磁力
 * ------------------------------------------------------------------ */

/** 前端临时态：番号 → 'busy' | 'done' | 'nodl'（会话内有效，刷新后由后端台账接管） */
const dlState = ref({})

/** 详情请求缓存：同一部片反复点不重复打接口 */
const detailCache = ref({})

const pickOpen = ref(false)
const pickGroup = ref(null)

const pickRowState = computed(() => {
  const g = pickGroup.value
  if (!g) return {}
  const st = dlState.value[g.number] || g.dlState || ''
  const out = {}
  for (const t of g.torrents || []) {
    out[torrentKey(t)] = st === 'done' ? 'done' : st === 'busy' ? 'busy' : ''
  }
  return out
})

function torrentKey(t) {
  return String(t?.hash || t?.magnet || '')
}

/**
 * 卡片实际显示的状态：前端临时态 > 后端台账态。
 * 刚推完那一刻台账还没同步，必须让「已提交」盖住台账的旧值。
 */
function stateOf(movie) {
  const num = movie?.number || ''
  if (!num) return ''
  const local = dlState.value[num]
  if (local) return local
  return movie?.dl_state || ''
}

function setState(number, v) {
  dlState.value = { ...dlState.value, [number]: v }
}

/** 取磁力列表：先缓存，再打 /api/detail */
async function fetchMagnets(movie) {
  const num = movie.number || ''
  if (!num) return []
  if (detailCache.value[num]) return detailCache.value[num]

  const d = await api.detail(num, movie.id || '', true)
  const data = d?.data || d || {}
  const list = Array.isArray(data.magnets) ? data.magnets : []
  detailCache.value = { ...detailCache.value, [num]: list }
  return list
}

/** 点卡片下载按钮 */
async function onDownload(movie) {
  const num = movie.number || ''
  if (!num) {
    toast('这个条目没有番号', 'err')
    return
  }
  // 只有「不可下载」的状态才拦截。已下载/已暂停/曾下载都允许再点（洗版/重下）。
  if (dlDisabled(stateOf(movie))) return

  setState(num, 'busy')
  try {
    const list = await fetchMagnets(movie)

    if (!list.length) {
      setState(num, 'nodl')
      toast(`${num} 没有磁力，可以进详情页找 PT 种子`, 'warn', 3200)
      return
    }

    const group = {
      number: num,
      title: posterTitle(movie) || movie.title || num,
      dlState: movie.dl_state || '',
      torrents: list.map((m) => ({
        hash: m.hash || '',
        magnet: m.magnet || m.link || '',
        size: (Number(m.size_mb) || 0) * 1024 ** 2,
        has_sub: !!m.cnsub,
        hd: !!m.hd,
        resolution: m.resolution || (m.hd ? 'hd' : ''),
        site_name: m.source || '磁力',
        seeders: m.seeders ?? 0,
        title: m.name || num,
      })),
    }

    // 有资源就弹选择框让用户挑；只有确实没有磁力时才走直接下单
    if (group.torrents.length >= 1) {
      pickGroup.value = group
      pickOpen.value = true
      setState(num, '')
      return
    }

    await pushMagnet(group.torrents[0], group)
  } catch (e) {
    setState(num, '')
    toast(e.message || '获取磁力失败，稍后再试', 'err', 4000)
  }
}

/** 真正推送一条磁力到下载器 */
async function pushMagnet(t, group) {
  const num = group?.number || ''
  const link = t?.magnet || ''
  if (!link) {
    toast('这条磁力缺少链接', 'err')
    return
  }

  setState(num, 'busy')
  try {
    const r = await api.magnetDownload({
      magnet: link,
      hash: t.hash || '',
      title: t.title || num,
      number: num,
      size_mb: Math.round((Number(t.size) || 0) / 1024 ** 2),
    })
    setState(num, 'done')
    toast(r?.message || `已推送：${num}`, 'ok')
  } catch (e) {
    setState(num, '')
    toast(e.message || '推送失败', 'err', 4000)
  }
}

function onPickDownload(t, group) {
  void pushMagnet(t, group)
}

onMounted(() => ensure())
</script>

<template>
  <div class="view">
    <!-- 筛选：浏览/分区/排序 + 分类分组；资源与方向收进右下「更多」 -->
    <FilterBar
      v-if="!anonMode && catalog?.available"
      class="card cat-card"
      :stuck="filtersStuck"
      type-row-full
      :show-reload="false"
      show-more
      :more-open="moreOpen"
      :more-active="moreActive"
      @toggle-more="moreOpen = !moreOpen"
    >
      <div class="filters-row period-row" role="group" aria-label="浏览">
        <span class="dim-tag">浏览</span>
        <button
          v-for="p in PERIODS.filter(p => p.k !== 'top250')"
          :key="p.k"
          type="button"
          class="chip"
          :class="{ active: period === p.k }"
          :aria-pressed="period === p.k"
          @click="switchPeriod(p.k)"
        >
          {{ p.label }}
        </button>
      </div>
      <div class="filters-row zone-row" role="group" aria-label="影片分区">
        <span class="dim-tag">分区</span>
        <button
          v-for="z in ZONES"
          :key="'zone-' + z.v"
          type="button"
          class="chip"
          :class="{ active: kind === z.v }"
          :aria-pressed="kind === z.v"
          @click="setKind(z.v)"
        >
          {{ z.l }}
        </button>
      </div>
      <template #more>
        <div class="filters-row" role="group" aria-label="其他浏览方式">
          <button
            v-for="p in PERIODS.filter(p => p.k === 'top250')"
            :key="p.k"
            type="button"
            class="chip"
            :class="{ active: period === p.k }"
            :aria-pressed="period === p.k"
            @click="switchPeriod(p.k)"
          >{{ p.label }}</button>
          <button type="button" class="chip my-lists-chip" @click="goListsPage">我的片单</button>
          <button type="button" class="chip tool-chip" aria-haspopup="dialog" @click="collectionsOpen = true">分类索引</button>
        </div>
        <div class="filters-row" role="group" aria-label="排序方式">
          <span class="dim-tag">排序</span>
          <button
            v-for="s in BROWSE_SORTS"
            :key="'sort-' + s.v"
            type="button"
            class="chip"
            :class="{ active: filters.sort === s.v }"
            :aria-pressed="filters.sort === s.v"
            @click="setSort(s.v)"
          >{{ s.l }}</button>
        </div>
        <div class="filters-row" role="group" aria-label="是否有磁力">
          <span class="dim-tag">资源</span>
          <button type="button" class="chip" :class="{ active: filters.has_magnets }" :aria-pressed="filters.has_magnets" @click="setFilter('has_magnets', !filters.has_magnets)">有磁力</button>
        </div>
        <div v-if="filters.sort === 'release'" class="filters-row" role="group" aria-label="排序方向">
          <span class="dim-tag">方向</span>
          <button v-for="o in BROWSE_ORDERS" :key="'order-' + o.v" type="button" class="chip" :class="{ active: filters.order === o.v }" :aria-pressed="filters.order === o.v" @click="setFilter('order', o.v)">{{ o.l }}</button>
        </div>
        <div v-if="filters.sort === 'release' && filters.has_magnets" class="filters-row" role="note">
          <span class="dim-tag">提示</span>
          <span>最新发行排序暂不支持同时筛选有磁力</span>
        </div>
      </template>
      <span class="filters-break" aria-hidden="true"></span>
      <div class="filters-row type-row" role="group" aria-label="标签分类">
        <span class="dim-tag">分类</span>
        <button
          v-for="g in tagGroups"
          :key="'grp-' + g.name"
          type="button"
          class="chip"
          :class="{ active: catPopOpen === g.name || groupSelectedLabel(g.name) }"
          :aria-pressed="catPopOpen === g.name"
          :aria-expanded="catPopOpen === g.name"
          @click="openTagGroup(g.name, $event)"
        >
          {{ groupSelectedLabel(g.name) || g.name }}
        </button>
        <button
          v-if="!tagGroups.length && tagFilterRef?.state?.tagsError"
          type="button"
          class="chip"
          @click="tagFilterRef?.loadTags?.(true)"
        >
          重试标签
        </button>
      </div>
    </FilterBar>

    <div v-if="catalogLoading || catalogError" class="catalog-status" role="status" aria-live="polite">
      <p v-if="catalogLoading">正在读取本地分类…</p>
      <template v-else-if="catalogError">
        <p>{{ catalogError }}，不会自动请求网站或切换分类。</p>
        <div class="catalog-actions">
          <button v-if="!anonMode" class="btn" type="button" @click="setAnonMode(true)">改用匿名分类浏览</button>
          <button class="btn btn-ghost" type="button" @click="loadCatalog(true).then(ok => ok && ensure())">重试</button>
        </div>
      </template>
    </div>
    <FilterBar v-if="anonMode && catalog" class="card cat-card" :show-reload="false">
      <div class="filters-row" role="group" aria-label="匿名影片分区">
        <button v-for="z in zones" :key="z.id" class="chip" type="button" :class="{active: kind === z.id}" @click="setKind(z.id)">{{ z.name }}</button>
      </div>
      <div v-for="g in anonGroups" :key="g.id" class="filters-row" role="group" :aria-label="g.name">
        <button v-for="item in g.items.filter(i => !i.kind || i.kind === kind)" :key="item.id" class="chip" type="button" :class="{active: anonFilter === item.id}" @click="setAnonFilter(item.id)">{{ item.name }}</button>
      </div>
    </FilterBar>


    <!-- 分类悬浮选项面板：点分组 chip 展开该组标签，选中后 chip 回显 -->
    <Teleport to="body">
      <div v-if="catPopOpen" class="cat-pop-mask" @click.self="catPopOpen = ''">
        <div class="cat-pop" role="menu" :aria-label="`${catPopOpen} 选项`" :style="catPopStyle">
          <div class="cat-pop-head">
            <span class="cat-pop-title">{{ catPopOpen }}</span>
            <span class="cat-pop-actions">
              <button
                v-if="groupSelectedLabel(catPopOpen)"
                class="cat-pop-close"
                type="button"
                @click="clearGroup(catPopOpen)"
              >
                清除
              </button>
              <button class="cat-pop-close" type="button" @click="catPopOpen = ''">收起</button>
            </span>
          </div>
          <div class="cat-pop-body">
            <button
              v-for="t in (tagFilterRef?.state?.tags || []).filter((x) => (x.group || '其他') === catPopOpen)"
              :key="'catpop-' + t.id"
              type="button"
              class="chip"
              :class="{ active: filters.year === t.name || filters.main.includes(t.id) || filters.tag.includes(t.id) }"
              @click="onCatPick(t)"
            >
              {{ t.name }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- 题材云（按题材入口，未选中题材） -->
    <TagFilter
      v-if="!anonMode && catalog?.available"
      ref="tagFilterRef"
      :catalog="catalog"
      v-model:open="tagBrowserOpen"
      :active="activeTag"
      :group="tagGroup"
      note="按题材浏览"
      back-label="关闭"
      @open="onTagOpen"
      @pick="onTagPick"
    />


    <!-- 标签浏览态（已选中某个题材）：返回按钮 + 影片网格 -->
    <template v-if="activeTag">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" type="button" @click="backToRank">返回</button>
        <p class="view-note">最新 · {{ activeTagName }}，共 {{ tagResults.length }} 部</p>
      </div>
      <div v-if="tagLoading && !tagResults.length" class="grid archive-grid" aria-busy="true" aria-label="正在加载标签影片">
        <div v-for="i in 8" :key="i" class="skel-card">
          <div class="skeleton skel-cover"></div>
          <div class="skeleton skel-line"></div>
          <div class="skeleton skel-line short"></div>
        </div>
      </div>
      <div v-else-if="tagError" class="errbar">
        <span>{{ tagError }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="doTagSearch(activeTag)">重试</button>
      </div>
      <div v-else-if="!tagResults.length" class="empty">
        <p class="empty-title">「{{ activeTagName }}」下暂无影片</p>
        <p class="empty-desc">换个题材标签看看，或返回列表。</p>
      </div>
      <div v-else :key="'tag-' + activeTag" class="grid archive-grid">
        <PosterCard
          v-for="(m, i) in tagResults"
          :key="m.id || m.number"
          :movie="m"
          :show-badges="false"
          :badge-items="posterBadgeItems(m)"
          :promo="posterPromo(m)"
          show-download
          :eager="i < 6"
          :priority="i === 0"
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        >
        </PosterCard>
      </div>
      <div v-if="tagResults.length" class="tag-more">
        <button v-if="tagHasMore" class="btn btn-ghost" type="button" :disabled="tagLoadingMore || pagingDisabled" :title="pagingHint" @click="moreTag">
          {{ tagLoadingMore ? '加载中…' : (pagingHint || '加载更多') }}
        </button>
        <span v-else class="foot-end">已到底部</span>
      </div>
    </template>

    <!-- 分类列表现态（已选题材结果时隐藏；题材云为浮窗，不隐藏列表） -->
    <template v-if="!activeTag && (anonMode || catalog?.available)">
      <!-- 加载骨架 -->
      <div v-if="loading && !movies.length" class="grid archive-grid" aria-busy="true" aria-label="正在加载列表">
        <div v-for="i in 8" :key="i" class="skel-card">
          <div class="skeleton skel-cover"></div>
          <div class="skeleton skel-line"></div>
          <div class="skeleton skel-line short"></div>
        </div>
      </div>

      <div v-else-if="error" class="errbar">
        <span>{{ error }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="retry">重试</button>
      </div>

      <div v-else-if="!movies.length" class="empty">
        <p class="empty-title">这个分类暂无数据</p>
        <p class="empty-desc">换个分区或筛选条件再看看。</p>
      </div>

      <div v-else :key="period" class="grid archive-grid">
        <PosterCard
          v-for="(m, i) in movies"
          :key="m.id || m.number"
          :movie="m"
          :show-badges="false"
          :badge-items="posterBadgeItems(m)"
          :promo="posterPromo(m)"
          show-download
          :eager="i < 6"
          :priority="i === 0"
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        >
        </PosterCard>
      </div>

      <!-- 加载更多（源站下一页） -->
      <div v-if="!loading && !error && movies.length" class="tag-more">
        <button v-if="hasMore" class="btn btn-ghost" type="button" :disabled="loadingMore || pagingDisabled" :title="pagingHint" @click="loadMore">
          {{ loadingMore ? '加载中…' : (pagingHint || '加载更多') }}
        </button>
        <span v-else class="foot-end">已到底部</span>
      </div>
    </template>

    <!-- 我的片单：只读 -->
    <JavdbCollectionsSheet v-model="collectionsOpen" @entity="openCollectionEntity" />
    <JavdbEntitySheet
      v-model="entityOpen"
      :kind="entityKind"
      :ref-name="entityRef"
      @open="emit('open', $event)"
    />

    <!-- 多磁力选种弹层 -->
    <PickDialog
      v-model="pickOpen"
      :group="pickGroup"
      :row-state="pickRowState"
      @download="onPickDownload"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
}
.catalog-status {
  font-size: var(--fs-headline);
  color: var(--tx-1);
  margin-block: 12px;
}
.catalog-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

/* 当前榜单说明：一行小字，交代上下文 */
.view-note {
  margin-bottom: 12px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
/* 标签浏览态头部：返回按钮 + 说明 */
.tag-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 2px 0 12px;
}
.tag-head .view-note {
  margin: 0;
}
.tag-more {
  display: flex;
  justify-content: center;
  margin-top: 20px;
}
.tag-more .btn {
  min-width: 132px;
}
.tag-more .foot-end {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
.tool-chip {
  position: relative;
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
/* 列表/标签云整批进场：切分类、切题材时柔和接上，不逐卡乱动 */
@media (prefers-reduced-motion: no-preference) {
  .grid {
    animation: discover-in var(--t-view) var(--ease-out) both;
  }
  .tag-head {
    animation: discover-fade var(--t-fast) var(--ease-out) both;
  }
}
@keyframes discover-in {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes discover-fade {
  from { opacity: 0; }
  to { opacity: 1; }
}

/* 网格列数/间距统一用全局 .archive-grid（P2-2），这里不再重复断点 */

/* ---------- 分类/筛选区响应式 ---------- */
.view :deep(.filters-inner) {
  padding-inline: 13px;
  box-sizing: border-box;
}
/* 桌面宽屏才允许行内换行（手机/平板保留原单行横滑排版） */
@media (min-width: 768px) {
  .view :deep(.filters-row) {
    flex-wrap: wrap;
    overflow-x: visible;
    row-gap: 8px;
  }
}
/* 三行分类栏各自独占一行：浏览 / 分区 / 主分类，不并排合并（吸顶折叠态除外） */
.view :deep(.filters:not(.stuck) .filters-inner.type-row-full .period-row),
.view :deep(.filters:not(.stuck) .filters-inner.type-row-full .zone-row),
.view :deep(.filters:not(.stuck) .filters-inner.type-row-full .type-row) {
  flex: 1 1 100%;
  width: 100%;
  max-width: 100%;
}
.view :deep(.filters:not(.stuck) .filters-inner.type-row-full .filters-break) {
  display: none;
}
/* ---------- 骨架 ---------- */
.skel-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.skel-cover {
  aspect-ratio: 377 / 538;
  border-radius: var(--r-m);
}
.skel-line {
  height: 10px;
  border-radius: var(--r-s);
}
.skel-line.short {
  width: 55%;
}

</style>
