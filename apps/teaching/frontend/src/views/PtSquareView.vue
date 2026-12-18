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
import { api, imgUrl } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { toast } from '../store'
import TorrentDetail from '../components/TorrentDetail.vue'
import PickDialog from '../components/PickDialog.vue'
import { queueMissing, covers as fillCovers, resetCoverQueue } from '../composables/coverQueue'
// 下载状态语义/文案/配色与发现页共用一套（见 dlState.js）
// dlDisabled 别名 dlOff —— 本文件已有同名函数 dlDisabled(torrent, group)
import { dlMeta, dlDisabled as dlOff } from '../dlState'

const emit = defineEmits(['open'])

const items = ref([])
const sites = ref([])
/** 题材筛选（javdb 题材标签，后端按最近题材影片番号筛 PT 行） */
const tags = ref([])
const tagsLoading = ref(false)
const tagsError = ref('')
const tagsLoaded = ref(false)
let tagsSeq = 0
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

/** 与发现页一致的滑动悬浮吸顶：下滑过顶栏后玻璃底悬浮 */
const barStuck = ref(false)
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0

function onMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) return // 时间节流
  lastScrollTs = now
  const top = scrollEl.scrollTop
  const delta = top - lastScrollTop
  if (delta > 6 && top > 60) barStuck.value = true
  else if (delta < -6 && top < 20) barStuck.value = false
  lastScrollTop = top
  // 滚到最底（距底 <240px）：自动加载下一页
  if (scrollEl.scrollHeight - top - scrollEl.clientHeight < 240) loadMore()
}

/** 滚动监听只在视图激活时挂载：KeepAlive 下切走栏目不会 unmount，
    隐藏的广场页不能再跟着别的页面滚到底而自动翻页 */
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
  nextTick(() => {
    if (scrollEl) lastScrollTop = scrollEl.scrollTop
  })
})
onDeactivated(unbindScroll)
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})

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
  return `按题材筛选，共 ${tags.value.length} 个标签`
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

const KINDS = [
  { k: 'all', label: '全部' },
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
]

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

    isStale.value = !fresh && !!d.stale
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

/**
 * 统一切换某个筛选位。
 *
 * ⚠️ 参数必须是**字符串键名**，不能传 ref ——
 *    Vue 模板里 ref 会被自动解包成 boolean，
 *    `toggleFlag(cnsubOnly)` 传进去的是 false 而不是 ref，静默失败。
 */
const FLAGS = { aiOnly, freeOnly, cnsubOnly, res4k }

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

function toggleFlag(key) {
  const r = FLAGS[key]
  if (!r) return
  r.value = !r.value
  resetListForFilterChange()
}

function switchKind(k) {
  if (kind.value === k) return
  kind.value = k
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
  toast('正在抓取站点…', 'info', 2000)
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

/** 卡片副标题：优选 description，没有则退回完整标题去掉番号部分 */
function subOf(g) {
  const d = g.best?.description || ''
  if (d) return d
  const title = String(g.title || '')
  const num = String(g.number || '')
  const rest = num && title.startsWith(num) ? title.slice(num.length).trim() : title
  return rest || title
}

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

function dlLabel(torrent, group) {
  return dlMeta(dlStateKey(torrent, group)).label
}

function dlTone(group) {
  return dlMeta(group?.dl_state || '').tone
}

function dlDisabled(torrent, group) {
  const k = dlKey(torrent)
  if (submitting.value[k] || submitted.value.has(k)) return true
  // completed / paused / deleted 都允许再下（洗版/重新下）
  return dlOff(group?.dl_state || '')
}

/** 下载入口：>= 2 条种子弹选种框，只有 1 条直接下单 */
function download(torrent, group) {
  const n = Array.isArray(group?.torrents) ? group.torrents.length : 0
  if (n >= 2) {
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

/** 站点筛选后的总数：未筛站点时优先用后端 total（缓存恢复后仍准），筛站点时按本地命中数 */
const filteredTotal = computed(() =>
  siteFilter.value === 'all' ? total.value || filteredItems.value.length : filteredItems.value.length,
)

/** 封面加载失败的卡片：退回 pt-cover-ph 占位，不显示裂图 */
const brokenCovers = ref({})
function onCoverError(num) {
  brokenCovers.value = { ...brokenCovers.value, [String(num || '')]: true }
}

/** 筛选位变化后：换数据集，页码从 1 起，有缓存先秒切（整套状态一起恢复） */
function resetListForFilterChange() {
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
  () => tags.value.find((t) => t.id === tagFilter.value)?.name || tagFilter.value,
)

function toggleTagBrowser() {
  if (tagBrowserOpen.value) {
    // 收起：只关题材云，不清已选题材的筛选结果
    tagBrowserOpen.value = false
    return
  }
  // 再次打开题材云：清空已选题材（列表回未筛选），云里无选中项
  if (tagFilter.value) {
    tagFilter.value = ''
    resetListForFilterChange()
  }
  tagBrowserOpen.value = true
  // 上次读取失败（或还没读过）时，打开题材云顺手重试
  if (!tagsLoaded.value && !tagsLoading.value) void loadTags()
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

/** 题材筛选的下钻层：系统返回先退筛选/题材云，再退栏目 */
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
    <!-- 筛选：与发现页同款骨架（sticky 吸顶 + 玻璃悬浮），第一行类型、第二行筛选 -->
    <div class="filters" :class="{ stuck: barStuck, 'sticky-bar': barStuck }">
      <div class="filters-inner">
        <div class="filters-row" role="group" aria-label="影片分类">
          <span class="dim-tag">类型</span>
          <button
            v-for="k in KINDS"
            :key="k.k"
            class="chip"
            type="button"
            :class="{ active: kind === k.k }"
            :aria-pressed="kind === k.k"
            @click="switchKind(k.k)"
          >
            {{ k.label }}
          </button>
        </div>
        <span class="filters-break" aria-hidden="true"></span>
        <div class="filters-row" role="group" aria-label="筛选条件">
          <span class="dim-tag">筛选</span>
          <button
            class="chip"
            type="button"
            :class="{ active: aiOnly }"
            :aria-pressed="aiOnly"
            @click="toggleFlag('aiOnly')"
          >
            AI破解
          </button>
          <button
            class="chip"
            type="button"
            :class="{ active: cnsubOnly }"
            :aria-pressed="cnsubOnly"
            @click="toggleFlag('cnsubOnly')"
          >
            中字
          </button>
          <button
            class="chip"
            type="button"
            :class="{ active: res4k }"
            :aria-pressed="res4k"
            @click="toggleFlag('res4k')"
          >
            4K
          </button>
          <button
            class="chip"
            type="button"
            :class="{ active: freeOnly }"
            :aria-pressed="freeOnly"
            @click="toggleFlag('freeOnly')"
          >
            免费
          </button>
          <span class="filters-sep" aria-hidden="true"></span>
          <span class="dim-tag">站点</span>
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
          <button
            v-if="sites.length > 1"
            class="chip"
            type="button"
            :class="{ active: siteFilter === 'all' }"
            :aria-pressed="siteFilter === 'all'"
            @click="switchSite('all')"
          >
            全部 {{ sites.length }} 站
          </button>
        </div>
        <!-- 过期提示：琥珀底小块，跟随筛选栏吸顶 -->
        <p v-if="isStale" class="stale-bar" role="status">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <circle cx="12" cy="12" r="9" />
            <path d="M12 7v5l3 2" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          数据{{ fmtAge(staleAge) }}，点右上角刷新抓最新
        </p>
      </div>
      <button
        class="tag-entry"
        :class="{ active: tagBrowserOpen || !!tagFilter }"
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
        :class="{ spinning: refreshing }"
        type="button"
        :disabled="loading || refreshing"
        :aria-label="refreshing ? '正在抓取站点' : '刷新列表'"
        @click="doRefresh"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M20 11a8 8 0 1 0-2.3 5.7" stroke-linecap="round" />
          <path d="M20 4v7h-7" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

    <!-- 题材云：选一个题材来筛当前列表 -->
    <template v-if="tagBrowserOpen">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" type="button" @click="tagBrowserOpen = false">← 返回</button>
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
      <div v-else class="tag-cloud">
        <button
          v-for="t in tags"
          :key="t.id"
          class="chip tag-cloud-chip"
          type="button"
          :class="{ active: tagFilter === t.id }"
          @click="switchTag(t.id)"
        >
          {{ t.name }}
        </button>
      </div>
    </template>

    <!-- 列表（可选已选题材） -->
    <template v-else>
    <!-- 已选题材：返回按钮 + 题材名；收起题材云不会清掉这里的筛选 -->
    <div v-if="tagFilter" class="tag-head">
      <button class="btn btn-sm btn-ghost" type="button" @click="clearTagFilter">← 返回</button>
      <p class="view-note">题材：{{ tagFilterName }}</p>
    </div>

    <!-- 结果计数 -->
    <div class="result-count">
      <span v-if="siteFilter !== 'all'">{{ siteFilter }} · </span>{{ filteredTotal }} 部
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
        {{ messages.join('；') || '各站暂时没有新发布，点右上角刷新再试。' }}
      </p>
      <button v-if="anyFilter" class="btn btn-ghost" type="button" @click="clearFilters">清空筛选</button>
    </div>

    <!-- 海报网格：PT 信息叠加在海报图片上 -->
    <ul v-else class="pt-grid archive-grid">
      <li v-for="(g, i) in filteredItems" :key="g.number" class="pt-card">
        <div class="pt-cover">
          <img
            v-if="coverOf(g) && !brokenCovers[g.number]"
            :src="imgUrl(coverOf(g))"
            :alt="g.number"
            referrerpolicy="no-referrer"
            :loading="i < 6 ? 'eager' : 'lazy'"
            :fetchpriority="i === 0 ? 'high' : null"
            decoding="async"
            @error="onCoverError(g.number)"
          />
          <div v-else class="pt-cover-ph">
            <span class="pt-ph-num">{{ g.number }}</span>
            <span class="pt-ph-sub">{{ subOf(g) }}</span>
          </div>

          <!-- 顶部角标 -->
          <div class="pt-top-badges">
            <span v-if="g.best?.has_sub" class="pt-badge pt-badge--cn">中字</span>
            <span v-if="g.best?.is_ai" class="pt-badge pt-badge--ai">AI</span>
            <span v-if="g.best?.is_uncensored" class="pt-badge pt-badge--unc">无码</span>
            <span v-if="(g.best?.resolution || '').toLowerCase() === '4k'" class="pt-badge pt-badge--4k">4K</span>
            <span v-if="g.torrent_count > 1" class="pt-badge pt-badge--count">{{ g.torrent_count }} 版</span>
          </div>

          <!-- 底部信息浮层：番号 / 折扣 / 大小·做种 / 下载 -->
          <div class="pt-overlay">
            <button
              class="pt-cover-hit"
              type="button"
              :aria-label="'查看 ' + g.number + ' 详情'"
              @click="openTorrent(g.best || (g.torrents || [])[0], g)"
            >
              <span class="pt-num-row">
                <span class="pt-num">{{ g.number }}</span>
                <span
                  v-if="g.discount_label"
                  class="pt-discount"
                  :class="g.discount_label === 'FREE' ? 'is-free' : 'is-cut'"
                >{{ g.discount_label }}</span>
              </span>
              <span class="pt-sub" :title="g.title">{{ subOf(g) }}</span>
            </button>
            <div class="pt-foot-row">
              <span class="pt-spec">{{ fmtSize(g.best?.size) }} · ↑{{ fmtSeeds(g.best?.seeders) }}</span>
              <button
                class="pt-dl-btn pt-dl-icon"
                type="button"
                :class="[
                  'tone-' + (dlTone(g) || 'idle'),
                  { 'is-busy': submitting[dlKey(g.best)], 'is-done': submitted.has(dlKey(g.best)) },
                ]"
                :disabled="dlDisabled(g.best, g)"
                :title="dlLabel(g.best, g)"
                :aria-label="dlLabel(g.best, g)"
                @click.stop="download(g.best, g)"
              >
                <span v-if="submitting[dlKey(g.best)]" class="dl-spin" />
                <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>
          </div>
        </div>
      </li>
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
        <span v-if="loadingMore" class="foot-spin" />
        {{ loadingMore ? '加载中…' : '加载更多' }}
      </button>
      <span v-else class="foot-end">已到底部</span>
    </div>
    </template>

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

/* 筛选栏：与发现页同款骨架（sticky 吸顶 + 玻璃悬浮 + 维度前缀） */
.filters {
  position: sticky;
  top: var(--safe-t);
  z-index: var(--z-sticky);
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-block: 0 12px;
  padding-block: 4px;
  transition: padding var(--t-fast) var(--ease);
}
/* 吸顶态：玻璃底 + 通栏留白由全局 .sticky-bar 提供（安全区 / --view-pad 统一） */
.filters.stuck {
  padding-block: 8px;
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
}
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
  /* 吸顶时整条筛选栏是一行横滑：分类、筛选、题材、刷新排在同一条轨道上。
     以前只有 inner 能滑、题材/刷新固定在右侧占掉 120px，导致只露出 3 个分类且被按钮压住。 */
  .filters.stuck {
    align-items: center;
    overflow-x: auto;
    overflow-y: hidden;
    scrollbar-width: none;
    -webkit-overflow-scrolling: touch;
  }
  .filters.stuck::-webkit-scrollbar { display: none; }
  .filters.stuck .filters-inner {
    flex: none;
    width: max-content;
    max-width: none;
    flex-wrap: nowrap;
    overflow: visible;
  }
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
.filters-row {
  display: flex;
  flex: 0 1 auto; /* 允许收缩到容器宽，再横向滚动（flex:none 会撑出去被父级 overflow:hidden 裁掉） */
  min-width: 0;
  max-width: 100%;
  gap: 8px; /* 触控目标间距 ≥8px（WCAG 准则） */
  align-items: center;
  overflow-x: auto;
  scrollbar-width: none;
}
.filters-row::-webkit-scrollbar { display: none; }
.filters-sep {
  flex: none;
  width: 1px;
  height: 14px;
  background: var(--bd-2);
  margin: 0 2px;
}
.dim-tag {
  flex: none;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  font-weight: 600;
}

/* 刷新按钮：与发现页同一套外观 */
/* 「题材」入口按钮：金边胶囊，与刷新并排 */
.tag-entry {
  flex: none;
  align-self: flex-start;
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
/* 题材云：全量题材标签，流式排布 */
.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 4px 0 16px;
}
.tag-cloud-chip {
  padding: 7px 14px;
  font-size: var(--fs-subhead);
}

.reload {
  flex: none;
  width: 32px;
  height: 32px;
  min-height: 32px;
  margin-left: auto;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  display: flex;
  align-items: center;
  justify-content: center;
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

/* 结果计数 */
.result-count {
  display: flex;
  align-items: center;
  margin-bottom: 10px;
  padding-left: 13px; /* 与筛选行内容左边界对齐 */
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  font-variant-numeric: tabular-nums;
}
.result-count span {
  color: var(--ac);
  font-weight: 600;
}

/* 缓存提示：琥珀底小块，跟随筛选栏吸顶 */
.stale-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  padding: 6px 10px;
  border-radius: var(--r-m);
  background: var(--warn-dim);
  border: 1px solid rgba(217, 138, 61, 0.28);
  color: var(--warn);
  font-size: var(--fs-caption1);
}
.stale-bar svg {
  width: 13px;
  height: 13px;
  flex: none;
}

/* ================= 海报网格 ================= */
/* 列数/间距统一用全局 .archive-grid（P2-2），这里只保留整批入场动画 */
.pt-grid {
  /* 一次编排好的入场：整批淡入，不逐卡动 */
  animation: grid-in 0.38s var(--ease);
}
@keyframes grid-in {
  from {
    opacity: 0;
    transform: translateY(10px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 海报卡片：封面铺满，PT 信息浮在图片上 */
.pt-card {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
  box-shadow: var(--sh-1);
}

/* 封面：377/538 竖版 + 贴右裁切 */
.pt-cover {
  position: relative;
  display: block;
  aspect-ratio: 377 / 538;
  overflow: hidden;
  background: var(--bg-3);
}
.pt-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: 100% 50%;
  display: block;
  transition: opacity var(--t-fast);
}
.pt-cover:active img { opacity: 0.86; }
.pt-cover-ph {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 30px 10px 60px; /* 上下留白：避开顶部角标和底部信息浮层 */
  text-align: center;
  word-break: break-all;
}
.pt-ph-num {
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: var(--tx-2);
}
.pt-ph-sub {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 顶部角标 */
.pt-top-badges {
  position: absolute;
  top: 6px;
  left: 6px;
  right: 6px;
  display: flex;
  align-items: flex-start;
  gap: 3px;
  flex-wrap: wrap;
  pointer-events: none;
  z-index: 2;
}
.pt-badge {
  padding: 1px 4px;
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1.5;
  border-radius: var(--r-s);
  background: rgba(6, 8, 10, 0.72);
  color: #fff;
}
.pt-badge--cn { background: var(--verd); color: var(--ink); }
.pt-badge--ai { background: var(--purple); color: #fff; }
.pt-badge--4k { background: var(--lamp); color: var(--ink); }
.pt-badge--unc { background: var(--signal); color: #fff; }
.pt-badge--count { font-family: var(--font-code); }

/* 底部信息浮层容器：现在铺满整张封面（背景由 ::before 只画底部渐变） */
.pt-overlay {
  position: absolute;
  inset: 0;
  z-index: 2;
  padding: 20px 6px 6px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  pointer-events: none; /* 点击穿透：只有按钮和下载键接收 */
}
/* 底部文字可读性渐变：只在底部一段（等同原浮层高度） */
.pt-overlay::before {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 96px;
  background: linear-gradient(to top, rgba(4, 5, 7, 0.94) 0%, rgba(4, 5, 7, 0.78) 42%, transparent 100%);
  pointer-events: none;
}
/* ⚠️ 2026-12-17：整张封面可点开详情（原来按钮只有底部 34px，
   点海报大图没反应——用户报「广场海报点击不会加载详情」）。 */
.pt-cover-hit {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: auto;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  align-items: stretch;
  text-align: left;
  padding: 20px 6px 36px; /* 底部留出规格行+下载键的位置 */
  border: 0;
  background: none;
  color: inherit;
  min-height: 0;
}
.pt-num-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pt-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: #fff;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
}
.pt-sub {
  display: block;
  margin-top: 1px;
  font-size: var(--fs-caption2);
  line-height: 1.4;
  color: rgba(255, 255, 255, 0.82);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-foot-row {
  position: relative;
  z-index: 1; /* 盖在整卡可点按钮之上 */
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pt-spec {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption2);
  color: rgba(255, 255, 255, 0.9);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 促销标 */
.pt-discount {
  flex: none;
  padding: 0 5px;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  font-weight: 700;
  line-height: 14px;
  border-radius: var(--r-s);
  font-variant-numeric: tabular-nums;
}
.pt-discount.is-free {
  background: var(--ok);
  color: var(--ink);
}
.pt-discount.is-cut {
  background: var(--lamp);
  color: var(--ink);
}

/* 海报浮层上的下载按钮：弱化的透明描边图标，不抢海报视觉 */
.pt-dl-btn {
  flex: none;
  padding: 3px 11px;
  pointer-events: auto; /* 父级 overlay 为 none（点击穿透给整卡按钮），下载键单独恢复 */
  font-size: var(--fs-caption2);
  font-weight: 700;
  font-family: inherit;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: var(--r-s);
  cursor: pointer;
  background: rgba(0, 0, 0, 0.18);
  color: rgba(255, 255, 255, 0.7);
  white-space: nowrap;
  min-height: 28px;
  transition: opacity var(--t-fast), border-color var(--t-fast), color var(--t-fast), background var(--t-fast);
}
.pt-dl-btn:hover {
  color: #fff;
  border-color: rgba(255, 255, 255, 0.5);
  background: rgba(0, 0, 0, 0.32);
}
/* tone 只给图标一点状态色，底保持透明 */
.pt-overlay .pt-dl-btn.tone-ok,
.pt-overlay .pt-dl-btn.tone-warn,
.pt-overlay .pt-dl-btn.tone-muted,
.pt-overlay .pt-dl-btn.tone-busy {
  background: rgba(0, 0, 0, 0.18);
}
.pt-dl-icon {
  min-width: 26px;
  width: 26px;
  min-height: 24px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.pt-dl-icon svg {
  width: 14px;
  height: 14px;
  display: block;
}
.pt-overlay .pt-dl-btn.tone-ok { color: rgba(150, 220, 170, 0.9); }
.pt-overlay .pt-dl-btn.tone-warn { color: rgba(240, 190, 110, 0.9); }
.pt-overlay .pt-dl-btn.tone-busy { color: rgba(150, 210, 240, 0.9); }

/*
 * tone 配色 —— 与发现页卡片按钮完全对应，两边共用 dlState.js 的 tone 语义：
 *   tone-idle 默认 / tone-ok 绿 / tone-warn 黄 / tone-muted 灰 / tone-busy 铜绿
 */
.pt-dl-btn.tone-ok {
  border-color: rgba(124, 191, 142, 0.5);
  color: var(--ok);
}
.pt-dl-btn.tone-warn {
  border-color: rgba(224, 164, 88, 0.5);
  color: var(--warn);
}
.pt-dl-btn.tone-muted {
  border-color: var(--bd);
  color: var(--tx-4);
}
.pt-dl-btn.tone-busy {
  border-color: rgba(227, 179, 65, 0.5);
  color: var(--verd);
}
.pt-dl-btn:disabled {
  cursor: default;
  opacity: 0.55;
}
.pt-dl-btn.is-busy {
  opacity: 0.7;
}

/* 转圈 */
.dl-spin {
  display: inline-block;
  width: 9px;
  height: 9px;
  margin-right: 4px;
  vertical-align: -1px;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: dl-rotate 0.7s linear infinite;
}
@keyframes dl-rotate {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .dl-spin {
    animation-duration: 2s;
  }
}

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
.foot-spin {
  width: 13px;
  height: 13px;
  border: 2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: foot-rotate 0.7s linear infinite;
  flex: none;
}
@keyframes foot-rotate {
  to {
    transform: rotate(360deg);
  }
}
.foot-end {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

/* 列数断点统一走全局 .archive-grid（P2-2） */

@media (pointer: coarse) {
  .reload {
    min-width: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
  /* 触屏：视觉保持小图标，用透明伪元素扩展命中区到 44px */
  .pt-overlay .pt-dl-btn {
    position: relative;
  }
  .pt-overlay .pt-dl-btn::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
  .pt-cover-hit {
    min-height: 44px;
  }
}
</style>