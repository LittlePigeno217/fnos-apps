<script setup>
/**
 * 发现 — 分类最新（javdb 分类列表，按源站翻页）。
 *
 * 数据：/api/discover（javdb 官网 /tags?c10=1，每页约 40 部，支持 page 翻页）。
 * 旧版是榜单（/api/rankings，源站固定 60 部无翻页），按用户选择改为可分页的分类列表。
 * 布局：海报网格；列数统一走全局 .archive-grid（手机 2–3 列 / 平板 3–4 列 / 桌面 4–5 列封顶）
 */
import { ref, computed, watch, nextTick, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { api } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { tagIntent } from '../composables/tagIntent'
import { toast } from '../store'
import PosterCard from '../components/PosterCard.vue'
import LibraryBadge from '../components/LibraryBadge.vue'
import PickDialog from '../components/PickDialog.vue'
import { dlDisabled } from '../dlState'

const emit = defineEmits(['open'])

const period = ref('latest') // 'latest' 分类最新（可分页）；'day'/'week'/'month' 榜单（固定 60 部）
const kind = ref('censored')
const movies = ref([])
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
const page = ref(1)
const hasMore = ref(false)
const reloading = ref(false)
const filtersStuck = ref(false) // 滑动时悬浮吸顶状态
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0

/** 题材标签（来源 /tags）：从分类栏移出，经「按题材」入口进入标签云浏览 */
const tags = ref([])
const tagsLoading = ref(false)
const tagsError = ref('')
const tagsLoaded = ref(false)
let tagsSeq = 0
/** 标签云是否打开：true 时内容区显示全量标签，替代分类列表 */
const tagBrowserOpen = ref(false)
/** 当前标签浏览态：非空时页面显示该标签的影片网格，优先于标签云 */
const activeTag = ref('')
const tagPage = ref(1)
const tagLoading = ref(false)
const tagError = ref('')
const tagResults = ref([])
const tagHasMore = ref(true)

async function loadTags(force = false) {
  if (tagsLoading.value) return
  if (tagsLoaded.value && !force) return
  const token = ++tagsSeq
  tagsLoading.value = true
  tagsError.value = ''
  try {
    const d = await api.tags()
    if (token !== tagsSeq) return
    tags.value = Array.isArray(d?.tags) ? d.tags : []
    tagsLoaded.value = true
  } catch (e) {
    if (token !== tagsSeq) return
    tags.value = []
    tagsLoaded.value = false
    tagsError.value = e?.message || '读取失败'
  } finally {
    if (token === tagsSeq) tagsLoading.value = false
  }
}

const tagCloudNote = computed(() => {
  if (tagsLoading.value) return '正在读取标签…'
  if (tagsError.value) return '标签读取失败'
  return `按题材浏览，共 ${tags.value.length} 个标签`
})

/** 按题材按钮：展开标签云 / 收起只关云（不清已选题材的结果） */
function toggleTagBrowser() {
  if (tagBrowserOpen.value) {
    // 收起：只关掉题材云；已选中的题材（activeTag）内容保留
    tagBrowserOpen.value = false
    return
  }
  // 打开标签云：重置标签浏览态（云可见需先退出已选题材内容）
  tagSeq += 1
  activeTag.value = ''
  tagPage.value = 1
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
  tagLoadingMore.value = false
  tagBrowserOpen.value = true
  scrollToTop()
  // 上次读取失败（或还没读过）时，打开标签云顺手重试
  if (!tagsLoaded.value && !tagsLoading.value) void loadTags()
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
  const token = ++tagSeq
  const first = page === 1
  if (tagId !== activeTag.value || first) tagResults.value = []
  activeTag.value = tagId
  tagPage.value = page
  if (first) {
    scrollToTop()
    tagLoading.value = true
  } else {
    tagLoadingMore.value = true
  }
  tagError.value = ''
  try {
    const d = await api.tagSearch(tagId, page)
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
  () => tags.value.find((t) => t.id === activeTag.value)?.name || activeTag.value,
)

function onMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) return // 时间节流，不依赖 rAF（后台标签页 rAF 会暂停）
  lastScrollTs = now
  const top = scrollEl.scrollTop
  const delta = top - lastScrollTop
  if (delta > 6 && top > 60) {
    // 下滑：进入悬浮态
    filtersStuck.value = true
  } else if (delta < -6 && top < 20) {
    // 回顶部：解除悬浮
    filtersStuck.value = false
  }
  lastScrollTop = top
  // 滚到最底（距底 <240px）：按当前所在列表自动加载下一页
  if (scrollEl.scrollHeight - top - scrollEl.clientHeight < 240) {
    if (activeTag.value) {
      if (tagHasMore.value) moreTag()
    } else if (!tagBrowserOpen.value) {
      loadMore()
    }
  }
}

/**
 * 滚动监听只在视图激活时挂到 .app-main 上：
 * KeepAlive 下切走栏目不会 unmount，若在 onMounted 绑定，
 * 隐藏的发现页会在别的页面滚到底时偷偷自动翻页。
 */
let scrollBound = false
function bindScroll() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  if (!scrollEl || scrollBound) return
  scrollBound = true
  lastScrollTop = scrollEl.scrollTop
  lastScrollTs = 0
  scrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}
function unbindScroll() {
  if (!scrollBound) return
  scrollBound = false
  scrollEl?.removeEventListener('scroll', onMainScroll)
}

onMounted(() => {
  void loadTags()
  ensure()
})
onActivated(() => {
  bindScroll()
  // App 在 nextTick 里恢复栏目的滚动位置，再同步一次基准避免误判方向
  nextTick(() => {
    if (scrollEl) lastScrollTop = scrollEl.scrollTop
  })
})
onDeactivated(unbindScroll)
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})

const KINDS = [
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
  { k: 'fc2', label: 'FC2' },
  { k: 'western', label: '欧美' },
]

/** 第一行「浏览」：最新（分类列表，可分页）/ 日榜·周榜·月榜（榜单，源站固定 60 部无翻页） */
const PERIODS = [
  { k: 'latest', label: '最新' },
  { k: 'day', label: '日榜' },
  { k: 'week', label: '周榜' },
  { k: 'month', label: '月榜' },
]

const isRank = computed(() => period.value !== 'latest')

/** 榜单缓存：key `${period}:${kind}`（源站不分页，一次 60 部） */
const rankCache = new Map()

const cache = new Map() // kind -> { items, page, hasMore } 分类最新首屏缓存

let seq = 0

/**
 * 榜单（javdb /api/rankings）：日/周/月 × 类型，源站固定 60 部、无下一页。
 * 命中本地缓存秒切；force=true 重新抓一次。
 */
async function fetchRank(targetPeriod, targetKind, force = false) {
  const key = `${targetPeriod}:${targetKind}`
  if (!force && rankCache.has(key)) {
    movies.value = rankCache.get(key)
    page.value = 1
    hasMore.value = false
    error.value = ''
    return
  }
  const token = ++seq
  loading.value = true
  loadingMore.value = false
  hasMore.value = false
  error.value = ''
  try {
    const d = await api.rankings(targetPeriod, targetKind)
    if (token !== seq) return
    movies.value = d.movies || []
    rankCache.set(key, movies.value)
    page.value = 1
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
  const token = ++seq
  if (append) loadingMore.value = true
  else loading.value = true
  if (!append) error.value = ''

  try {
    const d = await api.discover(targetKind, targetPage)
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
    cache.set(targetKind, { items: movies.value.slice(), page: page.value, hasMore: hasMore.value })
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

/** 首次进入：有数据就什么都不做 */
function ensure() {
  if (movies.value.length || loading.value) return
  void fetchPage(kind.value, 1, false)
}

/** 切回「最新」：有缓存秒回，没有就抓第一页 */
function restoreLatest() {
  error.value = ''
  const hit = cache.get(kind.value)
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

function switchKind(k) {
  if (kind.value === k) return
  kind.value = k
  if (isRank.value) void fetchRank(period.value, k)
  else restoreLatest()
}

function switchPeriod(p) {
  if (period.value === p) return
  period.value = p
  if (isRank.value) void fetchRank(p, kind.value)
  else restoreLatest()
}

function loadMore() {
  if (isRank.value || !hasMore.value || loading.value || loadingMore.value) return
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
  toast('正在重新抓取…', 'info', 1600)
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
      title: movie.title_zh || movie.title || num,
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
    <!-- 筛选：第一行「浏览」（最新/日榜/周榜/月榜）、第二行「类型」；下滑悬浮吸顶收成一行 -->
    <div class="filters" :class="{ stuck: filtersStuck, 'sticky-bar': filtersStuck }">
      <div class="filters-inner">
        <div class="filters-row period-row" role="group" aria-label="浏览方式">
          <span class="dim-tag">浏览</span>
          <button
            v-for="p in PERIODS"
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
        <span class="filters-break" aria-hidden="true"></span>
        <div class="filters-row type-row" role="group" aria-label="影片分类">
          <span class="dim-tag">类型</span>
          <button
            v-for="k in KINDS"
            :key="k.k"
            type="button"
            class="chip"
            :class="{ active: kind === k.k }"
            :aria-pressed="kind === k.k"
            @click="switchKind(k.k)"
          >
            {{ k.label }}
          </button>
        </div>
      </div>
      <button
        class="tag-entry"
        :class="{ active: tagBrowserOpen || !!activeTag }"
        type="button"
        :title="
          tagBrowserOpen
            ? '收起题材'
            : tagsError
              ? '标签读取失败，点击重试'
              : tagsLoading
                ? '正在读取标签…'
                : '按题材筛选（' + tags.length + ' 个标签）'
        "
        :aria-expanded="tagBrowserOpen"
        @click="toggleTagBrowser"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L4 14V4h10l6.6 6.6a2 2 0 0 1 0 2.8z" stroke-linecap="round" stroke-linejoin="round" />
          <path d="M9 9h.01" stroke-linecap="round" />
        </svg>
        <span>{{ tagBrowserOpen ? '收起' : '题材' }}</span>
      </button>
      <button
        class="reload"
        :class="{ spinning: reloading }"
        type="button"
        :disabled="reloading || loading"
        :aria-label="reloading ? '正在重新抓取' : '重新抓取列表'"
        @click="reload"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M20 11a8 8 0 1 0-2.3 5.7" stroke-linecap="round" />
          <path d="M20 4v7h-7" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

    <!-- 标签浏览态（已选中某个题材）：返回按钮 + 影片网格 -->
    <template v-if="activeTag">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" type="button" @click="backToRank">← 返回</button>
        <p class="view-note">{{ activeTagName }}，共 {{ tagResults.length }} 部</p>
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
          show-download
          :eager="i < 6"
          :priority="i === 0"
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        >
          <template #poster-badge>
            <LibraryBadge :number="m.number || ''" />
          </template>
        </PosterCard>
      </div>
      <div v-if="tagResults.length" class="tag-more">
        <button v-if="tagHasMore" class="btn btn-ghost" type="button" :disabled="tagLoadingMore" @click="moreTag">
          {{ tagLoadingMore ? '加载中…' : '加载更多' }}
        </button>
        <span v-else class="foot-end">已到底部</span>
      </div>
    </template>

    <!-- 标签云（按题材入口，未选中题材）：返回列表 + 全量标签 -->
    <template v-else-if="tagBrowserOpen">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" type="button" @click="closeTagBrowser">← 返回列表</button>
        <p class="view-note">{{ tagCloudNote }}</p>
      </div>
      <div v-if="tagsLoading" class="loading-row" aria-live="polite">
        <span class="spinner"></span>
        <span>读取标签…</span>
      </div>
      <div v-else-if="tagsError" class="errbar">
        <span>标签读取失败：{{ tagsError }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="loadTags(true)">重试</button>
      </div>
      <div v-else-if="!tags.length" class="empty">
        <p class="empty-title">暂无题材标签</p>
        <p class="empty-desc">标签列表为空，可以稍后重试。</p>
      </div>
      <div v-else class="tag-cloud" :key="'cloud-' + tags.length">
        <button
          v-for="t in tags"
          :key="t.id"
          class="chip tag-cloud-chip"
          type="button"
          @click="doTagSearch(t.id)"
        >
          {{ t.name }}
        </button>
      </div>
    </template>

    <!-- 分类列表现态 -->
    <template v-else>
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
        <p class="empty-desc">换个分类看看；也可以点右上角重新抓取一次。</p>
      </div>

      <div v-else :key="period + ':' + kind" class="grid archive-grid">
        <PosterCard
          v-for="(m, i) in movies"
          :key="m.id || m.number"
          :movie="m"
          show-download
          :eager="i < 6"
          :priority="i === 0"
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        >
          <template #poster-badge>
            <LibraryBadge :number="m.number || ''" />
          </template>
        </PosterCard>
      </div>

      <!-- 加载更多（源站下一页） -->
      <div v-if="!loading && !error && movies.length" class="tag-more">
        <button v-if="hasMore" class="btn btn-ghost" type="button" :disabled="loadingMore" @click="loadMore">
          {{ loadingMore ? '加载中…' : '加载更多' }}
        </button>
        <span v-else class="foot-end">已到底部</span>
      </div>
    </template>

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

/* ---------- 筛选：类型行；下滑悬浮吸顶 ---------- */
.filters {
  position: sticky;
  top: var(--safe-t);
  z-index: var(--z-sticky);
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-block: 0 12px;
  padding-block: 4px;
  border-bottom: 1px solid transparent;
  transition: padding 0.22s var(--ease-out),
    background-color 0.24s var(--ease-out),
    border-bottom-color 0.24s var(--ease-out);
}
/* 吸顶态：玻璃底 + 通栏留白由全局 .sticky-bar 提供（安全区 / --view-pad 统一）。
   .sticky-bar 的底色/描边在这里关掉，由 .filters 自己按状态过渡，避免吸顶瞬间硬切。 */
.filters.sticky-bar {
  background: transparent;
  border-bottom-color: transparent;
}
.filters.stuck {
  padding-block: 8px;
  background-color: var(--glass-1);
  border-bottom-color: var(--bd);
}
@media (prefers-reduced-motion: reduce) {
  .filters { transition: none; }
}
.filters-inner {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  overflow: hidden;
  padding-left: 13px; /* 与各页卡片内文字左边界对齐（统一内容起点） */
  transition: opacity var(--t-fast) var(--ease-out), transform var(--t-fast) var(--ease-out);
}
.filters-row {
  display: flex;
  flex: 0 1 auto; /* 允许收缩到容器宽再横向滚动（flex:none 会撑出去被父级 overflow:hidden 裁掉） */
  min-width: 0;
  max-width: 100%;
  gap: 8px; /* 触控目标间距 ≥8px（WCAG 准则） */
  align-items: center;
  overflow-x: auto;
  scrollbar-width: none;
}
.filters-row::-webkit-scrollbar { display: none; }
/* 组间分隔竖线：宽屏两组并列时显示；窄屏换行布局不显示 */
.filters-break {
  flex: none;
  align-self: center;
  width: 1px;
  height: 16px;
  background: var(--bd-2);
}
@media (max-width: 899px) {
  .filters-break { display: none; }
  /* 手机端筛选栏按钮收小一档，减少占用高度 */
  .filters .chip {
    height: 34px;
    min-height: 34px;
    padding: 0 9px;
    font-size: var(--fs-caption1);
  }
  .filters .tag-entry {
    height: 34px;
    min-height: 34px;
    padding: 0 8px;
  }
  .filters .reload {
    width: 34px;
    height: 34px;
    min-height: 34px;
  }
  /* 吸顶时只有筛选内容横滑；题材/刷新固定在右侧不随滚动走 */
  .filters.stuck {
    align-items: center;
    overflow: visible;
  }
  .filters.stuck .filters-inner {
    flex: 1;
    min-width: 0;
    width: auto;
    max-width: none;
    flex-wrap: nowrap;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: none;
    -webkit-overflow-scrolling: touch;
  }
  .filters.stuck .filters-inner::-webkit-scrollbar { display: none; }
  .filters.stuck .filters-row {
    flex: none;
    overflow: visible;
    max-width: none;
  }
  .filters.stuck .tag-entry,
  .filters.stuck .reload {
    flex: none;
    align-self: center;
  }
}
/* 吸顶瞬间从两行切到单行时给内容一个轻微收拢，减少布局跳变感 */
@media (max-width: 899px) and (prefers-reduced-motion: no-preference) {
  .filters.stuck .filters-inner {
    animation: filters-settle 0.24s var(--ease-out) both;
  }
}
@keyframes filters-settle {
  from { opacity: 0.78; transform: translateY(-4px); }
  to { opacity: 1; transform: translateY(0); }
}
.filters-row > * {
  scroll-snap-align: start;
}
/* 类型行：窄屏横向滚动 */
.filters-row.type-row {
  overflow-x: auto;
  scrollbar-width: none;
}
.filters-row.type-row::-webkit-scrollbar { display: none; }
/* 收起态的维度标签 + 分隔 */
.dim-tag {
  flex: none;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  font-weight: 600;
}
/* 「按题材」入口按钮：金边胶囊，与刷新并排 */
.tag-entry {
  flex: none;
  align-self: flex-start; /* 与刷新按钮同贴顶对齐，避免两按钮高低错开 */
  display: flex;
  align-items: center;
  gap: 4px;
  height: 32px;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--ac);
  border-radius: var(--r-full);
  background: var(--ac-dim);
  color: var(--ac);
  font-size: var(--fs-caption1);
  font-weight: 600;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease);
}
.tag-entry:hover,
.tag-entry.active {
  background: var(--ac);
  color: var(--ink);
}
.tag-entry svg {
  width: 14px;
  height: 14px;
}
@media (prefers-reduced-motion: reduce) {
  .tag-entry { transition: none; }
}

.reload {
  flex: none;
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: color var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.reload svg {
  width: 15px;
  height: 15px;
}
.reload:active {
  color: var(--tx-1);
}
.reload:disabled {
  opacity: 0.45;
  cursor: default;
}
.reload.spinning {
  animation: reload-spin 0.9s linear infinite;
  color: var(--verd);
}
@keyframes reload-spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .reload.spinning {
    animation-duration: 2.5s;
  }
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
/* 标签云：全量题材标签，流式排布 */
.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 4px 0 16px;
}
/* 列表/标签云整批进场：切分类、切题材时柔和接上，不逐卡乱动 */
@media (prefers-reduced-motion: no-preference) {
  .grid {
    animation: discover-in var(--t-view) var(--ease-out) both;
  }
  .tag-cloud {
    animation: discover-in var(--t-fast) var(--ease-out) both;
  }
  .tag-head {
    animation: discover-fade var(--t-fast) var(--ease-out) both;
  }
  .reload:active {
    transform: scale(0.94);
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
.tag-cloud-chip {
  padding: 7px 14px;
  font-size: var(--fs-subhead);
}

/* 网格列数/间距统一用全局 .archive-grid（P2-2），这里不再重复断点 */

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
  border-radius: 2px;
}
.skel-line.short {
  width: 55%;
}


@media (pointer: coarse) {
  /* 舒适型：触屏命中区直接 44px，与分类栏胶囊一致 */
  .tag-entry,
  .reload {
    height: 44px;
    min-height: 44px;
  }
  .reload {
    width: 44px;
  }
}
</style>
