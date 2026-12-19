import { reactive } from 'vue'
import { api } from '../api'
import { applyCounts } from './useUpload'
import { dup } from './useDup'

export const capsule = reactive({
  hidden: true,
  taskText: '',
  taskHidden: true,
  riskText: '',
  riskHidden: true,
})

/** 文件名太长时保留头尾（比如集数/扩展名），避免胶囊被撑长 */
function shortName(name, max = 22) {
  const s = String(name || '').trim()
  if (!s) return ''
  if (s.length <= max) return s
  const dot = s.lastIndexOf('.')
  const ext = dot > 0 && s.length - dot <= 6 ? s.slice(dot) : ''
  const keep = Math.max(6, max - ext.length - 1)
  return s.slice(0, keep) + '…' + ext
}

function strmTaskText(job) {
  if (!job || typeof job !== 'object') return ''
  const state = String(job.state || '')
  if (state === 'queued') return 'STRM 排队中'
  if (state !== 'running') return ''
  const total = Math.max(1, Number(job.mappingTotal) || 1)
  const idx = Math.max(1, Math.min(total, Number(job.mappingIndex) || 1))
  const phase = String(job.phase || 'scan')
  if (phase === 'write') {
    const pct = Math.round(((idx - 1) + 0.5) / total * 100)
    return `STRM 生成中 ${Math.min(100, Math.max(0, pct))}%`
  }
  if (phase === 'finalize') {
    const pct = Math.round(idx / total * 100)
    return `STRM 收尾中 ${Math.min(100, Math.max(0, pct))}%`
  }
  const dirsTotal = Number(job.dirsTotal) || 0
  const dirsScanned = Number(job.dirsScanned) || 0
  if (dirsTotal > 0) return `STRM 生成中 目录 ${dirsScanned}/${dirsTotal}`
  return dirsScanned > 0 ? `STRM 生成中 目录 ${dirsScanned}` : 'STRM 生成中…'
}

export async function updateStatusCapsule() {
  const [u, s] = await Promise.all([
    api.uploadStatus().catch(() => null),
    api.strmStatus().catch(() => null),
  ])

  const ud = u && u.success ? u.data : null
  const act = ud ? Number(ud.active) || 0 : 0
  const pend = ud ? Number(ud.pending) || 0 : 0
  applyCounts(act, pend)

  // 收集正在执行的任务，按「上传 → STRM → 查重」优先级展示第一个
  const tasks = []
  if (act + pend > 0 || (ud && ud.progress)) {
    const pg = ud && ud.progress && typeof ud.progress === 'object' ? ud.progress : null
    const name = pg ? shortName(pg.name) : ''
    const idx = pg ? Number(pg.index) || 0 : 0
    const total = pg ? Number(pg.total) || 0 : 0
    if (name) {
      tasks.push(`正在上传 ${name}${idx > 0 && total > 0 ? `（${idx}/${total}）` : ''}`)
    } else {
      tasks.push(act + pend > 0 ? `正在上传 ${act + pend} 个文件` : '正在上传…')
    }
  }
  if (s && s.success && s.data) {
    const text = strmTaskText(s.data.job)
    if (text) tasks.push(text)
  }
  if (dup.scanBusy) tasks.push('查重扫描中…')

  if (tasks.length) {
    capsule.taskText = tasks.length > 1 ? `${tasks[0]} 等 ${tasks.length} 项任务` : tasks[0]
    capsule.taskHidden = false
  } else {
    capsule.taskText = ''
    capsule.taskHidden = true
  }

  const rk = (ud && ud.risk) || null
  let riskShown = false
  if (rk && rk.limited) {
    const min = Math.max(1, Math.ceil((rk.remaining_ms || 0) / 60000))
    capsule.riskText = `风控暂停 ${min} 分钟`
    capsule.riskHidden = false
    riskShown = true
  } else {
    capsule.riskText = ''
    capsule.riskHidden = true
  }
  capsule.hidden = !tasks.length && !riskShown
}
