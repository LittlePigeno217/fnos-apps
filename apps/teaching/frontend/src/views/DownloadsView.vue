<script setup>
/**
 * 下载 — 台账卡片墙。
 *
 * 卡片 = 封面帧（377/538）+ 状态徽标 + 进度条 + 番号/标题 + 操作行。
 * 封面字段 it.thumb 是 /api/img?url=... 代理地址，直接 <img src>。
 */
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { api, mediaUrl } from '../api'
import { toast } from '../store'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const items = ref([])
const loading = ref(false)
const error = ref('')
const tab = ref('all')
const busy = ref('')
let timer = null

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
 * 是否算「已完成」：后端台账里完成标记是 finished，
 * state 可能仍是 downloading 之类，统一按 finished 判断，
 * 避免卡片显示已完成、tab 里却筛不到。
 */
function isFinished(x) {
  return !!x.finished || x.state === 'completed'
}

const filtered = computed(() => {
  // 「全部」页过滤掉 deleted：删了但卡片还在，用户会以为没删掉
  const list = items.value
  if (tab.value === 'all') return list.filter((x) => x.state !== 'deleted')
  if (tab.value === 'completed') return list.filter((x) => x.state !== 'deleted' && isFinished(x))
  return list.filter((x) => x.state === tab.value)
})

const counts = computed(() => {
  const c = { all: 0, downloading: 0, completed: 0, failed: 0, deleted: 0, paused: 0 }
  for (const x of items.value) {
    if (x.state === 'deleted') {
      c.deleted++
      continue
    }
    c.all++
    if (isFinished(x)) {
      c.completed++
      continue
    }
    if (['queued', 'pushing', 'paused'].includes(x.state)) {
      c.downloading++
      if (c[x.state] !== undefined) c[x.state]++
      continue
    }
    if (c[x.state] !== undefined) c[x.state]++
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
  if (it.state === 'completed') return 100
  const p = Number(it.last_progress ?? it.progress ?? 0)
  if (!isFinite(p) || p <= 0) return 0
  const v = Math.floor(p * 100)
  return Math.min(v, it.state === 'completed' ? 100 : 99)
}

function showProgress(it) {
  return ['downloading', 'paused', 'queued', 'pushing'].includes(it.state)
}

function canPause(it) {
  return ['downloading', 'queued', 'pushing'].includes(it.state)
}
function canResume(it) {
  return it.state === 'paused'
}
function canRemove(it) {
  return it.state !== 'deleted'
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

onMounted(() => {
  load()
  timer = setInterval(() => load(true), 10000)
})
onUnmounted(() => clearInterval(timer))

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
        :class="{ active: tab === t.k }"
        role="tab"
        :aria-selected="tab === t.k"
        @click="tab = t.k"
      >
        {{ t.label }}
        <span v-if="counts[t.k]" class="tab-n">{{ counts[t.k] }}</span>
      </button>
    </div>

    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span><span>读取台账…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" @click="load()">重试</button>
    </div>

    <div v-else-if="!filtered.length" class="empty">
      <p class="empty-title">{{ tab === 'all' ? '还没有下载记录' : '没有这类记录' }}</p>
      <p class="empty-desc">在搜索、广场或详情页点「下载」，任务就会出现在这里。</p>
    </div>

    <ul v-else class="dl-grid">
      <li v-for="it in filtered" :key="it.key || it.hash" class="dl-card">
        <div class="card-poster">
          <img
            v-if="it.thumb && !imgFailed[it.key]"
            :src="mediaUrl(it.thumb)"
            :alt="it.number || ''"
            loading="lazy"
            referrerpolicy="no-referrer"
            @error="onImgError(it.key)"
          />
          <div v-else class="poster-ph">
            <span>{{ (it.number || '?').slice(0, 2) }}</span>
          </div>

          <span class="card-state" :class="stateClass(it.state)">
            {{ stateLabel(it.state) }}
          </span>

          <div v-if="showProgress(it)" class="card-prog">
            <div class="prog-track">
              <div
                class="prog-fill"
                :class="{ 'is-paused': it.state === 'paused' }"
                :style="{ width: pct(it) + '%' }"
              ></div>
            </div>
            <span class="prog-text">{{ pct(it) }}%</span>
          </div>
        </div>

        <div class="card-body">
          <p class="card-num">{{ it.number || '—' }}</p>
          <p class="card-title clamp-2">{{ it.title }}</p>
          <p class="card-meta">
            <span class="mono">{{ fmtSize(it.size) }}</span>
            <span v-if="it.downloader" class="card-src">{{ it.downloader }}</span>
          </p>
        </div>

        <div class="card-acts">
          <button
            v-if="canPause(it)"
            class="act"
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
            :disabled="busy === it.key"
            aria-label="删除任务"
            title="删除"
            @click="askRemove(it)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
              <path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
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
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 0;
}

.tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 16px;
  overflow-x: auto;
  scrollbar-width: none;
}
.tabs::-webkit-scrollbar {
  display: none;
}

.tab-n {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  opacity: 0.75;
}

/* ================= 卡片网格 ================= */
.dl-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 16px 12px;
  list-style: none;
  padding: 0;
  margin: 0;
}

.dl-card {
  display: flex;
  flex-direction: column;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

/* 封面：377/538 竖版 + 贴右裁切（取封套展开图的右半边） */
.card-poster {
  position: relative;
  aspect-ratio: 377 / 538;
  background: var(--bg-3);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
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

/* 状态徽标：叠在封面上，深色衬底保证任何图上都能看清 */
.card-state {
  position: absolute;
  top: 6px;
  right: 6px;
  font-size: var(--fs-caption2);
  padding: 2px 7px;
  border-radius: var(--r-s);
  font-weight: 600;
  background: rgba(6, 8, 10, 0.72);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
.st-ok {
  color: var(--ok);
}
.st-err {
  color: var(--err);
}
.st-run {
  color: var(--verd);
}
.st-paused {
  color: var(--lamp);
}
.st-gone,
.st-idle {
  color: var(--tx-3);
}

/* 封面底部进度条 */
.card-prog {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 7px;
  background: linear-gradient(transparent, rgba(6, 8, 10, 0.78));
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

/* 卡片信息 */
.card-body {
  padding: 9px 10px 0;
  flex: 1;
  min-width: 0;
}

.card-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--verd);
  margin-bottom: 4px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-title {
  font-size: var(--fs-caption2);
  line-height: 1.45;
  color: var(--tx-3);
  min-height: 2.9em;
  margin-bottom: 6px;
}

.card-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  padding-bottom: 8px;
}

.card-src {
  padding: 0 5px;
  border-radius: var(--r-s);
  background: var(--bg-3);
  white-space: nowrap;
}

/* 操作行 */
.card-acts {
  display: flex;
  border-top: 1px solid var(--bd);
}

.act {
  flex: 1;
  min-height: 38px;
  padding: 0;
  color: var(--tx-3);
  background: transparent;
}
.act svg {
  width: 16px;
  height: 16px;
}
.act:active {
  background: var(--bg-3);
}
.act:disabled {
  opacity: 0.4;
  cursor: default;
}
.act.is-primary {
  color: var(--verd);
}
.act.is-danger {
  color: var(--err);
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

@media (max-width: 360px) {
  .dl-grid {
    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  }
}
</style>
