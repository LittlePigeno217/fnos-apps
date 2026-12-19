import { reactive, ref, nextTick } from 'vue'

/* ---------- 确认 / 提示弹窗（可带口令与目录预览） ---------- */
export const phraseDialog = reactive({
  visible: false,
  title: '确认操作',
  desc: '',
  needPhrase: false,
  phrase: '',
  okText: '确认',
  hideCancel: false,
  input: '',
  hint: '',
  previewState: 'none', // none | loading | ok | error
  preview: null,
  disabled: true,
})

let phraseResolve = null
let cancelInputWait = null

export function setPhraseDialogPreview(state, preview) {
  phraseDialog.previewState = state || 'none'
  phraseDialog.preview = preview || null
  syncPhraseState()
}

export function syncPhraseState() {
  if (!phraseDialog.visible) return
  if (!phraseDialog.needPhrase) {
    phraseDialog.disabled = phraseDialog.previewState === 'loading' || phraseDialog.previewState === 'error'
    phraseDialog.hint = ''
    return
  }
  const got = String(phraseDialog.input || '').trim()
  const matched = got === phraseDialog.phrase
  const previewBlocked = phraseDialog.previewState === 'loading' || phraseDialog.previewState === 'error'
  phraseDialog.disabled = !matched || previewBlocked
  if (!got || matched) {
    phraseDialog.hint = ''
  } else {
    phraseDialog.hint = '口令不匹配：需输入「' + phraseDialog.phrase + '」'
  }
}

export function openPhraseDialog(opts) {
  if (phraseResolve) {
    const prev = phraseResolve
    phraseResolve = null
    prev(false)
  }
  phraseDialog.title = opts.title || '确认操作'
  phraseDialog.desc = opts.desc || ''
  phraseDialog.needPhrase = !!opts.phrase
  phraseDialog.phrase = opts.phrase ? String(opts.phrase) : ''
  phraseDialog.okText = opts.okText || '确认'
  phraseDialog.hideCancel = opts.hideCancel === true
  phraseDialog.input = ''
  phraseDialog.hint = ''
  phraseDialog.previewState = 'none'
  phraseDialog.preview = null
  phraseDialog.visible = true
  syncPhraseState()
  return new Promise((resolve) => {
    phraseResolve = resolve
  })
}

export function closePhraseDialog(ok) {
  phraseDialog.visible = false
  phraseDialog.previewState = 'none'
  phraseDialog.preview = null
  phraseDialog.disabled = false
  const r = phraseResolve
  phraseResolve = null
  if (r) r(!!ok)
}

export function submitPhraseDialog() {
  if (!phraseDialog.visible) return
  if (phraseDialog.previewState === 'loading' || phraseDialog.previewState === 'error') {
    phraseDialog.hint = phraseDialog.previewState === 'loading'
      ? '目录内容还在加载，请稍候'
      : '目录内容加载失败，已禁止删除'
    return
  }
  if (phraseDialog.needPhrase) {
    const got = String(phraseDialog.input || '').trim()
    if (got !== phraseDialog.phrase) {
      phraseDialog.hint = '口令不匹配，请按提示重新输入'
      focusEl('uiDialogInput')
      return
    }
  }
  closePhraseDialog(true)
}

export function confirmAction(opts) {
  const o = opts && typeof opts === 'object' ? opts : { desc: String(opts || '') }
  return openPhraseDialog({
    title: o.title || '确认操作',
    desc: o.desc || '',
    okText: o.okText || '确认',
  })
}

export function confirmDanger(msg, phrase) {
  return openPhraseDialog({
    title: '确认操作',
    desc: msg + '\n请输入「' + phrase + '」。',
    phrase,
    okText: '确定',
  })
}

export function showNotice(msg, title, okText) {
  return openPhraseDialog({
    title: title || '提示',
    desc: String(msg == null ? '' : msg),
    okText: okText || '知道了',
    hideCancel: true,
  })
}

export function focusEl(id) {
  nextTick(() => {
    try {
      const e = document.getElementById(id)
      if (e) e.focus({ preventScroll: true })
    } catch (e) {}
  })
}

export function cancelPendingInputWait() {
  if (cancelInputWait) {
    cancelInputWait(null)
    cancelInputWait = null
  }
}

/* ---------- 名称输入弹窗（新建文件夹 / 重命名共用） ---------- */
export const nameDialog = reactive({
  visible: false,
  title: '输入名称',
  desc: '',
  label: '名称',
  value: '',
  okText: '确定',
  hint: '',
})

let nameResolve = null

export function openNameDialog(opts) {
  if (nameResolve) {
    const prev = nameResolve
    nameResolve = null
    prev(null)
  }
  nameDialog.title = opts.title || '输入名称'
  nameDialog.desc = opts.desc || ''
  nameDialog.label = opts.label || '名称'
  nameDialog.value = opts.value || ''
  nameDialog.okText = opts.okText || '确定'
  nameDialog.hint = ''
  nameDialog.visible = true
  focusEl('nameDialogInput')
  nextTick(() => {
    try {
      const input = document.getElementById('nameDialogInput')
      if (input) input.setSelectionRange(0, String(input.value).length)
    } catch (e) {}
  })
  return new Promise((resolve) => {
    nameResolve = resolve
  })
}

export function closeNameDialog(value) {
  nameDialog.visible = false
  const done = nameResolve
  nameResolve = null
  if (done) done(value == null ? null : value)
}

export function showNameError(msg) {
  nameDialog.hint = msg
  focusEl('nameDialogInput')
}

export { cancelInputWait }
