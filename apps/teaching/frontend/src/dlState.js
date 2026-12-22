/**
 * 下载状态统一定义 —— 发现页 / 广场页 / 详情页共用。
 *
 * 为什么单独抽出来
 * ----------------
 * 2026-12-12 之前发现页和广场页各写一套：
 *   · 广场页有 completed/paused/deleted/downloading 四态文字
 *   · 发现页只有「下载 / 已推送」，看不到「曾下载」
 *   · 而且广场页的 .pt-dl-btn 只挂了 dl-completed 等类，
 *     CSS 却写成 .dl-btn.dl-completed —— 类名对不上，样式全没生效，
 *     「↺ 曾下载」和「下载」按钮长得一模一样。
 *
 * 现在状态语义、文案、配色都从这里出，两边只负责排版。
 *
 * 数据来源：后端台账 downloads 表 → dl_state 字段
 *   pt_square.py::_mark_downloaded() 按番号归一化匹配后透传
 */

import { ref } from 'vue'

/**
 * 下载台账修订号：详情页弹层压在列表上时，列表不会触发 onActivated，
 * 推送下载成功后自增一次，活跃列表据此静默合并最新 dl_state。
 */
export const dlRevision = ref(0)
export function bumpDlRevision() {
  dlRevision.value += 1
}

/**
 * 状态 → 展示配置。
 *
 * icon   图标（发现页圆形按钮用）
 * label  文案（广场页文字按钮用）
 * tone   配色语义：'' 默认蓝 | 'ok' 绿 | 'warn' 黄 | 'muted' 灰 | 'busy' 蓝转圈
 * hint   鼠标悬停提示
 * canDownload 这个状态还允不允许点下载
 */
export const DL_STATES = {
  completed: {
    icon: '✓',
    label: '✅ 已下载',
    tone: 'ok',
    hint: '已下载完成，可另选版本洗版',
    canDownload: true,
  },
  paused: {
    icon: '⏸',
    label: '⏸ 已暂停',
    tone: 'warn',
    hint: '下过但没下完',
    canDownload: true,
  },
  deleted: {
    icon: '↺',
    label: '↺ 曾下载',
    tone: 'muted',
    hint: '下过又被删了，可以重新下载',
    canDownload: true,
  },
  downloading: {
    icon: '⏬',
    label: '⏬ 下载中',
    tone: 'busy',
    hint: '正在下载',
    canDownload: false,
  },
  busy: {
    icon: '',
    label: '⏳ 提交中…',
    tone: 'busy',
    hint: '请求提交中',
    canDownload: false,
  },
  done: {
    icon: '✓',
    label: '✅ 已提交',
    tone: 'ok',
    hint: '本次已推送，等待台账同步',
    canDownload: false,
  },
  nodl: {
    icon: '↓',
    label: '无磁力',
    tone: 'muted',
    hint: '这个番号没有磁力',
    canDownload: false,
  },
  '': {
    icon: '↓',
    label: '下载',
    tone: '',
    hint: '推送到下载器',
    canDownload: true,
  },
}

/**
 * 取状态配置，未知状态退化成默认「下载」。
 * @param {string} state 后端 dl_state 或前端临时态（busy/done/nodl）
 */
export function dlMeta(state) {
  return DL_STATES[state] ?? DL_STATES['']
}

/**
 * 是否禁用按钮。
 *
 * ⚠️ completed / paused / deleted 都**不禁用**：
 *    用户可能想换个版本洗版、或把删掉的重新下回来。
 *    只有「正在飞」「本次已提交」「没磁力」才禁用。
 */
export function dlDisabled(state) {
  return !dlMeta(state).canDownload
}

/* ---------------------------------------------------------------
 * 下载任务状态归一 / 进度 / 速度格式化（下载页与详情页共用）
 * --------------------------------------------------------------- */

/** 进行中状态集合（下载中 / 排队 / 推送中 / 暂停，同归「下载中」Tab） */
export const ACTIVE_STATES = ['downloading', 'queued', 'pushing', 'paused']

/**
 * 统一状态归一（filtered / counts / stateLabel / stateClass / 按钮判断共用）：
 * - finished 标记或 completed 状态 → 'completed'
 * - error → 'failed'（以前 error 不会进「失败」Tab，计数也漏掉）
 */
export function normalizeState(x) {
  const s = String(x?.state || '')
  if (s === 'deleted') return 'deleted'
  if (x?.finished || s === 'completed' || s === 'finished') return 'completed'
  if (s === 'error') return 'failed'
  return s
}

/** 进度百分比。未完成最高 99，避免四舍五入成 100% 的错觉。 */
export function pct(it) {
  const ns = normalizeState(it)
  if (ns === 'completed') return 100
  const p = Number(it?.last_progress ?? it?.progress ?? 0)
  if (!isFinite(p) || p <= 0) return 0
  const v = Math.floor(p * 100)
  return Math.min(v, ns === 'completed' ? 100 : 99)
}

/** 可暂停：下载中 / 排队 / 推送中 */
export function canPauseTask(it) {
  return ['downloading', 'queued', 'pushing'].includes(normalizeState(it))
}

/** 可继续：已暂停 */
export function canResumeTask(it) {
  return normalizeState(it) === 'paused'
}

/** 字节 → GB/MB（下载页卡片与详情页进度条同一口径） */
export function fmtSize(b) {
  if (!b) return '—'
  const gb = b / 1024 ** 3
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (b / 1024 ** 2).toFixed(0) + ' MB'
}

/** 实时速度（字节/秒 → 可读文本）。空值/非数字/≤0 当 0。 */
export function fmtSpeed(v) {
  const n = Number(v)
  if (!isFinite(n) || n <= 0) return '0 B/s'
  if (n < 1024) return Math.round(n) + ' B/s'
  const kb = n / 1024
  if (kb < 1024) return kb.toFixed(1) + ' KB/s'
  return (kb / 1024).toFixed(1) + ' MB/s'
}

/** 同一行里用的紧凑速度：3.4M/s、0B/s，完整可读版本仍走 fmtSpeed */
export function fmtSpeedShort(v) {
  return fmtSpeed(v)
    .replace(' KB/s', 'K/s')
    .replace(' MB/s', 'M/s')
    .replace(' B/s', 'B/s')
}
