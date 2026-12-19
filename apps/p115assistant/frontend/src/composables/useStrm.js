import { reactive, ref, computed } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction, showNotice } from './useDialog'
import { openSrcPicker, openTargetPicker } from './usePickers'
import { fmtRelativeTime, fmtStrmDuration, strmStateInfo } from '../utils/format'

export const strmCards = ref([])
export const strmBaseUrl = ref('')
export const strmIncremental = ref(false)
export const strmAddSubtitles = ref(false)
export const strmRelayHint = ref('')
export const strmOutboundHint = ref('')
export const strmHelp = computed(() => (strmCards.value.length ? `${strmCards.value.length} 个配对` : ''))

export const strmOnce = reactive({
  visible: false,
  source_cid: '',
  source_name: '',
  target_dir: '',
  resultText: '',
  resultColor: '',
  running: false,
})

export const strmJob = reactive({
  visible: false,
  job: null,
  queue: 0,
  jobText: '等待任务…',
  pct: 0,
  cancelBusy: false,
  resultText: '',
  resultColor: '',
  overviewExpanded: false,
  overview: {
    visible: false,
    timeText: '—',
    timeTitle: '',
    duration: '',
    resultLabel: '—',
    resultCls: 'neutral',
    errors: 0,
    added: 0,
    updated: 0,
    removed: 0,
    skipped: 0,
  },
})

let keySeq = 0
function nextKey() {
  keySeq += 1
  return 'strm-' + keySeq
}

export async function loadStrmMappings() {
  const r = await api.strmMappings()
  const mappings = r.success && r.data && Array.isArray(r.data.mappings) ? r.data.mappings : []
  strmCards.value = mappings.map((m) => ({ ...m, _key: m._key || nextKey() }))
  await saveStrmBase()
  const rc = await api.strmStatus()
  if (rc.success && rc.data) {
    const d = rc.data
    strmIncremental.value = d.incremental !== false
    applyOverview(d.job)
    const rc2 = await api.getConfig()
    if (rc2.success && rc2.data) {
      const cfg = rc2.data
      const v = cfg.strm_copy_sidecar ?? cfg.strm_add_subtitles
      strmAddSubtitles.value = v !== false
    }
  }
  return r
}

export async function saveStrmBase() {
  const rc = await api.strmStatus()
  if (!rc.success || !rc.data) return
  const d = rc.data
  strmBaseUrl.value = d.manual_base_url || d.base_url || ''
  strmRelayHint.value = `实际地址：${d.base_url || '未确定'}（播放代理端口 ${d.relay_port}）`
  const manual = d.manual_base_url || ''
  strmOutboundHint.value = manual
    ? '外网播放：地址要能在外面打开，路由器也得放行这个端口。'
    : '外网播放：填一个在外面能打开的地址，路由器要放行这个端口。'
  applyOverview(d.job)
}

export async function saveStrmCard(m) {
  const r = await api.saveStrmMapping({
    id: m.id || '',
    name: m.name || '未命名配对',
    source_cid: m.source_cid || '',
    source_name: m.source_name || '',
    target_dir: m.target_dir || '',
    enabled: m.enabled !== false,
  })
  if (r.success && !m.id && r.data && r.data.id) {
    m.id = r.data.id
  }
  strmJob.resultText = r.success ? (r.message || '已保存') : (r.message || '保存失败')
  strmJob.resultColor = r.success === true ? 'var(--ok)' : r.success === false ? 'var(--danger)' : ''
  showToast(strmJob.resultText, r.success)
}

export async function addStrmCard() {
  const name = 'STRM 配对 ' + (strmCards.value.length + 1)
  strmCards.value.push({
    _key: nextKey(),
    id: '',
    name,
    source_cid: '',
    source_name: '',
    target_dir: '',
    enabled: true,
  })
}

export async function removeStrmCard(m) {
  let records = 0
  if (m.id) {
    try {
      const st = await api.strmMappingStats(m.id)
      records = Number(st && st.success && st.data && st.data.records) || 0
    } catch (e) {
      records = 0
    }
  }
  const ok = await confirmAction({
    title: '移除 STRM 配对',
    desc:
      '将移除 STRM 配对「' + (m.name || '') + '」。\n' +
      '只删这条配置：本地 STRM、网盘文件都不会被删除。\n' +
      (records > 0
        ? '该名下已有 ' + records + ' 条记录。移除后这些记录会失去归属（文件仍在，但不再被这条配对管理），' +
          '以后可能显示为「无主记录」。\n'
        : '该名下还没有记录\n') +
      '能恢复：重新添加同样的配对即可（已有的 STRM 会按新配对继续同步）。',
    okText: '移除配对',
  })
  if (!ok) return
  if (m.id) await api.deleteStrmMapping(m.id)
  strmCards.value = strmCards.value.filter((x) => x._key !== m._key)
}

export function pickStrmSource(m) {
  openTargetPicker((cid, crumb) => {
    m.source_cid = cid
    m.source_name = crumb
    saveStrmCard(m)
  })
}

export function pickStrmTarget(m) {
  openSrcPicker((fullPath) => {
    m.target_dir = fullPath
    saveStrmCard(m)
  })
}

/* ---------- 临时生成一次 ---------- */
export function toggleOnceCard() {
  strmOnce.visible = !strmOnce.visible
}

export function pickOnce(field) {
  if (field === 'src115') {
    openTargetPicker((cid, crumb) => {
      strmOnce.source_cid = cid
      strmOnce.source_name = crumb
    })
  } else {
    openSrcPicker((fullPath) => {
      strmOnce.target_dir = fullPath
    })
  }
}

export const onceReady = computed(
  () => !!(strmOnce.source_cid && strmOnce.target_dir) && !strmOnce.running
)

export async function runStrmOnce() {
  const s = strmOnce
  if (!s.source_cid || !s.target_dir) {
    await showNotice('生成一次需要两个目录：115 上的源目录、本地输出目录。\n缺哪个就点哪个「选择」。', '还差目录没选')
    return
  }
  const okOnce = await confirmAction({
    title: '生成一次 STRM',
    desc:
      `源目录：${s.source_name || s.source_cid}\n输出目录：${s.target_dir}\n\n` +
      '只会跑这一次，不保存成配对。已有 STRM 会被更新，不会删除任何东西。',
    okText: '开始生成',
  })
  if (!okOnce) return
  s.running = true
  s.resultText = '生成中…（大目录可能较慢，请勿关闭页面）'
  s.resultColor = ''
  const r = await api.strmOnce({
    source_cid: s.source_cid,
    source_name: s.source_name,
    target_dir: s.target_dir,
  })
  s.running = false
  const onceErrors = Number(r && r.data && r.data.errors) || 0
  const onceOk = r.success === true && onceErrors === 0
  s.resultText = r.message || (onceOk ? '生成完成' : '生成失败')
  s.resultColor = onceOk === true ? 'var(--ok)' : onceOk === false ? 'var(--danger)' : ''
  showToast(s.resultText, onceOk)
  if (onceOk) hideErrorBar('strm')
  else showErrorBar('strm', r.message || '生成失败', 'strmOnce')
}

/* ---------- 同步概览 ---------- */
function applyOverview(job) {
  const ov = strmJob.overview
  if (!job) {
    ov.visible = false
    return
  }
  ov.visible = true
  const ts = Number(job.finishedAt || job.startedAt || 0)
  ov.timeText = ts ? fmtRelativeTime(ts) : '—'
  ov.timeTitle = ts ? new Date(ts).toLocaleString() : ''
  ov.duration = fmtStrmDuration(job)
  const info = strmStateInfo(job)
  ov.resultLabel = info.label
  ov.resultCls = info.cls
  ov.errors = Number(job.errors) || 0
  ov.added = Number(job.added) || 0
  ov.updated = Number(job.updated) || 0
  ov.removed = Number(job.removed) || 0
  ov.skipped = Number(job.skipped) || 0
}

export function toggleStrmOverview() {
  strmJob.overviewExpanded = !strmJob.overviewExpanded
}

export function strmJobSummary(job) {
  if (!job) return '暂无 STRM 任务'
  if (job.state === 'cancelled') return 'STRM 生成已取消'
  if (job.state === 'error') return job.message || 'STRM 生成失败'
  const parts = [`新增 ${job.added || 0}`, `更新 ${job.updated || 0}`, `删除 ${job.removed || 0}`, `跳过 ${job.skipped || 0}`]
  if (Number(job.errors) > 0) parts.push(`错误 ${job.errors}`)
  if (job.message) return `${job.message}；${parts.join(' / ')}`
  return `生成完成：${parts.join(' / ')}`
}

function strmJobTerminal(state) {
  return state === 'done' || state === 'error' || state === 'cancelled'
}

export function renderStrmJob(job, queue) {
  strmJob.visible = true
  strmJob.job = job
  strmJob.queue = Number(queue) || 0
  let label = '等待任务…'
  let pct = 0
  if (job && job.state === 'queued') {
    label = `排队中（前面还有 ${Math.max(0, Number(queue) || 0)} 个任务）`
  } else if (job && job.state === 'running') {
    const total = Math.max(1, Number(job.mappingTotal) || 1)
    const idx = Math.max(1, Math.min(total, Number(job.mappingIndex) || 1))
    const mp = `第 ${idx}/${total} 个配对`
    if (job.phase === 'write') {
      label = `写入中：新增 ${job.added || 0} / 更新 ${job.updated || 0} / 删除 ${job.removed || 0} / 跳过 ${job.skipped || 0}（${mp}）`
      pct = ((idx - 1) + 0.5) / total * 100
    } else if (job.phase === 'finalize') {
      label = `收尾中：新增 ${job.added || 0} / 更新 ${job.updated || 0} / 删除 ${job.removed || 0} / 跳过 ${job.skipped || 0}（${mp}）`
      pct = (idx / total) * 100
    } else {
      const name = job.mappingName ? ` ${job.mappingName}` : ''
      const dt = Number(job.dirsTotal) || 0
      const dirTxt = dt > 0 ? `${job.dirsScanned || 0}/${dt}` : `${job.dirsScanned || 0}`
      label = `生成 STRM（全部）中：目录 ${dirTxt}，媒体 ${job.filesFound || 0} 个（${mp}${name}）`
      pct = ((idx - 1) + 0.1) / total * 100
    }
  } else if (job) {
    if (job.state === 'done' || job.state === 'error' || job.state === 'cancelled') {
      label = strmJobSummary(job)
    } else {
      label = job.message ? `任务结束：${job.message}` : `任务结束：${job.state || '未知状态'}`
    }
    pct = 100
  }
  strmJob.jobText = label
  strmJob.pct = Math.min(100, Math.max(0, pct))
  if (job && strmJobTerminal(job.state)) applyOverview(job)
}

let strmJobTimer = null
let strmJobId = null

export function stopStrmJobPoll(hideCard) {
  if (strmJobTimer) {
    clearInterval(strmJobTimer)
    strmJobTimer = null
  }
  if (hideCard) strmJob.visible = false
}

export async function resumeStrmJob() {
  try {
    const r = await api.strmJob()
    if (!r || !r.success) return
    const d = r.data || {}
    const job = d.job || null
    if (!job) return
    strmJobId = job.id || strmJobId
    if (!strmJobTerminal(job.state) && !strmJobTimer) {
      strmJobTimer = setInterval(pollStrmJob, 1000)
    }
    try {
      renderStrmJob(job, Number(d.queue) || 0)
    } catch (err) {}
    if (strmJobTimer) pollStrmJob()
  } catch (err) {}
}

function finishStrmJob(job) {
  stopStrmJobPoll(true)
  strmJobId = null
  strmJob.resultText = strmJobSummary(job)
  const ok = job.state === 'done' && !(Number(job.errors) > 0)
  strmJob.resultColor = ok ? 'var(--ok)' : 'var(--danger)'
  showToast(strmJob.resultText, ok)
  loadStrmMappings()
}

export async function pollStrmJob() {
  if (!strmJobTimer) return
  const r = await api.strmJob()
  if (!strmJobTimer) return
  if (!r.success) {
    strmJob.jobText = r.message || '读取任务进度失败，重试中…'
    return
  }
  const d = r.data || {}
  const job = d.job || null
  const queue = Number(d.queue) || 0
  if (job && strmJobId && job.id !== strmJobId && job.state === 'running') {
    renderStrmJob({ state: 'queued' }, Math.max(1, queue + 1))
    return
  }
  renderStrmJob(job, queue)
  if (job && strmJobTerminal(job.state) && (!strmJobId || job.id === strmJobId)) finishStrmJob(job)
}

export async function cancelStrmJob() {
  const ok = await confirmAction({
    title: '中止 STRM 生成',
    desc:
      '正在处理的生成任务会尽快停下。\n' +
      '已生成的文件都保留，不会删除任何东西。\n' +
      '能恢复：重新生成即可继续。',
    okText: '中止生成',
  })
  if (!ok) return
  if (strmJob.cancelBusy) return
  strmJob.cancelBusy = true
  const r = await api.strmCancel()
  strmJob.cancelBusy = false
  if (r && r.message) strmJob.jobText = r.message
}

export async function runStrmSync() {
  stopStrmJobPoll(true)
  strmJob.resultText = '正在提交生成任务…'
  strmJob.resultColor = ''
  const r = await api.strmSync()
  if (!r.success) {
    strmJob.resultText = r.message || '生成失败'
    strmJob.resultColor = 'var(--danger)'
    showErrorBar('strm', '生成失败：' + friendlyError(r), 'strmSync')
    showToast(strmJob.resultText, false)
    return
  }
  hideErrorBar('strm')
  const d = r.data || {}
  if (!d.queued) {
    strmJob.resultText = r.message || '生成完成'
    strmJob.resultColor = 'var(--ok)'
    showToast(strmJob.resultText, true)
    loadStrmMappings()
    return
  }
  strmJobId = d.job_id || null
  renderStrmJob({ state: 'queued' }, Math.max(0, (Number(d.queue) || 0) - 1))
  strmJob.resultText = '已提交，后台正在生成…'
  strmJob.resultColor = ''
  strmJobTimer = setInterval(pollStrmJob, 1000)
  pollStrmJob()
}

/* 保留旧接口调用（原页面在 STRM 页加载时调用这两个只读接口） */
export async function loadRetransfer() {
  try {
    const r = await api.retransferJournal()
    return r && r.success && r.data ? r.data.entries : []
  } catch (e) {
    return []
  }
}

export async function loadProjectionCompare() {
  try {
    const r = await api.strmStateCompare()
    return r && r.success && r.data ? r.data : null
  } catch (e) {
    return null
  }
}

export async function refreshStrmPage() {
  try {
    await loadStrmMappings()
  } catch (e) {}
  try {
    await loadProjectionCompare()
  } catch (e) {}
  try {
    await loadRetransfer()
  } catch (e) {}
  showToast('已刷新', true)
}
