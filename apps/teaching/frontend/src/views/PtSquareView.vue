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
import { riskState } from '../composables/riskState.js'
import { pageVisible, canAutoPage } from '../composables/riskPolicy.js'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { posterTitle, syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { toast } from '../store'
import TorrentDetail from '../components/TorrentDetail.vue'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'
import FilterBar from '../components/FilterBar.vue'
import CatPopover from '../components/CatPopover.vue'
import { useTagCatalog } from '../composables/useTagCatalog.js'
import PosterCard from '../components/PosterCard.vue'
import PickDialog from '../components/PickDialog.vue'
import { queueMissing, covers as fillCovers, resetCoverQueue } from '../composables/coverQueue'
import { ensureNumbers } from '../composables/useLibraryBadges'
import { dlRevision } from '../dlState'

const emit = defineEmits(['open'])

const items = ref([])
const sites = ref([])
/** 已选题材（单选）：{ key: 'role:158', name, group, category_id } */
const activeTag = ref(null)
/** 分类浮层当前打开的分组 category_id（空串=关闭） */
const catOpenGroup = ref('')
/** 浮层锚点（触发按钮元素） */
const catAnchor = ref(null)
const moreOpen = ref(false)
const tagCatalog = useTagCatalog()
const CAT_NOTICE = 'PT 站没有题材分类，以下按标题关键词查找，结果可能不全，顺序也可能不是最新。'
const CAT_UNAVAILABLE = '分类数据暂不可用，请稍后重试'
/** 资源条件（更多抽屉多选） */
const RES_OPTIONS = [
  { key: 'cnsub', label: '中字' },
  { key: 'res4k', label: '4K' },
  { key: 'free', label: '免费' },
  { key: 'ai', label: 'AI破解' },
]
/**
 * 页面内数据缓存：切分类/切筛选时秒切，不打网络。
 *
 * ⚠️ CACHE_VER 必须在「接口字段结构变化」时递增 ——
 *    否则用户浏览器里还留着旧结构的数据，界面按新字段渲染会一片空白，
 *    看起来像「功能没生效」。
 *    2026-12：缓存值从「数组」改为完整快照对象（带页码/是否还有更多/过期信息）。
 */
const CACHE_VER = 6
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
  // 页面滚动时收起分类浮层，避免锚点漂移
  if (catOpenGroup.value) catOpenGroup.value = ''
  const top = scrollEl.scrollTop
  // 吸顶按当前位置重判（和切页同步同一口径）：过顶吸顶、回顶解除、中间保持
  const state = resolveStuckState(top)
  if (state !== null) barStuck.value = state
  lastScrollTop = top
  // FE-12：触底自动翻页统一走 riskPolicy.canAutoPage（保守档/页面隐藏/排队预热在途一律不翻）
  clearTimeout(autoPageTimer)
  if (scrollEl.scrollHeight - top - scrollEl.clientHeight < 240
      && canAutoPage(riskState, pageVisible(), Date.now(), lastAutoPage)) {
    autoPageTimer = setTimeout(() => {
      if (!canAutoPage(riskState, pageVisible(), Date.now(), lastAutoPage)) return
      if (!scrollBound || !scrollEl || scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight >= 240) return
      lastAutoPage = Date.now()
      loadMore()
    }, 1200)
  }
}

let autoPageTimer = null
let lastAutoPage = 0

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
  clearTimeout(autoPageTimer)
  autoPageTimer = null
}

onMounted(() => {
  ensure()
  void tagCatalog.load()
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
    activeTag.value?.key ? 't:' + activeTag.value.key : '',
  ].join('|')
}

/** 筛选组合变化时换 key，让整批入场过渡重新触发（翻页追加不动 key） */
const viewKey = computed(() => cacheKey())

/** 分区：全部 / 有码 / 无码（单选，始终有一项选中） */
const KINDS = [
  { k: 'all', label: '全部' },
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
]

const catGroups = computed(() => tagCatalog.state.groups || [])
const catPopOpen = computed(() => !!catOpenGroup.value)
const catUnavailable = computed(() =>
  tagCatalog.state.error ? CAT_UNAVAILABLE : '',
)
const activeGroup = computed(
  () => catGroups.value.find((g) => g.id === catOpenGroup.value) || null,
)
const activeGroupTitle = computed(() => activeGroup.value?.name || '')
const activeGroupOptions = computed(() => activeGroup.value?.options || [])

const moreCount = computed(
  () => [aiOnly.value, freeOnly.value, cnsubOnly.value, res4k.value].filter(Boolean).length,
)
const moreActive = computed(() => moreCount.value > 0)

function resFlag(key) {
  if (key === 'cnsub') return cnsubOnly.value
  if (key === 'res4k') return res4k.value
  if (key === 'free') return freeOnly.value
  return aiOnly.value
}
function setResFlag(key, value) {
  if (key === 'cnsub') cnsubOnly.value = value
  else if (key === 'res4k') res4k.value = value
  else if (key === 'free') freeOnly.value = value
  else if (key === 'ai') aiOnly.value = value
}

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
  const tagKey = activeTag.value?.key || ''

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
      // 题材筛选：传规范稳定键（如 role:158），后端按快照解析题材名作标题关键词
      tag: tagKey,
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
      tag: activeTag.value ? { ...activeTag.value } : null,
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
  const tagKey = activeTag.value?.key || ''
  try {
    const d = await api.ptSquare({
      page: 1,
      kind: kind.value,
      keyword: keyword.value,
      sites: siteFilter.value === 'all' ? '' : siteFilter.value,
      tag: tagKey,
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

/** 分区切换（单选；不改变站点/资源/题材） */
function setKind(k) {
  if (kind.value === k) return
  kind.value = k
  applyFilterChange()
}

/** 资源多选 → 180ms 去抖合并连续点击，只发最后一次状态 */
let resTimer = null
function toggleRes(key) {
  setResFlag(key, !resFlag(key))
  clearTimeout(resTimer)
  resTimer = setTimeout(() => {
    resTimer = null
    applyFilterChange()
  }, 180)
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
function applyFilterChange() {
  if (resTimer) {
    clearTimeout(resTimer)
    resTimer = null
  }
  scrollToTop()
  const key = `${CACHE_VER}|${cacheKey()}`
  let hit = cache.get(key)
  // 防御：缓存快照里的题材键必须与当前一致，不一致直接丢弃重取
  if (hit && (hit.tag?.key || '') !== (activeTag.value?.key || '')) {
    cache.delete(key)
    hit = null
  }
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

/** 兼容旧名（既有调用点统一走 applyFilterChange） */
function resetListForFilterChange() {
  applyFilterChange()
}

function switchSite(name) {
  const next = siteFilter.value === name ? 'all' : name
  if (siteFilter.value === next) return
  siteFilter.value = next
  applyFilterChange()
}

/** 打开主分类浮层：再点同组收起；换组直接切换内容；与更多抽屉互斥 */
function openCatGroup(g, ev) {
  if (catOpenGroup.value === g.id) {
    catOpenGroup.value = ''
    return
  }
  if (moreOpen.value) moreOpen.value = false
  catAnchor.value = ev?.currentTarget || ev?.target || null
  catOpenGroup.value = g.id
  if (!tagCatalog.state.loaded && !tagCatalog.state.loading) void tagCatalog.load()
}

function closeCatPopover() {
  catOpenGroup.value = ''
}

/** 选一个题材（单选；再点已选项即取消）：关浮层并按题材重取 */
function pickTag(option) {
  if (!option?.key) return
  const same = activeTag.value?.key === option.key
  activeTag.value = same
    ? null
    : {
        key: option.key,
        name: option.name || option.key,
        group: option.group || activeGroupTitle.value || '',
        category_id: option.category_id || catOpenGroup.value || '',
      }
  catOpenGroup.value = ''
  applyFilterChange()
}

function clearTag() {
  catOpenGroup.value = ''
  if (!activeTag.value) return
  activeTag.value = null
  applyFilterChange()
}

/** 抽屉开合：与分类浮层互斥 */
function toggleMore() {
  const next = !moreOpen.value
  if (next && catOpenGroup.value) catOpenGroup.value = ''
  moreOpen.value = next
}

/** 摘要条：站点 / 分区 / 资源 / 题材 每个已选条件可单独移除 */
const activeChips = computed(() => {
  const chips = []
  if (siteFilter.value !== 'all') {
    chips.push({
      id: 'site',
      label: `站点：${siteFilter.value}`,
      remove: () => {
        siteFilter.value = 'all'
        applyFilterChange()
      },
    })
  }
  if (kind.value !== 'all') {
    const label = kind.value === 'censored' ? '有码' : '无码'
    chips.push({
      id: 'kind',
      label: `分区：${label}`,
      remove: () => {
        kind.value = 'all'
        applyFilterChange()
      },
    })
  }
  for (const r of RES_OPTIONS) {
    if (!resFlag(r.key)) continue
    chips.push({
      id: 'res-' + r.key,
      label: `资源：${r.label}`,
      remove: () => {
        setResFlag(r.key, false)
        applyFilterChange()
      },
    })
  }
  if (activeTag.value) {
    chips.push({
      id: 'tag',
      label: `题材：${activeTag.value.name}（按标题查找）`,
      remove: () => clearTag(),
    })
  }
  return chips
})

/** 当前筛选是否开了任意一个 */
const anyFilter = computed(() => activeChips.value.length > 0)

/** 空态分支：仅题材生效 / 其它筛选 / 完全无筛选 */
const emptyMode = computed(() => {
  if (!isEmpty.value) return ''
  if (activeTag.value && activeChips.value.length === 1) return 'tag'
  if (anyFilter.value) return 'other'
  return 'plain'
})

function clearAllFilters() {
  if (resTimer) {
    clearTimeout(resTimer)
    resTimer = null
  }
  aiOnly.value = false
  freeOnly.value = false
  cnsubOnly.value = false
  res4k.value = false
  siteFilter.value = 'all'
  kind.value = 'all'
  activeTag.value = null
  catOpenGroup.value = ''
  applyFilterChange()
}

/** 返回层统一优先级：子分类浮层 → 更多抽屉 → 已选题材 → 栏目返回 */
let filterLayerId = null
const overlayOpen = computed(() => catPopOpen.value || moreOpen.value)
function filterBack() {
  filterLayerId = null
  if (catOpenGroup.value) {
    catOpenGroup.value = ''
  } else if (moreOpen.value) {
    moreOpen.value = false
  } else if (activeTag.value) {
    activeTag.value = null
    applyFilterChange()
  }
  nextTick(() => {
    if (drilling.value && !filterLayerId) {
      filterLayerId = pushBackLayer(filterBack)
    }
  })
}
const drilling = computed(() => overlayOpen.value || !!activeTag.value)
watch(drilling, (on) => {
  if (on && !filterLayerId) filterLayerId = pushBackLayer(filterBack)
  else if (!on && filterLayerId) {
    const id = filterLayerId
    filterLayerId = null
    popBackLayer(id)
  }
})
</script>

<template>
  <div class="view">
    <!-- 筛选：站点 / 分区 / 分类三行；资源条件进右下「更多筛选」抽屉 -->
    <FilterBar
      class="pt-filter-card"
      :stuck="barStuck"
      type-row-full
      show-more
      :more-open="moreOpen"
      :more-active="moreActive"
      :more-count="moreCount"
      :reloading="refreshing"
      :reload-disabled="loading"
      reload-label="刷新列表"
      reload-busy-label="正在刷新"
      @toggle-more="toggleMore"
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
      <div class="filters-row zone-row" role="group" aria-label="影片分区">
        <span class="dim-tag">分区</span>
        <button
          v-for="k in KINDS"
          :key="'kind-' + k.k"
          class="chip"
          type="button"
          :class="{ active: kind === k.k }"
          :aria-pressed="kind === k.k"
          @click="setKind(k.k)"
        >
          {{ k.label }}
        </button>
      </div>
      <div class="filters-row cat-row" role="group" aria-label="题材分类">
        <span class="dim-tag">分类</span>
        <button
          v-for="g in catGroups"
          :key="'cat-' + g.id"
          class="chip cat-btn"
          type="button"
          :class="{
            active: activeTag?.category_id === g.id,
            on: activeTag?.category_id === g.id,
            open: catOpenGroup === g.id,
          }"
          aria-haspopup="dialog"
          :aria-expanded="catOpenGroup === g.id"
          aria-controls="pt-cat-pop"
          :aria-pressed="activeTag?.category_id === g.id"
          :title="activeTag?.category_id === g.id ? `${g.name}：${activeTag.name}（按标题查找）` : g.name"
          :aria-label="activeTag?.category_id === g.id ? `${g.name}：${activeTag.name}（按标题查找）` : g.name"
          @click="openCatGroup(g, $event)"
        >
          {{ activeTag?.category_id === g.id ? activeTag.name : g.name }}
        </button>
        <span v-if="catUnavailable" class="cat-status">
          {{ catUnavailable }}
          <button class="btn btn-sm btn-ghost" type="button" @click="tagCatalog.load(true)">重试</button>
        </span>
        <span v-else-if="tagCatalog.state.loading && !catGroups.length" class="cat-status">加载中…</span>
      </div>
      <template #more>
        <div class="more-group">
          <p class="more-group-title">资源</p>
          <div class="filters-row res-row" role="group" aria-label="资源">
            <button
              v-for="r in RES_OPTIONS"
              :key="r.key"
              class="chip"
              type="button"
              :class="{ active: resFlag(r.key) }"
              :aria-pressed="resFlag(r.key)"
              @click="toggleRes(r.key)"
            >
              {{ r.label }}
            </button>
          </div>
          <p class="more-note">资源条件可以同时选择，并与站点、分区、题材一起生效。</p>
          <button
            class="btn btn-sm btn-ghost more-clear-all"
            type="button"
            :disabled="!anyFilter"
            @click="clearAllFilters"
          >
            清空全部筛选
          </button>
        </div>
      </template>
    </FilterBar>

    <!-- 主分类子分类浮层（单选题材） -->
    <CatPopover
      :open="catPopOpen"
      :anchor="catAnchor"
      :title="activeGroupTitle"
      :count="activeGroupOptions.length"
      :options="activeGroupOptions"
      :selected-keys="activeTag ? [activeTag.key] : []"
      single
      clearable
      :notice="CAT_NOTICE"
      dialog-id="pt-cat-pop"
      @pick="pickTag"
      @clear="clearTag"
      @close="closeCatPopover"
    >
      <template #empty>
        <span v-if="catUnavailable" class="cat-status">
          {{ catUnavailable }}
          <button class="btn btn-sm btn-ghost" type="button" @click="tagCatalog.load(true)">重试</button>
        </span>
        <span v-else class="cat-pop-empty">加载中…</span>
      </template>
    </CatPopover>

    <!-- 已选筛选摘要条：每个条件可单独移除，或一键清空 -->
    <div v-if="anyFilter" class="filter-summary" role="region" aria-label="已选筛选">
      <button
        v-for="chip in activeChips"
        :key="chip.id"
        class="chip active summary-chip"
        type="button"
        :aria-label="`移除${chip.label}`"
        @click="chip.remove()"
      >
        {{ chip.label }}<span class="summary-x" aria-hidden="true">×</span>
      </button>
      <button class="btn btn-sm btn-ghost summary-clear" type="button" @click="clearAllFilters">
        清空全部
      </button>
    </div>

    <!-- 海报墙计数标题 -->
    <h2
      v-if="!loading && !error && filteredItems.length"
      class="sec-title square-count"
      role="status"
      aria-live="polite"
    >
      本页 {{ filteredItems.length }} 条资源<span v-if="activeTag" class="tag-mode-note"> · 题材按标题查找</span>
    </h2>

    <!-- 加载 -->
    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span>
      <span>{{ anyFilter ? '正在加载…' : '正在浏览各站最新发布…' }}</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar" role="alert">
      <span>加载失败：{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="doRefresh">重试</button>
    </div>

    <!-- 空 -->
    <div v-else-if="isEmpty" class="empty">
      <template v-if="emptyMode === 'tag'">
        <p class="empty-title">没有找到“{{ activeTag?.name }}”相关资源</p>
        <p class="empty-desc">
          PT 站按标题关键词查找，结果可能不全，可以换个题材或清除筛选再看看。
        </p>
        <div class="empty-tag-actions">
          <button class="btn btn-ghost" type="button" @click="clearTag">清除题材筛选</button>
        </div>
      </template>
      <template v-else-if="emptyMode === 'other'">
        <p class="empty-title">当前筛选组合下本页没有资源</p>
        <p class="empty-desc">可以去掉一个资源条件，或切换站点后再试。</p>
        <div class="empty-tag-actions">
          <button class="btn btn-ghost" type="button" @click="clearAllFilters">清空筛选</button>
        </div>
      </template>
      <template v-else>
        <p class="empty-title">暂无最新发布</p>
        <p class="empty-desc">
          {{ messages.join('；') || '各站暂时没有新发布，点右上角刷新按钮再试。' }}
        </p>
      </template>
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

/* 三行筛选：站点 / 分区 / 分类；吸顶态仍保持单行横滑 */
.view :deep(.pt-filter-card:not(.stuck) > .filters-inner) {
  flex-wrap: wrap;
  align-items: flex-start;
}
.view :deep(.pt-filter-card:not(.stuck) > .filters-inner > .filters-row) {
  flex: 1 0 100%;
  width: 100%;
  max-width: 100%;
}
/* 分类行按钮多：任何宽度都允许换行（360 下两行） */
.view :deep(.pt-filter-card .cat-row) {
  flex-wrap: wrap;
  overflow-x: visible;
}
.view :deep(.pt-filter-card .cat-btn) {
  position: relative;
}
.view :deep(.pt-filter-card .cat-btn.open) {
  border-color: var(--verd);
  color: var(--verd);
}
.empty-tag-actions {
  display: flex;
  justify-content: center;
  gap: 8px;
}
.empty-desc {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
}
.errbar {
  font-size: var(--fs-subhead);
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