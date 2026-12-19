<script setup>
/**
 * 下载 — 台账卡片墙。
 *
 * 卡片 = 封面帧（377/538）+ 状态徽标 + 进度条 + 番号/标题 + 操作行。
 * 封面字段 it.thumb 经 imgUrl() 统一走本地 /api/img 代理。
 */
import { ref, computed, nextTick, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { api, imgUrl } from '../api'
import { toast } from '../store'
import { openFolder } from '../settings/useDirPicker'
import {
  getDetail,
  prefetchDetail as prefetchDetailRequest,
  prefetchDetailQuick,
} from '../composables/detailCache'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import LibraryBadge from '../components/LibraryBadge.vue'

const emit = defineEmits(['open'])

const items = ref([])
const loading = ref(false)
const error = ref('')
const tab = ref('all')
const busy = ref('')

const confirmOpen = ref(false)
const confirmItem = ref(null)
const confirmDeleteFiles = ref(false)

const TABS = [
  { k: 'all', label: '全部' },
  { k: 'downloading', label: '下载中' },
  { k: 'completed', label: '已完成' },
  { k: 'failed', label: '失败' },
  { k: 'deleted', label: '已删除' },
]

/**
 * 统一状态归一（filtered / counts / stateLabel / stateClass / 按钮判断共用）：
 * - finished 标记或 completed 状态 → 'completed'
 * - error → 'failed'（以前 error 不会进「失败」Tab，计数也漏掉）
 */
function normalizeState(x) {
  const s = String(x?.state || '')
  if (s === 'deleted') return 'deleted'
  if (x?.finished || s === 'completed' || s === 'finished') return 'completed'
  if (s === 'error') return 'failed'
  return s
}

/** 进行中状态集合（下载中 / 排队 / 推送中 / 暂停，同归「下载中」Tab） */
const ACTIVE_STATES = ['downloading', 'queued', 'pushing', 'paused']

const filtered = computed(() => {
  // 「全部」页过滤掉 deleted：删了但卡片还在，用户会以为没删掉
  const list = items.value
  if (tab.value === 'all') return list.filter((x) => normalizeState(x) !== 'deleted')
  if (tab.value === 'completed') return list.filter((x) => normalizeState(x) === 'completed')
  if (tab.value === 'failed') return list.filter((x) => normalizeState(x) === 'failed')
  if (tab.value === 'downloading') {
    return list.filter((x) => ACTIVE_STATES.includes(normalizeState(x)))
  }
  return list.filter((x) => normalizeState(x) === tab.value)
})

const counts = computed(() => {
  const c = { all: 0, downloading: 0, completed: 0, failed: 0, deleted: 0 }
  for (const x of items.value) {
    const ns = normalizeState(x)
    if (ns === 'deleted') {
      c.deleted++
      continue
    }
    c.all++
    if (ns === 'completed') c.completed++
    else if (ns === 'failed') c.failed++
    else if (ACTIVE_STATES.includes(ns)) c.downloading++
  }
  return c
})

function stateLabel(s) {
  return (
    {
      downloading: '下载中',
      completed: '已完成',
      failed: '失败',
      paused: '已暂停',
      queued: '排队中',
      pushing: '推送中',
      error: '失败',
      deleted: '已删除',
    }[s] || s || '未知'
  )
}

function stateClass(s) {
  if (s === 'completed') return 'st-ok'
  if (s === 'failed' || s === 'error') return 'st-err'
  if (s === 'paused') return 'st-paused'
  if (s === 'downloading' || s === 'queued' || s === 'pushing') return 'st-run'
  if (s === 'deleted') return 'st-gone'
  return 'st-idle'
}

/** 进度百分比。未完成最高 99，避免四舍五入成 100% 的错觉。 */
function pct(it) {
  const ns = normalizeState(it)
  if (ns === 'completed') return 100
  const p = Number(it.last_progress ?? it.progress ?? 0)
  if (!isFinite(p) || p <= 0) return 0
  const v = Math.floor(p * 100)
  return Math.min(v, ns === 'completed' ? 100 : 99)
}

function showProgress(it) {
  return ACTIVE_STATES.includes(normalizeState(it))
}

function canPause(it) {
  return ['downloading', 'queued', 'pushing'].includes(normalizeState(it))
}
function canResume(it) {
  return normalizeState(it) === 'paused'
}
function canRemove(it) {
  return normalizeState(it) !== 'deleted'
}

/* 「已删除」记录：可单条清除，也可整个分页清空（只删台账行，不动文件） */
const purgeOpen = ref(false)
const purgeItem = ref(null)
const clearOpen = ref(false)
const clearing = ref(false)

function askPurge(it) {
  purgeItem.value = it
  purgeOpen.value = true
}

async function doPurge() {
  const it = purgeItem.value
  if (!it) return
  busy.value = it.key
  try {
    const d = await api.downloadsRemove(it.key, false)
    toast(d?.message || '已清除记录', 'ok')
    purgeOpen.value = false
    await load(true)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = ''
  }
}

async function doClearDeleted() {
  if (clearing.value) return
  clearing.value = true
  try {
    const d = await api.downloadsClearDeleted()
    toast(d?.message || '已清空', 'ok')
    clearOpen.value = false
    await load(true)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    clearing.value = false
  }
}

const imgFailed = ref({})
function onImgError(key) {
  imgFailed.value = { ...imgFailed.value, [key]: true }
}

const prefetched = new Set()
const prefetching = new Set()
const quickWarmed = new Set()
const warmTimers = []
let prefetchTimer = 0

function numKey(it) {
  return String(it?.number || it?.hash || '').trim().toUpperCase()
}

/** 首屏可见卡片只探 /detail/quick（后端只读内存缓存），不触发 javdb 网络。 */
function startQuickWarm(it) {
  const num = numKey(it)
  if (!num || quickWarmed.has(num) || getDetail(num, '')) return
  quickWarmed.add(num)
  prefetchDetailQuick(num, '').catch(() => {})
}

/** 悬停/聚焦确实要点开时再拉完整详情；与详情页共用同一个 in-flight Promise。 */
function startPrefetch(it) {
  const num = numKey(it)
  if (!num || prefetched.has(num) || prefetching.has(num) || getDetail(num, '')) return
  prefetching.add(num)
  prefetchDetailRequest(num, '', true)
    .then((d) => {
      if (!d) return
      prefetched.add(num)
      quickWarmed.add(num)
    })
    .catch(() => {})
    .finally(() => prefetching.delete(num))
}

/** 悬停 120ms 才预热，避免鼠标扫过一整墙卡片时把接口打爆。 */
function prefetchDetail(it) {
  clearTimeout(prefetchTimer)
  if (!it?.number || getDetail(it.number, '')) return
  prefetchTimer = window.setTimeout(() => startPrefetch(it), 120)
}
function cancelPrefetch() {
  clearTimeout(prefetchTimer)
}

/** 手机没有悬停：列表加载后把首屏前几张卡片做 quick 预热，点开基本秒出。 */
function warmVisibleCards() {
  warmTimers.forEach(clearTimeout)
  warmTimers.length = 0
  const cards = [...document.querySelectorAll('.dl-card')]
  let n = 0
  for (const el of cards) {
    const r = el.getBoundingClientRect()
    if (r.bottom <= 0 || r.top >= window.innerHeight) continue
    const num = String(el.dataset.num || '').trim().toUpperCase()
    if (!num || quickWarmed.has(num) || getDetail(num, '')) continue
    warmTimers.push(window.setTimeout(() => startQuickWarm({ number: num }), 400 + n * 250))
    if (++n >= 4) break
  }
}

async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const d = await api.downloads(200)
    items.value = d.downloads || d.items || []
    error.value = ''
    nextTick(warmVisibleCards)
  } catch (e) {
    // 自动轮询失败不覆盖已有列表，只有首次加载才显示错误
    if (!silent || !items.value.length) error.value = e.message
  } finally {
    if (!silent) loading.value = false
  }
}

async function doPause(it) {
  if (busy.value) return
  busy.value = it.key
  try {
    const d = await api.downloadsPause(it.key)
    toast(d?.message || '已暂停', 'ok')
    await load(true)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = ''
  }
}

async function doResume(it) {
  if (busy.value) return
  busy.value = it.key
  try {
    const d = await api.downloadsResume(it.key)
    toast(d?.message || '已开始', 'ok')
    await load(true)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = ''
  }
}

function askRemove(it) {
  confirmItem.value = it
  confirmDeleteFiles.value = false
  confirmOpen.value = true
}

async function doRemove() {
  const it = confirmItem.value
  if (!it) return
  busy.value = it.key
  try {
    const d = await api.downloadsRemove(it.key, confirmDeleteFiles.value)
    toast(d?.message || '已删除', 'ok')
    confirmOpen.value = false
    await load(true)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = ''
  }
}

const POLL_MS = 10000
let timer = null
let viewActive = false

function stopPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}
function startPolling() {
  stopPolling()
  if (!viewActive || document.hidden) return
  timer = setInterval(() => {
    if (document.hidden) {
      stopPolling()
      return
    }
    load(true)
  }, POLL_MS)
}
/** 页面切到后台就停轮询，回到前台且当前在下载栏时立刻刷新并恢复 */
function onVisibilityChange() {
  if (document.hidden) {
    stopPolling()
  } else if (viewActive) {
    load(true)
    startPolling()
  }
}

onMounted(() => {
  load()
  document.addEventListener('visibilitychange', onVisibilityChange)
})
// KeepAlive：切走栏目时暂停轮询，切回来再恢复
onActivated(() => {
  viewActive = true
  startPolling()
})
onDeactivated(() => {
  viewActive = false
  stopPolling()
  clearTimeout(prefetchTimer)
  warmTimers.forEach(clearTimeout)
  warmTimers.length = 0
})
onUnmounted(() => {
  viewActive = false
  stopPolling()
  clearTimeout(prefetchTimer)
  warmTimers.forEach(clearTimeout)
  warmTimers.length = 0
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

/** 点封面打开媒体详情；番号是详情接口的主键，标题/封面作首帧种子。 */
function openDetail(it) {
  emit('open', {
    number: it.number || '',
    // id 是下载任务 hash，不是 javdb 内部 id；传空避免详情页按错 id 查询
    id: '',
    title: it.title || '',
    thumb: it.thumb || '',
    cover: it.thumb || '',
    date: it.completed_at || '',
    actor: it.actor || '',
  })
}

/** 打开这条下载任务对应的资源目录（历史记录 path 为空时由后端从归档目录解析）。 */
async function doOpenFolder(it) {
  let target = String(it.path || '').trim()
  if (!target) {
    try {
      const d = await api.downloadResourceDir(it.key || it.hash || '')
      target = String(d?.path || '').trim()
    } catch (e) {
      toast(e.message || '没找到这条任务的资源目录', 'err')
      return
    }
  }
  if (!target) {
    toast('没找到这条任务的资源目录', 'err')
    return
  }
  const r = await openFolder(target)
  if (!r.ok && r.msg) toast(r.msg, 'err')
}

function fmtSize(b) {
  if (!b) return '—'
  const gb = b / 1024 ** 3
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (b / 1024 ** 2).toFixed(0) + ' MB'
}

/** 实时速度（字节/秒 → 可读文本）。空值/非数字/≤0 当 0。 */
function fmtSpeed(v) {
  const n = Number(v)
  if (!isFinite(n) || n <= 0) return '0 B/s'
  if (n < 1024) return Math.round(n) + ' B/s'
  const kb = n / 1024
  if (kb < 1024) return kb.toFixed(1) + ' KB/s'
  return (kb / 1024).toFixed(1) + ' MB/s'
}

/** 同一行里用的紧凑速度：3.4M/s、0B/s，完整可读版本仍走 fmtSpeed */
function fmtSpeedShort(v) {
  return fmtSpeed(v)
    .replace(' KB/s', 'K/s')
    .replace(' MB/s', 'M/s')
    .replace(' B/s', 'B/s')
}

/** 只有活跃状态才展示实时速度，终态不显示 */
function showSpeed(it) {
  return ACTIVE_STATES.includes(normalizeState(it))
}
</script>

<template>
  <div class="view">
    <div class="tabs" role="tablist" aria-label="下载状态筛选">
      <button
        v-for="t in TABS"
        :key="t.k"
        class="chip"
        type="button"
        :class="{ active: tab === t.k }"
        role="tab"
        :aria-selected="tab === t.k"
        @click="tab = t.k"
      >
        {{ t.label }}
        <span v-if="counts[t.k]" class="tab-n">{{ counts[t.k] }}</span>
      </button>
    </div>

    <div v-if="tab === 'deleted' && counts.deleted" class="deleted-bar">
      <span class="deleted-note">{{ counts.deleted }} 条已删除记录</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="clearOpen = true">清空已删除</button>
    </div>

    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span><span>读取台账…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="load()">重试</button>
    </div>

    <div v-else-if="!filtered.length" class="empty">
      <p class="empty-title">{{ tab === 'all' ? '还没有下载记录' : '没有这类记录' }}</p>
      <p class="empty-desc">在搜索、广场、发现或详情页点「下载」，任务就会出现在这里。</p>
    </div>

    <ul v-else :key="tab" class="dl-grid archive-grid">
      <li
        v-for="(it, i) in filtered"
        :key="it.key || it.hash"
        class="dl-card poster-card"
        :data-num="it.number || ''"
      >
        <div
          class="card-poster poster-cover"
          role="button"
          tabindex="0"
          :aria-label="`打开 ${it.number || '详情'} 的媒体详情`"
          @click="openDetail(it)"
          @mouseenter="prefetchDetail(it)"
          @mouseleave="cancelPrefetch"
          @focus="prefetchDetail(it)"
          @blur="cancelPrefetch"
          @keydown.enter.prevent="openDetail(it)"
          @keydown.space.prevent="openDetail(it)"
        >
          <img
            v-if="it.thumb && !imgFailed[it.key || it.hash]"
            :src="imgUrl(it.thumb)"
            :alt="it.number || ''"
            :loading="i < 6 ? 'eager' : 'lazy'"
            :fetchpriority="i === 0 ? 'high' : null"
            decoding="async"
            referrerpolicy="no-referrer"
            @error="onImgError(it.key || it.hash)"
          />
          <div v-else class="poster-ph">
            <span>{{ (it.number || '?').slice(0, 2) }}</span>
          </div>

          <!-- 状态徽标：左上角，与广场角标同语言 -->
          <span class="badge card-state" :class="stateClass(normalizeState(it))">
            {{ stateLabel(normalizeState(it)) }}
          </span>

          <!-- 已入库徽标：左下角，仅有入库状态时出现 -->
          <LibraryBadge :number="it.number || ''" />

          <!-- 底部信息浮层：与广场海报同款（渐变底 + 白字），信息全叠在海报上 -->
          <div class="poster-overlay">
            <p class="poster-num">{{ it.number || '—' }}</p>
            <p class="poster-title clamp-2">{{ it.title }}</p>

            <div class="poster-foot">
              <span class="poster-spec card-meta">
                <span class="mono">{{ fmtSize(it.size) }}</span>
                <span
                  v-if="showSpeed(it)"
                  class="card-speed"
                  :title="`下载 ${fmtSpeed(it.dl_speed)}，上传 ${fmtSpeed(it.up_speed)}`"
                  :aria-label="`下载速度 ${fmtSpeed(it.dl_speed)}，上传速度 ${fmtSpeed(it.up_speed)}`"
                >
                  <span class="sp-dl" :title="`下载速度 ${fmtSpeed(it.dl_speed)}`">↓ {{ fmtSpeedShort(it.dl_speed) }}</span>
                  <span class="sp-up" :title="`上传速度 ${fmtSpeed(it.up_speed)}`">↑ {{ fmtSpeedShort(it.up_speed) }}</span>
                </span>
                <span v-if="it.downloader" class="card-src">{{ it.downloader }}</span>
                <span v-if="showProgress(it)" class="prog-text">{{ pct(it) }}%</span>
              </span>

              <!-- 进度条横贯整行，文字浮在它上面 -->
              <span v-if="showProgress(it) || showSpeed(it)" class="card-prog">
                <span class="prog-track">
                  <span
                    class="prog-fill"
                    :class="{ 'is-paused': normalizeState(it) === 'paused' }"
                    :style="{ width: pct(it) + '%' }"
                  ></span>
                </span>
              </span>

            </div>
          </div>
        </div>

        <span class="card-acts">
          <button
            class="act is-folder"
            type="button"
            aria-label="打开资源目录"
            title="打开资源目录"
            data-tip="打开资源目录"
            @click="doOpenFolder(it)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
              <path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l1.6 2h9.2A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            v-if="canPause(it)"
            class="act"
            type="button"
            :disabled="busy === it.key"
            aria-label="暂停"
            title="暂停"
            data-tip="暂停"
            @click="doPause(it)"
          >
            <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <rect x="7" y="5" width="3.5" height="14" rx="1" />
              <rect x="13.5" y="5" width="3.5" height="14" rx="1" />
            </svg>
          </button>
          <button
            v-if="canResume(it)"
            class="act is-primary"
            type="button"
            :disabled="busy === it.key"
            aria-label="开始下载"
            title="开始"
            data-tip="开始下载"
            @click="doResume(it)"
          >
            <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M8 5.5l10 6.5-10 6.5z" />
            </svg>
          </button>
          <button
            v-if="canRemove(it)"
            class="act is-danger"
            type="button"
            :disabled="busy === it.key"
            aria-label="删除任务"
            title="删除"
            data-tip="删除任务"
            @click="askRemove(it)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
              <path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            v-if="normalizeState(it) === 'deleted'"
            class="act is-danger"
            type="button"
            :disabled="busy === it.key"
            aria-label="清除这条记录"
            title="清除记录"
            data-tip="清除记录"
            @click="askPurge(it)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
              <path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </span>
      </li>
    </ul>

    <ConfirmDialog
      v-model="confirmOpen"
      title="删除任务"
      :message="`确定删除 ${confirmItem?.number || ''} 这个任务？`"
      :detail="
        confirmDeleteFiles
          ? '会删除下载目录的文件 + 归档目录的整个文件夹（含 NFO、封面、演员头像），不可恢复'
          : '只从下载器移除种子，文件保留（下载目录和归档目录都不动）。想彻底删除请勾选下面的选项'
      "
      confirm-text="删除"
      danger
      :loading="!!busy"
      @confirm="doRemove"
    >
      <label class="opt-row">
        <input v-model="confirmDeleteFiles" type="checkbox" />
        <span>同时删除文件</span>
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-model="purgeOpen"
      title="清除记录"
      :message="`从下载记录里清除 ${purgeItem?.number || ''} 这条？`"
      detail="只是把这条已删除的记录从列表里去掉，不动任何文件。"
      confirm-text="清除"
      danger
      :loading="!!busy"
      @confirm="doPurge"
    />

    <ConfirmDialog
      v-model="clearOpen"
      title="清空已删除"
      :message="`清空全部 ${counts.deleted} 条已删除记录？`"
      detail="只清下载记录，不动文件和下载器。"
      confirm-text="清空"
      danger
      :loading="clearing"
      @confirm="doClearDeleted"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
}

.tabs {
  display: flex;
  gap: 8px; /* 触控目标间距 ≥8px */
  margin-bottom: 16px;
  padding-left: 13px; /* 与各页卡片内文字左边界对齐（统一内容起点） */
  overflow-x: auto;
  scrollbar-width: none;
}
.tabs::-webkit-scrollbar {
  display: none;
}

.tab-n {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  min-width: 16px;
  padding: 0 4px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  color: var(--tx-2);
  line-height: 15px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.chip.active .tab-n {
  background: rgba(12, 10, 9, 0.22);
  color: var(--ink);
}

/* 「已删除」分页的批量清空条 */
.deleted-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: -6px 0 12px;
  padding-left: 13px; /* 与 tabs 内容起点对齐 */
}
.deleted-note {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}

/* ================= 卡片网格（列数/间距统一用全局 .archive-grid，浮层融合） ================= */
.dl-grid {
  list-style: none;
  padding: 0;
  margin: 0;
}
@media (prefers-reduced-motion: no-preference) {
  .dl-grid {
    animation: dl-grid-in var(--t-view) var(--ease-out) both;
  }
  .deleted-bar {
    animation: dl-grid-in var(--t-fast) var(--ease-out) both;
  }
}
@keyframes dl-grid-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}

/* 卡片/封面标准外观由 poster.css 的 poster-card / poster-cover 提供 */

/* 封面整块可点：打开媒体详情；保留键盘可达性 */
.card-poster[role='button'] {
  cursor: pointer;
}
.card-poster[role='button']:focus-visible {
  outline: 2px solid var(--ac);
  outline-offset: 2px;
}

/* 状态徽标：几何与字号走全局 .badge，这里只保留定位与深色玻璃底 */
.card-state {
  position: absolute;
  top: 5px;
  left: 5px;
  z-index: 2;
  background: rgba(6, 8, 10, 0.72);
  color: #fff;
}
/* 徽标永远压在深色玻璃底上，用浅色字（不跟主题 token 变暗） */
.st-ok { color: #7fdca2; }
.st-err { color: #ff9298; }
.st-run { color: var(--verd); }
.st-paused { color: #f0b072; }
.st-gone,
.st-idle { color: rgba(255, 255, 255, 0.82); }

/* 底部浮层标准外观走 .poster-overlay，这里只保留进度条与操作区排版 */
/* 进度条作为整行背景：未完成部分深色半透明，已完成部分绿色半透明 */
.card-prog {
  position: absolute;
  inset: 0;
  display: block;
  border-radius: var(--r-s);
  overflow: hidden;
  background: rgba(0, 0, 0, 0.42);
  pointer-events: none;
}
.prog-track {
  display: block;
  width: 100%;
  height: 100%;
  background: transparent;
  border-radius: inherit;
}
.prog-fill {
  display: block;
  position: relative;
  height: 100%;
  background: rgba(124, 191, 142, 0.38);
  border-radius: 0;
  transition: width var(--t-mid) var(--ease-out);
}
.prog-fill::after {
  content: '';
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: 2px;
  background: rgba(255, 255, 255, 0.5);
}
.prog-fill.is-paused {
  background: repeating-linear-gradient(
    45deg,
    rgba(255, 255, 255, 0.22) 0 4px,
    rgba(255, 255, 255, 0.08) 4px 8px
  );
}
.prog-fill.is-paused::after {
  display: none;
}
.prog-text {
  flex: 0 0 auto;
  margin-left: auto;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
}

/* 浮层末行：规格 + 操作键（几何走标准 .poster-foot） */
.poster-foot {
  position: relative;
  margin-top: 3px;
}
/* 有进度时不需要额外留白：进度条本身就是整行背景 */
.poster-foot:has(.card-prog) {
  padding-bottom: 0;
}
.card-meta {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  flex: 1 1 auto;
  gap: 4px;
  min-width: 0;
}
.card-src {
  flex: none;
  padding: 0 4px;
  border-radius: var(--r-s);
  background: rgba(255, 255, 255, 0.16);
  white-space: nowrap;
}
.card-acts {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
  /* 操作键浮在卡片上，不占底部「大小 + 进度 + 网速」那行的宽度 */
  position: absolute;
  right: 6px;
  bottom: 6px;
  z-index: 5;
}
/* 触屏操作键常显，挪到右上，避免挤掉底部信息 */
@media (pointer: coarse) {
  .card-acts {
    top: 6px;
    bottom: auto;
  }
}

/* 实时网速：与进度条同一行，空间不够时只截速度文字，不换行挤走进度 */
.card-speed {
  display: inline-flex;
  align-items: center;
  flex: 0 1 auto;
  min-width: 0;
  gap: 4px;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  line-height: 1.35;
  font-variant-numeric: tabular-nums;
  color: rgba(255, 255, 255, 0.86);
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
  white-space: nowrap;
  overflow: hidden;
}
.sp-dl {
  color: var(--ok);
}
.sp-up {
  color: #f0b072;
}
/* 手机卡片窄，一行里只留下载速度；上传数值仍在提示里 */
@media (max-width: 480px) {
  .sp-up {
    display: none;
  }
}

/* 精确指针：操作键默认隐藏，鼠标进卡片或键盘聚焦时才浮现可点；触屏始终显示 */
@media (hover: hover) and (pointer: fine) {
  .card-acts {
    opacity: 0;
    /* 隐藏时不占排版宽度，把空间全留给「大小 + 进度 + 网速」那一行 */
    position: absolute;
    right: 6px;
    bottom: 6px;
  }
  .card-acts .act {
    pointer-events: none;
  }
  .dl-card:hover .card-acts,
  .dl-card:focus-within .card-acts {
    opacity: 1;
  }
  /* 浮现时给操作键让位，避免盖住速度文字 */
  .dl-card:hover .card-meta,
  .dl-card:focus-within .card-meta {
    padding-right: 32px;
  }
  .dl-card:hover .card-acts .act,
  .dl-card:focus-within .card-acts .act {
    pointer-events: auto;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .card-acts {
    transition: opacity var(--t-fast);
  }
}

/* 操作键：海报浮层上的小玻璃键（同广场 .pt-dl-btn） */
.act {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  position: relative;
  width: 26px;
  min-height: 24px;
  height: 24px;
  padding: 0;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: var(--r-s);
  background: rgba(0, 0, 0, 0.18);
  color: rgba(255, 255, 255, 0.75);
  pointer-events: auto;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.act:active:not(:disabled) {
  background: rgba(0, 0, 0, 0.42);
}
.act:hover {
  color: #fff;
  border-color: rgba(255, 255, 255, 0.5);
  background: rgba(0, 0, 0, 0.32);
}
.act svg {
  width: 13px;
  height: 13px;
  display: block;
}

/* 鼠标悬停/键盘聚焦时显示按钮功能名，避免只靠图标猜 */
.act::before {
  content: attr(data-tip);
  position: absolute;
  left: 50%;
  bottom: calc(100% + 6px);
  transform: translateX(-50%);
  z-index: 30;
  padding: 4px 7px;
  border-radius: var(--r-s);
  background: rgba(6, 8, 10, 0.84);
  color: #fff;
  font-size: var(--fs-caption2);
  line-height: 1.3;
  white-space: nowrap;
  pointer-events: none;
  opacity: 0;
  transition: opacity var(--t-fast) var(--ease);
}
.act:hover::before,
.act:focus-visible::before {
  opacity: 1;
}

.act:disabled {
  opacity: 0.4;
  cursor: default;
}
.act.is-primary {
  /* 动作键用纸白，金色只留给强调/选中/番号 */
  color: var(--paper);
}
.act.is-danger {
  color: #ff9298;
}
.act.is-folder {
  color: var(--verd);
}

/* 触屏：伪元素把命中区扩到 44px（同广场下载键做法） */
@media (pointer: coarse) {
  .act {
    position: relative;
  }
  .act::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

/* 断点统一走全局 .archive-grid（P2-2），不再各写一套 */

.opt-row {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  cursor: pointer;
}

</style>
