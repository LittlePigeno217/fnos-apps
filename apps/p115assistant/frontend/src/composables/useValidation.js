import { reactive } from 'vue'

export function extListError(v, label) {
  const parts = String(v || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
  if (!parts.length) return ''
  const bad = parts.filter((s) => !/^\.[A-Za-z0-9]+$/.test(s))
  if (bad.length) return label + '需以点开头且用英文逗号分隔，例如 .mp4,.mkv'
  return ''
}

export const FIELD_VALIDATORS = {
  relayPortInput: (v) => {
    v = v.trim()
    if (!v) return ''
    return /^\d{2,5}$/.test(v) ? '' : '端口应为 2–5 位数字，例如 3667'
  },
  checkinTimeRange: (v) => {
    v = v.trim()
    if (!v) return ''
    return /^\d{2}:\d{2}-\d{2}:\d{2}$/.test(v) ? '' : '时间范围格式应为 HH:MM-HH:MM，例如 06:00-09:00'
  },
  strmBaseUrl: (v) => {
    v = v.trim()
    if (!v) return ''
    return /^https?:\/\/\S+$/i.test(v) ? '' : '请填写以 http:// 或 https:// 开头的完整地址'
  },
  feishuWebhook: (v) => {
    v = v.trim()
    if (!v) return ''
    return /^https:\/\/\S+$/i.test(v) ? '' : '请填写以 https:// 开头的 Webhook 地址'
  },
  mediaExtensions: (v) => extListError(v, '媒体扩展名'),
  sidecarExtensions: (v) => extListError(v, '附属文件扩展名'),
}

export const fieldHints = reactive({})

export function setFieldHint(id, msg) {
  fieldHints[id] = msg || ''
}

export function validateField(id, value) {
  const fn = FIELD_VALIDATORS[id]
  if (!fn) return ''
  const msg = fn(value == null ? '' : String(value))
  setFieldHint(id, msg)
  return msg
}
