<script setup>
/**
 * PT 广场 — 跨站浏览最新发布，按番号聚合。
 *
 * 与「搜索」的区别：这里是**浏览最新**，不是找特定番号。
 * 数据：/api/pt-square（馒头 + Rousi 并发，约 2-3 秒）
 *
 * 交互约定（都是踩过坑之后定下的）：
 *   · 进页面有数据就什么都不做，只有没数据才请求（不自动刷新）
 *   · 刷新（↻）是整体替换 + 明确告知有没有新片
 *   · 换筛选先看内存缓存，命中秒切
 *   · 补封面走串行队列，补到一张更新一张，不重建列表
 */
import { ref, computed, watch, nextTick, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { api } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { posterTitle, syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { toast } from '../store'
import TorrentDetail from '../components/TorrentDetail.vue'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'
import FilterBar from '../components/FilterBar.vue'
import TagEntry from '../components/TagEntry.vue'
import TagFilter from '../components/TagFilter.vue'
import PosterCard from '../components/PosterCard.vue'
import PickDialog from '../components/PickDialog.vue'
import { queueMissing, covers as fillCovers, resetCoverQueue } from '../composables/coverQueue'
import { ensureNumbers } from '../composables/useLibraryBadges'
import { dlRevision } from '../dlState'

const emit = defineEmits(['open'])

const items = ref([])
const sites = ref([])
/** 题材筛选（javdb 题材标签，后端按最近题材影片番号筛 PT 行）：标签状态由 TagFilter 模组维护 */
const tagFilterRef = ref(null)
const tagBrowserOpen = ref(false)
const tagFilter = ref('')
/**
 * 页面内数据缓存：切分类/切筛选时秒切，不打网络。
 *
 * ⚠️ CACHE_VER 必须在「接口字段结构变化」时递增 ——
 *    否则用户浏览器里还留着旧结构的数据，界面按新字段渲染会一片空白，
 *    看起来像「功能没生效」。
 *    2026-12：缓存值从「数组」改为完整快照对象（带页码/是否还有更多/过期信息）。
 */
const CACHE_VER = 5
const cache = new Map()
const loadingMore = ref(false)
const messages = ref([])
const loading = ref(false)
const error = ref('')
/** 每页条数（后端 limit=0 是不限制，必须显式传） */
const PAGE_SIZE = 40

const page = ref(1)
const hasMore = ref(false)
const kind = ref('all')
const aiOnly = ref(false)
const freeOnly = ref(false)
const cnsubOnly = ref(false)
const res4k = ref(false)
const keyword = ref('')
const total = ref(0)
const isStale = ref(false)
const staleAge = ref(0)

/** 数据过期提示改成浮动 toast：发现 stale 时弹一次，几秒自动消失、不占布局。
 *  同一批旧数据短期内只提示一次，避免切筛选/翻页反复弹。 */
let lastStaleToastAt = 0
watch(isStale, (v) => {
  if (!v) return
  const now = Date.now()
  if (now - lastStaleToastAt < 15000) return
  lastStaleToastAt = now
  toast(`数据${fmtAge(staleAge.value)}，点右上角刷新抓最新`, 'warn', 3200)
})

/** 与发现页一致的滑动悬浮吸顶：下滑过顶栏后玻璃底悬浮 */
const barStuck = ref(false)
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0
let scrollTrailTimer = null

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
  if (state !== null) barStuck.value = state
  lastScrollTop = top
  // 滚到最底（距底 <240px）：自动加载下一页
  if (scrollEl.scrollHeight - top - scrollEl.clientHeight < 240) loadMore()
}

/** 滑过的页面换筛选/题材后回到最顶部，并清掉吸顶态 */
function scrollToTop() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  barStuck.value = false
  lastScrollTop = 0
  lastScrollTs = 0
  if (scrollEl) scrollEl.scrollTop = 0
}

/** 滚动监听只在视图激活时挂载：KeepAlive 下切走栏目不会 unmount，
    隐藏的广场页不能再跟着别的页面滚到底而自动翻页 */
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
  if (!scrollBound) return
  scrollBound = false
  scrollEl?.removeEventListener('scroll', onMainScroll)
  if (scrollTrailTimer) {
    clearTimeout(scrollTrailTimer)
    scrollTrailTimer = null
  }
}

onMounted(() => {
  ensure()
})
onActivated(() => {
  viewActive = true
  bindScroll()
  nextTick(() => {
    syncStuckOnActivate(scrollEl, barStuck, (top) => {
      lastScrollTop = top
    })
  })
  // 切回来时刷新入库角标 + 下载状态（不动列表、页码和滚动位置）
  ensureNumbers(
    items.value.map((g) => g.number).filter(Boolean),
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

/** 缓存键：所有筛选位都要在内，否则切换筛选会命中别的筛选的数据 */
function cacheKey() {
  return [
    kind.value,
    keyword.value,
    aiOnly.value ? 'ai' : '',
    freeOnly.value ? 'free' : '',
    cnsubOnly.value ? 'cnsub' : '',
    res4k.value ? '4k' : '',
    siteFilter.value !== 'all' ? 's:' + siteFilter.value : '',
    tagFilter.value ? 't:' + tagFilter.value : '',
  ].join('|')
}

/** 筛选组合变化时换 key，让整批入场过渡重新触发（翻页追加不动 key） */
const viewKey = computed(() => cacheKey())

const TABS = [
  { k: 'all', label: '全部' },
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
  { k: 'cnsub', label: '中字' },
  { k: 'res4k', label: '4K' },
  { k: 'free', label: '免费' },
  { k: 'ai', label: 'AI破解' },
]

/** 当前激活的类型 tab：七个 tab 互斥高亮（kind 或某个属性 flag） */
const activeTab = computed(() => {
  if (aiOnly.value) return 'ai'
  if (cnsubOnly.value) return 'cnsub'
  if (res4k.value) return 'res4k'
  if (freeOnly.value) return 'free'
  return kind.value
})

/** 同番号合并（只用于「加载更多」把新一页并入已有卡片） */
function mergeSquareItems(current, incoming) {
  const out = (current || []).slice()
  const index = new Map()
  out.forEach((card, position) => index.set(card.number, position))

  for (const card of incoming || []) {
    const key = card.number
    const position = index.get(key)
    if (position === undefined) {
      index.set(key, out.length)
      out.push(card)
      continue
    }
    const prev = out[position]
    out[position] = {
      ...prev,
      ...card,
      number: prev.number || card.number,
      cover: card.cover || prev.cover,
      torrents: mergeTorrents(prev.torrents, card.torrents),
      best: card.best || prev.best,
    }
  }
  return out
}

/** 种子级合并：按 torrent_id 去重。 */
function mergeTorrents(current, incoming) {
  const out = (current || []).slice()
  const seen = new Set(out.map((t) => t.torrent_id || t.id))
  for (const t of incoming || []) {
    const id = t.torrent_id || t.id
    if (id && seen.has(id)) continue
    seen.add(id)
    out.push(t)
  }
  return out
}

let seq = 0

async function fetchPage(targetPage, fresh, append) {
  const targetKey = cacheKey()

  const token = ++seq
  if (append) loadingMore.value = true
  else loading.value = true
  if (!append) error.value = ''

  try {
    const d = await api.ptSquare({
      page: targetPage,
      kind: kind.value,
      keyword: keyword.value,
      // 按 PT 站分页：选了站点就只向该站取这一页（后端 sites 参数），不再本地筛
      sites: siteFilter.value === 'all' ? '' : siteFilter.value,
      // 题材筛选：后端把题材名转成关键词在 PT 站搜索（PT 无题材字段）
      tag: tagFilter.value || '',
      fresh: fresh ? 1 : 0,
      aiOnly: aiOnly.value ? 1 : 0,
      freeOnly: freeOnly.value ? 1 : 0,
      cnsubOnly: cnsubOnly.value ? 1 : 0,
      res4k: res4k.value ? 1 : 0,
      limit: PAGE_SIZE,
    })
    if (token !== seq) return

    const list = d.items || []

    // 合并基准必须是「屏幕上现在这批」，不是缓存里的那批
    items.value =
      append && items.value.length
        ? mergeSquareItems(items.value, list)
        : list
    page.value = Number(d.page) || targetPage

    // 站点列表：按站点查询时后端只回该站（sites=过滤后），筛选胶囊要保留全量列表
    if (siteFilter.value === 'all' || !sites.value.length) {
      sites.value = d.sites || []
    }
    messages.value = d.messages || []
    hasMore.value = !!d.has_more
    total.value = d.total || items.value.length

    // 后端在「刷新失败但还有旧数据」时也会返回 stale=true（即使这次是 fresh 请求），
    // 所以不能再用 !fresh 限制，否则用户点刷新后会以为看到的是最新数据。
    isStale.value = !!d.stale
    staleAge.value = d.age || 0

    // 缓存完整状态：只存数组会让「是否有下一页 / 过期提示 / 总数」在秒切后串台
    cache.set(`${CACHE_VER}|${targetKey}`, {
      items: items.value.slice(),
      page: page.value,
      hasMore: hasMore.value,
      total: total.value,
      messages: messages.value.slice(),
      stale: isStale.value,
      age: staleAge.value,
      sites: sites.value.slice(),
    })
    queueMissing(items.value)
  } catch (e) {
    if (token !== seq) return
    if (append) {
      toast('加载下一页失败：' + e.message, 'warn', 2500)
      page.value = Math.max(1, page.value - 1)
      return
    }
    if (items.value.length && !fresh) {
      toast('读取失败，显示上次数据', 'warn', 2200)
    } else {
      error.value = e.message
    }
  } finally {
    if (token === seq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

/**
 * 切回栏目时的静默刷新：用后端缓存快照（fresh=0）把第一页的下载状态合并回现有卡片。
 * 不替换列表、不改页码、不打断滚动位置；新片仍由刷新按钮主动抓。
 */
let stateRefreshAt = 0
async function refreshStatesQuiet() {
  if (!items.value.length || loading.value || loadingMore.value || refreshing.value) return
  if (Date.now() - stateRefreshAt < 1500) return
  stateRefreshAt = Date.now()
  const targetKey = cacheKey()
  try {
    const d = await api.ptSquare({
      page: 1,
      kind: kind.value,
      keyword: keyword.value,
      sites: siteFilter.value === 'all' ? '' : siteFilter.value,
      tag: tagFilter.value || '',
      fresh: 0,
      aiOnly: aiOnly.value ? 1 : 0,
      freeOnly: freeOnly.value ? 1 : 0,
      cnsubOnly: cnsubOnly.value ? 1 : 0,
      res4k: res4k.value ? 1 : 0,
      limit: PAGE_SIZE,
    })
    if (cacheKey() !== targetKey) return
    const list = d.items || []
    if (!list.length) return

    const byNum = new Map()
    for (const g of list) {
      if (g.number) byNum.set(String(g.number), g)
    }
    const merged = items.value.map((g) => {
      const f = byNum.get(String(g.number || ''))
      if (!f) return g
      return { ...g, dl_state: f.dl_state || '', downloaded: !!f.downloaded }
    })
    items.value = merged
    // 清掉会话内「已提交」标记，让后端台账态生效（下载页暂停/删除后这里要跟着变）
    if (submitted.value.size) submitted.value = new Set()

    const hit = cache.get(`${CACHE_VER}|${targetKey}`)
    if (hit) {
      const freshByNum = new Map(merged.map((g) => [String(g.number || ''), g]))
      cache.set(`${CACHE_VER}|${targetKey}`, {
        ...hit,
        items: hit.items.map((g) => freshByNum.get(String(g.number || '')) || g),
      })
    }
  } catch {
    /* 静默刷新失败不影响已有列表 */
  }
}

// 详情页弹层压在本页上时不会触发 onActivated，推完下载后据此静默合并状态
watch(dlRevision, () => {
  if (viewActive) void refreshStatesQuiet()
})

/** 进入页面：有数据就什么都不做，只有没数据时才发请求。 */
function ensure() {
  if (items.value.length) return
  void fetchPage(1, false, false)
}

async function load(reset = true, fresh = false) {
  if (loading.value || loadingMore.value) return
  if (reset) {
    await fetchPage(1, fresh, false)
  } else {
    await fetchPage(page.value + 1, false, true)
  }
}

function loadMore() {
  if (!hasMore.value || loading.value || loadingMore.value) return
  void load(false)
}

/** 从缓存快照恢复整套列表状态（页码 / 是否还有更多 / 总数 / 过期提示 / 站点） */
function applyCached(hit) {
  items.value = hit.items.slice()
  page.value = hit.page || 1
  hasMore.value = !!hit.hasMore
  total.value = hit.total ?? items.value.length
  messages.value = Array.isArray(hit.messages) ? hit.messages.slice() : []
  isStale.value = !!hit.stale
  staleAge.value = hit.age || 0
  error.value = ''
  // 站点全量列表只补空，不覆盖已有更完整的列表
  if (!sites.value.length && Array.isArray(hit.sites) && hit.sites.length) {
    sites.value = hit.sites.slice()
  }
}

/**
 * 七个类型 tab 互斥切换：
 *   all/censored/uncensored 走 kind；
 *   cnsub/res4k/free/ai 走对应 flag，同时把 kind 归到 all、其余 flag 关掉。
 */
function switchTab(k) {
  if (activeTab.value === k) return
  if (k === 'all' || k === 'censored' || k === 'uncensored') {
    kind.value = k
    cnsubOnly.value = false
    res4k.value = false
    freeOnly.value = false
    aiOnly.value = false
  } else {
    kind.value = 'all'
    cnsubOnly.value = k === 'cnsub'
    res4k.value = k === 'res4k'
    freeOnly.value = k === 'free'
    aiOnly.value = k === 'ai'
  }
  resetListForFilterChange()
}

/**
 * 刷新。
 *
 * fresh=1 要回源抓馒头 + Rousi，耗时 6-20 秒；PT 站「最新发布」本来就没变，
 * 刷新后前几条一模一样。所以刷新期间必须给足反馈，回来后明确说有没有新片。
 */
const refreshing = ref(false)

async function doRefresh() {
  if (refreshing.value) return

  const before = new Set(items.value.map((x) => String(x.number || '')))
  const pagesLoaded = Math.max(1, page.value)

  refreshing.value = true
  toast('正在刷新…', 'info', 2000)
  try {
    await fetchPage(1, true, false)
    if (error.value) return

    // 按原页数补齐（用户可能已经翻了好几页）
    for (let p = 2; p <= pagesLoaded; p++) {
      if (!hasMore.value) break
      await fetchPage(p, false, true)
    }

    const fresh = items.value.filter((x) => !before.has(String(x.number || ''))).length
    if (fresh > 0) {
      toast(`已更新，新增 ${fresh} 部`, 'ok', 2000)
    } else {
      toast('已是最新，站点暂无新发布', 'ok', 2000)
    }
  } finally {
    refreshing.value = false
  }
}

/**
 * 卡片直下的提交态 —— 按「站点+种子」记，互不阻塞。
 * 同一部片可能有多个站/多个版本，用户点第 2 个版本时不该被第 1 个卡住。
 */
const submitting = ref({})
const submitted = ref(new Set())
/** 选种弹层每行的提交态：dlKey → 'busy' | 'done'（与 DiscoverView 同一协议，不能传布尔） */
const pickRowState = computed(() => {
  const g = pickGroup.value
  if (!g) return {}
  const out = {}
  for (const t of g.torrents || []) {
    const k = dlKey(t)
    out[k] = submitted.value.has(k) ? 'done' : submitting.value[k] ? 'busy' : ''
  }
  return out
})

const tdOpen = ref(false)
const pickOpen = ref(false)
const pickGroup = ref(null)
const tdTorrent = ref(null)
const tdGroup = ref(null)

/** 卡片封面：组封面 → 补图结果（原插件 coverOf 同口径） */
function coverOf(g) {
  const own = g.cover || g.best?.cover_hint || ''
  if (own) return own
  const num = String(g.number || '')
  return fillCovers.value[num] || ''
}

/** 卡片副标题：统一海报标题规则（见 composables/posterTitle.js） */
function subOf(g) {
  return posterTitle(g)
}

/** 左上角标与右上促销标统一由 composables/posterBadges.js 计算 */

function openTorrent(t, g) {
  const num = (g && g.number) || ''
  if (!num) {
    // 没有番号（合集包）→ 没有影片可查，退化为种子信息面板
    tdTorrent.value = t
    tdGroup.value = g
    tdOpen.value = true
    return
  }
  const seed = {}
  if (g.cover) seed.cover = g.cover
  if (g.title) seed.title = g.title
  emit('open', { number: num, id: '', seed })
}

function dlKey(torrent) {
  // 与 PickDialog.keyOf 保持一致：PT 种子用 站点:种子id，缺字段时退回 hash/磁力
  if (torrent?.site_id || torrent?.torrent_id) {
    return `${torrent.site_id || ''}:${torrent.torrent_id || ''}`
  }
  return String(torrent?.hash || torrent?.magnet || '')
}

/**
 * 按钮文案 —— 统一走 dlState.js。
 * 会话内的动作优先：刚提交完还没同步台账时，「已提交」要盖住旧状态。
 */
function dlStateKey(torrent, group) {
  const k = dlKey(torrent)
  if (submitted.value.has(k)) return 'done'
  if (submitting.value[k]) return 'busy'
  return group?.dl_state || ''
}

/** 下载入口：总是弹选种框让用户挑资源；只有确实没有种子时才回退直接下单 */
function download(torrent, group) {
  const n = Array.isArray(group?.torrents) ? group.torrents.length : 0
  if (n >= 1) {
    pickGroup.value = group
    pickOpen.value = true
    return
  }
  return downloadOne(torrent, group)
}

async function downloadOne(torrent, group) {
  const k = dlKey(torrent)
  if (submitting.value[k] || submitted.value.has(k)) return

  submitting.value = { ...submitting.value, [k]: true }
  try {
    const r = await api.ptSquareDownload({
      site_id: torrent.site_id,
      torrent_id: torrent.torrent_id,
      title: torrent.title,
      number: group.number,
      size: torrent.size,
    })
    submitted.value = new Set([...submitted.value, k])
    if (group) group.pending = true
    // 不要硬编码「已推送」：重新下载时后端会返回「重新开始下载（之前已删除）」
    toast(r?.message || `已推送：${group.number}`, 'ok')
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    const next = { ...submitting.value }
    delete next[k]
    submitting.value = next
  }
}

function fmtSize(b) {
  if (!b) return '—'
  const gb = b / 1024 ** 3
  return gb >= 1 ? gb.toFixed(1) + 'GB' : (b / 1024 ** 2).toFixed(0) + 'MB'
}

function fmtSeeds(n) {
  if (n >= 100) return '99+'
  return String(n || 0)
}

function fmtAge(sec) {
  const s = Number(sec) || 0
  if (s < 60) return '刚刚'
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前'
  return Math.floor(s / 3600) + ' 小时前'
}

const isEmpty = computed(() => !loading.value && !filteredItems.value.length)

/** 站点来源过滤：'all' 或站点名；已选站点时后端按 sites 参数只取该站的一页（按 PT 站分页） */
const siteFilter = ref('all')

/** 展示列表：按站点查后端已只回该站；仍按站点本地兜底过滤（组内混装其它站种子时不漏判） */
const filteredItems = computed(() => {
  if (siteFilter.value === 'all') return items.value
  return items.value.filter(
    (g) =>
      g.site_name === siteFilter.value ||
      (g.best && g.best.site_name === siteFilter.value) ||
      (g.torrents || []).some((t) => t.site_name === siteFilter.value),
  )
})

/** 列表变化（换页/换筛选）后同步标题翻译范围：取消不在新列表里的排队请求，
 *  不整批预翻；具体每条由 PosterCard 进入视口时懒触发 */
watch(filteredItems, (list) => { syncPosterTitleScope(list || []) }, { immediate: true })


/** 站点筛选后的总数：未筛站点时优先用后端 total（缓存恢复后仍准），筛站点时按本地命中数 */
const filteredTotal = computed(() =>
  siteFilter.value === 'all' ? total.value || filteredItems.value.length : filteredItems.value.length,
)

/** 筛选位变化后：换数据集，页码从 1 起，有缓存先秒切（整套状态一起恢复） */
function resetListForFilterChange() {
  scrollToTop()
  const hit = cache.get(`${CACHE_VER}|${cacheKey()}`)
  if (hit) {
    applyCached(hit)
  } else {
    items.value = []
    page.value = 1
    hasMore.value = false
    total.value = 0
    messages.value = []
    isStale.value = false
    staleAge.value = 0
    error.value = ''
  }
  // 换筛选 = 换数据集：补图记忆作废，新一批重新排
  resetCoverQueue()
  if (hit) queueMissing(items.value)
  else void fetchPage(1, false, false)
}

function switchSite(name) {
  const next = siteFilter.value === name ? 'all' : name
  if (siteFilter.value === next) return
  siteFilter.value = next
  resetListForFilterChange()
}

const tagFilterName = computed(
  () =>
    (tagFilterRef.value?.state?.tags || []).find((t) => t.id === tagFilter.value)?.name ||
    tagFilter.value,
)

function toggleTagBrowser() {
  tagBrowserOpen.value = !tagBrowserOpen.value
}

/** 打开题材云：清空已选题材（列表回未筛选），云里无选中项；不关更多筛选抽屉 */
function onTagOpen() {
  if (tagFilter.value) {
    tagFilter.value = ''
    resetListForFilterChange()
  }
}

/** 选一个题材：收起题材云，按该题材重新筛当前 PT 列表 */
function switchTag(tagId) {
  tagBrowserOpen.value = false
  if (!tagId || tagFilter.value === tagId) return
  tagFilter.value = tagId
  resetListForFilterChange()
}

function clearTagFilter() {
  if (!tagFilter.value) return
  tagFilter.value = ''
  resetListForFilterChange()
}

/** 题材筛选的下钻层：系统返回先退题材云/题材筛选，再退栏目 */
let filterLayerId = null
function filterBack() {
  filterLayerId = null
  if (tagFilter.value) clearTagFilter()
  else if (tagBrowserOpen.value) tagBrowserOpen.value = false
  nextTick(() => {
    if ((tagFilter.value || tagBrowserOpen.value) && !filterLayerId) {
      filterLayerId = pushBackLayer(filterBack)
    }
  })
}
watch([tagBrowserOpen, tagFilter], () => {
  const drilling = tagBrowserOpen.value || !!tagFilter.value
  if (drilling && !filterLayerId) filterLayerId = pushBackLayer(filterBack)
  else if (!drilling && filterLayerId) {
    const id = filterLayerId
    filterLayerId = null
    popBackLayer(id)
  }
})

/** 当前筛选是否开了任意一个 */
const anyFilter = computed(
  () =>
    aiOnly.value ||
    freeOnly.value ||
    cnsubOnly.value ||
    res4k.value ||
    siteFilter.value !== 'all' ||
    !!tagFilter.value,
)

function clearFilters() {
  aiOnly.value = false
  freeOnly.value = false
  cnsubOnly.value = false
  res4k.value = false
  siteFilter.value = 'all'
  tagFilter.value = ''
  resetListForFilterChange()
}
</script>

<template>
  <div class="view">
    <!-- 筛选：与发现页同款骨架（FilterBar 共用），类型 tab 一眼切换 -->
    <FilterBar
      :stuck="barStuck"
      tag-placement="bar"
      type-row-full
      :reloading="refreshing"
      :reload-disabled="loading"
      reload-label="刷新列表"
      reload-busy-label="正在刷新"
      @reload="doRefresh"
    >
      <div class="filters-row site-row" role="group" aria-label="站点筛选">
        <span class="dim-tag">站点</span>
        <button
          class="chip"
          type="button"
          :class="{ active: siteFilter === 'all' }"
          :aria-pressed="siteFilter === 'all'"
          @click="switchSite('all')"
        >
          全部
        </button>
        <button
          v-for="s in sites"
          :key="s.name"
          class="chip"
          type="button"
          :class="{ active: siteFilter === s.name }"
          :aria-pressed="siteFilter === s.name"
          @click="switchSite(s.name)"
        >
          {{ s.name }}
        </button>
      </div>
      <span class="filters-break" aria-hidden="true"></span>
      <div class="filters-row type-row" role="group" aria-label="影片分类">
        <span class="dim-tag">类型</span>
        <button
          v-for="t in TABS"
          :key="t.k"
          class="chip"
          type="button"
          :class="{ active: activeTab === t.k }"
          :aria-pressed="activeTab === t.k"
          @click="switchTab(t.k)"
        >
          {{ t.label }}
        </button>
      </div>
      <template #tag>
        <TagEntry
          :open="tagBrowserOpen"
          :active="!!tagFilter"
          :state="tagFilterRef?.state"
          @toggle="toggleTagBrowser"
        />
      </template>
    </FilterBar>

    <!-- 题材云：选一个题材来筛当前列表 -->
    <TagFilter
      ref="tagFilterRef"
      v-model:open="tagBrowserOpen"
      :active="tagFilter"
      note="按题材筛选"
      back-label="关闭"
      @open="onTagOpen"
      @pick="(t) => switchTag(t.id)"
    />

    <!-- 列表（题材云为浮窗，不隐藏列表；已选题材时在列表上方显示筛选说明） -->
    <!-- 已选题材：返回按钮 + 题材名；收起题材云不会清掉这里的筛选 -->
    <div v-if="tagFilter" class="tag-head">
      <button class="btn btn-sm btn-ghost" type="button" @click="clearTagFilter">返回</button>
      <p class="view-note">题材：{{ tagFilterName }}</p>
    </div>

    <!-- 加载 -->
    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span>
      <span>正在浏览各站最新发布…</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="doRefresh">重试</button>
    </div>

    <!-- 空 -->
    <div v-else-if="isEmpty" class="empty">
      <p class="empty-title">暂无最新发布</p>
      <p class="empty-desc">
        {{ messages.join('；') || '各站暂时没有新发布，点右上角刷新按钮再试。' }}
      </p>
      <button v-if="anyFilter" class="btn btn-ghost" type="button" @click="clearFilters">清空筛选</button>
    </div>

    <!-- 海报网格：PT 信息叠加在海报图片上 -->
    <ul v-else :key="viewKey" class="pt-grid archive-grid">
      <PosterCard
        v-for="(g, i) in filteredItems"
        :key="g.number"
        tag="li"
        class="pt-card"
        :movie="g"
        :cover="coverOf(g)"
        :eager="i < 6"
        :priority="i === 0"
        :show-badges="false"
        :badge-items="posterBadgeItems(g)"
        :promo="posterPromo(g)"
        :show-title="false"
        :subtitle="subOf(g)"
        :placeholder-sub="subOf(g)"
        :spec="`${fmtSize(g.best?.size)} · ↑${fmtSeeds(g.best?.seeders)}`"
        show-download
        :dl-state="dlStateKey(g.best, g)"
        :show-duration="false"
        :aria-label="'查看 ' + g.number + ' 详情'"
        @tap="openTorrent(g.best || (g.torrents || [])[0], g)"
        @download="download(g.best, g)"
      />
    </ul>

    <!-- 加载更多 -->
    <div v-if="items.length" class="foot">
      <button
        v-if="hasMore"
        class="btn btn-ghost foot-btn"
        type="button"
        :disabled="loadingMore"
        @click="loadMore"
      >
        <span v-if="loadingMore" class="spinner spinner-sm" />
        {{ loadingMore ? '加载中…' : '加载更多' }}
      </button>
      <span v-else class="foot-end">已到底部</span>
    </div>

    <!-- 种子详情面板 -->
    <TorrentDetail
      v-model="tdOpen"
      :torrent="tdTorrent"
      :group="tdGroup"
      @download="downloadOne"
    />

    <!-- 选种弹层：同番号 >= 2 条种子时让用户挑 -->
    <PickDialog
      v-model="pickOpen"
      :group="pickGroup"
      :row-state="pickRowState"
      @download="downloadOne"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
}

/* 题材头行：返回 + 说明 */
.tag-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 2px 0 12px;
}
.tag-head .view-note,
.view-note {
  margin: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
/* ================= 海报网格 ================= */
/* 列数/间距统一用全局 .archive-grid（P2-2），这里只保留整批入场动画 */
@media (prefers-reduced-motion: no-preference) {
  .pt-grid {
    /* 一次编排好的入场：整批淡入，不逐卡动 */
    animation: grid-in var(--t-view) var(--ease-out) both;
  }
}
@keyframes grid-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 海报卡片标准外观（封面/角标/浮层/操作键）由 components/PosterCard.vue + poster.css 提供 */

/* 加载更多 */
.foot {
  padding: 20px 0 8px;
  text-align: center;
}
.foot-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-width: 140px;
}
.foot-end {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

/* 列数断点统一走全局 .archive-grid（P2-2） */


/* 列数断点统一走全局 .archive-grid（P2-2） */
</style>