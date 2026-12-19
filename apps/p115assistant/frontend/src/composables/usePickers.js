import { reactive, computed } from 'vue'
import { api } from '../api'

/* ---------- 本地目录选择器 ---------- */
export const srcPicker = reactive({
  visible: false,
  loading: false,
  emptyText: '加载中…',
  emptyVisible: false,
  tableVisible: false,
  items: [],
  base: '',
  relPath: '',
  stack: [],
  nameStack: [],
  crumb: '/',
  selText: '加载中…',
  confirmDisabled: true,
  upDisabled: true,
})

let srcOnConfirm = null
let srcLoadSeq = 0

export function closeSrcPicker() {
  srcPicker.visible = false
  srcOnConfirm = null
}

export async function openSrcPicker(onConfirm) {
  srcOnConfirm = onConfirm
  srcPicker.base = ''
  srcPicker.relPath = ''
  srcPicker.stack = []
  srcPicker.nameStack = []
  srcPicker.visible = true
  srcPicker.selText = '加载中…'
  srcPicker.crumb = '/'
  await loadSrcDirs('')
}

export async function loadSrcDirs(rel) {
  const seq = ++srcLoadSeq
  srcPicker.emptyText = '加载中…'
  srcPicker.emptyVisible = true
  srcPicker.tableVisible = false
  srcPicker.items = []
  const r = await api.browseLocal(rel)
  if (seq !== srcLoadSeq) return
  srcPicker.emptyVisible = false
  if (!r.success || !r.data) {
    srcPicker.emptyText = (r && r.message) || '加载失败'
    srcPicker.emptyVisible = true
    return
  }
  if (!srcPicker.base) srcPicker.base = r.data.base
  srcPicker.relPath = r.data.current || ''
  srcPicker.upDisabled = !srcPicker.stack.length
  const items = Array.isArray(r.data.items) ? r.data.items.filter((it) => it && typeof it === 'object') : []
  if (!items.length && srcPicker.stack.length) {
    srcPicker.emptyText = '此目录下没有子目录（可确认选择）'
    srcPicker.emptyVisible = true
    srcPicker.selText = '已选：' + (srcPicker.nameStack.length ? '/' + srcPicker.nameStack.join('/') : '/')
    srcPicker.confirmDisabled = false
    return
  }
  if (!items.length) {
    srcPicker.emptyText = '无可用目录'
    srcPicker.emptyVisible = true
    return
  }
  srcPicker.tableVisible = true
  srcPicker.items = items
  if (srcPicker.stack.length) {
    srcPicker.selText = '已选：' + (srcPicker.nameStack.length ? '/' + srcPicker.nameStack.join('/') : '/')
    srcPicker.confirmDisabled = false
  }
}

export function srcClick(it) {
  srcPicker.stack.push(srcPicker.relPath)
  srcPicker.nameStack.push(it.name)
  srcPicker.crumb = '/' + srcPicker.nameStack.join('/')
  srcPicker.selText = '已选：' + srcPicker.crumb
  srcPicker.confirmDisabled = false
  loadSrcDirs(it.path)
}

export function srcGoUp() {
  if (!srcPicker.stack.length) return
  srcPicker.relPath = srcPicker.stack.pop()
  srcPicker.nameStack.pop()
  srcPicker.crumb = srcPicker.nameStack.length ? '/' + srcPicker.nameStack.join('/') : '/'
  srcPicker.selText = '已选：' + srcPicker.crumb
  srcPicker.confirmDisabled = false
  loadSrcDirs(srcPicker.relPath)
}

export function srcConfirm() {
  const fullPath = srcPicker.base + (srcPicker.relPath ? '/' + srcPicker.relPath.replace(/\\/g, '/') : '')
  const cb = srcOnConfirm
  closeSrcPicker()
  if (cb) cb(fullPath)
}

/* ---------- 115 目录选择器 ---------- */
export const targetPicker = reactive({
  visible: false,
  emptyText: '加载中…',
  emptyVisible: false,
  tableVisible: false,
  items: [],
  cid: '0',
  cidStack: [],
  nameStack: [],
  crumb: '/',
  selText: '未选择目录（将传到网盘根目录）',
  confirmDisabled: true,
  upDisabled: true,
})

let targetOnConfirm = null
let targetLoadSeq = 0

export function closeTargetPicker() {
  targetPicker.visible = false
  targetOnConfirm = null
}

export async function openTargetPicker(onConfirm) {
  targetOnConfirm = onConfirm
  targetPicker.cid = '0'
  targetPicker.cidStack = []
  targetPicker.nameStack = []
  targetPicker.visible = true
  targetPicker.selText = '未选择目录（将传到网盘根目录）'
  targetPicker.crumb = '/'
  await loadTargetDirs('0')
}

export async function loadTargetDirs(cid) {
  const seq = ++targetLoadSeq
  targetPicker.emptyText = '加载中…'
  targetPicker.emptyVisible = true
  targetPicker.tableVisible = false
  targetPicker.items = []
  const r = await api.dirsOnly(cid)
  if (seq !== targetLoadSeq) return
  targetPicker.emptyVisible = false
  targetPicker.upDisabled = !targetPicker.cidStack.length
  if (!r.success || !r.data) {
    targetPicker.emptyText = (r && r.message) || '加载失败'
    targetPicker.emptyVisible = true
    return
  }
  const items = Array.isArray(r.data.items) ? r.data.items.filter((it) => it && typeof it === 'object') : []
  if (!items.length) {
    targetPicker.emptyText = '此目录下没有子目录'
    targetPicker.emptyVisible = true
    return
  }
  targetPicker.tableVisible = true
  targetPicker.items = items
}

export function targetDirClick(it) {
  targetPicker.cidStack.push(targetPicker.cid)
  targetPicker.nameStack.push(it.name)
  targetPicker.cid = String(it.cid)
  targetPicker.crumb = '/' + targetPicker.nameStack.join('/')
  targetPicker.selText = '已选：' + targetPicker.crumb
  targetPicker.confirmDisabled = false
  loadTargetDirs(targetPicker.cid)
}

export function targetGoUp() {
  if (!targetPicker.cidStack.length) return
  targetPicker.cid = targetPicker.cidStack.pop()
  targetPicker.nameStack.pop()
  targetPicker.crumb = targetPicker.nameStack.length ? '/' + targetPicker.nameStack.join('/') : '/'
  targetPicker.selText = '已选：' + targetPicker.crumb + '（可继续下钻）'
  targetPicker.confirmDisabled = false
  loadTargetDirs(targetPicker.cid)
}

export function targetConfirm() {
  const cb = targetOnConfirm
  const cid = targetPicker.cid
  const crumb = targetPicker.crumb || '/'
  closeTargetPicker()
  if (cb) cb(cid, crumb)
}
