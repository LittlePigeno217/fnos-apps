<script setup>
/**
 * 下载 — 卡片式台账（对齐 MP 的下载管理视觉）。
 *
 * ⚠️ 2026-12-10 改为卡片式
 * ------------------------------------------------------------
 * 用户要求「改成卡片式的，像 mp 那个一样，然后把封面图也显示出来」。
 *
 * 之前是竖向列表（一行一条，文字为主）。现在改成海报网格：
 *   · 封面用 3:4 竖版（复用项目 .pt-grid 规范：aspect-ratio 377/538）
 *   · 封面右下角叠状态徽标（下载中/已完成/已暂停/已删除）
 *   · 封面底部叠进度条 + 百分比（下载中的才显示）
 *   · 卡片底部：番号 + 标题（2 行截断）+ 大小/来源
 *   · 操作按钮（暂停/开始/删除）放在卡片底部一行，图标+短文字
 *
 * 封面来源：后端 /api/downloads 已合并 pt_square 封面缓存（19/21 命中），
 * 返回字段 it.thumb，是 /api/img?url=... 代理地址，可直接 <img src>。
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
 * 是否算「已完成」：后端台账里完成标记是 finished 字段，
 * state 可能仍是 downloading 之类，统一按 finished 判断，
 * 避免卡片显示已完成、tab 里却筛不到。
 */
function isFinished(x) {
  return !!x.finished || x.state === 'completed'
}

const filtered = computed(() => {
  // ⚠️ 2026-12-10 修「删了但卡片还在」
  // ------------------------------------------------------------
  // 用户删了 FWAY-104，界面看起来没反应 —— 其实后端删成功了，
  // 但台账把状态标成 deleted（保留记录便于追溯），
  // 「全部」页仍然显示这张卡，用户以为没删掉。
  //
  // 现在：「全部」页过滤掉 deleted，「已删除」页才显示。
  const list = items.value
  if (tab.value === 'all') return list.filter((x) => x.state !== 'deleted')
  if (tab.value === 'completed') return list.filter((x) => x.state !== 'deleted' && isFinished(x))
  return list.filter((x) => x.state === tab.value)
})

const counts = computed(() => {
  const c = {
    all: 0,                 // 不含 deleted
    downloading: 0,
    completed: 0,
    failed: 0,
    deleted: 0,
    paused: 0,
  }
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

/** 进度条/进度文字只在「进行中或暂停」时显示 */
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

// 封面加载失败的卡片记录，失败后显示占位符（避免碎图）
const imgFailed = ref({})
function onImgError(key) {
  imgFailed.value = { ...imgFailed.value, [key]: true }
}

async function load() {
  loading.value = true
  try {
    const d = await api.downloads(200)
    items.value = d.downloads || d.items || []
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function doPause(it) {
  if (busy.value) return
  busy.value = it.key
  try {
    const d = await api.downloadsPause(it.key)
    toast(d?.message || '已暂停', 'ok')
    await load()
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
    await load()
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
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = ''
  }
}

onMounted(() => {
  load()
  timer = setInterval(load, 10000)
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
    <div class="tabs">
      <button
        v-for="t in TABS"
        :key="t.k"
        class="chip"
        :class="{ active: tab === t.k }"
        @click="tab = t.k"
      >
        {{ t.label }}
        <span v-if="counts[t.k]" class="tab-n">{{ counts[t.k] }}</span>
      </button>
    </div>

    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span><span>读取台账…</span>
    </div>

    <div v-else-if="error" class="errbar">{{ error }}</div>

    <div v-else-if="!filtered.length" class="empty">
      <div class="empty-icon">📥</div>
      <div class="empty-title">{{ tab === 'all' ? '还没有下载记录' : '没有此类记录' }}</div>
      <div class="empty-desc">在「搜索」或详情页点下载后会出现在这里</div>
    </div>

    <div v-else class="dl-grid">
      <div v-for="it in filtered" :key="it.key || it.hash" class="dl-card">
        <!-- 封面 -->
        <div class="card-poster">
          <img
            v-if="it.thumb && !imgFailed[it.key]"
            :src="mediaUrl(it.thumb)"
            :alt="it.number || ''"
            loading="lazy"
            @error="onImgError(it.key)"
          />
          <div v-else class="poster-ph">
            <span>{{ (it.number || '?').slice(0, 2) }}</span>
          </div>

          <!-- 状态徽标（右上） -->
          <span class="card-state" :class="stateClass(it.state)">
            {{ stateLabel(it.state) }}
          </span>

          <!-- 进度条（封面底部，仅进行中/暂停） -->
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

        <!-- 卡片信息 -->
        <div class="card-body">
          <div class="card-num">{{ it.number || '—' }}</div>
          <div class="card-title clamp-2">{{ it.title }}</div>
          <div class="card-meta">
            <span class="mono">{{ fmtSize(it.size) }}</span>
            <span v-if="it.downloader" class="card-src">{{ it.downloader }}</span>
          </div>
        </div>

        <!-- 操作 -->
        <div class="card-acts">
          <button
            v-if="canPause(it)"
            class="act"
            :disabled="busy === it.key"
            title="暂停"
            @click="doPause(it)"
          >
            ⏸
          </button>
          <button
            v-if="canResume(it)"
            class="act is-primary"
            :disabled="busy === it.key"
            title="开始"
            @click="doResume(it)"
          >
            ▶
          </button>
          <button
            v-if="canRemove(it)"
            class="act is-danger"
            :disabled="busy === it.key"
            title="删除"
            @click="askRemove(it)"
          >
            🗑
          </button>
        </div>
      </div>
    </div>

    <ConfirmDialog
      v-model="confirmOpen"
      title="删除任务"
      :message="`确定删除 ${confirmItem?.number || ''} 这个任务？`"
      :detail="
        confirmDeleteFiles
          ? '⚠️ 会删除下载目录的文件 + 归档目录的整个文件夹（含 NFO、封面、演员头像），不可恢复'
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
  padding: 12px;
}

.tabs {
  display: flex;
  gap: 7px;
  margin-bottom: 14px;
  overflow-x: auto;
  scrollbar-width: none;
}
.tabs::-webkit-scrollbar {
  display: none;
}

.tab-n {
  font-size: var(--fs-caption2);
  opacity: 0.7;
}

/* ================= 卡片网格 =================
 * 复用项目 .pt-grid 规范：auto-fill minmax，竖版海报 377/538。
 * 卡片本身比纯海报多一行信息 + 一行操作，所以列宽略宽（156px）。
 */
.dl-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(156px, 1fr));
  gap: 12px;
}

.dl-card {
  display: flex;
  flex-direction: column;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

/* 封面
 * ⚠️ 2026-12-12 严格对齐原插件：377/538 竖版 + cover + 贴右裁切
 * ------------------------------------------------------------
 * 图源实测（vision 逐张确认）：dmm xxxpl.jpg 是 **DVD 封套展开图** ——
 *   左半边 = 封底（截图墙 / 剧情简介 / 条形码 / 价格标签）
 *   右半边 = 封面（女优画面 + 标题 + 厂牌 Logo）
 *   中间约 4px 竖折痕（书脊折边）
 *
 * 必须贴右裁切切出右半边封面。居中（默认 50%）会正好切在折痕上，
 * 看到「半张封底 + 半张封面」。
 *
 * 裁切计算（800×538 那档）：盒子宽 377、图高 538 与盒子等高，
 * 横向溢出 423；贴右显示 [423, 800]，折痕 [419,422] → 正好避开。
 */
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
  /* 贴右：取封套展开图的右半边（封面） */
  object-position: 100% 50%;
  display: block;
}

.poster-ph {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  font-weight: 700;
  color: var(--tx-4);
  letter-spacing: 1px;
}

/* 状态徽标 */
.card-state {
  position: absolute;
  top: 6px;
  right: 6px;
  font-size: var(--fs-caption2);
  padding: 2px 7px;
  border-radius: var(--r-s);
  font-weight: 600;
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}
/* 徽标叠在封面图上，必须用深色衬底保证任何封面上都能看清 */
.st-ok {
  background: rgba(0, 0, 0, 0.62);
  color: var(--ok);
}
.st-err {
  background: rgba(0, 0, 0, 0.62);
  color: var(--err);
}
.st-run {
  background: rgba(0, 0, 0, 0.62);
  color: var(--ac);
}
.st-paused {
  background: rgba(0, 0, 0, 0.62);
  color: var(--tx-2);
}
.st-gone,
.st-idle {
  background: rgba(0, 0, 0, 0.55);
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
  background: linear-gradient(transparent, rgba(0, 0, 0, 0.72));
}

.prog-track {
  flex: 1;
  height: 4px;
  background: rgba(255, 255, 255, 0.25);
  border-radius: 2px;
  overflow: hidden;
}

.prog-fill {
  height: 100%;
  background: var(--ac);
  border-radius: 2px;
  transition: width 0.4s ease;
}

.prog-fill.is-paused {
  background: rgba(255, 255, 255, 0.5);
}

.prog-text {
  flex: 0 0 auto;
  font-size: var(--fs-caption2);
  font-variant-numeric: tabular-nums;
  color: #fff;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.8);
}

/* 卡片信息 */
.card-body {
  padding: 8px 9px 0;
  flex: 1;
  min-width: 0;
}

.card-num {
  font-size: var(--fs-footnote);
  font-weight: 700;
  color: var(--ac);
  font-variant-numeric: tabular-nums;
  margin-bottom: 3px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-title {
  font-size: var(--fs-caption2);
  line-height: 1.4;
  color: var(--tx-3);
  min-height: 2.8em;
  margin-bottom: 5px;
}

.card-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  padding-bottom: 7px;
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
  gap: 1px;
  border-top: 1px solid var(--bd);
}

.act {
  flex: 1;
  padding: 7px 0;
  font-size: 13px;
  line-height: 1;
  color: var(--tx-3);
  background: transparent;
  border: none;
  cursor: pointer;
}

.act:active {
  background: var(--bg-3);
}

.act:disabled {
  opacity: 0.4;
  cursor: default;
}

.act.is-primary {
  color: var(--ac);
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
</style>
