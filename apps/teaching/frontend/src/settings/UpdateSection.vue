<script setup>
/**
 * 功能热更 — 检查 / 下载 / 自动重启，独立卡片。
 *
 * 「检查更新」与「立即更新」拆成两个独立按钮（2026-12-17）：
 * 检查只管查，更新只管更新；没查到更新时「立即更新」置灰不可点。
 * 进页面仍会静默检查一次，有更新时标题亮「有更新」角标。
 */
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { api, isTransientUpdateError } from '../api'
import { store } from '../store'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import UpdateNotesDialog, { notesKindLabel } from '../components/UpdateNotesDialog.vue'

/** 检查结果：{ current_version, remote_version, changed, up_to_date, pending_restart,
 *   relation, notes, versions_between, notes_url, stale } */
const upd = ref(null)
const updBusy = ref('') // '' | 'check' | 'apply' | 'poll' | 'restart'
/** 静默检查独立标记：进页自动检查不占用主按钮，按钮始终显示「检查更新/立即更新」。 */
const quietBusy = ref(false)
const updErr = ref('')
const updMsg = ref('')
const pending = ref(null)

/** 是否检测到新版本（驱动红点与按钮文案） */
const hasUpdate = ref(false)
/** 是否正在等待服务重启完成（轮询 /api/health） */
const pollingRestart = ref(false)
/** 带说明的确认更新弹层 */
const confirmOpen = ref(false)
/** 更新说明弹层 */
const notesOpen = ref(false)
const notesData = ref({
  versions: [],
  fromVersion: '',
  toVersion: '',
  mode: 'drawer',
  versionsBetween: [],
  notesUrl: '',
})

/** 类别白名单：更新说明是不可信文本，类别只按固定四类归类 */
const KINDS = ['new', 'improve', 'fix', 'other']
function safeKind(k) {
  return KINDS.includes(k) ? k : 'other'
}
/** 说明数据清洗：只保留白名单字段，异常条目直接丢弃（文本只做插值显示） */
function cleanReleases(list) {
  if (!Array.isArray(list)) return []
  const out = []
  for (const r of list) {
    if (!r || typeof r !== 'object' || typeof r.version !== 'string' || !r.version.trim()) continue
    const items = []
    for (const raw of Array.isArray(r.items) ? r.items : []) {
      const o = typeof raw === 'string' ? { kind: 'other', text: raw } : raw
      if (!o || typeof o !== 'object' || typeof o.text !== 'string') continue
      const text = o.text.trim()
      if (text) items.push({ kind: safeKind(o.kind), text })
    }
    out.push({
      version: r.version.trim(),
      title: typeof r.title === 'string' ? r.title : '',
      summary: typeof r.summary === 'string' ? r.summary : '',
      items,
    })
  }
  return out
}

const remoteNotes = computed(() => cleanReleases(upd.value?.notes))
const hasNotes = computed(() => remoteNotes.value.length > 0)
const topNote = computed(() => remoteNotes.value[0] || null)
const isStale = computed(() => upd.value?.stale === true)
const isOlder = computed(() => upd.value?.relation === 'older')
const canApply = computed(() => hasUpdate.value && !isStale.value && !pollingRestart.value)

const applyTitle = computed(() => {
  if (!hasUpdate.value) return '先检查有没有新版本'
  if (isStale.value) return '网络不稳，请先重新检查更新'
  if (pollingRestart.value) return '应用正在重启'
  return '下载并应用新版本'
})

const confirmTitle = computed(() =>
  upd.value?.remote_version ? `更新到 v${upd.value.remote_version}？` : '确认更新',
)

async function checkUpdate({ quiet = false } = {}) {
  if (updBusy.value || quietBusy.value) return
  // 静默检查用独立标记，不动主按钮状态——用户没点按钮，就不该看到「检查中…」卡住。
  if (quiet) quietBusy.value = true
  else {
    updBusy.value = 'check'
    updErr.value = ''
    updMsg.value = ''
  }
  try {
    upd.value = await api.updateCheck()
    pending.value = upd.value?.pending_restart || null
    const older = upd.value?.relation === 'older'
    hasUpdate.value = !upd.value?.up_to_date && !older
    if (quiet) return
    if (older) {
      updMsg.value = `当前版本 v${upd.value?.current_version || store.version || '?'} 高于远端 v${upd.value?.remote_version || '?'}，不提供降级`
    } else if (upd.value?.stale) {
      updMsg.value = '网络不稳，显示的是上次检查结果，可能不是最新'
    } else if (upd.value?.up_to_date) {
      updMsg.value = '已是最新功能版本'
    } else {
      const n = (upd.value?.changed || []).length
      updMsg.value = `发现新版本 v${upd.value?.remote_version || '?'}，${n} 个文件待更新`
    }
  } catch (e) {
    if (!quiet) updErr.value = e.message || '检查失败'
  } finally {
    if (quiet) quietBusy.value = false
    else updBusy.value = ''
  }
}

/** 点「立即更新」：先打开带更新说明摘要的确认弹层，确认后再真正执行。 */
function applyUpdate() {
  if (!canApply.value || updBusy.value) return
  updErr.value = ''
  confirmOpen.value = true
}

let pollAlive = true
function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/**
 * 应用重启后轮询健康检查：请求断开/502/503/504 不记失败，继续轮询；
 * 健康检查返回目标版本后刷新页面进入新版本。
 */
async function pollRestart(targetVersion) {
  if (pollingRestart.value) return
  pollingRestart.value = true
  const target = String(targetVersion || '').trim()
  const deadline = Date.now() + 60000
  let reloaded = false
  try {
    while (pollAlive && Date.now() < deadline) {
      await sleep(1500)
      if (!pollAlive) return
      try {
        const h = await api.updateHealth()
        const v = String(h?.version || '').trim()
        if (v && (!target || v === target)) {
          reloaded = true
          location.reload()
          return
        }
      } catch {
        /* 重启期间服务未就绪：连接断开/网关临时错误均属正常，继续轮询 */
      }
    }
  } finally {
    pollingRestart.value = false
  }
  if (!pollAlive || reloaded) return
  updMsg.value = '更新已提交，暂时没等到应用重启完成，请稍后刷新页面查看版本'
}

async function doApply() {
  if (updBusy.value) return
  const target = upd.value?.remote_version || ''
  updBusy.value = 'apply'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateApply()
    confirmOpen.value = false
    if (d?.success === false) {
      updErr.value = d?.message || '更新失败，当前版本未改动，已回滚'
      return
    }
    const n = (d?.applied || []).length
    if (d?.noop || (!n && d?.restarting !== true)) {
      // 没有文件被替换（已是最新/无需更新）：不是「待重启」
      pending.value = null
      updMsg.value = d?.message || '已是最新功能版本'
      hasUpdate.value = false
      upd.value = null
      return
    }
    if (d?.restarting === false) {
      // 确实替换了文件但自动重启未生效：记录状态，允许重试
      pending.value = { version: d?.version || target, reason: d?.message || '自动重启未生效' }
      updMsg.value = d?.message || `已更新 ${n} 个文件，但自动重启未生效，可点「重试重启」`
      hasUpdate.value = false
      upd.value = null
      return
    }
    pending.value = null
    hasUpdate.value = false
    updMsg.value = d?.message || `已更新 ${n} 个文件，应用正在重启…`
    upd.value = null
    await pollRestart(d?.version || target)
  } catch (e) {
    confirmOpen.value = false
    const code = String(e?.code || '')
    const status = Number(e?.status || 0)
    if (code === 'hotfix_files_pending') {
      updErr.value = '新版本文件还在同步，稍等 1–2 分钟再试'
      return
    }
    if (code === 'hotfix_busy' || status === 409) {
      updErr.value = '已有更新任务在执行，请稍后再试'
      return
    }
    if (code === 'hotfix_failed') {
      updErr.value = '更新失败，当前版本未改动，已回滚'
      return
    }
    if (isTransientUpdateError(e)) {
      // 重启瞬间请求断开/网关 502-504：不当作失败，改为轮询健康检查确认结果
      updMsg.value = '更新请求已发送，正在等待应用重启…'
      await pollRestart(target)
      return
    }
    updErr.value = e?.message || '更新失败，当前版本未改动，已回滚'
  } finally {
    updBusy.value = ''
  }
}

async function retryRestart() {
  updBusy.value = 'restart'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateRestart()
    if (d?.success === false) {
      updErr.value = d?.message || '重启失败'
      return
    }
    updMsg.value = d?.message || '已重新触发重启'
    if (d?.restarting) {
      const tv = pending.value?.version || ''
      pending.value = null
      await pollRestart(tv)
    }
  } catch (e) {
    updErr.value = e.message || '重启失败'
  } finally {
    updBusy.value = ''
  }
}

/** 打开远端更新说明（发现新版本时查看） */
function openNotes() {
  if (!upd.value || !hasNotes.value) return
  notesData.value = {
    versions: remoteNotes.value,
    fromVersion: upd.value.current_version || store.version || '',
    toVersion: upd.value.remote_version || '',
    mode: 'drawer',
    versionsBetween: Array.isArray(upd.value.versions_between) ? upd.value.versions_between : [],
    notesUrl: upd.value.notes_url || '',
  }
  notesOpen.value = true
}

/** 读取本机已应用清单里的更新说明（离线可读，不访问网络） */
async function openAppliedNotes() {
  updErr.value = ''
  try {
    const d = await api.updateAppliedNotes()
    const list = cleanReleases(d?.notes)
    if (!d?.available || !list.length) {
      updMsg.value = '当前版本没有可查看的更新说明'
      return
    }
    notesData.value = {
      versions: list,
      fromVersion: '',
      toVersion: d.version || store.version || '',
      mode: 'current',
      versionsBetween: [],
      notesUrl: d.notes_url || '',
    }
    notesOpen.value = true
  } catch (e) {
    updMsg.value = '暂时无法读取更新说明'
  }
}

// 打开「设置」页即静默检查：有更新自动亮红点，无需手动点。
onMounted(() => checkUpdate({ quiet: true }))
onUnmounted(() => { pollAlive = false })
</script>

<template>
  <section class="update" aria-label="功能热更">
    <p class="group-title">
      <span class="gt-mark" aria-hidden="true"></span>
      <span class="gt-name">功能热更</span>
      <span v-if="hasUpdate" class="upd-badge" title="发现新版本">有更新</span>
      <span class="gt-line" aria-hidden="true"></span>
    </p>
    <div class="update-card">
      <div class="row">
        <span class="row-label">当前功能版本</span>
        <span class="row-value mono">v{{ store.version || '—' }}</span>
      </div>
      <div class="row">
        <span class="row-label">远程最新版本</span>
        <span class="row-value mono">
          {{ upd?.remote_version ? 'v' + upd.remote_version : '—' }}
        </span>
      </div>

      <!-- 发现新版本横幅：标题 + 摘要 + 查看更新内容 -->
      <div v-if="hasUpdate && upd" class="row upd-banner">
        <div class="upd-banner-info">
          <div class="upd-banner-title">
            发现新版本 v{{ upd.remote_version }}
            <template v-if="topNote && topNote.title"> · {{ topNote.title }}</template>
            <template v-else-if="!hasNotes">（此版本未附带更新说明）</template>
          </div>
          <div v-if="topNote && topNote.summary" class="upd-banner-sum">{{ topNote.summary }}</div>
        </div>
        <button
          v-if="hasNotes"
          type="button"
          class="upd-btn upd-btn-ghost"
          @click="openNotes()"
        >查看更新内容</button>
      </div>

      <div class="row upd-actions">
        <button
          class="upd-btn"
          :disabled="!!updBusy"
          @click="checkUpdate()"
        >
          {{ updBusy === 'check' ? '检查中…' : '检查更新' }}
        </button>
        <button
          class="upd-btn upd-btn-primary"
          :class="{ 'has-update': hasUpdate }"
          :disabled="!!updBusy || !canApply"
          :title="applyTitle"
          @click="applyUpdate()"
        >
          <span v-if="hasUpdate" class="upd-dot" aria-hidden="true"></span>
          {{ updBusy === 'apply' ? '更新中…' : '立即更新' }}
        </button>
      </div>

      <div v-if="isStale" class="row upd-msg upd-msg-warning">
        网络不稳，显示的是上次检查结果，可能不是最新，请稍后重新检查。
      </div>
      <div v-if="isOlder" class="row upd-msg upd-msg-warning">
        当前版本 v{{ upd?.current_version || store.version || '?' }} 高于远端
        v{{ upd?.remote_version || '?' }}，不提供降级。
      </div>
      <div v-if="pending" class="row upd-msg upd-msg-warning">
        代码已更新，但自动重启未完成（v{{ pending.version || '?' }}）。
        <button
          class="upd-btn"
          :disabled="!!updBusy"
          @click="retryRestart"
        >
          {{ updBusy === 'restart' ? '重启中…' : '重试重启' }}
        </button>
      </div>
      <div v-if="pollingRestart" class="row upd-msg">应用正在重启，稍候将自动刷新页面…</div>
      <div v-if="updMsg" class="row upd-msg">{{ updMsg }}</div>
      <div v-if="updErr" class="row upd-msg upd-msg-err">{{ updErr }}</div>

      <div class="row upd-links">
        <button type="button" class="upd-link" @click="openAppliedNotes()">
          查看当前版本更新内容
        </button>
      </div>
    </div>

    <!-- 更新前先看说明再确认 -->
    <ConfirmDialog
      :model-value="confirmOpen"
      :title="confirmTitle"
      message="将下载并替换运行时文件，完成后应用会自动重启。"
      confirm-text="更新并重启"
      cancel-text="取消"
      :loading="updBusy === 'apply'"
      danger
      @update:model-value="confirmOpen = $event"
      @confirm="doApply"
    >
      <div v-if="hasNotes" class="cf-notes">
        <div v-for="r in remoteNotes.slice(0, 3)" :key="r.version" class="cf-ver">
          <div class="cf-ver-head">
            <span class="cf-ver-num">v{{ r.version }}</span>
            <span v-if="r.title" class="cf-ver-title">{{ r.title }}</span>
          </div>
          <p v-if="r.summary" class="cf-ver-sum">{{ r.summary }}</p>
          <ul v-if="r.items.length" class="cf-items">
            <li v-for="(it, i) in r.items.slice(0, 4)" :key="i" class="cf-item">
              <span class="cf-kind" :class="'k-' + it.kind">{{ notesKindLabel(it.kind) }}</span>
              <span class="cf-text">{{ it.text }}</span>
            </li>
          </ul>
        </div>
        <p v-if="remoteNotes.length > 3" class="cf-more">
          还有 {{ remoteNotes.length - 3 }} 个版本的说明，更新后可在设置页查看完整内容。
        </p>
      </div>
      <p v-else class="cf-notes cf-notes-empty">此版本未附带更新说明，仍可正常更新。</p>
    </ConfirmDialog>

    <UpdateNotesDialog
      :open="notesOpen"
      :versions="notesData.versions"
      :from-version="notesData.fromVersion"
      :to-version="notesData.toVersion"
      :mode="notesData.mode"
      :versions-between="notesData.versionsBetween"
      :notes-url="notesData.notesUrl"
      @update:open="notesOpen = $event"
      @close="notesOpen = false"
    />
  </section>
</template>

<style scoped>
.update {
  margin-top: 20px;
}
.group-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 0 8px; /* 与设置页分组标题统一（含节奏与字号） */
}
.gt-mark {
  width: 3px;
  height: 13px;
  border-radius: 1px;
  background: var(--verd);
  flex: none;
}
.gt-name {
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.gt-line {
  flex: 1;
  height: 1px;
  background: var(--bd);
}
.upd-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--err);
  color: #fff;
  font-size: var(--fs-caption2, 10px);
  font-weight: 600;
}
.update-card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px; /* 与设置页 .row 触控标准一致 */
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-subhead);
}
.row:last-child {
  border-bottom: none;
}
.row-label {
  flex: 1;
  min-width: 0;
}
.row-value {
  font-size: var(--fs-caption1); /* 与设置页行值同阶同色 */
  color: var(--tx-4);
}
.mono {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
}

/* 热更按钮区 */
.upd-actions {
  gap: 8px;
}
.upd-btn {
  flex: 1;
  min-height: 44px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-footnote);
  font-weight: 600;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease);
}
.upd-btn:disabled {
  opacity: 0.45;
}
.upd-btn-primary {
  border-color: transparent;
  background: var(--ac);
  color: #fff;
}
.upd-btn.has-update {
  background: var(--err);
  color: #fff;
}
.upd-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 7px;
  border-radius: 50%;
  background: #fff;
  vertical-align: middle;
}
.upd-msg {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.upd-msg-err {
  color: var(--err);
}
.upd-msg-warning {
  color: var(--lamp);
}
.upd-msg-warning .upd-btn {
  margin-left: 6px;
}

/* 发现新版本横幅：标题 + 摘要 + 查看更新内容 */
.upd-banner {
  align-items: flex-start;
  gap: 10px;
}
.upd-banner-info {
  flex: 1;
  min-width: 0;
}
.upd-banner-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.upd-banner-sum {
  margin-top: 3px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.5;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.upd-btn.upd-btn-ghost {
  flex: none;
  min-height: 36px;
  padding: 0 10px;
  font-size: var(--fs-caption1);
}

/* 查看当前版本更新内容（离线读取本机清单） */
.upd-links {
  min-height: 40px;
}
.upd-link {
  border: none;
  background: transparent;
  padding: 0;
  color: var(--ac);
  font-size: var(--fs-footnote);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: color var(--t-fast) var(--ease);
}
.upd-link:active {
  opacity: 0.7;
}

/* 确认更新弹层里的说明摘要（纯文本插值，超长滚动） */
.cf-notes {
  max-height: 200px;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  overscroll-behavior: contain;
  text-align: left;
  margin-top: 12px;
  padding: 10px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  border: 1px solid var(--bd);
}
.cf-notes-empty {
  text-align: center;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.cf-ver + .cf-ver {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--bd);
}
.cf-ver-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
}
.cf-ver-num {
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: var(--ac);
}
.cf-ver-title {
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-1);
  overflow-wrap: anywhere;
}
.cf-ver-sum {
  margin: 3px 0 0;
  font-size: var(--fs-caption2, 11px);
  line-height: 1.5;
  color: var(--tx-3);
  overflow-wrap: anywhere;
  word-break: break-word;
}
.cf-items {
  margin: 5px 0 0;
  padding: 0;
  list-style: none;
}
.cf-item {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: var(--fs-caption2, 11px);
  line-height: 1.55;
  color: var(--tx-2);
}
.cf-item + .cf-item {
  margin-top: 4px;
}
.cf-kind {
  flex: none;
  padding: 0 5px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  color: var(--tx-3);
  white-space: nowrap;
}
.cf-kind.k-new {
  color: var(--verd);
  border-color: var(--ac-line);
}
.cf-kind.k-improve {
  color: var(--info);
  border-color: var(--info-line);
}
.cf-kind.k-fix {
  color: var(--ok);
  border-color: var(--ok-line);
}
.cf-text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.cf-more {
  margin: 8px 0 0;
  font-size: var(--fs-caption2, 11px);
  color: var(--tx-4);
}
</style>
