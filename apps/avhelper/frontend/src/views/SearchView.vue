<script setup>
/**
 * 搜索 — 番号搜索 + PT 站搜索。
 *
 * 两种模式：
 *   元数据（javdb）：搜番号，看信息
 *   PT 种子：跨站搜，能下载
 */
import { ref, computed } from 'vue'
import { api } from '../api'
import { store, toast } from '../store'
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

const HOT = ['SSIS-001', 'IPZZ-236', 'MIDV', 'FC2', 'SSNI', 'ABW', 'STARS']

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
      if (!results.value.length) toast('没有找到', 'warn')
    } else {
      const d = await api.ptSquare({ page: 1, keyword: k, limit: 40, fresh: 1 })
      ptResults.value = d.items || []
      ptMessages.value = d.messages || []
      if (!ptResults.value.length) toast('各站都没搜到', 'warn')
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

async function download(item) {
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
  }
}

const hasResult = computed(() =>
  mode.value === 'meta' ? results.value.length : ptResults.value.length,
)
</script>

<template>
  <div class="view">
    <!-- 搜索框 -->
    <div class="searchbar">
      <input
        v-model="keyword"
        class="input search-input"
        placeholder="输入番号或关键词"
        @keyup.enter="doSearch()"
      />
      <button class="btn btn-primary search-btn" :disabled="loading" @click="doSearch()">
        {{ loading ? '…' : '搜索' }}
      </button>
    </div>

    <!-- 模式切换 -->
    <div class="modes">
      <button
        class="chip"
        :class="{ active: mode === 'meta' }"
        @click="switchMode('meta')"
      >
        番号信息
      </button>
      <button class="chip" :class="{ active: mode === 'pt' }" @click="switchMode('pt')">
        PT 种子
      </button>
    </div>

    <!-- 热门推荐（未搜索时） -->
    <div v-if="!searched" class="hot">
      <div class="hot-title">试试这些</div>
      <div class="hot-list">
        <button v-for="h in HOT" :key="h" class="chip" @click="doSearch(h)">
          {{ h }}
        </button>
      </div>
    </div>

    <!-- 加载 -->
    <div v-if="loading" class="loading-row">
      <span class="spinner"></span>
      <span>{{ mode === 'pt' ? '跨站搜索中，可能要几十秒…' : '搜索中…' }}</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar">{{ error }}</div>

    <!-- 无结果 -->
    <div v-else-if="searched && !hasResult" class="empty">
      <div class="empty-icon">🔍</div>
      <div class="empty-title">没有找到结果</div>
      <div class="empty-desc">
        {{ mode === 'pt' ? 'PT 站点可能没有这个资源，或站点限流' : '试试完整番号，如 SSIS-001' }}
      </div>
    </div>

    <!-- 番号信息结果 -->
    <div v-else-if="mode === 'meta' && results.length" class="grid">
      <PosterCard
        v-for="m in results"
        :key="m.id || m.number"
        :movie="m"
        @tap="emit('open', m)"
      />
    </div>

    <!-- PT 种子结果 -->
    <div v-else-if="mode === 'pt' && ptResults.length" class="pt-list">
      <div class="pt-count">找到 {{ ptResults.length }} 个种子</div>

      <div v-for="(it, i) in ptResults" :key="i" class="pt-item">
        <div class="pt-main">
          <div class="pt-title clamp-2">{{ it.title }}</div>
          <div class="pt-meta">
            <span v-if="it.parsed?.number" class="pt-num">{{ it.parsed.number }}</span>
            <span v-if="it.site_name" class="badge badge-site">{{ it.site_name }}</span>
            <span v-if="it.size" class="mono t3">{{ (it.size / 1024 / 1024 / 1024).toFixed(2) }} GB</span>
            <span v-if="it.seeders" class="pt-seed">↑{{ it.seeders }}</span>
          </div>
          <div v-if="it.parsed?.resolution" class="pt-res">
            {{ it.parsed.resolution }}
            <span v-if="it.parsed?.has_sub" class="badge badge-cnsub">中字</span>
          </div>
        </div>
        <button class="btn btn-sm btn-primary" @click="download(it)">下载</button>
      </div>

      <details v-if="ptMessages.length" class="pt-msgs">
        <summary>各站情况</summary>
        <div v-for="(m, i) in ptMessages" :key="i" class="pt-msg">{{ m }}</div>
      </details>
    </div>
  </div>
</template>

<style scoped>
.view {
  padding: 12px;
}

.searchbar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}
.search-input {
  flex: 1;
  min-width: 0;
}
.search-btn {
  flex-shrink: 0;
  padding: 0 20px;
}

.modes {
  display: flex;
  gap: 7px;
  margin-bottom: 14px;
}

.hot {
  padding: 24px 0;
}
.hot-title {
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  margin-bottom: 10px;
}
.hot-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px 10px;
}
@media (min-width: 560px) {
  .grid {
    grid-template-columns: repeat(3, 1fr);
  }
}
@media (min-width: 900px) {
  .grid {
    grid-template-columns: repeat(4, 1fr);
    gap: 16px 14px;
  }
  .view {
    padding: 16px 20px;
  }
}

/* PT 结果 */
.pt-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.pt-count {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  margin-bottom: 2px;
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
  line-height: 1.45;
  color: var(--tx-1);
  margin-bottom: 5px;
}
.pt-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  font-size: var(--fs-caption2);
}
.pt-num {
  color: var(--ac);
  font-weight: 600;
}
.pt-seed {
  color: var(--ok);
}
.pt-res {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 5px;
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}

.pt-msgs {
  margin-top: 10px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}
.pt-msgs summary {
  cursor: pointer;
  padding: 6px 0;
}
.pt-msg {
  padding: 3px 0 3px 12px;
  color: var(--tx-4);
}
</style>
