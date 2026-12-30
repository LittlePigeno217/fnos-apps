import { reactive, ref, computed } from 'vue'
import { api, friendlyError, showErrorBar, hideErrorBar } from '../api'
import { showToast } from './useToast'
import { confirmAction } from './useDialog'
import { markDirty, clearDirty } from './useDirty'
import { watchState } from './useUpload'
import { openSrcPicker, openTargetPicker } from './usePickers'
import { clientTypeName } from '../utils/format'
import { saveUploadCfg } from './useSettings'

export const mappingCards = ref([])
export const deletedMappingIds = ref([])
export const lastAddedKey = ref('')
let mappingOrig = null

export const hasMappingDraft = computed(
  () =>
    deletedMappingIds.value.length > 0 ||
    mappingCards.value.some((m) => m && (m._saved === false || !m.id))
)

export const mappingBriefText = computed(() => {
  const cards = mappingCards.value
  if (!cards.length) {
    return '尚未添加配对；到设置页添加「本地目录 → 115 目录」后，文件会自动上传。'
  }
  const parts = cards.slice(0, 2).map((m) => `${m.source || '未选本地目录'} → ${m.target_path || '115 根目录'}`)
  return `${cards.length} 个配对：${parts.join('；')}${cards.length > 2 ? ' 等' : ''}`
})

export function mappingTargetTitle(m) {
  return `本地：${m.source || '未选择'}；115：${m.target_path || '根目录'}${m.target_cid ? ' (cid ' + m.target_cid + ')' : ''}`
}

export function mappingStatus(m) {
  const idKey = m.id != null ? String(m.id) : ''
  const watched = idKey !== '' && Object.prototype.hasOwnProperty.call(watchState.pendingByMapping, idKey)
  const starting = idKey !== '' && watchState.startingByMapping[idKey] === true
  const meta = watchState.mappingMeta[idKey] || {}
  const err = watchState.mappingErrors.find(
    (it) => (it && String(it.id) === idKey) || (it && it.source && it.source === m.source)
  )
  let text = '未监听'
  let cls = 'b-off'
  let lead = 'off'
  let title = ''
  if (m._saved === false) {
    text = '未保存'
    cls = 'b-warn'
    lead = 'warn'
  } else if (m.enabled === false) {
    text = '已停用'
    cls = 'b-off'
    lead = 'off'
  } else if (err) {
    text = '● 监听异常'
    cls = 'b-err'
    lead = 'err'
    title = err.error || '配对目录不可访问'
  } else if (watchState.running && watched && meta.baselineOnly) {
    text = '● 待上传存量'
    cls = 'b-warn'
    lead = 'warn'
    title = '首次扫描只建立文件基线，点「立即上传全部」可上传现有文件'
  } else if (watchState.running && watched) {
    text = '● 监听中'
    cls = 'b-ok'
    lead = 'ok'
  } else if (watchState.running && starting) {
    text = '● 启动中'
    cls = 'b-warn'
    lead = 'warn'
  }
  const p = Number(watchState.pendingByMapping[idKey] || 0)
  if (!title) title = p > 0 ? `待稳定 ${p} 个文件（接口未提供逐文件进度）` : ''
  if (!err && meta.skippedDirs > 0) {
    const skipText = `本轮跳过 ${meta.skippedDirs} 个未变化目录，已检查 ${meta.files} 个文件`
    title = title ? `${title}；${skipText}` : skipText
  }
  return { text, cls, lead, title }
}

function cloneCards(cards) {
  return cards.map((m) => ({ ...m, _key: m._key || nextKey() }))
}

let keySeq = 0
function nextKey() {
  keySeq += 1
  return 'map-' + keySeq
}

export async function loadMappings() {
  const r = await api.uploadMappings()
  const cards = r.success && r.data && Array.isArray(r.data.mappings) ? r.data.mappings : []
  mappingCards.value = cloneCards(cards).map((m) => ({ ...m, _saved: true }))
  mappingOrig = JSON.stringify(mappingCards.value.map(({ _key, ...rest }) => rest))
  deletedMappingIds.value = []
  return r
}

export function markMappingDraft(m) {
  if (m) m._saved = false
  markDirty('upload')
}

export function rollbackMappingDraft() {
  if (mappingOrig) {
    try {
      const parsed = JSON.parse(mappingOrig)
      mappingCards.value = parsed.map((m) => ({ ...m, _key: m._key || nextKey(), _saved: true }))
    } catch (e) {}
  }
  deletedMappingIds.value = []
}

export function discardMappingChanges() {
  rollbackMappingDraft()
  clearDirty('upload', true)
  showToast('已放弃配对改动', true)
}

export async function commitMappingDraft() {
  for (const id of deletedMappingIds.value) {
    const r = await api.deleteUploadMapping(id)
    if (!r || !r.success) return { ok: false, reason: '移除配对失败：' + friendlyError(r) }
  }
  for (const m of mappingCards.value) {
    if (!m || (m._saved === true && m.id)) continue
    const r = await api.saveUploadMapping({
      id: m.id || '',
      name: m.name || '未命名配对',
      source: m.source || '',
      target_cid: m.target_cid || '0',
      target_path: m.target_path || '/',
      enabled: m.enabled !== false,
    })
    if (!r || !r.success) return { ok: false, reason: '保存配对失败：' + friendlyError(r) }
    if (!m.id && r.data && r.data.id) m.id = r.data.id
  }
  return { ok: true }
}

export function addMappingCard() {
  const m = {
    _key: nextKey(),
    id: '',
    name: '新配对 ' + (mappingCards.value.length + 1),
    source: '',
    target_cid: '0',
    target_path: '/',
    enabled: true,
    _saved: false,
  }
  mappingCards.value.push(m)
  lastAddedKey.value = m._key
  markDirty('upload')
  return m
}

export async function removeMappingCard(m) {
  const ok = await confirmAction({
    title: '移除上传配对',
    desc:
      '将移除上传配对「' + (m.name || '') + '」。\n' +
      '只删这条配置：本地文件、网盘文件、上传记录都不动。\n' +
      '能恢复：重新添加同样的配对即可。',
    okText: '移除配对',
  })
  if (!ok) return
  if (m.id) deletedMappingIds.value.push(String(m.id))
  mappingCards.value = mappingCards.value.filter((x) => x._key !== m._key)
  markDirty('upload')
}

export function pickMappingSource(m) {
  openSrcPicker((fullPath) => {
    m.source = fullPath
    markMappingDraft(m)
  })
}

export function pickMappingTarget(m) {
  openTargetPicker((cid, crumb) => {
    m.target_cid = cid
    m.target_path = crumb
    markMappingDraft(m)
  })
}

export async function saveMappingCard(m) {
  if (m) markMappingDraft(m)
  return saveUploadCfg({ silent: true })
}

export { clientTypeName }
