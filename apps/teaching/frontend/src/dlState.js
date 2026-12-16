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
