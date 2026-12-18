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

const emit = defineEmits(['open'])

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
/** 下载中的种子下标，防重复点击 */
const busyIdx = ref(-1)
const searchInput = ref(null)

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

  keyword.value = k
  loading.value = true
  error.value = ''
  searched.value = true
  userPicked = false // 新搜索重新允许自动切换
  activeTab.value = 'num'
  results.value = []
  ptResults.value = []
  ptMessages.value = []

  try {
    // 番号信息（快）和 PT 种子（慢）同时搜，互不阻塞：
    // 番号结果先出、先停转圈；PT 好了再补上，用独立的 searchingPt 标记
    searchingPt.value = true
    ptFailed.value = false
    const ptTask = api.ptSquare({ page: 1, keyword: k, limit: 40, fresh: 1 })
      .then(d => { ptResults.value = d.items || []; ptMessages.value = d.messages || [] })
      .catch(() => { ptFailed.value = true })
      .finally(() => { searchingPt.value = false })
    void ptTask // 后台继续，不阻塞番号结果
    const d = await api.search(k)
    results.value = d.movies || []
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false // 只跟番号搜索绑定，PT 慢不阻塞主结果
  }
}

/** 下载中的种子下标，防重复点击 */
async function download(item, i) {
  if (busyIdx.value >= 0) return
  busyIdx.value = i
  try {
    await api.taskDownload({
      site_id: item.site_id,
      torrent_id: item.torrent_id || item.id,
      title: item.title || '',
      number: item.parsed?.number || item.number || '',
      size: item.size || 0,
    })
    toast('已推送下载', 'ok')
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    busyIdx.value = -1
  }
}

/** 清空搜索，回到「试试这些」 */
async function reset() {
  keyword.value = ''
  searched.value = false
  results.value = []
  ptResults.value = []
  ptMessages.value = []
  error.value = ''
  await nextTick()
  searchInput.value?.focus()
}

const hasResult = computed(() =>
  results.value.length + ptResults.value.length,
)

/** 结果区 tab：'num' 番号 / 'pt' PT 种子（取代上下堆叠） */
const activeTab = ref('num')
/** 用户是否手动点过 tab；点过之后不再自动切换，尊重用户选择 */
let userPicked = false
function pickTab(t) {
  userPicked = true
  activeTab.value = t
}
// PT 结果抵达时：若番号栏是空的，自动切到 PT 栏
watch(ptResults, (r) => {
  if (r.length === 0) return
  if (!userPicked && results.value.length === 0 && activeTab.value === 'num') activeTab.value = 'pt'
})
// 番号结果抵达时：若当前是因自动切换而落在 PT 栏，切回番号（番号是主结果）
watch(results, (r) => {
  if (r.length === 0) return
  if (!userPicked && activeTab.value === 'pt' && ptResults.value.length === 0) activeTab.value = 'num'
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

        <!-- 试试这些：嵌在搜索栏内，与搜索框连成一体；点 chip 只填词不搜索 -->
        <div v-if="!searched && !loading" class="hot">
          <span class="hot-title">试试这些</span>
          <div class="hot-list">
            <button
              v-for="h in HOT"
              :key="h"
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
      <button class="btn btn-sm btn-ghost" @click="doSearch()">
        重试
      </button>
    </div>

    <!-- 无结果（番号和 PT 都没有；loading 时不显示，避免闪现） -->
    <div v-if="searched && !loading && !hasResult" class="empty">
      <p class="empty-title">
        没有找到「{{ keyword }}」
      </p>
      <p class="empty-desc">
        试试完整番号，如 SSIS-001；演员名用中文或日文原名都可以。番号和 PT 种子都没找到时，换个关键词再试。
      </p>
      <div class="empty-actions">
        <button class="btn btn-ghost" @click="reset">清空重搜</button>
      </div>
    </div>

    <!-- 结果区：双 tab 切换（番号 / PT 种子），取代上下堆叠 -->
    <template v-if="hasResult">
      <div class="result-tabs" role="tablist" aria-label="搜索结果分类">
        <button
          class="result-tab"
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
        <div v-if="results.length" class="grid">
          <PosterCard
            v-for="m in results"
            :key="m.id || m.number"
            :movie="m"
            @tap="emit('open', m)"
          />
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
        <div v-if="searchingPt && !ptResults.length" class="empty">
          <span class="spinner"></span>
          <p class="empty-desc">PT 种子跨站搜索中，可能几十秒…</p>
        </div>
        <div v-else-if="ptFailed && !ptResults.length" class="empty">
          <p class="empty-title">PT 这次没搜到</p>
          <p class="empty-desc">番号信息照常可用，切回「番号」tab 查看。</p>
        </div>
        <!-- PT 结果列表 -->
        <template v-else-if="ptResults.length">
          <ul class="pt-list">
            <li v-for="(it, i) in ptResults" :key="i" class="pt-item">
              <div class="pt-main">
                <p class="pt-title clamp-2">{{ it.title }}</p>
                <ul class="pt-meta">
                  <li v-if="it.parsed?.number" class="pt-num">{{ it.parsed.number }}</li>
                  <li v-if="it.site_name" class="badge badge-site">{{ it.site_name }}</li>
                  <li v-if="it.size" class="mono t3">
                    {{ (it.size / 1024 / 1024 / 1024).toFixed(2) }} GB
                  </li>
                  <li v-if="it.seeders" class="pt-seed">↑{{ it.seeders }}</li>
                  <li v-if="it.parsed?.resolution" class="t3">{{ it.parsed.resolution }}</li>
                  <li v-if="it.parsed?.has_sub" class="badge badge-cnsub">中字</li>
                </ul>
              </div>
              <button
                class="btn btn-sm btn-primary"
                :disabled="busyIdx >= 0"
                @click="download(it, i)"
              >
                {{ busyIdx === i ? '推送中…' : '下载' }}
              </button>
            </li>
          </ul>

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

.pt-pending {
  margin: 12px 0 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  font-style: italic;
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

.result-note {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 14px;
  padding-bottom: 11px;
  border-bottom: 1px solid var(--bd); /* 与结果分隔，形成层级 */
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  color: var(--tx-4);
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

/* ---------- 网格：与广场同款（auto-fill 自适应列宽 + 统一间距） ---------- */
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(126px, 1fr));
  gap: 14px 10px;
  /* 整批淡入，不逐卡 stagger：搜索结果是一次动作的结果 */
  animation: results-in 0.26s var(--ease) both;
}
@keyframes results-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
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

/* ---------- PT 结果 ---------- */
.pt-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  list-style: none;
  padding: 0;
  margin: 0;
  animation: results-in 0.26s var(--ease) both;
}
.pt-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 11px 13px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
}
.pt-main {
  flex: 1;
  min-width: 0;
}
.pt-title {
  font-size: var(--fs-footnote);
  line-height: 1.5;
  color: var(--tx-1);
  margin-bottom: 6px;
}
.pt-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  list-style: none;
  padding: 0;
  margin: 0;
  font-size: var(--fs-caption2);
}
.pt-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  color: var(--verd);
  font-weight: 600;
}
.pt-seed {
  font-family: var(--font-code);
  color: var(--ok);
}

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
