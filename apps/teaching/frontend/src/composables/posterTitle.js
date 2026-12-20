/**
 * 海报标题统一规则 —— 发现 / 广场 / 搜索 / 演员 / 订阅 / 下载 所有海报都走这一份，
 * 以后改规则只改这里，不用各处同步。
 *
 * 规则：
 *   1) 影片条目带 PT 种子描述时：描述不是「分辨率/时长」这类元数据 → 去掉站点水印、
 *      来源、LTX 破解、【初撮り】等杂项后当标题（一般是中文译名）
 *   2) 否则用 title_zh / title / origin_title，去掉重复的番号前缀和【…】标记
 *   3) 结果还是日文原文 → 自动翻成中文（按原文缓存；后端也有翻译缓存，第二次秒回）
 */
import { ref } from 'vue'
import { api } from '../api'

/** 原文 → 中文译文（响应式；翻好一条界面自动换一条） */
const zhCache = ref({})
const seen = new Set()

export function hasKana(s) {
  return /[\u3040-\u30ff]/.test(String(s || ''))
}

/** 去掉 【初撮り】 【廃版/極秘】 这类方括号标记 */
function stripBrackets(s) {
  return String(s || '')
    .replace(/【[^】]*】/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** 只是站点元数据（分辨率/时长/日期/水印提示），不是片名 */
function isMetaDesc(s, num) {
  const t = String(s || '').trim()
  if (!t) return true
  const parts = t.split(/\s*[|｜]\s*/).filter(Boolean)
  if (parts.length < 2) return false
  if (num && parts[0].trim().toUpperCase() === String(num).trim().toUpperCase()) return true
  return parts.some((p) =>
    /^(?:\d{3,4}[pi]|4k|uhd|hdtv|\d{1,2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2})$/.test(p.trim()),
  )
}

/** 去掉站点描述里的水印/来源/破解等杂项 */
function cleanDesc(raw) {
  const s = String(raw || '')
    .replace(/带\s*[^\s|｜]*水印/g, ' ')
    .replace(/(?:含)?(?:非源站|官方)?浮?水印/g, ' ')
    .replace(/存在水印/g, ' ')
    .replace(/来源[:：]\s*[^\s|｜]*/g, ' ')
    .replace(/LTX\s*(?:模型)?\s*破解/gi, ' ')
    .replace(/\bLTX\b\s*[|｜]?/gi, ' ')
    .replace(/\d{2,3}堂(?:中字|字幕)?/g, ' ')
    .replace(/\d{2,3}Tang\.com/gi, ' ')
    .replace(/\bx\d{3,4}x\b/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return s.replace(/^[|｜\s]+|[|｜\s]+$/g, '')
}

/** 去掉标题开头重复的番号（含 FC2-PPV-5009288 与 FC2-5009288 这种写法差异） */
function stripNumber(title, num) {
  const t = String(title || '').trim()
  if (!t) return ''
  const digits = (x) => String(x || '').replace(/[^0-9]/g, '')
  const first = t.split(/\s+/)[0] || ''
  const n = digits(num)
  if (n.length >= 3 && digits(first).includes(n)) {
    const rest = t.slice(first.length).trim()
    if (rest) return rest
  }
  return t
}

/** 统一：一条影片条目的标题原文（已去杂项、去【…】、去重复番号） */
export function posterTitleBase(item) {
  if (!item) return ''
  const num = String(item.number || item.display_number || '')
  const d = String((item.best && item.best.description) || item.description || '').trim()
  if (d && !isMetaDesc(d, num)) {
    const c = stripBrackets(cleanDesc(d))
    if (c) return c
  }
  const raw = [item.title_zh, item.title, item.origin_title, item.title_ja].find((x) => String(x || '').trim())
  const t = String(raw || '').trim()
  if (!t) return ''
  const stripped = stripBrackets(stripNumber(t, num))
  return stripped || t
}

/** 统一：展示用标题（有中文译文就用中文，否则用清理后的原文） */
export function posterTitle(item) {
  const base = posterTitleBase(item)
  return zhCache.value[base] || base
}

/** 后台把列表里的日文标题翻成中文（2 路并发，翻好一条更新一条，不挡渲染） */
export function ensurePosterTitles(items) {
  const queue = []
  for (const it of items || []) {
    const base = typeof it === 'string' ? stripBrackets(it) : posterTitleBase(it)
    if (!base || !hasKana(base) || seen.has(base)) continue
    seen.add(base)
    queue.push(base)
  }
  if (!queue.length) return Promise.resolve()
  const worker = async () => {
    while (queue.length) {
      const src = queue.shift()
      try {
        const d = await api.translateTitle(src)
        if (d && d.ok && d.zh) zhCache.value = { ...zhCache.value, [src]: d.zh }
      } catch {
        /* 翻不了保持原文 */
      }
    }
  }
  return Promise.all([worker(), worker()])
}

export { zhCache }
