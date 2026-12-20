<script setup>
/**
 * 搜索 — 番号搜索 + PT 站搜索。
 *
 * 两种模式：
 *   番号信息（javdb）：搜番号，看信息
 *   PT 种子：跨站搜，能下载
 */
import { ref, computed, nextTick, onMounted, watch } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import PosterCard from '../components/PosterCard.vue'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { queueMissing, covers as fillCovers } from '../composables/coverQueue'

const emit = defineEmits(['open'])

/**
 * 从别处（订阅卡片「搜索资源」）带过来的番号：对象 + 时间戳。
 * 拿到就回填输入框并立刻搜一次。
 */
const props = defineProps({
  searchSeed: { type: Object, default: null },
})

const keyword = ref('')
// 搜索不再区分模式：一次同时出「番号信息」+「PT 种子」两组结果
const searchingPt = ref(false)
const ptFailed = ref(false)
const loading = ref(false)
const error = ref('')
const results = ref([])
const ptResults = ref([])
const ptMessages = ref([])
const searched = ref(false)
/** 每行种子的提交态：行 key → 'busy' | 'done'（不同行互不阻塞） */
const rowStates = ref({})
const searchInput = ref(null)

/** 请求序号：新搜索/清空时递增，旧请求的响应回来发现序号不对就丢弃 */
let searchToken = 0
/** 当前正在进行的搜索关键词，用于忽略同一关键词的重复触发 */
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

onMounted(() => {
  loadHot() // 尝试用真实榜单替换「试试这些」
})

async function doSearch(kw) {
  const k = String(kw ?? keyword.value).trim()
  if (!k) return
  // 同一关键词且仍在搜索中：忽略重复触发（连点热词 / 连按回车）
  if (k === activeKw && (loading.value || searchingPt.value)) return
  activeKw = k

  const token = ++searchToken
  keyword.value = k
  loading.value = true
  searchingPt.value = true
  error.value = ''
  ptFailed.value = false
  searched.value = true
  userPicked = false // 新搜索重新允许自动切换
  autoSwitchedToPt = false
  activeTab.value = 'num'
  results.value = []
  ptResults.value = []
  ptMessages.value = []
  rowStates.value = {}

  // 番号信息（快）和 PT 种子（慢）同时搜，互不阻塞：
  // 番号结果先出、先停转圈；PT 好了再补上，用独立的 searchingPt 标记。
  // 两边都按 token 校验：旧请求的响应不能覆盖新搜索，也不能提前把状态置回完成。
  api.ptSquare({ page: 1, keyword: k, limit: 40, fresh: 1 })
    .then((d) => {
      if (token !== searchToken) return
      ptResults.value = d.items || []
      ptMessages.value = d.messages || []
      queueMissing(
        ptResults.value.map((g) => ({ number: ptNumOf(g), cover: ptCoverOf(g) })),
      )
    })
    .catch(() => {
      if (token !== searchToken) return
      ptFailed.value = true
      // 番号没结果而 PT 失败时，直接落在 PT 栏让用户看到失败与重试
      if (!userPicked && results.value.length === 0 && activeTab.value === 'num') {
        activeTab.value = 'pt'
        autoSwitchedToPt = true
      }
    })
    .finally(() => {
      if (token !== searchToken) return
      searchingPt.value = false
    })

  try {
    const d = await api.search(k)
    if (token !== searchToken) return
    results.value = d.movies || []
  } catch (e) {
    if (token !== searchToken) return
    error.value = e.message
  } finally {
    if (token === searchToken) loading.value = false // 只跟番号搜索绑定，PT 慢不阻塞主结果
  }
}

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

/**
 * PT 结果兼容两种形状：按番号聚合的组（含 best/torrents）与单条种子行。
 * 卡片统一走 PosterCard，由这里把 PT 字段映射成海报卡所需字段。
 */
function ptTorrentOf(g) {
  if (!g) return {}
  if (g.best && typeof g.best === 'object') return g.best
  if (Array.isArray(g.torrents) && g.torrents.length) return g.torrents[0]
  return g
}

function ptNumOf(g) {
  const t = ptTorrentOf(g)
  return String(g?.number || t?.parsed?.number || t?.number || '').trim()
}

function ptTitleOf(g) {
  const t = ptTorrentOf(g)
  return String(g?.title || t?.title || '').trim()
}

function ptOwnCoverOf(g) {
  const t = ptTorrentOf(g)
  return String(g?.cover || t?.cover_hint || t?.cover || '').trim()
}

/** 封面：组/种子自带 → 串行补图队列结果（与广场页同口径） */
function ptCoverOf(g) {
  const own = ptOwnCoverOf(g)
  if (own) return own
  return fillCovers.value[ptNumOf(g)] || ''
}

function ptSiteOf(g) {
  const t = ptTorrentOf(g)
  return String(
    t?.site_name || g?.best?.site_name || (Array.isArray(g?.sites) ? g.sites[0] : '') || '',
  ).trim()
}

function ptResolutionOf(g) {
  const t = ptTorrentOf(g)
  return String(g?.best?.resolution || t?.parsed?.resolution || t?.resolution || '').trim()
}

function ptSizeOf(g) {
  const t = ptTorrentOf(g)
  return Number(t?.size || g?.best?.size || g?.total_size || 0)
}

function ptSeedersOf(g) {
  const t = ptTorrentOf(g)
  return Number(t?.seeders ?? g?.best?.seeders ?? g?.max_seeders ?? 0)
}

function ptSpecOf(g) {
  const parts = []
  const res = ptResolutionOf(g)
  if (res) parts.push(res)
  const size = ptSizeOf(g)
  if (size) parts.push(fmtSize(size))
  const seeds = ptSeedersOf(g)
  if (seeds) parts.push(`↑${seeds}`)
  const site = ptSiteOf(g)
  if (site) parts.push(site)
  return parts.join(' · ')
}

function ptMovieOf(g) {
  const t = ptTorrentOf(g)
  const p = t?.parsed || {}
  const best = g?.best || {}
  const hasSub = best.has_sub ?? p.has_sub
  const isUnc = best.is_uncensored ?? p.is_uncensored
  const isAi = best.is_ai ?? p.is_ai
  return {
    number: ptNumOf(g),
    title: ptTitleOf(g),
    cover: ptCoverOf(g),
    cnsub: !!hasSub,
    is_uncensored: !!isUnc,
    crack: isAi ? 'AI' : '',
  }
}

function fmtSize(bytes) {
  const n = Number(bytes || 0)
  if (!n) return ''
  if (n >= 1024 ** 4) return (n / 1024 ** 4).toFixed(2) + ' TB'
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + ' GB'
  return (n / 1024 ** 2).toFixed(0) + ' MB'
}

/** PT 结果的稳定 key：优先站点+种子 id，缺字段时退回番号/标题兜底 */
function ptKey(g, i = 0) {
  const t = ptTorrentOf(g)
  if (t?.site_id || t?.torrent_id) {
    return `${t.site_id || ''}:${t.torrent_id || t.id || ''}`
  }
  const num = ptNumOf(g)
  if (num) return `num:${num}`
  return `${g?.hash || ptTitleOf(g) || ''}:${i}`
}

/** 下载状态：本次会话提交态优先，其次后端台账状态 */
function ptDlState(g, i = 0) {
  return rowStates.value[ptKey(g, i)] || g?.dl_state || g?.best?.dl_state || ''
}

/** 单卡下载：只禁用当前卡，成功后置 done 显示「已提交」，失败恢复可重试 */
async function download(g, i = 0) {
  const t = ptTorrentOf(g)
  const key = ptKey(g, i)
  if (rowStates.value[key]) return
  const siteId = t?.site_id
  const torrentId = t?.torrent_id || t?.id
  if (!siteId || !torrentId) {
    toast('这条资源缺少站点或种子编号，无法下载', 'err', 4000)
    return
  }
  rowStates.value = { ...rowStates.value, [key]: 'busy' }
  try {
    const r = await api.taskDownload({
      site_id: siteId,
      torrent_id: torrentId,
      title: t?.title || ptTitleOf(g) || '',
      number: ptNumOf(g) || t?.parsed?.number || '',
      size: t?.size || 0,
    })
    rowStates.value = { ...rowStates.value, [key]: 'done' }
    toast(r?.message || '已推送下载', 'ok')
  } catch (e) {
    const next = { ...rowStates.value }
    delete next[key]
    rowStates.value = next
    toast(e.message, 'err', 4000)
  }
}

/** 打开 PT 资源详情：没有番号的合集包没有影片详情可看 */
function openPt(g) {
  const num = ptNumOf(g)
  if (!num || g?.has_number === false) {
    toast('这条资源没有番号，无法打开详情', 'info', 2500)
    return
  }
  const seed = {}
  const cover = ptCoverOf(g)
  const title = ptTitleOf(g)
  if (cover) seed.cover = cover
  if (title) seed.title = title
  emit('open', { number: num, id: '', seed })
}

/** 清空搜索，回到「试试这些」 */
async function reset() {
  searchToken++ // 让在途请求的响应作废
  activeKw = ''
  keyword.value = ''
  searched.value = false
  loading.value = false
  searchingPt.value = false
  ptFailed.value = false
  results.value = []
  ptResults.value = []
  ptMessages.value = []
  rowStates.value = {}
  error.value = ''
  await nextTick()
  searchInput.value?.focus()
}

const hasResult = computed(() => results.value.length + ptResults.value.length > 0)

/** 结果区（双 tab）是否展示：有结果、PT 仍在搜、或 PT 失败（要显示失败原因与重试） */
const showResultArea = computed(
  () => searched.value && !loading.value && (hasResult.value || searchingPt.value || ptFailed.value),
)

/** 结果区 tab：'num' 番号 / 'pt' PT 种子（取代上下堆叠） */
const activeTab = ref('num')
/** 用户是否手动点过 tab；点过之后不再自动切换，尊重用户选择 */
let userPicked = false
/** 是否因为番号无结果而自动切到了 PT 栏（番号结果抵达时据此切回） */
let autoSwitchedToPt = false
function pickTab(t) {
  userPicked = true
  autoSwitchedToPt = false
  activeTab.value = t
}
// PT 结果抵达时：若番号栏是空的，自动切到 PT 栏
watch(ptResults, (r) => {
  if (r.length === 0) return
  if (!userPicked && results.value.length === 0 && activeTab.value === 'num') {
    activeTab.value = 'pt'
    autoSwitchedToPt = true
  }
})
// 番号结果抵达时：若之前是因自动切换而落在 PT 栏，切回番号（番号是主结果）
watch(results, (r) => {
  if (r.length === 0) return
  if (!userPicked && autoSwitchedToPt && activeTab.value === 'pt') activeTab.value = 'num'
  autoSwitchedToPt = false
})
</script>

<template>
  <div class="view">
    <!-- 搜索面板：页面主角，搜索框与两种模式收在一张卡里 -->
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
            class="input search-input"
            type="search"
            placeholder="输入番号或关键词，如 SSIS-001"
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
      <!-- 搜索范围：不再分模式，一次同时搜番号信息与 PT 种子 -->
    </section>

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

    <!-- 无结果（番号和 PT 都搜完、都为空且无错误时才显示，避免 PT 搜索中/失败时误报） -->
    <div
      v-if="searched && !loading && !searchingPt && !error && !ptFailed && !hasResult"
      class="empty"
    >
      <p class="empty-title">
        没有找到「{{ keyword }}」
      </p>
      <p class="empty-desc">
        试试完整番号，如 SSIS-001；演员名用中文或日文原名都可以。番号和 PT 种子都没找到时，换个关键词再试。
      </p>
      <div class="empty-actions">
        <button class="btn btn-ghost" type="button" @click="reset">清空重搜</button>
      </div>
    </div>

    <!-- 结果区：双 tab 切换（番号 / PT 种子），取代上下堆叠 -->
    <template v-if="showResultArea">
      <div class="result-tabs" role="tablist" aria-label="搜索结果分类">
        <button
          class="result-tab"
          type="button"
          :class="{ active: activeTab === 'num' }"
          role="tab"
          :aria-selected="activeTab === 'num'"
          @click="pickTab('num')"
        >
          番号 <span class="tab-count">{{ results.length }}</span>
          <span v-if="!results.length && !ptFailed && searchingPt" class="tab-spin" aria-hidden="true"></span>
        </button>
        <button
          class="result-tab"
          type="button"
          :class="{ active: activeTab === 'pt' }"
          role="tab"
          :aria-selected="activeTab === 'pt'"
          @click="pickTab('pt')"
        >
          PT 种子 <span class="tab-count">{{ ptResults.length }}</span>
          <span v-if="searchingPt && !ptResults.length" class="tab-spin" aria-hidden="true"></span>
        </button>
      </div>

      <!-- 番号 tab -->
      <template v-if="activeTab === 'num'">
        <div v-if="results.length" class="grid archive-grid">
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
          >
          </PosterCard>
        </div>
        <div v-else class="empty">
          <p class="empty-title">没搜到番号信息</p>
          <p class="empty-desc">
            {{ searchingPt ? 'PT 种子还在搜，切到「PT 种子」看结果。' : '试试完整番号，或换关键词。' }}
          </p>
        </div>
      </template>

      <!-- PT 种子 tab -->
      <template v-else>
        <!-- PT 后台搜索中 -->
        <div v-if="searchingPt && !ptResults.length" class="empty" aria-live="polite">
          <span class="spinner"></span>
          <p class="empty-desc">PT 种子跨站搜索中，可能几十秒…</p>
        </div>
        <div v-else-if="ptFailed && !ptResults.length" class="empty">
          <p class="empty-title">PT 搜索失败</p>
          <p class="empty-desc">站点这次没有响应，可以重试；番号信息照常可用，切回「番号」用来看。</p>
          <div class="empty-actions">
            <button class="btn btn-ghost" type="button" @click="doSearch(keyword)">重试 PT 搜索</button>
          </div>
        </div>
        <div v-else-if="!ptResults.length" class="empty">
          <p class="empty-title">没搜到 PT 种子</p>
          <p class="empty-desc">换个关键词，或去「广场」看看最新发布。</p>
        </div>
        <!-- PT 结果：与番号结果同一套海报卡网格，不切列表 -->
        <template v-else>
          <div class="grid archive-grid">
            <PosterCard
              v-for="(g, i) in ptResults"
              :key="ptKey(g, i)"
              :movie="ptMovieOf(g)"
              :show-badges="false"
              :badge-items="posterBadgeItems(g)"
              :promo="posterPromo(g)"
              show-download
              :spec="ptSpecOf(g)"
              :dl-state="ptDlState(g, i)"
              :eager="i < 6"
              :priority="i === 0"
              @tap="openPt(g)"
              @download="download(g, i)"
            />
          </div>

          <details v-if="ptMessages.length" class="pt-msgs">
            <summary>各站情况</summary>
            <ul>
              <li v-for="(m, i) in ptMessages" :key="i" class="pt-msg">{{ m }}</li>
            </ul>
          </details>
        </template>
      </template>
    </template>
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
  height: 48px;
  padding-left: 40px;
  font-size: var(--fs-subhead);
  background: var(--bg-1);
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

/* ---------- 试试这些：与搜索栏连成一体的填词建议 ---------- */
.hot {
  flex: 1 0 100%; /* 占满一行，落到搜索框下方 */
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  padding: 2px 0 0;
  margin: 0;
  animation: results-in var(--t-fast) var(--ease-out) both;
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
  transition: transform var(--t-fast) var(--ease), background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.hot-list .chip:active {
  transform: scale(0.95);
}
@media (pointer: coarse) {
  .hot-list .chip {
    min-height: 32px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .hot-list .chip { transition: none; }
  .hot-list .chip:active { transform: none; }
}

/* ---------- 结果双 tab（番号 / PT 种子） ---------- */
.result-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 14px;
  padding-bottom: 11px;
  border-bottom: 1px solid var(--bd);
}
.result-tab {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--bd);
  border-radius: var(--r-full);
  background: var(--bg-2);
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 600;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.result-tab:hover {
  border-color: var(--bd-2);
  color: var(--tx-2);
}
.result-tab.active {
  background: var(--ac);
  border-color: var(--ac);
  color: var(--ink);
  font-weight: 700;
}
.result-tab .tab-count {
  min-width: 18px;
  padding: 0 5px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  color: var(--tx-2);
  font-family: var(--font-code);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  line-height: 17px;
  text-align: center;
}
.result-tab.active .tab-count {
  background: rgba(12, 10, 9, 0.22);
  color: var(--ink);
}
/* PT 还在搜的小转圈（嵌在 tab 里） */
.tab-spin {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 2px solid var(--ac-dim);
  border-top-color: var(--ac);
  animation: spin 0.8s linear infinite;
}
.result-tab.active .tab-spin {
  border-color: rgba(12, 10, 9, 0.25);
  border-top-color: var(--ink);
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .tab-spin { animation-duration: 2s; }
}

/* ---------- 网格：列数/间距统一用全局 .archive-grid（P2-2）；这里只保留整批进场 ---------- */
.grid {
  /* 整批淡入，不逐卡 stagger：搜索结果是一次动作的结果 */
  animation: results-in var(--t-view) var(--ease-out) both;
}
@keyframes results-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}

/* ---------- PT 各站搜索情况 ---------- */
.pt-msgs {
  margin-top: 14px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.pt-msgs summary {
  cursor: pointer;
  padding: 8px 0;
  min-height: 32px;
}
.pt-msgs ul {
  list-style: none;
  padding: 0;
  margin: 0;
}
.pt-msg {
  padding: 3px 0 3px 12px;
  color: var(--tx-4);
  border-left: 1px solid var(--bd);
}
@media (prefers-reduced-motion: no-preference) {
  .result-tab:active { transform: scale(0.94); }
}
</style>
