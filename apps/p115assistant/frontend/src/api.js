import { reactive } from 'vue'
import { activeTab } from './composables/useAppState'
import { showToast } from './composables/useToast'

const API = '/app/p115assistant/action/'

export async function call(name, method = 'GET', body = null, signal) {
  const opt = { method, headers: { Accept: 'application/json' } }
  if (signal) opt.signal = signal
  if (body) {
    opt.headers['Content-Type'] = 'application/json'
    opt.body = JSON.stringify(body)
  }
  let resp
  try {
    resp = await fetch(API + name, opt)
  } catch (_e) {
    return { success: false, message: '网络请求失败（没连上）', __net: { status: 0, url: API + name } }
  }
  let json = { success: false }
  try {
    json = await resp.json()
  } catch (_e) {}
  if (!json || typeof json !== 'object') json = { success: false }
  json.__net = { status: resp.status, url: API + name }
  return json
}

export function refreshAuth() {
  /* 授权刷新由宿主选择器提供；独立页面忽略 */
}

export function friendlyError(r, fallback) {
  const m = r && r.message ? String(r.message) : ''
  return m || fallback || '操作失败，请稍后重试'
}

/** 所有后端 action 调用的集中封装（名字、参数、GET/POST 与原实现一致）。 */
export const api = {
  status: () => call('status'),
  getConfig: () => call('get_config'),
  saveConfig: (updates) => call('save_config', 'POST', updates),

  qrcode: (clientType) => call('qrcode?client_type=' + encodeURIComponent(clientType)),
  checkLogin: () => call('check_login'),
  logout: () => call('logout', 'POST', {}),
  testNotify: () => call('test_notify', 'POST', {}),

  diskList: (cid) => call('disk_list?cid=' + encodeURIComponent(cid)),
  dirsOnly: (cid) => call('dirs_only?cid=' + encodeURIComponent(cid)),
  browseLocal: (rel) => call(rel ? 'browse_local?path=' + encodeURIComponent(rel) : 'browse_local'),
  link: (pickcode) => call('link?pickcode=' + encodeURIComponent(pickcode)),
  diskMkdir: (payload) => call('disk_mkdir', 'POST', payload),
  diskRename: (payload) => call('disk_rename', 'POST', payload),
  diskDelete: (fileIds) => call('disk_delete', 'POST', { file_ids: fileIds }),

  uploadMappings: () => call('upload_mappings'),
  saveUploadMapping: (payload) => call('save_upload_mapping', 'POST', payload),
  deleteUploadMapping: (id) => call('delete_upload_mapping', 'POST', { id }),
  uploadStatus: () => call('upload_status'),
  uploadFailures: () => call('upload_failures'),
  retryUploadFailure: (filePath) => call('upload_failures_retry', 'POST', { filePath }),
  dismissUploadFailure: (filePath) => call('upload_failures_dismiss', 'POST', { filePath }),
  uploadSweep: () => call('upload_sweep', 'POST', {}),
  taskCancel: (kind) => call('task_cancel', 'POST', { kind }),
  watcherStatus: () => call('watcher_status'),

  checkinNow: () => call('checkin_now', 'POST', {}),
  checkinHistory: () => call('history?type=checkin&limit=100'),

  strmMappings: () => call('strm_mappings'),
  saveStrmMapping: (payload) => call('save_strm_mapping', 'POST', payload),
  deleteStrmMapping: (id) => call('delete_strm_mapping', 'POST', { id }),
  strmMappingStats: (id) => call('strm_mapping_stats?id=' + encodeURIComponent(id)),
  strmStatus: () => call('strm_status'),
  strmSync: () => call('strm_sync', 'POST', { mode: 'full', confirm_full: true }),
  strmJob: () => call('strm_job'),
  strmCancel: () => call('strm_cancel', 'POST', {}),
  strmOnce: (payload) => call('strm_once', 'POST', payload),
  strmDeleteStatus: () => call('strm_delete_status'),
  strmDeleteResolve: (action, paths) => call('strm_delete_resolve', 'POST', { action, paths }),
  strmReverseRetry: () => call('strm_reverse_retry', 'POST'),
  strmCleanupForce: () => call('strm_cleanup_force', 'POST', { force_cleanup: true }),
  strmStateCompare: () => call('strm_state_compare'),
  strmStateSwitch: () => call('strm_state_switch', 'POST', {}),
  strmStateRollback: () => call('strm_state_rollback', 'POST', {}),
  retransferJournal: () => call('retransfer_journal'),

  checkHotfix: () => call('check_hotfix'),
  applyHotfix: () => call('apply_hotfix', 'POST', {}),

  dupReport: () => call('dup_report'),
  dupScan: () => call('dup_scan', 'POST', { force: true }),
  dupClearPreview: () => call('dup_clear_preview'),
  dupClearHistory: () => call('dup_clear_history', 'POST', {}),
  dupOrphanPrune: () => call('dup_orphan_prune', 'POST', {}),
  dupSuppress: () => call('dup_suppress'),
  dupSuppressClear: () => call('dup_suppress_clear', 'POST', {}),
  dupSuppressRemove: (path) => call('dup_suppress_remove', 'POST', { path }),
  dupExecute: (payload, signal) => call('dup_execute', 'POST', payload, signal),
  dupCloudStatus: (paths, signal) => call('dup_cloud_status', 'POST', { paths }, signal),
  dupQueue: () => call('dup_queue'),

  logsList: (since, limit = 500) => call('logs_list?since=' + since + '&limit=' + limit),
  logsClear: () => call('logs_clear', 'POST', { from: '页面' }),
  recordsLog: (opts = {}) => {
    let q = 'records?scope=log&limit=2000'
    if (opts.source) q += '&source=' + encodeURIComponent(opts.source)
    if (opts.since) q += '&since=' + encodeURIComponent(opts.since)
    if (opts.before) q += '&before=' + encodeURIComponent(opts.before)
    return call(q)
  },
  recordsCount: () => call('records_count'),
  recordsClear: () => call('records_clear', 'POST', { scope: 'log' }),
}

/** 每个区块只保留一个错误条（与旧实现一致，放在底部固定层）。 */
export const errorBars = reactive({})

const HOST_TAB = {
  upload: 'upload',
  signin: 'signin',
  strm: 'settings',
  settings: 'settings',
  dup: 'dup',
}

export function showErrorBar(host, msg, retryKey) {
  const tab = HOST_TAB[host]
  if (!errorBars[host]) errorBars[host] = reactive({ visible: false, msg: '', retryKey: host })
  const bar = errorBars[host]
  if ((tab && tab !== activeTab.value)) {
    showToast(String(msg), false)
    return false
  }
  bar.visible = true
  bar.msg = String(msg)
  bar.retryKey = retryKey || host
  return true
}

export function hideErrorBar(host) {
  const bar = errorBars[host]
  if (bar) bar.visible = false
}

export function ensureErrorBar(host) {
  if (!errorBars[host]) errorBars[host] = reactive({ visible: false, msg: '', retryKey: host })
  return errorBars[host]
}

const retryFns = new Map()
export function registerRetry(key, fn) {
  retryFns.set(key, fn)
}
export async function retryErrorBar(key) {
  hideErrorBar(key)
  const fn = retryFns.get(key)
  if (fn) await fn()
}
