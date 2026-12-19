import { reactive, ref, computed, nextTick } from 'vue'
import { api } from '../api'
import { showToast } from './useToast'
import { confirmAction } from './useDialog'

const SRC_NAME = {
  SYSTEM: '系统',
  UPLOAD: '上传',
  STRM: 'STRM',
  LINK: '取链',
  CONFIG: '配置',
  WATCH: '监听',
  CHECKIN: '签到',
  DUP: '查重',
  SYNC: '同步',
  RISK: '风控',
}
const OP_SOURCES = { CONFIG: 1, LINK: 1, CHECKIN: 1, DUP: 1 }
const SRC_SEGMENTS = ['SYSTEM', 'UPLOAD', 'STRM', 'SYNC', 'WATCH', 'LINK', 'CHECKIN', 'DUP', 'RISK', 'CONFIG']

export const logs = reactive({
  items: [],
  lastId: 0,
  live: true,
  level: 'all',
  source: 'all',
  kind: 'all',
  q: '',
  searchInput: '',
  auto: true,
  loading: false,
  serverTotal: 0,
  degraded: false,
})

export const logSegments = {
  kind: [
    { v: 'all', label: '全部' },
    { v: 'run', label: '运行' },
    { v: 'op', label: '操作' },
  ],
  level: [
    { v: 'all', label: '全部' },
    { v: 'info', label: 'INFO' },
    { v: 'warn', label: 'WARN' },
    { v: 'error', label: 'ERROR' },
    { v: 'debug', label: 'DEBUG' },
  ],
  source: [
    { v: 'all', label: '全部' },
    ...SRC_SEGMENTS.map((s) => ({ v: s, label: SRC_NAME[s] || s })),
  ],
}

function kindOf(source) {
  return OP_SOURCES[String(source || '').toUpperCase()] ? 'op' : 'run'
}

function srcName(s) {
  s = String(s || 'SYSTEM').toUpperCase()
  return SRC_NAME[s] || s
}

function fmtTime(ms) {
  const d = new Date(ms)
  const p = (n) => String(n).padStart(2, '0')
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds())
}

export const filteredLogs = computed(() => {
  const n = logs.q.trim().toLowerCase()
  return logs.items.filter((e) => {
    const lv = String(e.level || '').toLowerCase()
    if (logs.level === 'all') {
      if (lv === 'debug') return false
    } else if (lv !== logs.level) return false
    if (logs.source !== 'all' && e.source !== logs.source) return false
    if (logs.kind !== 'all' && kindOf(e.source) !== logs.kind) return false
    if (n && String(e.message || '').toLowerCase().indexOf(n) < 0) return false
    return true
  })
})

export const logOverview = computed(() => {
  const baseItems = logs.items.filter((e) => String((e && e.level) || '').toLowerCase() !== 'debug')
  let cRun = 0
  let cOp = 0
  let cWarn = 0
  for (const it of baseItems) {
    const lvx = String(it.level || '').toLowerCase()
    if (kindOf(it.source) === 'op') cOp++
    else cRun++
    if (lvx === 'warn' || lvx === 'error') cWarn++
  }
  return {
    total: Math.max(logs.serverTotal, baseItems.length),
    run: cRun,
    op: cOp,
    warn: cWarn,
  }
})

export const logFiltering = computed(() => {
  return !!logs.q.trim() || logs.level !== 'all' || logs.source !== 'all'
})

export function logRowView(e) {
  const lv = String(e.level || 'info').toLowerCase()
  const message = String(e.message || '')
  const reasonSuffix = e.reason_code && message.indexOf('reason_code') < 0
    ? '（reason_code=' + e.reason_code + '）'
    : ''
  return {
    id: e.id,
    time: fmtTime(e.time),
    lvClass: 'lv-' + lv,
    lvText: String(e.level || 'INFO').toUpperCase(),
    srcName: srcName(e.source),
    srcTitle: e.source || 'SYSTEM',
    kind: kindOf(e.source),
    message: message + reasonSuffix,
  }
}

let loading = false
let timer = null
let bodyElRef = null

export function setLogBodyEl(el) {
  bodyElRef = el
}

function scrollToBottom() {
  nextTick(() => {
    if (bodyElRef) bodyElRef.scrollTop = bodyElRef.scrollHeight
  })
}

export async function fetchLogs(initial) {
  if (loading) return
  loading = true
  logs.loading = true
  const since = initial ? 0 : logs.lastId
  try {
    const r = await api.logsList(since, 500)
    loading = false
    logs.loading = false
    if (!r || !r.success || !r.data) return
    const d = r.data
    if (typeof d.total === 'number') logs.serverTotal = d.total
    if (d.degraded) logs.degraded = true
    if (typeof d.latestId === 'number' && d.latestId < logs.lastId) {
      logs.lastId = 0
      logs.items = []
      return fetchLogs(true)
    }
    const list = d.items || []
    if (initial) logs.items = list.slice()
    else if (list.length) logs.items = logs.items.concat(list)
    if (logs.items.length > 1500) logs.items = logs.items.slice(-1500)
    if (list.length) logs.lastId = Math.max(logs.lastId, list[list.length - 1].id)
    else if (!logs.lastId && typeof d.latestId === 'number') logs.lastId = d.latestId
    if (logs.auto && logs.live) scrollToBottom()
  } catch (e) {
    loading = false
    logs.loading = false
  }
}

export function startLogPoll() {
  if (timer) clearInterval(timer)
  timer = setInterval(() => {
    if (logs.live) fetchLogs(false)
  }, 2000)
}

export function stopLogPoll() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

export function setLogSearch(value) {
  logs.searchInput = value
  clearTimeout(setLogSearch._t)
  setLogSearch._t = setTimeout(() => {
    logs.q = value
  }, 150)
}

export function clearLogSearch() {
  logs.searchInput = ''
  logs.q = ''
}

export function toggleLogAuto() {
  logs.auto = !logs.auto
  if (logs.auto) {
    if (logs.live) scrollToBottom()
  }
}

export function onLogBodyScroll(el) {
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 32
  logs.auto = atBottom
}

export function toggleLogLive() {
  logs.live = !logs.live
  if (logs.live) fetchLogs(false)
}

export function resetLogFilters() {
  logs.q = ''
  logs.searchInput = ''
  logs.level = 'all'
  logs.source = 'all'
  logs.kind = 'all'
}

export function exportLogs() {
  const text = filteredLogs.value
    .map((e) => new Date(e.time).toISOString() + ' [' + String(e.level || '').toUpperCase() + '] [' + e.source + '] ' + e.message)
    .join('\n')
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  a.download = 'p115-logs-' + new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-') + '.log'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 2000)
}

export async function clearLogs() {
  const ok = await confirmAction({
    title: '清空日志',
    desc: '清空内存缓冲与 logs/app.log 当前内容；历史 .legacy 文件不会被删除，且不可恢复。',
    okText: '清空',
  })
  if (!ok) return
  const r = await api.logsClear()
  if (r && r.success) {
    logs.items = []
    logs.lastId = 0
    showToast('日志已清空，审计记录已写入', true)
  }
}

/** 旧日志页（隐藏）的 records 拉取：保留接口调用等价性 */
let legacyRecordsTimer = null
export function startLegacyRecordsFetch() {
  if (legacyRecordsTimer) return
  api.recordsLog({})
  legacyRecordsTimer = setInterval(() => {
    if (document.hidden) return
    api.recordsLog({})
  }, 4000)
}
export function stopLegacyRecordsFetch() {
  if (legacyRecordsTimer) {
    clearInterval(legacyRecordsTimer)
    legacyRecordsTimer = null
  }
}
