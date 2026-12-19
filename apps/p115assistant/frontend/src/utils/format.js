export function fmtSize(n) {
  n = Number(n || 0)
  if (!Number.isFinite(n)) n = 0
  if (n < 1024) return n + ' B'
  const u = ['KB', 'MB', 'GB', 'TB']
  let i = -1
  do {
    n /= 1024
    i++
  } while (n >= 1024 && i < 3)
  return n.toFixed(1) + ' ' + u[i]
}

export function fmtMtime(m) {
  let n = Number(m)
  if (!n || isNaN(n)) return '—'
  if (n < 1e12) n *= 1000
  const d = new Date(n)
  return isNaN(d.getTime()) ? '—' : d.toLocaleString()
}

const CLIENT_TYPE_NAMES = {
  alipaymini: '支付宝小程序',
  wechatmini: '微信小程序',
  '115android': 'Android',
  '115ios': 'iOS',
  '115ipad': 'iPad',
  web: '网页',
  tv: 'TV',
}

export function clientTypeName(ct) {
  const k = String(ct || '').trim()
  if (!k) return ''
  return CLIENT_TYPE_NAMES[k] || k
}

export function clientTypeHint(name, raw) {
  return '登录所用客户端：' + name + (raw && raw !== name ? '（' + raw + '）' : '') +
    '。不同客户端在取链、下载链接等能力上可能不同；若遇到取链失败或播放异常，可在「登录 / 切换账号」里换一种客户端重新扫码。'
}

export function fmtRelativeTime(ts) {
  const t = Number(ts) || 0
  if (!t) return '—'
  const diff = Date.now() - t
  if (diff < 60e3) return '刚刚'
  if (diff < 3600e3) return Math.floor(diff / 60e3) + ' 分钟前'
  if (diff < 86400e3) return Math.floor(diff / 3600e3) + ' 小时前'
  const days = Math.floor(diff / 86400e3)
  if (days === 1) return '昨天'
  if (days < 7) return days + ' 天前'
  return new Date(t).toLocaleDateString()
}

export function fmtStrmDuration(job) {
  const start = Number(job && job.startedAt) || 0
  const end = Number(job && job.finishedAt) || 0
  if (!start || !end || end < start) return ''
  const sec = Math.max(1, Math.round((end - start) / 1000))
  if (sec < 60) return '用时 ' + sec + ' 秒'
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return '用时 ' + m + ' 分 ' + (s ? s + ' 秒' : '')
}

export function strmStateInfo(job) {
  if (!job) return { label: '—', cls: 'neutral' }
  switch (job.state) {
    case 'done':
      return Number(job.errors) > 0 ? { label: '完成（有错误）', cls: 'warn' } : { label: '成功', cls: 'ok' }
    case 'error':
      return { label: '失败', cls: 'danger' }
    case 'cancelled':
      return { label: '已中止', cls: 'warn' }
    case 'queued':
      return { label: '排队中', cls: 'info' }
    case 'running':
      return { label: '进行中', cls: 'info' }
    default:
      return { label: String(job.state || '未知'), cls: 'neutral' }
  }
}

export function fmtDupSize(n) {
  const v = Number(n) || 0
  if (v >= 1024 * 1024 * 1024) return fmtSize(v)
  if (v >= 1024 * 1024) return fmtSize(v)
  if (v >= 1024) return (v / 1024).toFixed(1) + ' KB'
  return v + ' B'
}

export function fmtDupWhen(ms) {
  const n = Number(ms) || 0
  if (!n) return '—'
  const d = new Date(n)
  if (isNaN(d.getTime())) return '—'
  const now = new Date()
  const pad = (v) => String(v).padStart(2, '0')
  const hm = pad(d.getHours()) + ':' + pad(d.getMinutes())
  const md = pad(d.getMonth() + 1) + '-' + pad(d.getDate())
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) return hm
  if (d.getFullYear() === now.getFullYear()) return md + ' ' + hm
  return d.getFullYear() + '-' + md + ' ' + hm
}

export function fmtDupTime(ms) {
  return fmtDupWhen(ms)
}

export const DUP_BATCH_STRATEGIES = [
  ['resolution', '按清晰度优先（保留最高）'],
  ['size', '按文件体积最大'],
  ['pathDepth', '按路径更浅 / 更规整'],
  ['mtime', '按加入时间最早'],
]

export function dupBatchVariant(file) {
  const v = String((file && file.variant) || '')
  if (v) return v
  const base = String((file && file.path) || '').split('/').pop().replace(/\.strm$/i, '')
  const m = /(2160p|1080p|720p|480p|4k|8k)/i.exec(base)
  const ext = (/\.([a-z0-9]{1,5})$/i.exec(base) || [])[1] || ''
  return [m ? m[1].toLowerCase() : '', ext.toLowerCase()].filter(Boolean).join('/')
}

export function dupBatchResScore(v) {
  const m = /(8k|4k|2160p|1080p|720p|480p)/i.exec(String(v || ''))
  const map = { '8k': 6, '4k': 5, '2160p': 4, '1080p': 3, '720p': 2, '480p': 1 }
  return m ? map[m[1].toLowerCase()] || 0 : 0
}

export function dupBatchDepth(p) {
  return String(p || '').split('/').filter(Boolean).length
}

export function dupBatchRecommend(group, strategy = 'resolution') {
  const files = (group && group.files) || []
  const scored = files.map((f) => ({
    file: f,
    res: dupBatchResScore(dupBatchVariant(f)),
    size: Number(f.size) || 0,
    depth: dupBatchDepth(f.path),
    mtime: Number(f.mtime) || 0,
  }))
  let best
  if (strategy === 'size') best = scored.slice().sort((a, b) => (b.size - a.size) || (b.res - a.res))[0]
  else if (strategy === 'pathDepth') best = scored.slice().sort((a, b) => (a.depth - b.depth) || (b.res - a.res))[0]
  else if (strategy === 'mtime') best = scored.slice().sort((a, b) => a.mtime - b.mtime)[0]
  else best = scored.slice().sort((a, b) => (b.res - a.res) || (b.size - a.size) || (a.depth - b.depth))[0]
  return { keep: best, scored }
}

export function dupBatchReason(best, row) {
  const parts = []
  if (row.res !== best.res) parts.push(dupBatchVariant(row.file) + (row.res < best.res ? ' 清晰度更低' : ' 清晰度更高'))
  else if (row.size < best.size) parts.push('体积更小')
  else if (row.depth > best.depth) parts.push('路径层级更深')
  else parts.push('不是最优先的版本')
  if (String(row.file.path).indexOf('.') >= 0 && /-[0-9]+\.strm$/i.test(String(row.file.path))) parts.push('疑似重复下载')
  return parts.join('；')
}

export function dupBatchCodeText(code) {
  const map = {
    invalid_path: '路径不合法',
    busy: '有任务在运行',
    blocked_history: '有历史删除记录',
    not_tracked: '不在查重目录',
    rejected: '被拦截',
    duplicate_item: '同一路径重复提交',
    not_regular_file: '不是普通文件',
    group_changed: '分组已变化，请重新扫描',
    file_changed: '文件状态已变化，请重新扫描',
    ledger_changed: '记录条目变化，请重新扫描',
  }
  return map[String(code || '')] || '失败'
}

export function dupLocallyDeleted(row) {
  return row?.ok === true || row?.localDeleted === true
}

export function dupMediaName(files) {
  const basename = (f) => String(f?.path || '').split(/[\\/]/).pop().replace(/\.strm$/i, '')
  const first = basename(files[0]) || '重复文件'
  return files.some((f) => basename(f) !== first) ? `${first} 等 ${files.length} 个` : first
}

export function dupDeleteCopy(enabled, hasCoords) {
  if (enabled === false) return '仅删除本地 1 个，网盘文件保留。'
  if (!hasCoords) return '仅删除本地 1 个；未记录网盘位置，网盘文件不动。'
  if (enabled === true) return '删除本地 1 个，网盘对应文件也会删除（可从 115 回收站找回）。'
  return '无法确认网盘是否保留，可能一并删除。'
}

export function dupCloudFeedback(cloud, reason) {
  if (cloud === 'pending') return '网盘处理中…'
  if (cloud === 'done') return reason || '网盘已删除'
  if (cloud === 'failed') return '本地已删除，网盘仍在' + (reason ? '：' + reason : '')
  if (cloud === 'unknown') return '网盘状态未知，请稍后刷新本页查看'
  if (cloud === 'skipped') return reason?.includes('未确认') ? reason : '未记录网盘位置，网盘文件不动'
  return ''
}

export function dupRenderableGroups(report) {
  return report?.schemaVersion === 2 && Array.isArray(report.groups)
    ? report.groups.filter((g) => g && typeof g.groupKey === 'string' && Array.isArray(g.files) && g.files.length >= 2)
    : []
}

export function dupRemoveFile(report, groupKey, path) {
  return {
    ...report,
    groups: report.groups.flatMap((g) => {
      if (g.groupKey !== groupKey) return [g]
      const files = g.files.filter((f) => f.path !== path)
      return files.length <= 1
        ? []
        : [{ ...g, files, totalBytes: files.reduce((sum, f) => sum + (Number(f.size) || 0), 0) }]
    }),
  }
}

export function dupGroupMetric(group) {
  return `${group.files.length} 个文件`
}

export function dupSuppressStateText(cloudDelete) {
  const s = String(cloudDelete || '')
  if (s === 'pending') return '网盘已排队'
  if (s === 'staged') return '网盘未处理'
  if (s === 'skipped') return '网盘未动'
  return ''
}

export function dupSuppressShortPath(p) {
  const s = String(p || '')
  return s.length <= 44 ? s : s.slice(0, 22) + '…' + s.slice(-21)
}

export function dupQueueStateText(state, reason) {
  const detail = String(reason || '')
  if (state === 'queued') return '排队中'
  if (state === 'deleting_local') return '正在删除本地'
  if (state === 'waiting_cloud') return '等待网盘删除…'
  if (state === 'done_both') return detail ? '完成（本地+网盘已删）· ' + detail : '完成（本地+网盘已删）'
  if (state === 'done_local') return detail ? '完成（仅删本地）· ' + detail : '完成（仅删本地）'
  if (state === 'failed') return detail ? '失败：' + detail : '失败'
  return detail ? '状态未知（' + detail + '）' : '状态未知'
}

export function validateDiskName(raw) {
  const v = String(raw == null ? '' : raw).trim()
  if (!v) return { ok: false, msg: '名称不能为空' }
  if (v === '.' || v === '..') return { ok: false, msg: '名称不能是 . 或 ..' }
  if (/[\\/:*?"<>|]/.test(v)) return { ok: false, msg: '名称不能包含 / \\ : * ? " < > |' }
  if (/[\u0000-\u001f]/.test(v)) return { ok: false, msg: '名称不能包含控制字符' }
  if (v.length > 200) return { ok: false, msg: '名称过长（最多 200 个字符）' }
  return { ok: true, value: v }
}
