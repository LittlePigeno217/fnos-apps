<script setup>
/**
 * 搜索 — 番号搜索 + PT 站搜索。
 *
 * 两种模式：
 *   番号信息（javdb）：搜番号，看信息
 *   PT 种子：跨站搜，能下载
 */
import { ref, computed, nextTick } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import PosterCard from '../components/PosterCard.vue'

const emit = defineEmits(['open'])

const keyword = ref('')
const mode = ref('meta') // meta | pt
const loading = ref(false)
const error = ref('')
const results = ref([])
const ptResults = ref([])
const ptMessages = ref([])
const searched = ref(false)
/** 下载中的种子下标，防重复点击 */
const busyIdx = ref(-1)
const searchInput = ref(null)

const HOT = ['SSIS-001', 'IPZZ-236', 'MIDV', 'FC2', 'SSNI', 'ABW', 'STARS']

const modeLabel = computed(() => (mode.value === 'pt' ? 'PT 种子' : '番号信息'))

async function doSearch(kw) {
  const k = String(kw ?? keyword.value).trim()
  if (!k) return

  keyword.value = k
  loading.value = true
  error.value = ''
  searched.value = true
  results.value = []
  ptResults.value = []
  ptMessages.value = []

  try {
    if (mode.value === 'meta') {
      const d = await api.search(k)
      results.value = d.movies || []
    } else {
      const d = await api.ptSquare({ page: 1, keyword: k, limit: 40, fresh: 1 })
      ptResults.value = d.items || []
      ptMessages.value = d.messages || []
    }
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

function switchMode(m) {
  if (mode.value === m) return
  mode.value = m
  if (searched.value && keyword.value) doSearch(keyword.value)
}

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
  mode.value === 'meta' ? results.value.length : ptResults.value.length,
)
</script>

<template>
  <div class="view">
    <!-- 搜索框 -->
    <form class="searchbar" role="search" @submit.prevent="doSearch()">
      <label class="sr-only" for="search-kw">搜索关键词</label>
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
      <button class="btn btn-primary search-btn" type="submit" :disabled="loading || !keyword.trim()">
        {{ loading ? '搜索中' : '搜索' }}
      </button>
    </form>

    <!-- 模式切换 -->
    <div class="modes" role="group" aria-label="搜索模式">
      <button
        class="chip"
        :class="{ active: mode === 'meta' }"
        :aria-pressed="mode === 'meta'"
        @click="switchMode('meta')"
      >
        番号信息
      </button>
      <button
        class="chip"
        :class="{ active: mode === 'pt' }"
        :aria-pressed="mode === 'pt'"
        @click="switchMode('pt')"
      >
        PT 种子
      </button>
    </div>

    <!-- 未搜索时的引导 -->
    <div v-if="!searched && !loading" class="hot">
      <p class="hot-title">试试这些</p>
      <div class="hot-list">
        <button v-for="h in HOT" :key="h" class="chip" @click="doSearch(h)">
          {{ h }}
        </button>
      </div>
      <p class="hot-hint">
        番号信息查封面、演员和剧照；PT 种子会同时搜所有已配置站点，可能要几十秒。
      </p>
    </div>

    <!-- 加载 -->
    <div v-if="loading" class="loading-row" aria-live="polite">
      <span class="spinner"></span>
      <span>{{ mode === 'pt' ? '跨站搜索中，可能要几十秒…' : '搜索中…' }}</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" @click="doSearch()">重试</button>
    </div>

    <!-- 无结果 -->
    <div v-else-if="searched && !hasResult" class="empty">
      <p class="empty-title">没有找到「{{ keyword }}」</p>
      <p class="empty-desc">
        {{
          mode === 'pt'
            ? 'PT 站点可能没有这个资源，或站点正在限流。换个关键词，或稍后再搜。'
            : '试试完整番号，如 SSIS-001；演员名用中文或日文原名都可以。'
        }}
      </p>
    </div>

    <!-- 番号信息结果 -->
    <template v-else-if="mode === 'meta' && results.length">
      <p class="result-note">{{ results.length }} 个结果</p>
      <div class="grid">
        <PosterCard
          v-for="m in results"
          :key="m.id || m.number"
          :movie="m"
          @tap="emit('open', m)"
        />
      </div>
    </template>

    <!-- PT 种子结果 -->
    <template v-else-if="mode === 'pt' && ptResults.length">
      <p class="result-note">找到 {{ ptResults.length }} 个种子</p>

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
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 0;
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

/* ---------- 搜索框 ---------- */
.searchbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.search-input {
  flex: 1;
  min-width: 0;
}
.search-clear {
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
  height: 44px;
  padding: 0 18px;
}

.modes {
  display: flex;
  gap: 6px;
  margin-bottom: 18px;
}

/* ---------- 引导 ---------- */
.hot {
  padding: 12px 0 0;
}
.hot-title {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  margin-bottom: 10px;
}
.hot-list {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.hot-hint {
  margin-top: 16px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.65;
  max-width: 40ch;
}

.result-note {
  margin-bottom: 12px;
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

/* ---------- 网格 ---------- */
.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px 12px;
}
@media (min-width: 560px) {
  .grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@media (min-width: 900px) {
  .grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 22px 16px;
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
</style>
