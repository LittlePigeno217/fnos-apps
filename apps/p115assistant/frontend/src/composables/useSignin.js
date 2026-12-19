import { reactive, ref } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { clearDirty, markDirty } from './useDirty'
import { fieldHints, validateField } from './useValidation'

export const signin = reactive({
  todayText: '—',
  todayCls: 'neutral',
  range: '06:00-09:00',
  lastAt: '—',
  lastResultText: '—',
  lastResultCls: 'neutral',
  history: [],
  historyVisible: true,
  autoHint: '',
  cfgOpen: false,
  savedAt: '',
  saving: false,
  checking: false,
})

export const signinEnabled = ref(false)
export const signinTimeRange = ref('06:00-09:00')
export const checkinNotify = ref(false)

function pad(n) {
  return String(n).padStart(2, '0')
}

function fmtTs(ts) {
  const d = new Date(ts)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export async function checkinNow() {
  if (signin.checking) return
  signin.checking = true
  try {
    const r = await api.checkinNow()
    showToast(r.message || (r.success ? '签到完成' : '签到失败'), r.success)
  } finally {
    signin.checking = false
    refreshSigninStatus()
  }
}

export async function refreshSigninStatus() {
  const r = await api.checkinHistory()
  const all = r && r.success && r.data && Array.isArray(r.data.items) ? r.data.items : []
  const items = all
    .filter((it) => it && typeof it === 'object' && it.type === 'checkin')
    .map((it) => ({
      ts: Number(it.ts) || 0,
      ok: it.ok !== false,
      skipped: !!it.skipped,
      detail: it.detail || it.title || '每日签到',
    }))
    .filter((it) => it.ts > 0)
    .sort((a, b) => b.ts - a.ts)
  const now = new Date()
  const isToday = (ts) => {
    const d = new Date(ts)
    return d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()
  }
  const today = items.find((it) => it.ok && isToday(it.ts))
  const last = items[0]
  signin.todayText = today ? '已签到' : '未签到'
  signin.todayCls = today ? 'ok' : 'neutral'
  signin.lastAt = last ? fmtTs(last.ts) : '—'
  if (last) {
    signin.lastResultText = last.ok ? (last.skipped ? '已跳过' : '成功') : '失败'
    signin.lastResultCls = last.ok ? (last.skipped ? 'warn' : 'ok') : 'danger'
  } else {
    signin.lastResultText = '—'
    signin.lastResultCls = 'neutral'
  }
  const top = items.slice(0, 5)
  signin.history = top.map((it) => ({
    ts: fmtTs(it.ts),
    detail: it.detail,
    cls: it.ok ? (it.skipped ? 'warn' : 'ok') : 'danger',
    label: it.ok ? (it.skipped ? '已跳过' : '成功') : '失败',
  }))
  signin.historyVisible = top.length > 0
}

export async function refreshSigninRange() {
  const r = await api.getConfig()
  if (!r.success) return
  const d = r.data || {}
  const range = d.checkin_time_range
  if (range) signin.range = range
  signin.autoHint = d.checkin_enabled ? '' : '每日自动签到已关闭（定时不执行）；手动签到仍可用'
}

export function toggleSigninCfg() {
  signin.cfgOpen = !signin.cfgOpen
}

export async function saveSigninCfg(opts) {
  const range = String(signinTimeRange.value || '').trim()
  const rangeMsg = validateField('checkinTimeRange', range)
  if (rangeMsg || !/^\d{2}:\d{2}-\d{2}:\d{2}$/.test(range)) {
    const m = rangeMsg || '签到时段格式应为 HH:MM-HH:MM'
    fieldHints.checkinTimeRange = m
    showErrorBar('signin', m, 'signin')
    return { ok: false, reason: m }
  }
  const updates = {
    checkin_enabled: signinEnabled.value === true,
    checkin_time_range: range,
  }
  const r = await api.saveConfig(updates)
  if (r.success) {
    clearDirty('signin', opts && opts.silent)
    refreshSigninRange()
    hideErrorBar('signin')
    if (!(opts && opts.silent)) {
      const d = new Date()
      signin.savedAt = '已保存 ' + pad(d.getHours()) + ':' + pad(d.getMinutes())
    }
    return { ok: true }
  }
  showErrorBar('signin', '保存失败：' + friendlyError(r), 'signin')
  return { ok: false, reason: '保存失败：' + friendlyError(r) }
}
