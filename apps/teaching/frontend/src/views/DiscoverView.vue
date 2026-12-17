<script setup>
/**
 * 发现 — 榜单浏览。
 *
 * 数据：/api/rankings（javdb，约 700ms，后端缓存 10 分钟）
 * 布局：海报网格；手机 2 列 / 平板 3 列 / 桌面 4–6 列
 */
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { api } from '../api'
import { store, loadRank, toast } from '../store'
import PosterCard from '../components/PosterCard.vue'
import PickDialog from '../components/PickDialog.vue'
import { dlDisabled } from '../dlState'

const emit = defineEmits(['open'])

const period = ref('day')
const kind = ref('censored')
const reloading = ref(false)
const filtersStuck = ref(false) // 滑动时悬浮吸顶状态
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0

/** 题材标签（来源 /tags）：从分类栏移出，经「按题材」入口进入标签云浏览 */
const tags = ref([])
/** 标签云是否打开：true 时内容区显示全量标签，替代榜单 */
const tagBrowserOpen = ref(false)
/** 当前标签浏览态：非空时页面显示该标签的影片网格，优先于标签云 */
const activeTag = ref('')
const tagPage = ref(1)
const tagLoading = ref(false)
const tagError = ref('')
const tagResults = ref([])

async function loadTags() {
  try {
    const d = await api.tags()
    tags.value = d.tags || []
  } catch {
    tags.value = []
  }
}

/** 按题材按钮：展开标签云 / 再点收起回榜单（toggle） */
function toggleTagBrowser() {
  if (tagBrowserOpen.value) {
    // 已展开 → 收起回榜单，并清掉标签浏览态
    activeTag.value = ''
    tagBrowserOpen.value = false
    return
  }
  // 未展开 → 打开标签云，重置标签选中态
  activeTag.value = ''
  tagPage.value = 1
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
  tagBrowserOpen.value = true
}

/** 关闭标签云：回榜单 */
function closeTagBrowser() {
  tagBrowserOpen.value = false
}

/** 点标签：退出榜单，进入该题材的影片浏览态 */
async function doTagSearch(tagId, page = 1) {
  if (!tagId) return
  if (tagId !== activeTag.value || page === 1) tagResults.value = []
  activeTag.value = tagId
  tagPage.value = page
  tagLoading.value = true
  tagError.value = ''
  try {
    const d = await api.tagSearch(tagId, page)
    const movies = d.movies || []
    tagResults.value = page === 1 ? movies : tagResults.value.concat(movies)
  } catch (e) {
    tagError.value = e.message
  } finally {
    tagLoading.value = false
  }
}

/** 标签结果加载下一页 */
function moreTag() {
  if (!activeTag.value || tagLoading.value) return
  doTagSearch(activeTag.value, tagPage.value + 1)
}

/** 回到上一级：从影片浏览态回标签云；若标签云未开则回榜单 */
function backToRank() {
  activeTag.value = ''
  tagPage.value = 1
  tagResults.value = []
  tagError.value = ''
  tagLoading.value = false
}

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
}

onMounted(() => {
  scrollEl = document.querySelector('.app-main')
  scrollEl?.addEventListener('scroll', onMainScroll, { passive: true })
  loadTags()
})
onUnmounted(() => {
  scrollEl?.removeEventListener('scroll', onMainScroll)
  scrollEl = null
})

const PERIODS = [
  { k: 'day', label: '日榜' },
  { k: 'week', label: '周榜' },
  { k: 'month', label: '月榜' },
]

const KINDS = [
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
  { k: 'fc2', label: 'FC2' },
  { k: 'western', label: '欧美' },
]

const cacheKey = computed(() => `${period.value}:${kind.value}`)
const movies = computed(() => store.rankCache[cacheKey.value] || [])
const loading = computed(() => !!store.rankLoading[cacheKey.value])
const error = computed(() => store.rankError[cacheKey.value] || '')

const currentPeriodLabel = computed(
  () => PERIODS.find((p) => p.k === period.value)?.label || '',
)
const currentKindLabel = computed(
  () => KINDS.find((k) => k.k === kind.value)?.label || '',
)

async function load(force = false) {
  await loadRank(period.value, kind.value, force)
}

async function reload() {
  if (reloading.value) return
  const before = new Set(movies.value.map((m) => String(m.number || '')))

  reloading.value = true
  toast('正在重新抓取…', 'info', 1600)
  try {
    await load(true)
    // 明确告诉用户有没有新内容 —— 刷新后数据没变不等于按钮坏了
    const fresh = movies.value.filter((m) => !before.has(String(m.number || ''))).length
    if (fresh > 0) {
      toast(`已更新，新增 ${fresh} 部`, 'ok', 2000)
    } else if (movies.value.length) {
      toast('已是最新，暂无新片', 'ok', 2000)
    } else {
      toast('没有取到数据，换个榜单或稍后再试', 'warn', 2400)
    }
  } finally {
    reloading.value = false
  }
}

/* ------------------------------------------------------------------ *
 * 卡片下载
 * ------------------------------------------------------------------ *
 * 榜单接口只给「磁力数量」，没有真实磁力链接。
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

    if (group.torrents.length >= 2) {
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

watch([period, kind], () => load())
onMounted(() => load())
</script>

<template>
  <div class="view">
    <!-- 筛选：第一行周期、第二行类型；下滑悬浮吸顶 -->
    <div class="filters" :class="{ stuck: filtersStuck }">
      <div class="filters-inner">
        <!-- 第一组：周期；宽屏时与「类型」并列一行，窄屏自动换行 -->
        <div class="filters-row period-row" role="group" aria-label="榜单周期">
          <span class="dim-tag">周期</span>
          <button
            v-for="p in PERIODS"
            :key="p.k"
            class="chip"
            :class="{ active: period === p.k }"
            :aria-pressed="period === p.k"
            @click="period = p.k"
          >
            {{ p.label }}
          </button>
        </div>
        <span class="filters-break" aria-hidden="true"></span>
        <!-- 第二组：类型 -->
        <div class="filters-row type-row" role="group" aria-label="影片分类">
          <span class="dim-tag">类型</span>
          <button
            v-for="k in KINDS"
            :key="k.k"
            class="chip"
            :class="{ active: kind === k.k }"
            :aria-pressed="kind === k.k"
            @click="kind = k.k"
          >
            {{ k.label }}
          </button>
        </div>
      </div>
      <button
        class="tag-entry"
        :class="{ active: tagBrowserOpen }"
        type="button"
        :title="tagBrowserOpen ? '收起题材，回榜单' : '按题材浏览（' + tags.length + ' 个标签）'"
        :aria-expanded="tagBrowserOpen"
        @click="toggleTagBrowser"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L4 14V4h10l6.6 6.6a2 2 0 0 1 0 2.8z" stroke-linecap="round" stroke-linejoin="round" />
          <path d="M9 9h.01" stroke-linecap="round" />
        </svg>
        <span>{{ tagBrowserOpen ? '收起' : '按题材' }}</span>
      </button>
      <button
        class="reload"
        :class="{ spinning: reloading }"
        :disabled="reloading || loading"
        :aria-label="reloading ? '正在重新抓取' : '重新抓取榜单'"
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
        <button class="btn btn-sm btn-ghost" @click="backToRank">← 返回</button>
        <p class="view-note">{{ activeTagName }}，共 {{ tagResults.length }} 部</p>
      </div>
      <div v-if="tagLoading" class="grid" aria-busy="true" aria-label="正在加载标签影片">
        <div v-for="i in 8" :key="i" class="skel-card">
          <div class="skeleton skel-cover"></div>
          <div class="skeleton skel-line"></div>
          <div class="skeleton skel-line short"></div>
        </div>
      </div>
      <div v-else-if="tagError" class="errbar">
        <span>{{ tagError }}</span>
        <button class="btn btn-sm btn-ghost" @click="doTagSearch(activeTag)">重试</button>
      </div>
      <div v-else-if="!tagResults.length" class="empty">
        <p class="empty-title">「{{ activeTagName }}」下暂无影片</p>
        <p class="empty-desc">换个题材标签看看，或返回榜单。</p>
      </div>
      <div v-else class="grid">
        <PosterCard
          v-for="m in tagResults"
          :key="m.id || m.number"
          :movie="m"
          show-download
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        />
      </div>
      <div v-if="!tagLoading && tagResults.length" class="tag-more">
        <button class="btn btn-ghost" :disabled="tagLoading" @click="moreTag">
          加载更多
        </button>
      </div>
    </template>

    <!-- 标签云（按题材入口，未选中题材）：返回榜单 + 全量标签 -->
    <template v-else-if="tagBrowserOpen">
      <div class="tag-head">
        <button class="btn btn-sm btn-ghost" @click="closeTagBrowser">← 返回榜单</button>
        <p class="view-note">按题材浏览，共 {{ tags.length }} 个标签</p>
      </div>
      <div v-if="!tags.length" class="loading-row">
        <span class="spinner"></span>
        <span>读取标签…</span>
      </div>
      <div v-else class="tag-cloud">
        <button
          v-for="t in tags"
          :key="t.id"
          class="chip tag-cloud-chip"
          @click="doTagSearch(t.id)"
        >
          {{ t.name }}
        </button>
      </div>
    </template>

    <!-- 榜单态 -->
    <template v-else>
      <!-- 当前榜单说明（信息层级：告诉用户「你在看哪一栏」） -->
      <p v-if="!loading && movies.length" class="view-note">
        {{ currentKindLabel }}{{ currentPeriodLabel }}，共 {{ movies.length }} 部
      </p>

      <!-- 加载骨架 -->
      <div v-if="loading" class="grid" aria-busy="true" aria-label="正在加载榜单">
        <div v-for="i in 8" :key="i" class="skel-card">
          <div class="skeleton skel-cover"></div>
          <div class="skeleton skel-line"></div>
          <div class="skeleton skel-line short"></div>
        </div>
      </div>

      <div v-else-if="error" class="errbar">
        <span>{{ error }}</span>
        <button class="btn btn-sm btn-ghost" @click="load(true)">重试</button>
      </div>

      <div v-else-if="!movies.length" class="empty">
        <p class="empty-title">这个榜单暂无数据</p>
        <p class="empty-desc">换个周期或分类看看；也可以点右上角重新抓取一次。</p>
      </div>

      <div v-else class="grid">
        <PosterCard
          v-for="m in movies"
          :key="m.id || m.number"
          :movie="m"
          show-download
          :dl-state="stateOf(m)"
          @tap="emit('open', m)"
          @download="onDownload"
        />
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

/* ---------- 筛选：第一行周期、第二行类型；下滑悬浮吸顶 ---------- */
.filters {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0 0 12px;
  padding: 4px 0;
  transition: padding var(--t-fast) var(--ease);
}
/* 悬浮态：玻璃底 + 发丝线 */
.filters.stuck {
  margin-inline: -16px;
  padding: 8px 16px;
  background: var(--glass-1);
  backdrop-filter: saturate(140%) blur(16px);
  -webkit-backdrop-filter: saturate(140%) blur(16px);
  border-bottom: 1px solid var(--bd);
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
.filters-row {
  display: flex;
  flex: none;
  gap: 8px; /* 触控目标间距 ≥8px（WCAG 准则） */
  align-items: center;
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
.filters-sep {
  flex: none;
  width: 1px;
  height: 14px;
  background: var(--bd-2);
  margin: 0 2px;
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
/* 标签云：全量题材标签，流式排布 */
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

/* ---------- 网格：与广场同款（auto-fill 自适应列宽 + 统一间距） ---------- */
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(126px, 1fr));
  gap: 14px 10px;
}
@media (min-width: 768px) {
  .grid {
    grid-template-columns: repeat(auto-fill, minmax(138px, 1fr));
    gap: 22px 14px;
  }
}
@media (max-width: 360px) {
  .grid {
    grid-template-columns: repeat(auto-fill, minmax(104px, 1fr));
  }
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
