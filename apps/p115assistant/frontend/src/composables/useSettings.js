import { reactive, ref } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction, openPhraseDialog, showNotice } from './useDialog'
import { strmDelete } from './useStrmDelete'
import {
  dirtyAreas,
  saveAllBusy,
  markDirty,
  clearDirty,
  areaName,
  setAreaStatusText,
  isDirty,
} from './useDirty'
import { fieldHints, validateField } from './useValidation'
import {
  loadMappings,
  rollbackMappingDraft,
  commitMappingDraft,
  hasMappingDraft,
} from './useMappings'
import {
  strmBaseUrl,
  strmIncremental,
  strmAddSubtitles,
  saveStrmBase,
} from './useStrm'
import {
  signinEnabled,
  signinTimeRange,
  checkinNotify,
  saveSigninCfg,
} from './useSignin'
import { refreshWatchStatus } from './useUpload'

export const settingsForm = reactive({
  cfgEnabled: false,
  cfgFeishuEnabled: false,
  feishuWebhook: '',
  relayPort: '3667',
  feishuWebhookConfigured: false,
  upGenStrm: false,
  upDelSrc: false,
  upConflict: '',
  upRisk: '',
  rateLimit: '',
  uploadIncludeSidecars: true,
  mediaExtensions: '',
  sidecarExtensions: '',
  cleanupAfterHotfix: true,
  appVersion: 'v2.1.0',
  advExtResult: '',
  advExtColor: '',
  testNotifyBusy: false,
  cleanupBusy: false,
})

export const hotfixState = reactive({
  hasUpdate: false,
  version: '',
  changed: 0,
  statusText: '',
  statusVisible: false,
  btnDisabled: false,
  btnText: '检查功能更新',
  hideTimer: null,
  checked: false,
  currentVersion: '',
  remoteVersion: '',
  relation: '',
  notes: [],
  versionsBetween: [],
  notesUrl: '',
})

/** 更新内容弹层数据（与教材管理同款展示组件）。 */
export const hotfixNotesState = reactive({
  open: false,
  versions: [],
  fromVersion: '',
  toVersion: '',
  mode: 'drawer',
  versionsBetween: [],
  notesUrl: '',
})

const WHATSNEW_KEY = 'p115.notes.whatsnew.v1'

function normalizeNotesList(raw) {
  if (!Array.isArray(raw)) return []
  return raw.filter((x) => x && typeof x === 'object' && typeof x.version === 'string' && x.version.trim())
}

let cfgSnapshot = {}

export function normDirPath(v) {
  return String(v || '').trim().replace(/\\/g, '/').replace(/\/+$/, '')
}

export function dirsOverlap(a, b) {
  const x = normDirPath(a)
  const y = normDirPath(b)
  if (!x || !y) return ''
  if (x === y) return '两者是同一个目录 ' + x
  if (y.startsWith(x + '/')) return '输出目录位于本地目录内：' + y
  if (x.startsWith(y + '/')) return '本地目录位于输出目录内：' + x
  return ''
}

export async function uploadDeleteSourceOverlap() {
  const [ru, rs] = await Promise.all([api.uploadMappings(), api.strmMappings()])
  const ups = ((ru && ru.success && ru.data && ru.data.mappings) || [])
    .filter((m) => m && m.enabled !== false && m.source)
    .map((m) => m.source)
  const outs = ((rs && rs.success && rs.data && rs.data.mappings) || [])
    .filter((m) => m && m.enabled !== false && m.target_dir)
    .map((m) => m.target_dir)
  for (const s of ups) {
    for (const t of outs) {
      const ov = dirsOverlap(s, t)
      if (ov) return { source: s, target: t, overlap: ov }
    }
  }
  return null
}

export async function loadSettings() {
  const r = await api.getConfig()
  if (!r.success || !r.data) return
  const d = r.data
  const ver = d.function_version || d.version || '1.0.0'
  settingsForm.appVersion = d.build_label || ('v' + ver + (d.build_commit ? ' · ' + d.build_commit : ''))
  await loadAppSettings(d)
}

export async function loadAppSettings(d) {
  if (!d) {
    const r = await api.getConfig()
    if (!r.success || !r.data) return
    d = r.data
  }
  cfgSnapshot = d || {}
  settingsForm.cfgEnabled = d.enabled === true || d.enabled === 'true'
  settingsForm.cfgFeishuEnabled = d.feishu_enabled === true || d.feishu_enabled === 'true'
  settingsForm.upGenStrm = d.upload_generate_strm === true || d.upload_generate_strm === 'true'
  settingsForm.upDelSrc = d.upload_delete_source === true || d.upload_delete_source === 'true'
  settingsForm.upConflict = String(d.upload_conflict_policy == null ? '' : d.upload_conflict_policy)
  settingsForm.upRisk = String(d.upload_risk_profile == null ? '' : d.upload_risk_profile)
  settingsForm.rateLimit = String(d.rate_limit_profile == null ? '' : d.rate_limit_profile)
  signinEnabled.value = d.checkin_enabled === true || d.checkin_enabled === 'true'
  checkinNotify.value = d.checkin_notify === true || d.checkin_notify === 'true'
  signinTimeRange.value = d.checkin_time_range || '06:00-09:00'
  settingsForm.relayPort = String(d.relay_port || 3667)
  settingsForm.cleanupAfterHotfix = !d || d.cleanup_after_hotfix !== false
}

export async function loadExtensions() {
  const r = await api.getConfig()
  if (!r.success || !r.data) return
  const d = r.data
  settingsForm.uploadIncludeSidecars = d.upload_include_sidecars !== false
  settingsForm.mediaExtensions = d.upload_media_extensions || ''
  settingsForm.sidecarExtensions = d.upload_sidecar_extensions || ''
}

export async function saveRunCfg(opts) {
  const portMsg = validateField('relayPortInput', settingsForm.relayPort)
  if (portMsg) {
    showErrorBar('settings', portMsg, 'settings')
    return { ok: false, reason: portMsg }
  }
  const updates = {
    enabled: settingsForm.cfgEnabled === true,
    relay_port: String(settingsForm.relayPort || '').trim(),
  }
  const r = await api.saveConfig(updates)
  if (r.success) {
    clearDirty('settings', opts && opts.silent)
    hideErrorBar('settings')
    return { ok: true }
  }
  showErrorBar('settings', '保存失败：' + friendlyError(r), 'settings')
  setAreaStatusText('settings', '保存失败：' + friendlyError(r), 'var(--danger, #e5484d)')
  return { ok: false, reason: '保存失败：' + friendlyError(r) }
}

export async function saveNotifyCfg(opts) {
  const hookMsg = validateField('feishuWebhook', settingsForm.feishuWebhook)
  if (hookMsg) {
    showErrorBar('settings', hookMsg, 'settings')
    return { ok: false, reason: hookMsg }
  }
  const updates = {
    feishu_enabled: settingsForm.cfgFeishuEnabled === true,
    checkin_notify: checkinNotify.value === true,
  }
  const hook = String(settingsForm.feishuWebhook || '').trim()
  if (hook) updates.feishu_webhook = hook
  const r = await api.saveConfig(updates)
  if (r.success) {
    clearDirty('notify', opts && opts.silent)
    settingsForm.feishuWebhook = ''
    hideErrorBar('settings')
    return { ok: true }
  }
  showErrorBar('settings', '保存失败：' + friendlyError(r), 'settings')
  setAreaStatusText('notify', '保存失败：' + friendlyError(r), 'var(--danger, #e5484d)')
  return { ok: false, reason: '保存失败：' + friendlyError(r) }
}

export async function saveAppCfg(opts) {
  const a = await saveRunCfg(opts)
  if (!a.ok) return a
  return saveNotifyCfg(opts)
}

export async function saveUploadCfg(opts) {
  try {
    if (hasMappingDraft.value) {
      const cr = await commitMappingDraft()
      if (!cr.ok) {
        rollbackMappingDraft()
        showErrorBar('upload', cr.reason, 'upload')
        setAreaStatusText('upload', cr.reason, 'var(--danger)')
        return { ok: false, reason: cr.reason }
      }
      await loadMappings()
      refreshWatchStatus()
    }
  } catch (err) {
    rollbackMappingDraft()
    const msg = '保存配对失败：' + (err && err.message ? err.message : err)
    showErrorBar('upload', msg, 'upload')
    return { ok: false, reason: msg }
  }
  const e1 = validateField('mediaExtensions', settingsForm.mediaExtensions)
  const e2 = validateField('sidecarExtensions', settingsForm.sidecarExtensions)
  if (e1 || e2) {
    const msg = '请先修正表单：' + (e1 || e2)
    showErrorBar('upload', msg, 'upload')
    return { ok: false, reason: msg }
  }
  const updates = {
    upload_include_sidecars: settingsForm.uploadIncludeSidecars === true,
    upload_conflict_policy: settingsForm.upConflict,
    upload_risk_profile: settingsForm.upRisk,
    rate_limit_profile: settingsForm.rateLimit,
    upload_media_extensions: String(settingsForm.mediaExtensions || '').trim(),
    upload_sidecar_extensions: String(settingsForm.sidecarExtensions || '').trim(),
  }
  if (updates.upload_conflict_policy === 'reupload' && cfgSnapshot.strm_reverse_delete === true) {
    console.warn('[STRM] 重传覆盖与联动删网盘同时开启：两者可同开；联动删网盘会直接删网盘，程序自己删的会跳过')
  }
  const r = await api.saveConfig(updates)
  if (r.success) {
    cfgSnapshot.upload_conflict_policy = updates.upload_conflict_policy
    clearDirty('upload', opts && opts.silent)
    hideErrorBar('upload')
    return { ok: true }
  }
  showErrorBar('upload', '保存失败：' + friendlyError(r), 'upload')
  return { ok: false, reason: '保存失败：' + friendlyError(r) }
}

export async function saveStrmCfg(opts) {
  const urlMsg = validateField('strmBaseUrl', strmBaseUrl.value)
  if (urlMsg) {
    showErrorBar('strm', urlMsg, 'strmSave')
    return { ok: false, reason: urlMsg }
  }
  const reverseEnabled = strmDelete.status?.enabled === true
  const autoDeleteEnabled = !!(strmDelete.status?.auto_delete && strmDelete.status.auto_delete.enabled === true)
  const updates = {
    strm_base_url: String(strmBaseUrl.value || '').trim(),
    strm_incremental: strmIncremental.value === true,
    strm_copy_sidecar: strmAddSubtitles.value === true,
    upload_generate_strm: settingsForm.upGenStrm === true,
    upload_delete_source: settingsForm.upDelSrc === true,
    strm_reverse_delete: reverseEnabled,
    strm_auto_delete: autoDeleteEnabled,
  }
  if (updates.upload_delete_source) {
    const hit = await uploadDeleteSourceOverlap()
    if (hit) {
      await showNotice(
        `本地目录：${hit.source}\n输出目录：${hit.target}\n重叠部分：${hit.overlap}\n\n` +
          '为什么不让：这样字幕/刮削会「下载 → 上传 → 删本地 → 再下载」形成死循环。\n' +
          '怎么改：把输出目录改到本地目录之外，或关闭「上传后删除本地文件」。',
        '不能这样设置：两个目录重叠'
      )
      return { ok: false, reason: '上传后删除本地文件与 STRM 输出目录重叠，已阻止保存' }
    }
  }
  const r = await api.saveConfig(updates)
  if (r.success) {
    cfgSnapshot.strm_base_url = updates.strm_base_url
    cfgSnapshot.strm_incremental = updates.strm_incremental
    cfgSnapshot.strm_copy_sidecar = updates.strm_copy_sidecar
    cfgSnapshot.upload_delete_source = updates.upload_delete_source
    cfgSnapshot.upload_generate_strm = updates.upload_generate_strm
    cfgSnapshot.strm_reverse_delete = updates.strm_reverse_delete
    cfgSnapshot.strm_auto_delete = updates.strm_auto_delete
    clearDirty('strm', opts && opts.silent)
    await saveStrmBase()
    hideErrorBar('strm')
    return { ok: true }
  }
  showErrorBar('strm', '保存失败：' + friendlyError(r), 'strmSave')
  return { ok: false, reason: '保存失败：' + friendlyError(r) }
}

export async function saveAllCfg() {
  if (saveAllBusy.value) return
  const areas = ['settings', 'notify', 'upload', 'strm', 'signin'].filter((a) => dirtyAreas.value.includes(a))
  if (!areas.length) {
    showToast('没有需要保存的更改', true)
    return
  }
  saveAllBusy.value = true
  const ok = []
  const fail = []
  const fns = {
    settings: () => saveRunCfg({ silent: true }),
    notify: () => saveNotifyCfg({ silent: true }),
    upload: () => saveUploadCfg({ silent: true }),
    strm: () => saveStrmCfg({ silent: true }),
    signin: () => saveSigninCfg({ silent: true }),
  }
  try {
    for (const area of areas) {
      let res = null
      try {
        res = await fns[area]()
      } catch (e) {
        res = { ok: false, reason: e && e.message ? e.message : '请求失败' }
      }
      if (res && res.ok === true) {
        ok.push(area)
        clearDirty(area, true)
      } else {
        fail.push({ area, reason: (res && res.reason) || '未知原因' })
      }
    }
  } finally {
    saveAllBusy.value = false
  }
  if (!fail.length) {
    showToast('已保存 ' + ok.length + ' 处更改', true)
    return
  }
  const detail = fail.map((f) => (areaName(f.area) || f.area) + '：' + f.reason).join('；')
  showToast('保存完成：成功 ' + ok.length + ' 处，失败 ' + fail.length + ' 处', false)
  showErrorBar('settings', '保存失败 — ' + detail)
}

export async function restoreDefaultExtensions() {
  const defaults = {
    upload_media_extensions: '.mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.flv,.m2ts,.tp,.f4v',
    upload_sidecar_extensions: '.nfo,.jpg,.jpeg,.png,.webp,.srt,.ass,.ssa,.sup',
  }
  const r = await api.saveConfig(defaults)
  if (r.success) {
    settingsForm.mediaExtensions = defaults.upload_media_extensions
    settingsForm.sidecarExtensions = defaults.upload_sidecar_extensions
    settingsForm.advExtResult = '已恢复默认'
    settingsForm.advExtColor = 'var(--ok,#3fb950)'
  } else {
    settingsForm.advExtResult = r.message || '恢复失败'
    settingsForm.advExtColor = 'var(--danger)'
  }
}

export async function testNotify() {
  if (settingsForm.testNotifyBusy) return
  settingsForm.testNotifyBusy = true
  const r = await api.testNotify()
  settingsForm.testNotifyBusy = false
  if (r && r.success) showToast(r.message || '测试通知已发送', true)
  else showToast((r && r.message) || '发送失败，请检查飞书配置', false)
}

export async function toggleCleanupAfterHotfix(checked) {
  const on = checked === true
  if (settingsForm.cleanupBusy) return
  settingsForm.cleanupBusy = true
  const r = await api.saveConfig({ cleanup_after_hotfix: on })
  settingsForm.cleanupBusy = false
  if (!r.success) {
    await showNotice('原因：' + (r.message || '服务器没有返回具体原因'), '保存失败')
    settingsForm.cleanupAfterHotfix = !on
    return
  }
  cfgSnapshot.cleanup_after_hotfix = on
  settingsForm.cleanupAfterHotfix = !cfgSnapshot || cfgSnapshot.cleanup_after_hotfix !== false
}

export async function hotfixMiniClick() {
  if (hotfixState.hasUpdate) return hotfixMiniApply()
  return hotfixMiniCheck()
}

export async function hotfixMiniCheck(opts = {}) {
  const quiet = !!(opts && opts.quiet)
  hotfixState.btnDisabled = true
  if (!quiet) {
    hotfixState.statusVisible = true
    hotfixState.statusText = '检查中…'
  }
  const r = await api.checkHotfix()
  const d = (r && r.data) || {}
  if (!r.success) {
    if (!quiet) hotfixState.statusText = (r.message || '检查失败') + '（可稍后重试）'
    hotfixState.btnDisabled = false
    return false
  }
  hotfixState.hasUpdate = !!d.has_update
  hotfixState.version = String(d.remote_version || d.version || '')
  hotfixState.changed = Array.isArray(d.changed) ? d.changed.length : 0
  hotfixState.notes = normalizeNotesList(d.notes)
  hotfixState.notesUrl = String(d.notes_url || '')
  hotfixState.versionsBetween = Array.isArray(d.versions_between) ? d.versions_between.map(String) : []
  hotfixState.currentVersion = String(d.current_version || '')
  hotfixState.remoteVersion = String(d.remote_version || d.version || '')
  hotfixState.relation = String(d.relation || '')
  hotfixState.checked = true
  hotfixState.btnDisabled = false
  if (quiet) return true
  if (!hotfixState.hasUpdate) {
    const older = d.relation === 'older'
    hotfixState.statusText = (older ? '清单版本低于当前版本（v' : '功能已是最新（v') + (hotfixState.version || '?') + '）'
    hotfixState.btnText = '检查功能更新'
    clearTimeout(hotfixState.hideTimer)
    hotfixState.hideTimer = setTimeout(() => {
      if (!hotfixState.hasUpdate) hotfixState.statusVisible = false
    }, 4000)
    return true
  }
  hotfixState.statusText = '发现新版本 v' + hotfixState.version + '（' + hotfixState.changed + ' 个文件）· 可查看更新内容'
  hotfixState.btnText = '应用功能更新'
  return true
}

/** 查看更新内容：没检查过先静默检查一次；有新版本看跨版本说明，已是最新看当前版本说明。 */
export async function openHotfixNotes() {
  if (!hotfixState.checked) {
    const okCheck = await hotfixMiniCheck({ quiet: true })
    if (!okCheck) {
      hotfixState.statusVisible = true
      hotfixState.statusText = '检查更新失败，暂时无法查看更新内容'
      return
    }
  }
  const hasUpdate = hotfixState.hasUpdate
  hotfixNotesState.mode = hasUpdate ? 'drawer' : 'current'
  hotfixNotesState.versions = hotfixState.notes.slice()
  hotfixNotesState.fromVersion = hasUpdate ? hotfixState.currentVersion : ''
  hotfixNotesState.toVersion = hasUpdate
    ? hotfixState.remoteVersion
    : (hotfixState.currentVersion || String(settingsForm.appVersion || '').replace(/^v/, '').split(' ')[0])
  hotfixNotesState.versionsBetween = hotfixState.versionsBetween.slice()
  hotfixNotesState.notesUrl = hotfixState.notesUrl || ''
  hotfixNotesState.open = true
}

/** 更新并重启后，用本地标记在下一次打开应用时展示「本次更新内容」。 */
export async function showPendingWhatsNew() {
  try {
    const raw = localStorage.getItem(WHATSNEW_KEY)
    if (!raw) return
    const data = JSON.parse(raw)
    if (!data || !data.version) {
      localStorage.removeItem(WHATSNEW_KEY)
      return
    }
    const notes = normalizeNotesList(data.notes)
    if (!notes.length) {
      localStorage.removeItem(WHATSNEW_KEY)
      return
    }
    const r = await api.getConfig()
    const d = (r && r.data) || {}
    const cur = String(d.function_version || d.version || '')
    if (cur && String(data.version) !== cur) return
    localStorage.removeItem(WHATSNEW_KEY)
    hotfixNotesState.mode = 'whatsnew'
    hotfixNotesState.versions = notes
    hotfixNotesState.fromVersion = String(data.fromVersion || '')
    hotfixNotesState.toVersion = String(data.version || '')
    hotfixNotesState.versionsBetween = Array.isArray(data.versionsBetween) ? data.versionsBetween.map(String) : []
    hotfixNotesState.notesUrl = String(data.notesUrl || '')
    hotfixNotesState.open = true
  } catch {
    /* 本地标记损坏时忽略 */
  }
}

export async function hotfixMiniApply() {
  const ver = hotfixState.version || ''
  const files = Number(hotfixState.changed) || 0
  const okGo = await openPhraseDialog({
    title: '应用功能更新' + (ver ? ' · v' + ver : ''),
    desc:
      '将下载并替换运行时代码' + (ver ? '，更新到 v' + ver : '') +
      (files ? '（' + files + ' 个文件）' : '') + '。\n' +
      '完成后会重启应用：重启期间应用会短暂不可用（大约十几秒），' +
      '正在跑的同步/上传任务会被打断，未完成的会在重启后继续或重来。\n' +
      '重启完成后，文件监听与自动检查会按设置自动恢复。',
    okText: '更新并重启',
  })
  if (!okGo) return
  hotfixState.btnDisabled = true
  hotfixState.statusText = '正在下载并应用，完成后自动重启…'
  const r = await api.applyHotfix()
  const dres = (r && r.data) || {}
  const msg = dres.message || r.message || '完成'
  hotfixState.statusText = msg
  if (r.success) {
    const nlist = normalizeNotesList(dres.notes).length ? normalizeNotesList(dres.notes) : hotfixState.notes
    if (nlist.length) {
      try {
        localStorage.setItem(WHATSNEW_KEY, JSON.stringify({
          version: String(dres.version || ver || ''),
          fromVersion: String(dres.current_version || hotfixState.currentVersion || ''),
          notes: nlist,
          versionsBetween: Array.isArray(dres.versions_between) ? dres.versions_between : hotfixState.versionsBetween,
          notesUrl: String(dres.notes_url || hotfixState.notesUrl || ''),
        }))
      } catch {
        /* localStorage 不可用时忽略 */
      }
    }
  }
  if (r.success && dres.restarting) {
    setTimeout(() => location.reload(), 12000)
    return
  }
  hotfixState.btnDisabled = false
}

export { isDirty, markDirty }