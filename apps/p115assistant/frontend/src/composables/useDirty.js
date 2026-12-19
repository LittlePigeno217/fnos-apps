import { reactive, ref, computed } from 'vue'
import { showToast } from './useToast'

const AREA_NAME = { settings: '运行', notify: '通知', upload: '上传', strm: 'STRM', signin: '签到' }
const SAVE_LABEL = { settings: '保存运行', notify: '保存通知', upload: '保存上传', strm: '保存 STRM', signin: '保存' }

/** 区块脏状态（顺序影响「有 N 个区块未保存：...」的展示顺序） */
export const dirtyAreas = ref([])
export const saveAllBusy = ref(false)

export const dirtySummary = computed(() => {
  const n = dirtyAreas.value.length
  const areasText = dirtyAreas.value.map((a) => AREA_NAME[a] || a).join('、')
  return {
    count: n,
    hint: n === 0 ? '全部更改已保存' : `有 ${n} 个区块未保存：${areasText}`,
    saveLabel: n === 0 ? '保存全部更改' : `保存全部更改（${n} 处）`,
  }
})

export function areaName(area) {
  return AREA_NAME[area] || area
}

export function saveLabel(area) {
  return SAVE_LABEL[area] || '保存设置'
}

export function isDirty(area) {
  return dirtyAreas.value.includes(area)
}

export function markDirty(area) {
  if (!dirtyAreas.value.includes(area)) dirtyAreas.value = [...dirtyAreas.value, area]
  fieldStatus[area] = '有未保存的更改'
  fieldStatusColor[area] = ''
}

export function clearDirty(area, silent) {
  dirtyAreas.value = dirtyAreas.value.filter((a) => a !== area)
  fieldStatus[area] = ''
  fieldStatusColor[area] = ''
  if (silent !== true) showToast('已保存', true)
}

export const fieldStatus = reactive({})
export const fieldStatusColor = reactive({})
export function setAreaStatusText(area, text, color) {
  fieldStatus[area] = text || ''
  fieldStatusColor[area] = color || ''
}

export function areaStatusText(area) {
  return fieldStatus[area] || ''
}
