import { reactive, ref, computed } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction } from './useDialog'
import { activeTab } from './useAppState'

export const upload = reactive({
  active: 0,
  pending: 0,
  dirty: 0,
  failCount: 0,
  failItems: [],
  failVisible: false,
  failOpen: false,
  failFirst: '',
  failLoading: false,
  failHasData: false,
  flash: false,
  mainCanceling: false,
  riskBarVisible: false,
  riskBarText: '',
  riskBarColor: '',
})

export const uploadTicks = reactive({ active: false, pending: false })
const tickTimers = {}

export const watchState = reactive({
  running: false,
  pendingByMapping: {},
  startingByMapping: {},
  mappingMeta: {},
  mappingErrors: [],
  risk: {},
})

export const uploadMainBusy = computed(() => (Number(upload.active) || 0) + (Number(upload.pending) || 0) > 0)

export const uploadWatchText = computed(() => {
  const errs = watchState.mappingErrors.length
  if (!watchState.running) return errs ? `未监听 · ${errs} 个配对异常` : '未监听'
  let total = 0
  for (const k in watchState.pendingByMapping) total += watchState.pendingByMapping[k]
  const parts = []
  if (total) parts.push(`${total} 个待稳定`)
  if (errs) parts.push(`${errs} 个配对异常`)
  return `● 监听中${parts.length ? ' · ' + parts.join(' · ') : ''}`
})

export const watchBaselineHint = computed(() => {
  let count = 0
  let files = 0
  for (const k in watchState.mappingMeta) {
    const meta = watchState.mappingMeta[k]
    if (meta && meta.baselineOnly) {
      count += 1
      files += Number(meta.baselineCount) || 0
    }
  }
  if (!count) return ''
  return `首次扫描只记下现有文件，尚未上传：${count} 个配对共 ${files} 个文件。点「立即上传全部」即可上传这些存量文件。`
})

export const watchScanHint = computed(() => {
  let files = 0
  let skipped = 0
  for (const k in watchState.mappingMeta) {
    const meta = watchState.mappingMeta[k]
    if (!meta) continue
    files += Number(meta.files) || 0
    skipped += Number(meta.skippedDirs) || 0
  }
  if (!files && !skipped) return ''
  return `本轮已检查 ${files} 个文件${skipped ? `，跳过 ${skipped} 个未变化目录` : ''}`
})

export function bumpStat(kind, next) {
  const val = Number(next) || 0
  if (upload[kind] === val) return
  upload[kind] = val
  const tickKey = kind
  uploadTicks[tickKey] = false
  clearTimeout(tickTimers[tickKey])
  // 同一帧内先移除再加回，让脉冲动画可重复触发
  requestAnimationFrame(() => {
    uploadTicks[tickKey] = true
    tickTimers[tickKey] = setTimeout(() => {
      uploadTicks[tickKey] = false
    }, 200)
  })
}

export function applyCounts(act, pend) {
  bumpStat('active', act)
  bumpStat('pending', pend)
  if (uploadTabActive()) {
    refreshUploadFailures({ onlyIfChanged: true })
  }
}

function uploadTabActive() {
  return activeTab.value === 'upload'
}

export async function uploadStatus() {
  const r = await api.uploadStatus()
  if (r.success && r.data) {
    const act = Number(r.data.active) || 0
    const pend = Number(r.data.pending) || 0
    const prev = Number(upload.active) || 0
    if (prev === 0 && act > 0) {
      upload.flash = false
      requestAnimationFrame(() => {
        upload.flash = true
        setTimeout(() => {
          upload.flash = false
        }, 650)
      })
    }
    bumpStat('active', act)
    bumpStat('pending', pend)
    const dirty = r.data.dirty
    upload.dirty = Number(dirty && typeof dirty === 'object' ? dirty.total : dirty) || 0
  }
  await refreshUploadFailures()
}

export function updateUploadFailBadge(count) {
  const c = Number(count) || 0
  upload.failCount = c
}

export async function refreshUploadFailures(opts) {
  const onlyIfChanged = !!(opts && opts.onlyIfChanged)
  if (!upload.failHasData && !onlyIfChanged) {
    upload.failLoading = true
  }
  const r = await api.uploadFailures()
  upload.failLoading = false
  if (!r.success || !r.data) return
  const items = Array.isArray(r.data.items) ? r.data.items.filter((it) => it && typeof it === 'object') : []
  const count = r.data.count != null ? r.data.count : items.length
  if (onlyIfChanged && String(count) === String(upload.failCount) && items.length === upload.failItems.length) return
  upload.failHasData = true
  upload.failCount = count
  upload.failItems = items
  upload.failVisible = Number(count) > 0 || items.length > 0
  const first = items[0]
  upload.failFirst = first ? (first.name || first.path || '') + (first.error ? ' · ' + first.error : '') : ''
}

export function toggleFailures() {
  upload.failOpen = !upload.failOpen
}

export function jumpToUploadFailures() {
  upload.failOpen = true
  const box = document.getElementById('uploadFailuresBox')
  if (box) {
    upload.failVisible = true
    try {
      box.scrollIntoView({ block: 'start', behavior: 'smooth' })
    } catch (e) {
      box.scrollIntoView()
    }
  }
  refreshUploadFailures()
}

let lastRetryPath = ''
export async function retryUploadFailure(filePath) {
  lastRetryPath = filePath
  const r = await api.retryUploadFailure(filePath)
  if (r.success) {
    showToast('已重新加入上传列表', true)
    refreshUploadFailures()
    uploadStatus()
    hideErrorBar('upload')
    return
  }
  const msg = friendlyError(r, '重试失败')
  const hint = /不在任何配对/.test(msg) ? '可点该行「忽略」把它从清单移除。' : ''
  showErrorBar('upload', '重试失败：' + msg + (hint ? '　' + hint : ''), 'uploadRetry')
}

export async function dismissUploadFailure(filePath) {
  const r = await api.dismissUploadFailure(filePath)
  if (r.success) {
    showToast('已从失败清单移除', true)
    hideErrorBar('upload')
    refreshUploadFailures()
    uploadStatus()
    return
  }
  showErrorBar('upload', '移除失败：' + friendlyError(r, '移除失败'), 'uploadRetry')
}

export async function retryAllFailures() {
  const r = await api.uploadFailures()
  const items = r.data && Array.isArray(r.data.items) ? r.data.items.filter((it) => it && typeof it === 'object') : []
  for (const it of items) await api.retryUploadFailure(it.path)
  if (items.length) showToast('已重新加入上传列表', true)
  refreshUploadFailures()
  uploadStatus()
}

export async function sweep() {
  const r = await api.uploadSweep()
  showToast(r.message || '开始上传', !!r.success)
  refreshWatchStatus()
  if (r.success) uploadStatus()
}

export async function cancelTask() {
  const ok = await confirmAction({
    title: '取消当前上传任务',
    desc:
      '当前正在上传的文件会尽快停止。\n' +
      '已上传完成的文件不受影响，列表会保留。\n' +
      '能恢复：重新扫描即可继续。',
    okText: '取消上传',
  })
  if (!ok) return
  upload.mainCanceling = true
  const r = await api.taskCancel('upload')
  upload.mainCanceling = false
  if (r && r.success) showToast(r.message || '已请求取消', true)
  else showToast((r && r.message) || '取消失败', false)
  await uploadStatus()
  refreshWatchStatus()
}

export function onUploadMainAction() {
  if (uploadMainBusy.value) return cancelTask()
  return sweep()
}

let watchPollTimer = null
let watchStatusSeq = 0

export async function refreshWatchStatus() {
  const seq = ++watchStatusSeq
  const r = await api.watcherStatus()
  if (seq !== watchStatusSeq) return
  if (!r.success) return
  const d = r.data || {}
  const w = d.watch || {}
  watchState.running = !!d.running
  const pend = {}
  const start = {}
  const meta = {}
  if (Array.isArray(w.mappings)) {
    for (const mp of w.mappings) {
      if (mp && mp.id != null) pend[String(mp.id)] = Number(mp.pending) || 0
      if (mp && mp.id != null && mp.starting === true) start[String(mp.id)] = true
      if (mp && mp.id != null) {
        meta[String(mp.id)] = {
          files: Number(mp.files_total != null ? mp.files_total : mp.files) || 0,
          skippedDirs: Number(mp.skipped_dirs) || 0,
          baselineOnly: mp.baseline_only === true,
          baselineCount: Number(mp.baseline_count) || 0,
          lastError: mp.last_error || '',
        }
      }
    }
  }
  watchState.pendingByMapping = pend
  watchState.startingByMapping = start
  watchState.mappingMeta = meta
  watchState.mappingErrors = Array.isArray(d.mapping_errors)
    ? d.mapping_errors.filter((it) => it && typeof it === 'object')
    : []
  const rk = d.risk || {}
  watchState.risk = rk
  if (rk.limited) {
    const min = Math.ceil((rk.remaining_ms || 0) / 60000)
    upload.riskBarVisible = true
    upload.riskBarColor = 'var(--danger)'
    upload.riskBarText = `🛡️ 风控暂停：${rk.message || '115 访问上限'}，剩余约 ${min} 分钟恢复（${rk.profile_name} 档）`
  } else {
    upload.riskBarVisible = false
    upload.riskBarText = ''
  }
}

export function startWatchPolling() {
  if (watchPollTimer) return
  refreshWatchStatus()
  watchPollTimer = setInterval(refreshWatchStatus, 10000)
}

export function stopWatchPolling() {
  if (watchPollTimer) {
    clearInterval(watchPollTimer)
    watchPollTimer = null
  }
}

export { lastRetryPath }
