<script setup>
/**
 * 下载 — 台账卡片墙。
 *
 * 卡片 = 封面帧（377/538）+ 状态徽标 + 进度条 + 番号/标题 + 操作行。
 * 封面字段 it.thumb 经 imgUrl() 统一走本地 /api/img 代理。
 */
import { ref, computed, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { api, imgUrl } from '../api'
import { toast } from '../store'
import ConfirmDialog from '../components/ConfirmDialog.vue'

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

async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const d = await api.downloads(200)
    items.value = d.downloads || d.items || []
    error.value = ''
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
})
onUnmounted(() => {
  viewActive = false
  stopPolling()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

function fmtSize(b) {
  if (!b) return '—'
  const gb = b / 1024 ** 3
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (b / 1024 ** 2).toFixed(0) + ' MB'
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

    <ul v-else class="dl-grid archive-grid">
      <li v-for="(it, i) in filtered" :key="it.key || it.hash" class="dl-card">
        <div class="card-poster">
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
          <span class="card-state" :class="stateClass(normalizeState(it))">
            {{ stateLabel(normalizeState(it)) }}
          </span>

          <!-- 底部信息浮层：与广场海报同款（渐变底 + 白字），信息全叠在海报上 -->
          <div class="card-overlay">
            <div v-if="showProgress(it)" class="card-prog">
              <div class="prog-track">
                <div
                  class="prog-fill"
                  :class="{ 'is-paused': normalizeState(it) === 'paused' }"
                  :style="{ width: pct(it) + '%' }"
                ></div>
              </div>
              <span class="prog-text">{{ pct(it) }}%</span>
            </div>

            <p class="card-num">{{ it.number || '—' }}</p>
            <p class="card-title clamp-2">{{ it.title }}</p>

            <div class="card-foot">
              <span class="card-meta">
                <span class="mono">{{ fmtSize(it.size) }}</span>
                <span v-if="it.downloader" class="card-src">{{ it.downloader }}</span>
              </span>

              <span class="card-acts">
                <button
                  v-if="canPause(it)"
                  class="act"
                  type="button"
                  :disabled="busy === it.key"
                  aria-label="暂停"
                  title="暂停"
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
                  @click="askPurge(it)"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
                    <path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </button>
              </span>
            </div>
          </div>
        </div>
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

.dl-card {
  min-width: 0;
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-2);
  border: 1px solid var(--bd);
}

/* 封面：377/538 竖版 + 贴右裁切（同广场 .pt-cover） */
.card-poster {
  position: relative;
  aspect-ratio: 377 / 538;
  background: var(--bg-3);
  overflow: hidden;
  display: block;
}

.card-poster img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: 100% 50%;
  display: block;
}

.poster-ph {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-code);
  font-size: 24px;
  font-weight: 700;
  color: var(--tx-4);
  letter-spacing: 1px;
}

/* 状态徽标：左上角，与广场角标同语言（玻璃深底 + 小字） */
.card-state {
  position: absolute;
  top: 5px;
  left: 5px;
  z-index: 2;
  padding: 1px 4px;
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1.5;
  border-radius: var(--r-s);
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

/* 底部信息浮层：与广场 .pt-overlay 同款渐变 + 白字 */
.card-overlay {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 1;
  padding: 20px 6px 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: linear-gradient(
    to top,
    rgba(4, 5, 7, 0.94) 0%,
    rgba(4, 5, 7, 0.78) 42%,
    transparent 100%
  );
}

/* 进度条：浮层最上方 */
.card-prog {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 3px;
}
.prog-track {
  flex: 1;
  height: 3px;
  background: rgba(255, 255, 255, 0.24);
  border-radius: 2px;
  overflow: hidden;
}
.prog-fill {
  height: 100%;
  background: var(--verd);
  border-radius: 2px;
  transition: width 0.4s var(--ease);
}
.prog-fill.is-paused {
  background: rgba(255, 255, 255, 0.5);
}
.prog-text {
  flex: 0 0 auto;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  font-variant-numeric: tabular-nums;
  color: #fff;
}

/* 番号：白字压在海报上（与广场 .pt-num 同语言） */
.card-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-title {
  font-size: var(--fs-caption2);
  line-height: 1.4;
  color: rgba(255, 255, 255, 0.82);
}

/* 浮层末行：规格 + 操作键（与广场 .pt-foot-row 同型） */
.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 3px;
}
.card-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  font-size: var(--fs-caption2);
  color: rgba(255, 255, 255, 0.88);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.card-src {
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
}

/* 操作键：海报浮层上的小玻璃键（同广场 .pt-dl-btn） */
.act {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  min-height: 24px;
  height: 24px;
  padding: 0;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: var(--r-s);
  background: rgba(0, 0, 0, 0.18);
  color: rgba(255, 255, 255, 0.75);
  cursor: pointer;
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
