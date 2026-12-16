<script setup>
/**
 * 发现 — 榜单浏览。
 *
 * 数据：/api/rankings（javdb，约 700ms，后端缓存 10 分钟）
 * 布局：海报网格；手机 2 列 / 平板 3 列 / 桌面 4–6 列
 */
import { ref, computed, onMounted, watch } from 'vue'
import { api } from '../api'
import { store, loadRank, toast } from '../store'
import PosterCard from '../components/PosterCard.vue'
import PickDialog from '../components/PickDialog.vue'
import { dlDisabled } from '../dlState'

const emit = defineEmits(['open'])

const period = ref('day')
const kind = ref('censored')
const reloading = ref(false)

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
    <!-- 筛选 -->
    <div class="filters">
      <div class="filters-row" role="group" aria-label="榜单周期">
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
      <div class="filters-row" role="group" aria-label="影片分类">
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
  padding: 12px 16px 0;
}

/* ---------- 筛选 ---------- */
.filters {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;
}

.filters-row {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
  scroll-snap-type: x proximity;
  -webkit-overflow-scrolling: touch;
}
.filters-row::-webkit-scrollbar {
  display: none;
}
.filters-row > * {
  scroll-snap-align: start;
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

/* 当前榜单说明：一行小字，交代上下文 */
.view-note {
  margin-bottom: 12px;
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
@media (min-width: 1300px) {
  .grid {
    grid-template-columns: repeat(5, minmax(0, 1fr));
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
  .reload {
    min-width: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
}
</style>
