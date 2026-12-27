import { reactive, ref, computed } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction, showNotice } from './useDialog'

export const strmDelete = reactive({
  status: null,
  pendingVisible: false,
  pendingBusy: false,
  forceBusy: false,
  reverseSaving: false,
})

let strmDeleteTimer = null
let strmPendingTimer = null

export const strmPendingCounts = computed(() => {
  const d = strmDelete.status || {}
  const cq = d.confirm_queue && Array.isArray(d.confirm_queue.items) ? d.confirm_queue.items : []
  const rb = Array.isArray(d.rebuild_pending) ? d.rebuild_pending : []
  return { confirm: cq, rebuild: rb, total: cq.length + rb.length }
})

export const strmReverseState = computed(() => {
  const d = strmDelete.status
  const enabled = !!(d && d.enabled === true)
  const autoOn = !!(d && d.auto_delete && d.auto_delete.enabled === true)
  const badgeText = enabled && autoOn ? '已开启' : enabled ? '仅记录' : '已关闭'
  const badgeCls = enabled && autoOn ? 'bad' : ''
  const desc = enabled && autoOn
    ? '开启：删本地 STRM 时，网盘对应媒体、字幕、海报会一起删除（进 115 回收站，可找回）；程序自己删的会跳过。'
    : enabled
      ? '仅记录：只记下要删的清单，不自动动网盘。'
      : '关闭：删本地 STRM 不会动网盘文件。'
  const switchOn = enabled && autoOn
  return { enabled, autoOn, badgeText, badgeCls, desc, switchOn }
})

export const strmPendingButton = computed(() => {
  const c = strmPendingCounts.value
  if (c.total > 0) {
    return { text: '待处理 ' + c.total + ' 项', cls: 'btn btn-sm primary', disabled: !(strmDelete.status && strmDelete.status.enabled === true) }
  }
  return { text: '暂无待处理', cls: 'btn btn-sm', disabled: true }
})

export const strmLastRunText = computed(() => {
  const d = strmDelete.status
  const rep = d && d.auto_delete_runs
  const runs = rep && Array.isArray(rep.runs) ? rep.runs : []
  const last = runs[0]
  if (!last) return '上次处理：暂无记录'
  const pad = (n) => String(n).padStart(2, '0')
  const t = new Date(Number(last.tsMs) || Date.parse(last.ts) || Date.now())
  const when = pad(t.getMonth() + 1) + '-' + pad(t.getDate()) + ' ' + pad(t.getHours()) + ':' + pad(t.getMinutes())
  return '上次处理（' + when + '）：删掉 ' + (Number(last.deleted) || 0) +
    ' 个，待你确认 ' + (Number(last.pending) || 0) + ' 条'
})

export const pendingRows = computed(() => {
  const c = strmPendingCounts.value
  const confirm = c.confirm.map((item) => {
    const p = String(item.path || '')
    return { type: 'confirm', path: p, name: p.split('/').pop() || p, meta: '本地 STRM 已不见 · ' + p }
  })
  const rebuild = c.rebuild.map((item) => {
    const p = String(item.path || '')
    const at = Number(item.at) > 0 ? new Date(Number(item.at)).toLocaleString() : '-'
    return { type: 'rebuild', path: p, name: p.split('/').pop() || p, meta: '记录于 ' + at + ' · 下次生成会补回 STRM' }
  })
  return { confirm, rebuild }
})

export async function onStrmReverseToggle(checked) {
  const on = checked === true
  if (on) {
    const ok = await confirmAction({
      title: '开启联动删网盘',
      desc:
        '开启后：删掉本地 STRM，会立刻删掉网盘对应的媒体文件及其字幕、海报（进 115 回收站，可找回）。\n' +
        '同目录的剧集封面只在这个目录一集不剩时才清；程序自己删的一律跳过。\n' +
        '误删只能去 115 回收站找回。确认开启？',
      okText: '开启',
    })
    if (!ok) return false
  }
  const r = await api.saveConfig({ strm_reverse_delete: on, strm_auto_delete: on })
  if (!r || !r.success) {
    await showNotice('原因：' + ((r && r.message) || '服务器没有返回具体原因'), '开关没有保存成功')
    return false
  }
  await refreshStrmDeleteStatus()
  return true
}

export async function openStrmPending() {
  strmDelete.pendingVisible = true
  if (!strmPendingTimer) strmPendingTimer = setInterval(refreshStrmDeleteStatus, 5000)
  await refreshStrmDeleteStatus()
}

export function closeStrmPending() {
  strmDelete.pendingVisible = false
  if (strmPendingTimer) {
    clearInterval(strmPendingTimer)
    strmPendingTimer = null
  }
}

export async function strmPendingAct(action, pathText, label, isDelete) {
  const name = String(pathText || '').split('/').pop()
  const ok = await confirmAction({
    title: label,
    desc: isDelete
      ? '将从网盘删掉「' + name + '」以及它的字幕/海报，进 115 回收站（可找回）。\n本地 STRM 已经被删了，这次只是把网盘也清掉。'
      : '不会删除网盘任何文件。\n会清掉这一条的处理记录，让下次生成把本地 STRM 补回来。',
    okText: label,
  })
  if (!ok) return
  const r = await api.strmDeleteResolve(action, [pathText])
  if (!r || !r.success) {
    await showNotice(
      '原因：' + ((r && r.message) || '服务器没有返回具体原因') + '\n这条还没被处理，可以稍后重试。',
      '处理失败：' + label
    )
    return
  }
  await refreshStrmDeleteStatus()
}

export async function strmPendingBatch(group, action, label, isDelete) {
  if (strmDelete.pendingBusy) return
  const rows = group === 'confirm' ? pendingRows.value.confirm : pendingRows.value.rebuild
  const paths = rows.map((r) => r.path).filter(Boolean)
  if (!paths.length) return
  const ok = await confirmAction({
    title: label + '（共 ' + paths.length + ' 项）',
    desc: isDelete
      ? '将从网盘批量删掉这 ' + paths.length + ' 项及其字幕/海报，进 115 回收站（可找回）。\n本地 STRM 已经不见了，这次只是把网盘也清掉。'
      : '不会删除网盘任何文件。\n会清掉这 ' + paths.length + ' 条处理记录，让下次生成把本地 STRM 补回来。',
    okText: label + '（' + paths.length + '）',
  })
  if (!ok) return
  strmDelete.pendingBusy = true
  try {
    const r = await api.strmDeleteResolve(action, paths)
    if (!r || !r.success) {
      await showNotice(
        '原因：' + ((r && r.message) || '服务器没有返回具体原因') + '\n这些条目还没被处理，可以稍后重试。',
        '批量处理失败：' + label
      )
      return
    }
    await refreshStrmDeleteStatus()
  } finally {
    strmDelete.pendingBusy = false
  }
}

export async function strmPendingRetryQueued() {
  if (strmDelete.pendingBusy) return
  strmDelete.pendingBusy = true
  try {
    const r = await api.strmReverseRetry()
    if (!r || !r.success) {
      await showNotice(
        '原因：' + ((r && r.message) || '服务器没有返回具体原因') + '\n没删成的条目仍然保留，可以稍后再试。',
        '重试没删成的失败'
      )
    }
    await refreshStrmDeleteStatus()
  } finally {
    strmDelete.pendingBusy = false
  }
}

export async function strmPendingForceCleanup() {
  if (strmDelete.forceBusy) return
  strmDelete.forceBusy = true
  try {
    const ok = await confirmAction({
      title: '清理多余 STRM',
      desc: '只删本地已经失效的 STRM，不动网盘任何文件。\n被清掉的条目可能在下次同步时重新生成。',
      okText: '开始清理',
    })
    if (ok) {
      const r = await api.strmCleanupForce()
      if (!r || !r.success) {
        await showNotice(
          '原因：' + ((r && r.message) || '服务器没有返回具体原因') + '\n本地文件没有被删除。',
          '清理失败'
        )
      }
      await refreshStrmDeleteStatus()
    }
  } finally {
    strmDelete.forceBusy = false
  }
}

export async function refreshStrmDeleteStatus() {
  const r = await api.strmDeleteStatus()
  if (!r.success || !r.data) {
    strmDelete.status = null
    return
  }
  strmDelete.status = r.data
}

export function startStrmDeletePoll() {
  if (strmDeleteTimer) return
  refreshStrmDeleteStatus()
  strmDeleteTimer = setInterval(refreshStrmDeleteStatus, 5000)
}

export function stopStrmDeletePoll() {
  if (strmDeleteTimer) {
    clearInterval(strmDeleteTimer)
    strmDeleteTimer = null
  }
}
