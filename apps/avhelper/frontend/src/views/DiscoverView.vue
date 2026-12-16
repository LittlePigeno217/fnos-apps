<script setup>
/**
 * 发现 — 榜单浏览。
 *
 * 数据：/api/rankings（javdb-cli，约 700ms）
 * 布局：海报网格，手机 2 列 / 桌面多列
 */
import { ref, computed, onMounted, watch } from 'vue'
import { api } from '../api'
import { store, loadRank, toast } from '../store'
import PosterCard from '../components/PosterCard.vue'
import PickDialog from '../components/PickDialog.vue'
import { dlDisabled } from '../dlState'

const emit = defineEmits(['open'])

// ⚠️ 2026-12-10 用户要求：默认分类固定在日榜
// 原来是 'week'（周榜），改为 'day'（日榜）。
// 注意：这里只是初始值，用户切到其它榜单后仍会记住当前会话的选择，
// 只有重新打开 App 才会回到日榜。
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
    // 和广场页同一套反馈：明确告诉用户有没有新内容
    const fresh = movies.value.filter((m) => !before.has(String(m.number || ''))).length
    if (fresh > 0) {
      toast(`已更新，新增 ${fresh} 部`, 'ok', 2000)
    } else if (movies.value.length) {
      toast('已是最新，暂无新片', 'ok', 2000)
    } else {
      toast('没有取到数据', 'warn', 2200)
    }
  } finally {
    reloading.value = false
  }
}

/* ------------------------------------------------------------------ *
 * 卡片下载
 * ------------------------------------------------------------------ *
 * 榜单接口只给「磁力数量」（magnets: 3），**没有真实磁力链接**。
 * 点下载时才去 /api/detail?with_magnets=true 取真实磁力列表。
 *
 * 分流规则和广场页 download() 一致：
 *   磁力 >= 2 条 → 弹 PickDialog 让用户挑版本
 *   只有 1 条     → 直接推 qB
 *   0 条         → 提示没有磁力
 *
 * 状态按番号记（不是按种子）：发现页一部片只有一个按钮，
 * 用番号做 key 最直接。
 * ------------------------------------------------------------------ */

/** 前端临时态：番号 → 'busy' | 'done' | 'nodl'（会话内有效，刷新后由后端台账接管） */
const dlState = ref({})

/** 详情请求缓存：同一部片反复点不重复打接口 */
const detailCache = ref({})

/** 选种弹层 */
const pickOpen = ref(false)
const pickGroup = ref(null)

/** PickDialog 需要的行内状态（key = hash，磁力没有 site_id/torrent_id） */
const pickRowState = computed(() => {
  const g = pickGroup.value
  if (!g) return {}
  // 用「临时态 > 台账态」合并后的结果，和卡片按钮保持一致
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
 * 卡片实际显示的状态。
 *
 * 优先级：前端临时态 > 后端台账态。
 *
 * ⚠️ 为什么要分两层：
 *    后端台账（movie.dl_state）是持久事实 —— 已下载/曾下载/下载中。
 *    前端临时态（dlState）是本次会话的动作 —— 刚点下去提交中、刚推完。
 *    刚推完那一刻台账还没同步，必须让「✅ 已提交」盖住台账的旧值；
 *    等刷新后台账变成 downloading，前端临时态已清空，自然接管。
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
  // ⚠️ 只有「不可下载」的状态才拦截（提交中 / 已提交 / 下载中 / 无磁力）。
  //    已下载、已暂停、曾下载都允许再点 —— 用户可能想换版本洗版，
  //    或者把删掉的重新下回来。判断统一走 dlState.js，别在这里另写一套。
  if (dlDisabled(stateOf(movie))) return

  setState(num, 'busy')
  try {
    const list = await fetchMagnets(movie)

    if (!list.length) {
      setState(num, 'nodl')
      toast(`${num} 没有磁力`, 'warn', 3000)
      return
    }

    // 组装成 PickDialog 认识的 group 形状
    const group = {
      number: num,
      title: movie.title_zh || movie.title || num,
      // 台账状态带进弹层，弹层行内按钮才能显示「已下载/曾下载」
      dlState: movie.dl_state || '',
      torrents: list.map((m) => ({
        // 磁力专有字段
        hash: m.hash || '',
        magnet: m.magnet || m.link || '',
        // PickDialog 排序/展示需要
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
      // 多版本：弹框让用户挑
      pickGroup.value = group
      pickOpen.value = true
      // 弹框阶段不算 busy，等用户选了才提交
      setState(num, '')
      return
    }

    // 只有一条：直接推
    await pushMagnet(group.torrents[0], group)
  } catch (e) {
    setState(num, '')
    toast(e.message || '获取磁力失败', 'err', 4000)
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

/** PickDialog 选了某条 */
function onPickDownload(t, group) {
  void pushMagnet(t, group)
}

watch([period, kind], () => load())
onMounted(() => load())
</script>

<template>
  <div class="view">
    <!-- 筛选栏 -->
    <div class="filters">
      <div class="filters-row">
        <button
          v-for="p in PERIODS"
          :key="p.k"
          class="chip"
          :class="{ active: period === p.k }"
          @click="period = p.k"
        >
          {{ p.label }}
        </button>
      </div>
      <div class="filters-row">
        <button
          v-for="k in KINDS"
          :key="k.k"
          class="chip"
          :class="{ active: kind === k.k }"
          @click="kind = k.k"
        >
          {{ k.label }}
        </button>
        <button
          class="reload-btn"
          :class="{ spinning: reloading }"
          :disabled="reloading"
          @click="reload"
        >
          ↻
        </button>
      </div>
    </div>

    <!-- 状态 -->
    <div v-if="loading" class="grid">
      <div v-for="i in 8" :key="i" class="skel-card">
        <div class="skeleton skel-cover"></div>
        <div class="skeleton skel-line"></div>
        <div class="skeleton skel-line short"></div>
      </div>
    </div>

    <div v-else-if="error" class="errbar">
      {{ error }}
      <button class="err-retry" @click="load(true)">重试</button>
    </div>

    <div v-else-if="!movies.length" class="empty">
      <div class="empty-icon">📭</div>
      <div class="empty-title">该榜单暂无数据</div>
      <div class="empty-desc">换个周期或分类试试</div>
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

    <div v-if="movies.length" class="grid-foot">共 {{ movies.length }} 部</div>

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
  padding: 12px 12px 0;
}

/* 筛选 */
.filters {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 14px;
}

.filters-row {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
  padding-bottom: 2px;
  scroll-snap-type: x proximity;
  /* 右侧渐隐提示还有更多 */
  -webkit-overflow-scrolling: touch;
}
.filters-row::-webkit-scrollbar {
  display: none;
}
.filters-row > * {
  scroll-snap-align: start;
}

/* ⚠️ 2026-12-10 用户要求：和「广场」的刷新按钮保持一致
 * 广场 PtSquareView 的 .refresh 是：
 *   width/height 32px、border-radius: var(--r-full)、
 *   background: var(--bg-2)、无边框、font-size: var(--fs-callout)
 * 这里原来是 --fs-subhead + 有 border，视觉上比广场的粗一圈。
 * 现在完全对齐：去掉 border，字号改 --fs-callout。
 */
.reload-btn {
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-full);
  background: var(--bg-2);
  color: var(--tx-2);
  font-size: var(--fs-callout);
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 0;
  cursor: pointer;
}
.reload-btn:active {
  background: var(--bg-3);
}
.reload-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

/* 刷新中：图标转圈（与广场页 .refresh.spinning 同一套） */
.reload-btn.spinning {
  animation: reload-spin 0.9s linear infinite;
  opacity: 1;
}
@keyframes reload-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .reload-btn.spinning { animation-duration: 2.5s; }
}

/* 网格：横纵间距统一 12px */
.grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
}

@media (min-width: 560px) {
  .grid {
    grid-template-columns: repeat(3, 1fr);
  }
}
@media (min-width: 900px) {
  .grid {
    grid-template-columns: repeat(4, 1fr);
    gap: 16px;
  }
  .view {
    padding: 16px 20px 0;
  }
}
@media (min-width: 1300px) {
  .grid {
    grid-template-columns: repeat(6, 1fr);
  }
}

/* 骨架 */
.skel-card {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.skel-cover {
  /* ⚠️ 2026-12-12 与 PosterCard 封面比例保持一致（377/538 竖版） */
  aspect-ratio: 377 / 538;
  border-radius: var(--r-m);
}
.skel-line {
  height: 10px;
  border-radius: 4px;
}
.skel-line.short {
  width: 55%;
}

.err-retry {
  margin-left: 10px;
  color: var(--ac);
  font-size: var(--fs-footnote);
  text-decoration: underline;
}

.grid-foot {
  text-align: center;
  padding: 20px 0 8px;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}
</style>
