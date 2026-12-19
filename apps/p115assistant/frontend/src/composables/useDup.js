import { reactive, ref, computed } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction, openPhraseDialog } from './useDialog'
import { activeTab } from './useAppState'
import { markDirty } from './useDirty'
import {
  fmtDupSize,
  fmtDupTime,
  fmtDupWhen,
  dupBatchRecommend,
  dupBatchResScore,
  dupBatchVariant,
  dupBatchReason,
  dupBatchCodeText,
  dupLocallyDeleted,
  dupMediaName,
  dupDeleteCopy,
  dupCloudFeedback,
  dupRenderableGroups,
  dupRemoveFile,
  dupGroupMetric,
  dupSuppressStateText,
  dupSuppressShortPath,
  dupQueueStateText,
  DUP_BATCH_STRATEGIES,
} from '../utils/format'

export const dup = reactive({
  report: null,
  busy: false,
  scanBusy: false,
  scanning: false,
  dialogGroup: null,
  dialogInert: false,
  orphanOpen: false,
  orphanPruneBusy: false,
  orphanPruneLabel: '删除失效记录',
  orphanPruneResult: '',
  suppressOpen: false,
  suppressVisible: false,
  suppressLoaded: false,
  suppressLoading: false,
  suppressItems: [],
  suppressTotal: 0,
  suppressQuery: '',
  suppressError: '',
  clearHistoryBusy: false,
  detailRecent: [],
})

export const dupRowResults = reactive(new Map())
let dupActionBusy = false
let dupLoadId = 0
const dupCloudPolls = new Map()
const DUP_CLOUD_INTERVAL = 1000
const DUP_CLOUD_ATTEMPTS = 6
const DUP_CLOUD_TIMEOUT = 6000

export function dupTabVisible() {
  return activeTab.value === 'dup'
}

export const dupGroups = computed(() => dupRenderableGroups(dup.report))
export const dupGlobalDisabled = computed(() => dupGroups.value.length === 0)

export const dupDeletedRows = computed(() => {
  const out = []
  if (!dup.dialogGroup) return out
  const group = dupGroups.value.find((g) => g.groupKey === dup.dialogGroup)
  if (!group) return out
  for (const row of dupRowResults.values()) {
    if (dupLocallyDeleted(row) && row.groupKey === group.groupKey && !group.files.some((f) => f.path === row.file.path)) {
      out.push(row)
    }
  }
  return out
})

export const dupRecentRows = computed(() => {
  return [...dupRowResults.values()].filter(dupLocallyDeleted)
})

export const dupDialogData = computed(() => {
  if (dup.dialogGroup === null) return null
  const group = dupGroups.value.find((g) => g.groupKey === dup.dialogGroup)
  if (!group) return null
  const rows = group.files.map((file) => {
    const result = dupRowResults.get(file.path)
    return { file, result: dupLocallyDeleted(result) ? undefined : result }
  })
  for (const row of dupDeletedRows.value) rows.push({ file: row.file, result: row })
  return { group, title: dupMediaName(group.files), metric: dupGroupMetric(group), rows }
})

export const dupOrphan = computed(() => {
  const orphan = dup.report && dup.report.schemaVersion === 2 ? dup.report.orphanLedger : null
  const count = orphan && orphan.count
  const visible = Number.isSafeInteger(count) && count > 0
  const samples = visible && Array.isArray(orphan.samples)
    ? orphan.samples.filter((p) => typeof p === 'string').slice(0, 3)
    : []
  return { visible, count: visible ? count : 0, note: visible ? `另有 ${count} 条记录对应的文件已不存在（可能已删除），不参与查重` : '', samples }
})

export const dupSuppressFiltered = computed(() => {
  const q = String(dup.suppressQuery || '').trim().toLowerCase()
  const all = dup.suppressItems
  const shown = q ? all.filter((it) => String((it && it.path) || '').toLowerCase().indexOf(q) >= 0) : all
  return { q, all, shown, countText: q ? `匹配 ${shown.length} / ${all.length} 条` : '' }
})

export const dupSuppressNote = computed(() => {
  if (dup.suppressLoading) return '排除清单（加载中…）'
  return dup.suppressTotal > 0 ? `排除清单（${dup.suppressTotal} 条）` : '排除清单'
})

export function dupFeedbackText(result) {
  if (!result) return { show: false }
  if (!result.ok) {
    return {
      show: true,
      cls: 'dup-row-status err',
      text: (result.localDeleted ? '部分失败：' : '失败：') + (result.reason || '文件未删除'),
    }
  }
  const cloud = dupCloudFeedback(result.cloud, result.reason)
  return { show: true, cls: 'dup-row-status muted', text: '已删除' + (cloud ? ' · ' + cloud : '') }
}

export function setDupReport(reportData) {
  const valid = reportData?.schemaVersion === 2 && Array.isArray(reportData.groups)
  if (!valid) {
    dup.report = null
    dup.orphanOpen = false
    closeDupGroupDialog(false)
    return
  }
  dup.report = reportData
  const oc = reportData.orphanLedger && Number(reportData.orphanLedger.count)
  if (!(Number.isSafeInteger(oc) && oc > 0)) dup.orphanOpen = false
}

export async function loadDupPage() {
  if (dupActionBusy) return
  const id = ++dupLoadId
  try {
    const r = await api.dupReport()
    if (id === dupLoadId) {
      if (r?.success) setDupReport(r.data)
      else if (!dup.report) setDupReport(null)
    }
  } catch (e) {
    if (id === dupLoadId && !dup.report) setDupReport(null)
  }
}

export async function runDupScan() {
  if (dup.scanBusy) return
  dup.scanBusy = true
  const id = ++dupLoadId
  hideErrorBar('dup')
  if (!dup.report) dup.scanning = true
  try {
    const r = await api.dupScan()
    if (id !== dupLoadId) return
    if (!r?.success || r.data?.schemaVersion !== 2) {
      if (!dup.report) setDupReport(null)
      showErrorBar('dup', '扫描失败：' + (r?.success ? '数据格式已更新，请刷新页面后重试' : friendlyError(r)), 'dup')
      return
    }
    setDupReport(r.data)
  } catch (e) {
    if (id !== dupLoadId) return
    if (!dup.report) setDupReport(null)
    showErrorBar('dup', '扫描失败：' + (e?.message || '网络错误'), 'dup')
  } finally {
    dup.scanning = false
    dup.scanBusy = false
  }
}

export async function clearDupHistory() {
  if (dup.clearHistoryBusy) return
  dup.clearHistoryBusy = true
  let p = null
  try {
    p = await api.dupClearPreview()
  } catch (e) {
    p = null
  } finally {
    dup.clearHistoryBusy = false
  }
  const d = p && p.success && p.data ? p.data : null
  if (!d) {
    showToast((p && p.message) || '读取查重历史失败', false)
    return
  }
  const ok = await confirmAction({
    title: '清空查重历史',
    desc:
      '将清空：查重结果 ' + (d.groups || 0) + ' 组、' + (d.files || 0) + ' 个文件；审计 ' + (d.audit || 0) + ' 条。\n' +
      '不会动排除清单（' + (d.suppress || 0) + ' 条）和上传记录；删除记录也不会被清。\n' +
      '审计记录清空后不可恢复。',
    okText: '清理',
  })
  if (!ok) return
  const r = await api.dupClearHistory()
  showToast(r && r.message ? r.message : '已清理', !!(r && r.success))
  if (r && r.success) {
    try {
      await loadDupPage()
    } catch (e) {}
  }
}

/* ---------- 单组详情弹窗 ---------- */
export function openDupGroupDialog(groupKey) {
  if (!dupTabVisible() || !dupGroups.value.some((g) => g.groupKey === groupKey)) return
  dup.dialogInert = false
  dup.dialogGroup = groupKey
}

export function closeDupGroupDialog(restoreFocus = true) {
  const key = dup.dialogGroup
  dup.dialogGroup = null
  dup.dialogInert = false
  if (restoreFocus && key && dupTabVisible()) {
    try {
      const card = document.querySelector(`.dup-card[data-group="${CSS.escape(key)}"]`)
      ;(card || document.getElementById('dupScanBtn'))?.focus({ preventScroll: true })
    } catch (e) {}
  }
}

export async function readDupReverseDelete() {
  const r = await api.getConfig()
  const state = r?.success ? r.data?.strm_reverse_delete : null
  return typeof state === 'boolean' ? state : null
}

async function runDupSingleDelete(path, groupKey) {
  if (dupActionBusy || dup.scanBusy) return
  const report = dup.report
  const file = dupRenderableGroups(report).find((g) => g.groupKey === groupKey)?.files.find((f) => f.path === path)
  if (!file) return
  dupActionBusy = true
  dup.busy = true
  ++dupLoadId
  let submitted = false
  try {
    const fromDialog = dup.dialogGroup === groupKey
    const enabled = await readDupReverseDelete()
    if (fromDialog && dup.dialogGroup !== groupKey) return
    if (fromDialog) dup.dialogInert = true
    let confirmed
    try {
      confirmed = await openPhraseDialog({
        title: '删除 1 个 STRM',
        desc: dupDeleteCopy(enabled, file.hasCoords) + '\n' + path + '（' + fmtDupSize(file.size) + '）\n本地文件将直接删除，不可还原。',
        okText: '删除',
      })
    } finally {
      if (fromDialog) dup.dialogInert = false
    }
    if (!confirmed || dup.report !== report) return
    hideErrorBar('dup')
    submitted = true
    const r = await api.dupExecute({ items: [{ path, groupKey }] })
    const row = r?.success && Array.isArray(r.data?.results) ? r.data.results.find((x) => x.path === path) : null
    if (row?.local !== 'deleted') {
      dupRowResults.set(path, { file, groupKey, ok: false, reason: row?.reason || friendlyError(r) })
      return
    }
    dupRowResults.set(path, { file, groupKey, ok: row.ok, localDeleted: true, cloud: row.cloud, reason: row.reason })
    const next = dupRemoveFile(report, groupKey, path)
    setDupReport(next)
    if (row.ok && row.cloud === 'pending') startDupCloudPoll(path)
    await loadDupQueue()
  } catch (e) {
    if (submitted) {
      dupRowResults.set(path, { file, groupKey, ok: false, reason: e?.message || '网络错误' })
    } else {
      showErrorBar('dup', '读取配置失败：' + (e?.message || '网络错误'), 'dup')
    }
  } finally {
    dupActionBusy = false
    dup.busy = false
  }
}

export function runDupFileDelete(path, groupKey) {
  return runDupSingleDelete(path, groupKey)
}

/* ---------- 网盘删除结果轮询 ---------- */
function setDupCloudResult(path, cloud, reason) {
  const row = dupRowResults.get(path)
  if (!row?.ok || row.cloud !== 'pending') return
  row.cloud = cloud
  row.reason = reason
}

function finishDupCloudPoll(path, state, cloud = 'unknown', reason) {
  if (dupCloudPolls.get(path) !== state) return
  dupCloudPolls.delete(path)
  clearInterval(state.interval)
  clearTimeout(state.deadline)
  state.controller?.abort()
  setDupCloudResult(path, cloud, reason)
}

export function stopDupCloudPolls() {
  for (const [path, state] of dupCloudPolls) finishDupCloudPoll(path, state)
}

function startDupCloudPoll(path) {
  if (dupRowResults.get(path)?.cloud !== 'pending' || dupCloudPolls.has(path)) return
  if (!dupTabVisible()) {
    setDupCloudResult(path, 'unknown')
    return
  }
  const state = { attempts: 0, controller: null, stopAt: Date.now() + DUP_CLOUD_TIMEOUT }
  dupCloudPolls.set(path, state)
  async function tick() {
    if (dupCloudPolls.get(path) !== state) return
    if (!dupTabVisible() || Date.now() >= state.stopAt) {
      finishDupCloudPoll(path, state)
      return
    }
    if (state.controller) return
    if (state.attempts >= DUP_CLOUD_ATTEMPTS) {
      finishDupCloudPoll(path, state)
      return
    }
    state.attempts++
    state.controller = new AbortController()
    try {
      const r = await api.dupCloudStatus([path], state.controller.signal)
      if (dupCloudPolls.get(path) !== state) return
      if (!dupTabVisible() || Date.now() >= state.stopAt) {
        finishDupCloudPoll(path, state)
        return
      }
      const item = r?.success && Array.isArray(r.data?.items) ? r.data.items.find((x) => x.path === path) : null
      if (['done', 'failed', 'unknown'].includes(item?.cloud)) finishDupCloudPoll(path, state, item.cloud, item.reason)
    } catch (e) {
    } finally {
      state.controller = null
    }
  }
  state.interval = setInterval(tick, DUP_CLOUD_INTERVAL)
  state.deadline = setTimeout(() => finishDupCloudPoll(path, state), DUP_CLOUD_TIMEOUT)
  void tick()
}

/* ---------- 失效记录清理 ---------- */
export async function dismissDupOrphans() {
  if (dup.orphanPruneBusy) return
  const ok = await confirmAction({
    title: '删除失效记录',
    desc:
      '将删除「本地播放文件已不存在」的失效记录（不影响云端文件）。\n' +
      '可恢复：重新同步后，仍存在的文件会重新生成记录。\n' +
      '不会动：云端文件、排除清单、上传记录。',
    okText: '删除',
  })
  if (!ok) return
  dup.orphanPruneBusy = true
  dup.orphanPruneLabel = '正在清理…'
  try {
    const r = await api.dupOrphanPrune()
    if (!r || !r.success) {
      showErrorBar('dup', '清理失败：' + friendlyError(r, '请稍后重试'), 'dupOrphan')
      return
    }
    hideErrorBar('dup')
    const n = Number(r.data && r.data.removed) || 0
    dup.orphanPruneResult = n > 0 ? '已移除 ' + n + ' 条' : '没有失效记录了'
    showToast(n > 0 ? '已移除 ' + n + ' 条失效记录' : '没有失效记录了', true)
    if (n > 0) {
      dup.report = null
      dup.orphanOpen = false
    }
  } catch (e) {
    showErrorBar('dup', '清理失败：' + ((e && e.message) || '网络错误'), 'dupOrphan')
  } finally {
    dup.orphanPruneBusy = false
    dup.orphanPruneLabel = '移除失效记录'
  }
}

/* ---------- 排除清单 ---------- */
export function onDupSuppressToggle(open) {
  if (!open || dup.suppressLoaded) return
  loadDupSuppress()
}

async function loadDupSuppress() {
  dup.suppressLoaded = true
  dup.suppressLoading = true
  dup.suppressError = ''
  try {
    const r = await api.dupSuppress()
    if (!r || !r.success) throw new Error(friendlyError(r, '读取排除清单失败'))
    dup.suppressLoading = false
    const items = Array.isArray(r.data && r.data.items) ? r.data.items : []
    const total = Number.isFinite(Number(r.data && r.data.total)) ? Number(r.data.total) : items.length
    dup.suppressItems = items
    dup.suppressTotal = total
    dup.suppressVisible = true
    dup.suppressError = ''
  } catch (e) {
    dup.suppressLoading = false
    dup.suppressLoaded = false
    dup.suppressError = '读取失败：' + ((e && e.message) || '网络错误') + '（收起后再展开可重试）'
  }
}

export async function clearDupSuppress() {
  if (!Array.isArray(dup.suppressItems) || dup.suppressItems.length === 0) return
  const total = Number(dup.suppressTotal) || dup.suppressItems.length
  const ok = await openPhraseDialog({
    title: '清空排除清单' + (total ? ' · ' + total + ' 条' : ''),
    desc:
      '将清空排除清单' + (total ? '（当前 ' + total + ' 条）' : '') + '。\n' +
      '不会删除网盘文件，也不会还原任何已删内容。\n' +
      '不可恢复：清空后这些记录找不回来；相关文件可能在下次查重时重新出现并被提示删除。\n' +
      '请输入「清空」确认。',
    phrase: '清空',
    okText: '清空',
  })
  if (!ok) return
  const r = await api.dupSuppressClear()
  if (!r || !r.success) {
    showErrorBar('dup', '清空失败：' + friendlyError(r, '请稍后重试'), 'dupSuppressClear')
    return
  }
  hideErrorBar('dup')
  dup.suppressItems = []
  dup.suppressTotal = 0
  dup.suppressQuery = ''
  dup.suppressVisible = true
  showToast('已清空 ' + ((r.data && r.data.cleared) || 0) + ' 条排除记录', true)
}

export async function removeDupSuppressEntry(path) {
  if (!path) return
  const ok = await openPhraseDialog({
    title: '移除排除记录',
    desc: '移除后这条记录不再阻止重建：该文件可能在下次同步时被重新生成，下次查重会再次出现。\n不会删除网盘文件，也不会还原任何已删内容。\n操作不可撤销。',
    okText: '移除',
  })
  if (!ok) return
  try {
    const r = await api.dupSuppressRemove(path)
    if (!r || !r.success) {
      showErrorBar('dup', '移除失败：' + friendlyError(r, '请稍后重试'), 'dupSuppress')
      return
    }
    hideErrorBar('dup')
    dup.suppressItems = dup.suppressItems.filter((it) => String((it && it.path) || '') !== path)
    dup.suppressTotal = dup.suppressItems.length
    showToast('已移除 1 条排除记录', true)
  } catch (e) {
    showErrorBar('dup', '移除失败：' + ((e && e.message) || '网络错误'), 'dupSuppress')
  }
}

/* ---------- 查重处理队列 ---------- */
export const dupQueue = reactive({
  visible: false,
  last: null,
  error: '',
  busy: false,
  timer: null,
})
const DUP_QUEUE_INTERVAL = 2000

export const dupQueueView = computed(() => {
  const view = dupQueue.last
  const items = view && Array.isArray(view.items) ? view.items : []
  const history = view && Array.isArray(view.history) ? view.history : []
  return {
    active: items.map((it) => dupQueueRowView(it, false)),
    history: history.map((it) => dupQueueRowView(it, true)),
    meta: !view ? '刷新失败' : view.active ? '处理中 · 每 2 秒自动刷新' : '已完成 · 已停止自动刷新',
    noteVisible: !!dupQueue.error,
    note: dupQueue.error ? '列表刷新失败：' + dupQueue.error + '（列表保留上次状态，不会误报完成）' : '',
  }
})

function dupQueueRowView(it, done) {
  const state = it && it.state ? it.state : 'unknown'
  const cls = 'dup-queue-row' + (done ? (it.ok === false || state === 'failed' ? ' is-failed' : ' is-done') : '')
  return {
    cls,
    text: (it && it.text) || dupQueueStateText(state, it && it.reason),
    path: (it && it.path) || '',
    when: it && it.at ? fmtDupWhen(Date.parse(it.at)) : '',
  }
}

function dupQueueShouldPoll(data) {
  return !!data && data.active === true && dupTabVisible() && !(typeof document !== 'undefined' && document.hidden === true)
}

export function stopDupQueuePoll() {
  if (dupQueue.timer) {
    clearInterval(dupQueue.timer)
    dupQueue.timer = null
  }
}

function startDupQueuePoll() {
  if (dupQueue.timer) return
  dupQueue.timer = setInterval(() => {
    if (!dupQueueShouldPoll(dupQueue.last)) {
      stopDupQueuePoll()
      return
    }
    void loadDupQueue()
  }, DUP_QUEUE_INTERVAL)
}

export async function loadDupQueue() {
  if (dupQueue.busy) return
  dupQueue.busy = true
  try {
    const r = await api.dupQueue()
    dupQueue.visible = true
    if (!r?.success) {
      dupQueue.error = friendlyError(r)
      return
    }
    dupQueue.error = ''
    dupQueue.last = r.data || {}
    if (dupQueueShouldPoll(dupQueue.last)) startDupQueuePoll()
    else stopDupQueuePoll()
  } catch (e) {
    dupQueue.error = e?.message || '网络错误'
    dupQueue.visible = true
  } finally {
    dupQueue.busy = false
  }
}

export function loadDupAudit() {
  return loadDupQueue()
}

export function onDupVisibilityChange() {
  if (document.hidden) {
    stopDupQueuePoll()
    return
  }
  if (dupTabVisible()) void loadDupQueue()
}

/* ---------- 批量整理（单组） ---------- */
export const dupBatch = reactive({
  visible: false,
  group: null,
  strategy: 'resolution',
  rec: null,
  selection: new Map(), // path -> bool
  scope: null,
  reverseOn: false,
  phrase: '',
  busy: false,
  resultLines: null,
  hint: '',
})

export const DUP_BATCH_LIMIT = 50
export const dupBatchStrategies = DUP_BATCH_STRATEGIES

export const dupBatchRows = computed(() => {
  const g = dupBatch.group
  if (!g) return []
  const rec = dupBatch.rec || dupBatchRecommend(g, dupBatch.strategy)
  const keepPath = rec && rec.keep ? rec.keep.file.path : ''
  const scoredByPath = {}
  for (const r of rec ? rec.scored : []) scoredByPath[r.file.path] = r
  return g.files.map((f) => {
    const isKeep = f.path === keepPath
    const reason = isKeep ? '推荐保留' : dupBatchReason(rec.keep, scoredByPath[f.path] || { file: f, res: 0, size: 0, depth: 0 })
    return {
      path: f.path,
      size: fmtDupSize(f.size),
      variant: dupBatchVariant(f) || '—',
      reason,
      isKeep,
      checked: dupBatch.selection.get(f.path) === true,
    }
  })
})

export const dupBatchSelectedPaths = computed(() => {
  const out = []
  dupBatch.selection.forEach((del, p) => {
    if (del) out.push(p)
  })
  return out
})

export const dupBatchMetric = computed(() => {
  const paths = dupBatchSelectedPaths.value
  let cloud = 0
  if (dupBatch.scope === 'cloud' && dupBatch.group) {
    for (const f of dupBatch.group.files) if (paths.indexOf(f.path) >= 0 && f.hasCoords) cloud += 1
  }
  const scopeText = dupBatch.scope === 'local' ? '仅删本地' : dupBatch.scope === 'cloud' ? '本地 + 网盘' : '未选择范围'
  return `将删除本地 ${paths.length} 个；其中网盘也会被删 ${cloud} 个（范围：${scopeText}；单次上限 ${DUP_BATCH_LIMIT} 条）`
})

export const dupBatchValidateMsg = computed(() => {
  const paths = dupBatchSelectedPaths.value
  const phrase = String(dupBatch.phrase || '').trim()
  if (!paths.length) return '没有勾选要删除的文件'
  if (!dupBatch.scope) return '请先选择删除范围'
  if (paths.length > DUP_BATCH_LIMIT) return `本次超出单次上限（${DUP_BATCH_LIMIT} 条），请分批操作`
  if (phrase !== '确认删除') return '请输入「确认删除」'
  return ''
})

export function dupBatchRecompute() {
  if (!dupBatch.group) return
  dupBatch.selection = new Map()
  const rec = dupBatchRecommend(dupBatch.group, dupBatch.strategy)
  dupBatch.rec = rec
  if (rec && rec.keep) {
    for (const f of dupBatch.group.files) {
      dupBatch.selection.set(f.path, f.path !== rec.keep.file.path)
    }
  }
}

export function dupBatchToggle(path, checked) {
  const next = new Map(dupBatch.selection)
  next.set(path, !!checked)
  dupBatch.selection = next
}

export async function openDupBatchDialog() {
  const group = dupGroups.value.find((g) => g.groupKey === dup.dialogGroup)
  if (!group) return
  dupBatch.group = group
  dupBatch.strategy = 'resolution'
  dupBatch.scope = null
  dupBatch.phrase = ''
  dupBatch.hint = ''
  dupBatch.resultLines = null
  let cfg = null
  try {
    cfg = await api.getConfig()
  } catch (e) {
    cfg = null
  }
  dupBatch.reverseOn = !!(cfg && cfg.success && cfg.data && cfg.data.strm_reverse_delete === true)
  dupBatchRecompute()
  dupBatch.visible = true
}

export function closeDupBatchDialog() {
  dupBatch.visible = false
  dupBatch.group = null
  dupBatch.scope = null
  dupBatch.selection = new Map()
}

export async function dupBatchExecute() {
  if (!dupBatch.group || dupBatch.busy) return
  const paths = dupBatchSelectedPaths.value
  if (!paths.length || !dupBatch.scope) return
  dupBatch.busy = true
  dupBatch.hint = ''
  try {
    const items = paths.map((p) => ({ path: p, groupKey: dupBatch.group.groupKey }))
    const r = await api.dupExecute({ scope: dupBatch.scope, items })
    if (!r || !r.success) {
      dupBatch.hint = '批量删除失败：' + friendlyError(r, '请稍后重试')
      return
    }
    const sum = (r.data && r.data.summary) || {}
    const failed = Array.isArray(r.data && r.data.results) ? r.data.results.filter((x) => !x.ok) : []
    const lines = [
      '成功 ' + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + ' 条（本地 ' + (sum.localDeleted || 0) + ' / 网盘 ' + (sum.cloudQueued || 0) + '）',
      '失败 ' + failed.length + ' 条',
    ]
    failed.slice(0, 5).forEach((x) => lines.push('· ' + dupBatchCodeText(x.code) + '：' + x.path))
    dupBatch.resultLines = lines
    showToast('批量删除完成：成功 ' + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + ' / 失败 ' + failed.length, failed.length === 0)
    dup.report = null
    await loadDupPage()
  } finally {
    dupBatch.busy = false
  }
}

/* ---------- 全局批量处理 ---------- */
export const dupGlobal = reactive({
  visible: false,
  plans: [],
  sel: new Map(),
  scope: null,
  reverseOn: false,
  busy: false,
  limit: 50,
  filter: 'all',
  openKey: null,
  phrase: '',
  resultLines: null,
  hint: '',
})

export function dupGlobalPlanFor(group) {
  const rec = dupBatchRecommend(group, dupBatch.strategy)
  const files = (group && group.files) || []
  const keepPath = rec.keep ? rec.keep.file.path : ''
  const byPath = {}
  rec.scored.forEach((r) => {
    byPath[r.file.path] = r
  })
  const dels = []
  const reasons = {}
  files.forEach((f) => {
    if (f.path === keepPath) return
    dels.push(f.path)
    reasons[f.path] = dupBatchReason(rec.keep, byPath[f.path] || { file: f, res: 0, size: 0, depth: 0 })
  })
  const resEq = files.every((f) => dupBatchResScore(dupBatchVariant(f)) === dupBatchResScore(dupBatchVariant(files[0])))
  const sizes = files.map((f) => Number(f.size) || 0)
  const maxS = Math.max.apply(null, sizes)
  const minS = Math.min.apply(null, sizes)
  const sizeEq = maxS === 0 ? true : (maxS - minS) / maxS < 0.02
  const hasDupSuffix = files.some((f) => /-[0-9]+\.strm$/i.test(String(f.path)))
  const manual = resEq && sizeEq && !hasDupSuffix
  let cloud = 0
  dels.forEach((p) => {
    const hit = files.filter((x) => x.path === p)[0]
    if (hit && hit.hasCoords) cloud += 1
  })
  return { group, keep: keepPath, dels, reasons, manual, delCount: dels.length, cloudCount: cloud }
}

function dupGlobalSummaryCalc(plans, sel, scope) {
  const out = { groups: 0, files: 0, del: 0, cloud: 0 }
  for (const p of plans || []) {
    if (!sel || sel.get(p.group.groupKey) !== true) continue
    out.groups += 1
    out.files += p.group.files.length
    out.del += p.delCount
    if (scope === 'cloud') out.cloud += p.cloudCount
  }
  return out
}

export const dupGlobalSummary = computed(() => {
  const t = dupGlobalSummaryCalc(dupGlobal.plans, dupGlobal.sel, dupGlobal.scope)
  const scopeText = dupGlobal.scope === 'local' ? '仅删本地' : dupGlobal.scope === 'cloud' ? '本地 + 网盘' : '未选择范围'
  return `共 ${dupGlobal.plans.length} 组 / 涉及 ${t.files} 个文件 / 建议删除 ${t.del} 个（其中网盘 ${t.cloud} 个会一并删）；已选 ${t.groups} 组，将删 ${t.del} 条（范围：${scopeText}；单次上限 ${dupGlobal.limit} 条）`
})

export const dupGlobalDanger = computed(() => {
  if (dupGlobal.scope !== 'cloud') return ''
  const t = dupGlobalSummaryCalc(dupGlobal.plans, dupGlobal.sel, 'cloud')
  return t.cloud > 0 ? `注意：本次还会删除 ${t.cloud} 个网盘文件（进 115 回收站）` : ''
})

export const dupGlobalRows = computed(() => {
  let budget = 0
  const out = []
  for (const p of dupGlobal.plans) {
    const key = p.group.groupKey
    const sel = dupGlobal.sel.get(key) === true
    const over = sel && budget + p.delCount > dupGlobal.limit
    if (sel && !over) budget += p.delCount
    if (dupGlobal.filter === 'manual' && p.manual !== true) continue
    if (dupGlobal.filter === 'clear' && p.manual === true) continue
    const keepFile = p.group.files.filter((x) => x.path === p.keep)[0] || {}
    const keepTag = dupBatchVariant(keepFile)
    const keepName = String(p.keep || '').split('/').pop()
    const tags = []
    p.group.files.forEach((f) => {
      const t = dupBatchVariant(f)
      if (t && tags.indexOf(t) < 0) tags.push(t)
    })
    const tagText = tags.slice(0, 2).join(' + ') + (tags.length > 2 ? ' +…' : '')
    const cloud = dupGlobal.scope === 'cloud' ? p.cloudCount : 0
    const open = dupGlobal.openKey === key
    const items = open
      ? p.group.files.map((ff) => ({
          path: ff.path,
          isKeep: ff.path === p.keep,
          tag: dupBatchVariant(ff),
          size: fmtDupSize(ff.size),
          reason: ff.path === p.keep ? '保留' : p.reasons[ff.path] || '建议删除',
        }))
      : []
    out.push({
      key,
      plan: p,
      sel,
      over,
      open,
      name: dupMediaName(p.group.files),
      delCount: p.delCount,
      tagText,
      keepName,
      keepTag,
      manual: p.manual,
      cloud,
      items,
    })
  }
  return out
})

export const dupGlobalSelectedItems = computed(() => {
  const out = []
  for (const p of dupGlobal.plans) {
    if (dupGlobal.sel.get(p.group.groupKey) !== true) continue
    p.dels.forEach((pp) => out.push({ path: pp, groupKey: p.group.groupKey }))
  }
  return out
})

export const dupGlobalValidateMsg = computed(() => {
  const items = dupGlobalSelectedItems.value
  const phrase = String(dupGlobal.phrase || '').trim()
  if (!items.length) return '没有勾选任何要删除的文件'
  if (items.length > dupGlobal.limit) return `本次选中 ${items.length} 条，超过单次上限（${dupGlobal.limit} 条），请减少勾选后再执行`
  if (!dupGlobal.scope) return '请先选择删除范围'
  if (phrase !== '确认删除') return '请输入「确认删除」'
  return ''
})

export async function openDupGlobalDialog() {
  const groups = dupGroups.value
  if (!groups.length) return
  dupGlobal.scope = null
  const plans = groups.map((g) => dupGlobalPlanFor(g))
  dupGlobal.plans = plans
  const sel = new Map()
  plans.forEach((p) => sel.set(p.group.groupKey, !p.manual))
  dupGlobal.sel = sel
  let cfg = null
  try {
    cfg = await api.getConfig()
  } catch (e) {
    cfg = null
  }
  dupGlobal.reverseOn = !!(cfg && cfg.success && cfg.data && cfg.data.strm_reverse_delete === true)
  dupGlobal.phrase = ''
  dupGlobal.hint = ''
  dupGlobal.resultLines = null
  dupGlobal.visible = true
}

export function closeDupGlobalDialog() {
  dupGlobal.visible = false
  dupGlobal.scope = null
}

export function dupGlobalSelectAll(v) {
  const sel = new Map()
  dupGlobal.plans.forEach((p) => sel.set(p.group.groupKey, !!v))
  dupGlobal.sel = sel
}

export function dupGlobalSelectClear() {
  const sel = new Map()
  dupGlobal.plans.forEach((p) => sel.set(p.group.groupKey, !p.manual))
  dupGlobal.sel = sel
}

export function dupGlobalTrimToLimit() {
  let budget = 0
  const sel = new Map(dupGlobal.sel)
  dupGlobal.plans.forEach((p) => {
    const key = p.group.groupKey
    if (sel.get(key) !== true) return
    if (budget + p.delCount > dupGlobal.limit) {
      sel.set(key, false)
      return
    }
    budget += p.delCount
  })
  dupGlobal.sel = sel
}

export function dupGlobalToggle(key, checked) {
  const sel = new Map(dupGlobal.sel)
  sel.set(key, !!checked)
  dupGlobal.sel = sel
}

export function dupGlobalExpand(key) {
  dupGlobal.openKey = dupGlobal.openKey === key ? null : key
}

export function dupGlobalSetKeep(path) {
  const plan = dupGlobal.plans.find((p) => p.group.files.some((f) => f.path === path))
  if (!plan) return
  plan.keep = path
  plan.dels = plan.group.files.filter((f) => f.path !== path).map((f) => f.path)
  plan.delCount = plan.dels.length
  plan.reasons = {}
  plan.dels.forEach((dp) => {
    plan.reasons[dp] = '已手动改为保留 ' + String(path).split('/').pop()
  })
  plan.manual = false
  dupGlobal.openKey = plan.group.groupKey
}

export function dupGlobalSetFilter(f) {
  dupGlobal.filter = f
}

export async function dupGlobalExecute() {
  if (dupGlobal.busy) return
  const items = dupGlobalSelectedItems.value
  if (!items.length || !dupGlobal.scope) return
  dupGlobal.busy = true
  dupGlobal.hint = ''
  try {
    const r = await api.dupExecute({ scope: dupGlobal.scope, items })
    if (!r || !r.success) {
      dupGlobal.hint = '批量处理失败：' + friendlyError(r, '请稍后重试')
      return
    }
    const sum = (r.data && r.data.summary) || {}
    const results = Array.isArray(r.data && r.data.results) ? r.data.results : []
    const failed = results.filter((x) => !x.ok)
    const donePaths = {}
    results.forEach((x) => {
      if (x.ok) donePaths[x.path] = true
    })
    if (dup.report && Array.isArray(dup.report.groups)) {
      const groups = dup.report.groups
        .map((g) => {
          const remain = g.files.filter((ff) => !donePaths[ff.path])
          return remain.length >= 2 ? { ...g, files: remain } : null
        })
        .filter(Boolean)
      setDupReport({ ...dup.report, groups })
    }
    const lines = [
      '成功 ' + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + ' 条（本地 ' + (sum.localDeleted || 0) + ' / 网盘 ' + (sum.cloudQueued || 0) + '）',
      '失败 ' + failed.length + ' 条',
    ]
    failed.slice(0, 5).forEach((x) => lines.push('· ' + dupBatchCodeText(x.code) + '：' + x.path))
    dupGlobal.resultLines = lines
    showToast('批量处理完成：成功 ' + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + ' / 失败 ' + failed.length, failed.length === 0)
    dupGlobal.plans = []
    dupGlobal.sel = new Map()
  } finally {
    dupGlobal.busy = false
  }
}

export { markDirty, fmtDupTime }
