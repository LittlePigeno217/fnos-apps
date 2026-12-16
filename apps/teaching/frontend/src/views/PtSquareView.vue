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
import { ref, computed, onMounted } from 'vue'
import { api, mediaUrl } from '../api'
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
/**
 * 页面内数据缓存：切分类/切筛选时秒切，不打网络。
 *
 * ⚠️ CACHE_VER 必须在「接口字段结构变化」时递增 ——
 *    否则用户浏览器里还留着旧结构的数据，界面按新字段渲染会一片空白，
 *    看起来像「功能没生效」。
 */
const CACHE_VER = 4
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

/** 缓存键：所有筛选位都要在内，否则切换筛选会命中别的筛选的数据 */
function cacheKey(kindOverride) {
  return [
    kindOverride ?? kind.value,
    keyword.value,
    aiOnly.value ? 'ai' : '',
    freeOnly.value ? 'free' : '',
    cnsubOnly.value ? 'cnsub' : '',
    res4k.value ? '4k' : '',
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
    cache.set(`${CACHE_VER}|${targetKey}`, items.value)
    queueMissing(items.value)
    page.value = Number(d.page) || targetPage

    sites.value = d.sites || []
    messages.value = d.messages || []
    hasMore.value = !!d.has_more
    total.value = d.total || items.value.length

    isStale.value = !fresh && !!d.stale
    staleAge.value = d.age || 0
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

function toggleFlag(key) {
  const r = FLAGS[key]
  if (!r) return
  r.value = !r.value

  const hit = cache.get(`${CACHE_VER}|${cacheKey()}`)
  items.value = hit ? hit.slice() : []
  page.value = 1
  error.value = ''
  // 换筛选 = 换数据集：补图记忆作废，新一批重新排
  resetCoverQueue()
  if (hit) queueMissing(items.value)
  if (!hit) void fetchPage(1, false, false)
}

function switchKind(k) {
  if (kind.value === k) return
  kind.value = k
  const hit = cache.get(`${CACHE_VER}|${cacheKey(k)}`)
  items.value = hit ? hit.slice() : []
  page.value = 1
  error.value = ''
  resetCoverQueue()
  if (hit) queueMissing(items.value)
  if (!hit) void fetchPage(1, false, false)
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
  return `${torrent.site_id || ''}:${torrent.torrent_id || ''}`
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

const isEmpty = computed(() => !loading.value && !items.value.length)

/** 当前筛选是否开了任意一个 */
const anyFilter = computed(
  () => aiOnly.value || freeOnly.value || cnsubOnly.value || res4k.value,
)

function clearFilters() {
  const active = ['aiOnly', 'freeOnly', 'cnsubOnly', 'res4k'].filter((k) => FLAGS[k].value)
  for (const k of active) toggleFlag(k)
}

onMounted(() => {
  ensure()
})
</script>

<template>
  <div class="view">
    <!-- 筛选 -->
    <div class="bar">
      <div class="chips">
        <button
          v-for="k in KINDS"
          :key="k.k"
          class="chip"
          :class="{ active: kind === k.k }"
          :aria-pressed="kind === k.k"
          @click="switchKind(k.k)"
        >
          {{ k.label }}
        </button>
        <button
          class="chip"
          :class="{ active: aiOnly }"
          :aria-pressed="aiOnly"
          @click="toggleFlag('aiOnly')"
        >
          AI破解
        </button>
        <button
          class="chip"
          :class="{ active: cnsubOnly }"
          :aria-pressed="cnsubOnly"
          @click="toggleFlag('cnsubOnly')"
        >
          中字
        </button>
        <button
          class="chip"
          :class="{ active: res4k }"
          :aria-pressed="res4k"
          @click="toggleFlag('res4k')"
        >
          4K
        </button>
        <button
          class="chip"
          :class="{ active: freeOnly }"
          :aria-pressed="freeOnly"
          @click="toggleFlag('freeOnly')"
        >
          免费
        </button>
        <button
          class="refresh"
          :class="{ spinning: refreshing }"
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
    </div>

    <!-- 站点 + 总数 -->
    <div v-if="sites.length" class="site-bar">
      <span v-for="s in sites" :key="s.name" class="site-pill">{{ s.name }}</span>
      <span class="site-total">{{ total }} 部</span>
    </div>

    <!-- 缓存提示：显示数据年龄 -->
    <p v-if="isStale" class="stale-bar">
      数据{{ fmtAge(staleAge) }}。点右上角刷新可以抓最新的。
    </p>

    <!-- 加载 -->
    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span>
      <span>正在浏览各站最新发布…</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" @click="doRefresh">重试</button>
    </div>

    <!-- 空 -->
    <div v-else-if="isEmpty" class="empty">
      <p class="empty-title">暂无最新发布</p>
      <p class="empty-desc">
        {{ messages.join('；') || '各站暂时没有新发布，点右上角刷新再试。' }}
      </p>
      <button v-if="anyFilter" class="btn btn-ghost" @click="clearFilters">清空筛选</button>
    </div>

    <!-- 海报网格 -->
    <ul v-else class="pt-grid">
      <li v-for="g in items" :key="g.number" class="pt-card">
        <button
          class="pt-hit"
          type="button"
          @click="openTorrent(g.best || (g.torrents || [])[0], g)"
        >
          <span class="pt-cover">
            <img
              v-if="coverOf(g)"
              :src="mediaUrl(coverOf(g))"
              :alt="g.number"
              referrerpolicy="no-referrer"
              loading="lazy"
            />
            <span v-else class="pt-cover-ph">{{ g.number }}</span>

            <span class="pt-badges">
              <span v-if="g.best?.has_sub" class="pt-badge pt-badge--cn">中字</span>
              <span v-if="g.best?.is_ai" class="pt-badge pt-badge--ai">AI</span>
              <span v-if="g.best?.is_uncensored" class="pt-badge pt-badge--unc">无码</span>
              <span
                v-if="(g.best?.resolution || '').toLowerCase() === '4k'"
                class="pt-badge pt-badge--4k"
              >4K</span>
            </span>

            <span class="pt-badges pt-badges--right">
              <span v-if="g.torrent_count > 1" class="pt-badge pt-badge--count">
                {{ g.torrent_count }} 版
              </span>
            </span>
          </span>
        </button>

        <div class="pt-info">
          <p class="pt-num-row">
            <span class="pt-num">{{ g.number }}</span>
            <span
              v-if="g.discount_label"
              class="pt-discount"
              :class="g.discount_label === 'FREE' ? 'is-free' : 'is-cut'"
            >{{ g.discount_label }}</span>
          </p>

          <p class="pt-sub" :title="g.title">{{ subOf(g) }}</p>

          <p class="pt-foot-row">
            <span class="pt-spec">{{ fmtSize(g.best?.size) }} · ↑{{ fmtSeeds(g.best?.seeders) }}</span>
            <button
              class="pt-dl-btn"
              :class="[
                'tone-' + (dlTone(g) || 'idle'),
                { 'is-busy': submitting[dlKey(g.best)], 'is-done': submitted.has(dlKey(g.best)) },
              ]"
              :disabled="dlDisabled(g.best, g)"
              @click.stop="download(g.best, g)"
            >
              <span v-if="submitting[dlKey(g.best)]" class="dl-spin" />
              {{ dlLabel(g.best, g) }}
            </button>
          </p>
        </div>
      </li>
    </ul>

    <!-- 加载更多 -->
    <div v-if="items.length" class="foot">
      <button
        v-if="hasMore"
        class="btn btn-ghost foot-btn"
        :disabled="loadingMore"
        @click="loadMore"
      >
        <span v-if="loadingMore" class="foot-spin" />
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
      :row-state="submitting"
      @download="downloadOne"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
}

/* 筛选栏 */
.bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.chips {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
}
.chips::-webkit-scrollbar {
  display: none;
}

/* 刷新按钮：与发现页同一套外观 */
.refresh {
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
.refresh svg {
  width: 15px;
  height: 15px;
}
.refresh:active {
  color: var(--tx-1);
}
.refresh:disabled {
  opacity: 0.45;
  cursor: default;
}
.refresh.spinning {
  animation: refresh-spin 0.9s linear infinite;
  color: var(--verd);
}
@keyframes refresh-spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .refresh.spinning {
    animation-duration: 2.5s;
  }
}

/* 站点状态 */
.site-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
  font-size: var(--fs-caption1);
}
.site-pill {
  padding: 1px 8px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  color: var(--tx-3);
}
.site-total {
  margin-left: auto;
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  color: var(--tx-4);
}

/* 缓存提示 */
.stale-bar {
  margin-bottom: 12px;
  padding: 7px 10px;
  border-radius: var(--r-s);
  border-left: 2px solid var(--bd-2);
  background: var(--bg-2);
  color: var(--tx-3);
  font-size: var(--fs-caption1);
}

/* ================= 海报网格 ================= */
.pt-grid {
  display: grid;
  gap: 18px 12px;
  grid-template-columns: repeat(auto-fill, minmax(148px, 1fr));
  list-style: none;
  padding: 0;
  margin: 0;
  /* 一次编排好的入场：整批淡入，不逐卡动 */
  animation: grid-in 0.32s var(--ease);
}
@keyframes grid-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.pt-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
}

.pt-hit {
  display: block;
  width: 100%;
  padding: 0;
  min-height: 0;
}
.pt-hit:active .pt-cover img {
  opacity: 0.86;
}

/* 封面：377/538 竖版 + 贴右裁切（封套展开图取右半边封面） */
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
.pt-cover-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 8px;
  text-align: center;
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-4);
  word-break: break-all;
  line-height: 1.35;
}

/* 封面徽标 */
.pt-badges {
  position: absolute;
  top: 6px;
  left: 6px;
  right: 6px;
  display: flex;
  align-items: flex-start;
  gap: 3px;
  flex-wrap: wrap;
  pointer-events: none;
}
.pt-badges--right {
  justify-content: flex-end;
}
.pt-badge {
  padding: 1px 5px;
  font-size: 10px;
  font-weight: 600;
  line-height: 1.5;
  border-radius: var(--r-s);
  background: rgba(6, 8, 10, 0.72);
  color: #fff;
}
.pt-badge--cn {
  background: var(--verd);
  color: var(--ink);
}
.pt-badge--ai {
  background: var(--purple);
  color: #fff;
}
.pt-badge--4k {
  background: var(--lamp);
  color: var(--ink);
}
.pt-badge--unc {
  background: var(--signal);
  color: #fff;
}
.pt-badge--count {
  font-family: var(--font-code);
}

/* 信息区 */
.pt-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 9px 10px;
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
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-sub {
  font-size: var(--fs-caption2);
  line-height: 1.45;
  color: var(--tx-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-foot-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 2px;
}
.pt-spec {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 促销标 */
.pt-discount {
  flex: none;
  padding: 0 5px;
  font-family: var(--font-code);
  font-size: 10px;
  font-weight: 700;
  line-height: 16px;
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

/* 卡片下载按钮 */
.pt-dl-btn {
  flex: none;
  padding: 3px 9px;
  font-size: var(--fs-caption2);
  font-weight: 600;
  font-family: inherit;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  cursor: pointer;
  background: transparent;
  color: var(--tx-2);
  white-space: nowrap;
  min-height: 24px;
  transition: opacity var(--t-fast), border-color var(--t-fast), color var(--t-fast);
}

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
  border-color: rgba(95, 179, 161, 0.5);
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

/* 平板/桌面：更宽的列 */
@media (min-width: 768px) {
  .pt-grid {
    grid-template-columns: repeat(auto-fill, minmax(168px, 1fr));
    gap: 22px 14px;
  }
}
@media (min-width: 1024px) {
  .view {
    padding: 16px 0 32px;
  }
}


@media (pointer: coarse) {
  .refresh {
    min-width: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
}

@media (max-width: 360px) {
  .pt-grid {
    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  }
}
</style>
