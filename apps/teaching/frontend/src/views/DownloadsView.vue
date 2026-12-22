<script setup>
/**
 * 下载 — 台账卡片墙。
 *
 * 卡片 = 封面帧（377/538）+ 状态徽标 + 进度条 + 番号/标题 + 操作行。
 * 封面字段 it.thumb 经 imgUrl() 统一走本地 /api/img 代理。
 */
import { ref, computed, nextTick, onMounted, onUnmounted, onActivated, onDeactivated, watch } from 'vue'
import { api } from '../api'
import { syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { toast } from '../store'
import { openFolder } from '../settings/useDirPicker'
import {
  normalizeState,
  ACTIVE_STATES,
  pct,
  fmtSize,
  fmtSpeed,
  fmtSpeedShort,
  canPauseTask,
  canResumeTask,
} from '../dlState'
import {
  getDetail,
  prefetchDetail as prefetchDetailRequest,
  prefetchDetailQuick,
} from '../composables/detailCache'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'
import FilterBar from '../components/FilterBar.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import PosterCard from '../components/PosterCard.vue'
import DownloadsManageSheet from '../components/downloads/DownloadsManageSheet.vue'

const emit = defineEmits(['open'])

const items = ref([])
const loading = ref(false)
const error = ref('')
const tab = ref('all')
const busy = ref('')

const confirmOpen = ref(false)
const confirmItem = ref(null)
const confirmDeleteFiles = ref(false)
const showManage = ref(false)

const TABS = [
  { k: 'all', label: '全部' },
  { k: 'downloading', label: '下载中' },
  { k: 'completed', label: '已完成' },
  { k: 'failed', label: '失败' },
  { k: 'deleted', label: '已删除' },
]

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

watch(filtered, (list) => { syncPosterTitleScope(list || []) }, { immediate: true })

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

function showProgress(it) {
  return ACTIVE_STATES.includes(normalizeState(it))
}

function canPause(it) {
  return canPauseTask(it)
}
function canResume(it) {
  return canResumeTask(it)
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

/** 左上角标：下载状态放在最前，其余内容角标由共用口径补齐 */
function badgeItemsOf(it) {
  const ns = normalizeState(it)
  return posterBadgeItems(it, {
    status: { text: stateLabel(ns), tone: stateClass(ns) },
  })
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
    lastLoadAt = Date.now()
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
/** 上一次 load 结束时间：切回栏目时若刚拉过就不重复打接口 */
let lastLoadAt = 0

/** 与发现页一致的滑动悬浮吸顶状态 */
const downloadsStuck = ref(false)
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0
let scrollTrailTimer = null

function onMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) {
    // 节流窗口内的滚动不能丢：惯性滚动最后一条常被节流吞掉，安排一次尾随补判
    if (!scrollTrailTimer) {
      scrollTrailTimer = setTimeout(() => {
        scrollTrailTimer = null
        applyMainScroll()
      }, 50)
    }
    return
  }
  lastScrollTs = now
  applyMainScroll()
}

function applyMainScroll() {
  if (!scrollEl) return
  const top = scrollEl.scrollTop
  const state = resolveStuckState(top)
  if (state !== null) downloadsStuck.value = state
  lastScrollTop = top
}

/** 滚动监听只在视图激活时挂到 .app-main 上 */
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
  if (scrollTrailTimer) {
    clearTimeout(scrollTrailTimer)
    scrollTrailTimer = null
  }
}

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
// KeepAlive：切走栏目时暂停轮询，切回来立刻拉一次再恢复轮询（只靠轮询最多要等 10 秒）
onActivated(() => {
  viewActive = true
  bindScroll()
  nextTick(() => {
    syncStuckOnActivate(scrollEl, downloadsStuck, (top) => {
      lastScrollTop = top
    })
  })
  if (!loading.value && Date.now() - lastLoadAt > 800) void load(true)
  startPolling()
})
onDeactivated(() => {
  viewActive = false
  unbindScroll()
  stopPolling()
  clearTimeout(prefetchTimer)
  warmTimers.forEach(clearTimeout)
  warmTimers.length = 0
})
onUnmounted(() => {
  viewActive = false
  unbindScroll()
  scrollEl = null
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

/** 只有活跃状态才展示实时速度，终态不显示 */
function showSpeed(it) {
  return ACTIVE_STATES.includes(normalizeState(it))
}
</script>

<template>
  <div class="view">
    <FilterBar :stuck="downloadsStuck" :show-reload="false">
      <div class="filters-row" role="tablist" aria-label="下载状态筛选">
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
      <template #tag>
        <button class="btn btn-ghost btn-sm manage-btn" type="button" @click="showManage = true">
          管理 {{ items.length }}
        </button>
      </template>
    </FilterBar>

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
      <PosterCard
        v-for="(it, i) in filtered"
        :key="it.key || it.hash"
        tag="li"
        class="dl-card"
        :data-num="it.number || ''"
        :movie="it"
        :cover="it.thumb"
        :prefetch="false"
        :eager="i < 6"
        :priority="i === 0"
        :show-badges="false"
        :badge-items="badgeItemsOf(it)"
        :promo="posterPromo(it)"
        :use-library-title="true"
        :show-duration="false"
        :aria-label="`打开 ${it.number || '详情'} 的媒体详情`"
        @tap="openDetail(it)"
        @hover="prefetchDetail(it)"
        @leave="cancelPrefetch"
      >
        <template #foot>
          <span class="card-meta">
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
        </template>

        <template #acts>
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
        </template>
      </PosterCard>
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

    <DownloadsManageSheet
      v-model="showManage"
      :items="items"
      @changed="load(true)"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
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

/* 底部浮层标准外观走 .poster-overlay，这里只保留进度条与操作区排版 */
/* 浮层末行随进度条横向铺开（外层 .poster-foot 由 PosterCard 渲染） */
.dl-card :deep(.poster-foot) {
  margin-top: 3px;
}
/* 有进度时不需要额外留白：进度条本身就是整行背景 */
.dl-card :deep(.poster-foot:has(.card-prog)) {
  padding-bottom: 0;
}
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
.card-meta {
  position: relative;
  z-index: var(--z-base);
  display: flex;
  align-items: center;
  flex: 1 1 auto;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption2);
  color: rgba(255, 255, 255, 0.9);
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: padding-right var(--t-fast) var(--ease);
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
  z-index: calc(var(--z-raise) + 3);
}
/* 触屏操作键常显：改为卡片底部固定操作栏，不叠在封面角落压住角标 */
@media (pointer: coarse) {
  .card-acts {
    position: static;
    justify-content: flex-end;
    min-height: var(--touch-min);
    padding: 10px 2px 2px;
    border-top: 1px solid var(--bd);
    margin-top: 2px;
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
    transition: opacity var(--t-fast) var(--ease);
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
  z-index: var(--z-overlay);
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
  /* 动作键用纸白：卡片底是深色半透明，深墨色在这里几乎看不见（同 is-folder） */
  color: var(--ink);
}
.act.is-danger {
  color: #ff9298;
}
.act.is-folder {
  /* 纸白图标：卡片底是深色半透明，深墨色在这里几乎看不见（用户反馈「图标不见了」） */
  color: var(--ink);
}

/* 触屏：视觉加大到 32px（命中区仍用伪元素扩到 44px），按钮更明显 */
@media (pointer: coarse) {
  .act {
    position: relative;
    width: var(--touch-secondary);
    height: var(--touch-secondary);
    min-height: var(--touch-secondary);
  }
  .act svg {
    width: 16px;
    height: 16px;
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

.manage-btn {
  position: relative;
  align-self: center;
  /* 与 FilterBar 刷新按钮同尺寸：桌面 32px（不跟 .btn-sm 的 coarse 44px 走） */
  height: var(--touch-secondary);
  min-height: var(--touch-secondary);
}
@media (max-width: 899px) {
  /* 手机端筛选栏按钮统一 34px（对齐 FilterBar 的 .reload / .chip） */
  .manage-btn {
    height: 34px;
    min-height: 34px;
    padding: 0 10px;
    font-size: var(--fs-caption1);
  }
}
@media (pointer: coarse) {
  .manage-btn::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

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
