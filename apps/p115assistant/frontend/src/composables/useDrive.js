import { reactive, ref } from 'vue'
import { api } from '../api'
import { showToast } from './useToast'
import { fmtMtime, fmtSize } from '../utils/format'
import { setPhraseDialogPreview, phraseDialog } from './useDialog'
import { qrAuthExpired } from './useAuth'

export const drive = reactive({
  cid: '0',
  stack: [],
  nameStack: [],
  crumbExpanded: false,
  loading: false,
  tableVisible: false,
  items: [],
  emptyVisible: false,
  emptyTitle: '',
  emptyDesc: '',
  emptyError: false,
})

export const linkResult = reactive({
  visible: false,
  pickcode: '',
  name: '取链结果',
  value: '',
})

let driveLoadSeq = 0
export function crumbSegments() {
  const segs = [{ id: '0', name: '根目录' }]
  if (drive.nameStack.length) {
    for (let i = 0; i < drive.nameStack.length; i += 1) {
      const id = i === drive.nameStack.length - 1 ? drive.cid : drive.stack[i + 1]
      segs.push({ id, name: drive.nameStack[i] })
    }
  } else if (drive.cid !== '0') {
    segs.push({ id: drive.cid, name: '当前目录' })
  }
  return segs
}

export function gotoCrumb(idx) {
  const segs = crumbSegments()
  const seg = segs[idx]
  if (!seg) return
  if (idx === segs.length - 1 && String(seg.id) === String(drive.cid)) return
  drive.crumbExpanded = false
  if (idx === 0) {
    drive.cid = '0'
    drive.stack = []
    drive.nameStack = []
  } else {
    const k = idx - 1
    drive.nameStack = drive.nameStack.slice(0, k + 1)
    drive.stack = drive.stack.slice(0, k)
    drive.cid = String(seg.id)
  }
  refreshDrive()
}

export function expandCrumb() {
  drive.crumbExpanded = true
}

export async function refreshDrive() {
  const seq = ++driveLoadSeq
  closeLinkResult()
  drive.loading = true
  const r = await api.diskList(drive.cid)
  if (seq !== driveLoadSeq) return
  drive.loading = false
  drive.items = []
  if (!r.success || !r.data || !Array.isArray(r.data.items)) {
    drive.tableVisible = false
    drive.emptyVisible = true
    drive.emptyTitle = '加载失败'
    drive.emptyDesc = r.message || '加载失败'
    drive.emptyError = true
    const msg = String(r.message || '')
    if (/(重新扫码|重新登录|登录超时|登录状态已失效|授权已失效|Cookie 已失效|未登录)/.test(msg)) {
      qrAuthExpired.value = true
    }
    return
  }
  if (qrAuthExpired.value) qrAuthExpired.value = false
  if (!r.data.items.length) {
    drive.tableVisible = false
    drive.emptyVisible = true
    drive.emptyTitle = '空目录'
    drive.emptyDesc = '当前目录没有可显示的内容'
    drive.emptyError = false
    return
  }
  drive.emptyVisible = false
  drive.emptyError = false
  drive.tableVisible = true
  drive.items = r.data.items.filter((it) => it && typeof it === 'object')
}

export function enterDir(id, name) {
  drive.stack.push(drive.cid)
  drive.nameStack.push(String(name ?? id))
  drive.cid = id
  refreshDrive()
}

export function goUp() {
  if (drive.stack.length) {
    drive.cid = drive.stack.pop()
    drive.nameStack.pop()
    refreshDrive()
  }
}

export function closeLinkResult() {
  linkResult.visible = false
  linkResult.pickcode = ''
  linkResult.value = ''
}

export async function fetchLink(pc, name) {
  if (linkResult.visible && linkResult.pickcode === pc) {
    closeLinkResult()
    return
  }
  closeLinkResult()
  linkResult.visible = true
  linkResult.pickcode = pc
  linkResult.name = name ? '取链：' + name : '取链结果'
  linkResult.value = '获取中…'
  const r = await api.link(pc)
  if (!linkResult.visible || linkResult.pickcode !== pc) return
  if (r.success && r.data && (r.data.redirect_url || r.data.url)) {
    linkResult.value = r.data.redirect_url || r.data.url
  } else {
    linkResult.value = r.message || '获取失败'
    showToast(r.message || '获取链接失败')
  }
}

export function copyLinkResult(inputEl) {
  const val = (inputEl && inputEl.value) || linkResult.value || ''
  if (!val) return
  const done = () => showToast('链接已复制')
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(val).then(done).catch(() => {
      if (inputEl) {
        inputEl.focus()
        inputEl.select()
      }
      try {
        document.execCommand('copy')
        done()
      } catch (e) {}
    })
  } else if (inputEl) {
    inputEl.focus()
    inputEl.select()
    try {
      document.execCommand('copy')
      done()
    } catch (e) {}
  }
}

export function renameFileRow(fileId, oldName, openNameDialog) {
  return openNameDialog({
    title: '重命名',
    desc: '原名称：' + (oldName || ''),
    label: '新名称',
    value: oldName || '',
    okText: '改名',
  }).then(async (name) => {
    if (name == null) return
    if (name === oldName) {
      showToast('新名称与原名称一样，未做修改')
      return
    }
    const r = await api.diskRename({ file_id: fileId, name })
    showToast(r.message || (r.success ? '已重命名' : '重命名失败'), r.success)
    if (r.success) refreshDrive()
  })
}

export async function mkdirFlow(openNameDialog) {
  const name = await openNameDialog({
    title: '新建文件夹',
    desc: '在当前位置新建一个文件夹',
    label: '文件夹名称',
    okText: '创建',
  })
  if (name == null) return
  const r = await api.diskMkdir({ cid: drive.cid, name })
  showToast(r.message || (r.success ? '已新建文件夹' : '新建失败'), r.success)
  if (r.success) refreshDrive()
}

export async function loadDirPreview(dirId) {
  setPhraseDialogPreview('loading', null)
  let r
  try {
    r = await api.diskList(dirId)
  } catch (e) {
    r = { success: false, message: (e && e.message) || '网络异常' }
  }
  if (!phraseDialog.visible) return
  if (!r || !r.success || !r.data || !Array.isArray(r.data.items)) {
    setPhraseDialogPreview('error', { error: (r && r.message) || '未知错误' })
    return
  }
  const items = r.data.items || []
  const dirs = items.filter((i) => i && i.is_dir)
  const files = items.filter((i) => i && !i.is_dir)
  const bytes = files.reduce((sum, i) => sum + (Number(i.size) || 0), 0)
  const LIMIT = 15
  const shown = items.slice(0, LIMIT)
  const sizeText = dirs.length
    ? '直属文件 ' + fmtSize(bytes) + '（不含子目录）'
    : '共 ' + fmtSize(bytes)
  setPhraseDialogPreview('ok', {
    total: items.length,
    fileCount: files.length,
    dirCount: dirs.length,
    sizeText,
    rows: shown.map((i) => ({
      isDir: !!i.is_dir,
      name: i.name || '',
      size: i.is_dir ? '' : fmtSize(i.size),
    })),
    more: items.length > shown.length ? items.length - shown.length : 0,
    dirWarn: dirs.length,
    isEmpty: items.length === 0,
  })
}

export async function deleteItem(id, name, isDir, openPhraseDialog) {
  const kind = isDir ? '文件夹' : '文件'
  const shown = name || id
  const desc = isDir
    ? '删除网盘文件夹「' + shown + '」：该文件夹本身、它下面的所有子文件夹和所有文件都会被删除，' +
      '不是只删空目录。\n' +
      '能恢复：这些内容都会进 115 回收站，可从回收站找回（应用里没有撤销按钮）。\n' +
      '另外，本地对应的 STRM 记录会一起失效，不会残留指向已删除文件的记录。'
    : '删除网盘文件「' + shown + '」：只删这一个文件，不动同目录的其它文件。\n' +
      '能恢复：文件会进 115 回收站，可从回收站找回（应用里没有撤销按钮）。\n' +
      '另外，本地对应的 STRM 记录会一起失效，不会残留指向已删除文件的记录。'
  const dlg = openPhraseDialog({
    title: '删除' + kind + ' · ' + shown,
    desc,
    okText: '确认删除',
  })
  if (isDir) loadDirPreview(id)
  const confirmed = await dlg
  if (!confirmed) return
  const r = await api.diskDelete([id])
  showToast(r.message || (r.success ? '已删除' : '删除失败'), r.success)
  refreshDrive()
}

export { fmtMtime, fmtSize }
