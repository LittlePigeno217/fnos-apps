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
const STORAGE_KEY =
  String.fromCharCode(116, 101, 97, 99, 104, 105, 110, 103) + '.posterZh.v1'
const MAX_PERSIST = 4000

function loadPersistedZh() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const obj = JSON.parse(raw)
    return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {}
  } catch {
    return {}
  }
}

const zhCache = ref(loadPersistedZh())
// 已译的原文直接视为见过：刷新页面后不再重复请求翻译，也不再闪回日文
const seen = new Set(Object.keys(zhCache.value))
let persistTimer = 0

function persistZh() {
  clearTimeout(persistTimer)
  persistTimer = setTimeout(() => {
    try {
      let entries = Object.entries(zhCache.value)
      if (entries.length > MAX_PERSIST) entries = entries.slice(entries.length - MAX_PERSIST)
      localStorage.setItem(STORAGE_KEY, JSON.stringify(Object.fromEntries(entries)))
    } catch {
      /* localStorage 满/禁用：仅内存缓存，下次再试 */
    }
  }, 150)
}

export function hasKana(s) {
  // 只认平假名/片假名文字：不含 ・(30FB)、ー(30FC) 这类中文译文里也会出现的符号，
  // 否则已翻好的中文标题只要带了「・」又会被当成日文再翻一遍。
  return /[\u3041-\u3096\u30a1-\u30fa]/.test(String(s || ''))
}

/** 去掉 【初撮り】 【廃版/極秘】 这类方括号标记 */
function stripBrackets(s) {
  return String(s || '')
    .replace(/【[^】]*】/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

// 与后端 title_translate._CODE_PREFIX_RE 同一规则：
// 字母数字混合的番号 token（SSIS-334 / FC2-PPV-123），后面必须跟空白或冒号且还有正文。
const CODE_PREFIX_RE =
  /^\s*(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*[\s:：]+(?=\S)/

/**
 * 统一翻译原文：去开头番号前缀、去【…】标记、压缩连续空白。
 * 与后端 title_translate.normalize_translate_source 保持一致，
 * 海报 / 详情 / 刮削三处得到同一个后端缓存键。
 */
export function normalizeTranslateSource(text) {
  const raw = String(text || '').trim()
  if (!raw) return ''
  // 先去【…】再剥番号，与后端 title_translate.normalize_translate_source 同序
  let s = stripBrackets(raw)
  s = s.replace(CODE_PREFIX_RE, '')
  s = s.replace(/\s+/g, ' ').trim()
  return s || raw.replace(/\s+/g, ' ').trim()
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
  // 已有可用中文标题（不含假名）直接用，不再走描述/日文原文触发翻译
  const zhRaw = String(item.title_zh || '').trim()
  if (zhRaw && !hasKana(zhRaw)) {
    return normalizeTranslateSource(zhRaw) || zhRaw
  }
  const d = String((item.best && item.best.description) || item.description || '').trim()
  if (d && !isMetaDesc(d, num)) {
    const c = normalizeTranslateSource(stripBrackets(cleanDesc(d)))
    if (c) return c
  }
  const raw = [item.title, item.origin_title, item.title_ja, item.title_zh].find((x) =>
    String(x || '').trim(),
  )
  const t = String(raw || '').trim()
  if (!t) return ''
  const stripped = normalizeTranslateSource(stripNumber(t, num))
  return stripped || t
}

/** 统一：展示用标题（有中文译文就用中文，否则用清理后的原文） */
export function posterTitle(item) {
  const base = posterTitleBase(item)
  return zhCache.value[base] || base
}

/** 读列表/详情共享的中文译文缓存（base 为归一化后的原文，见 posterTitleBase/normalizeTranslateSource） */
export function getCachedTitle(base) {
  if (!base) return ''
  return zhCache.value[base] || ''
}

/** 写共享译文缓存并持久化，让列表与详情互相复用、少一次上游请求 */
export function setCachedTitle(base, zh) {
  if (!base || !zh) return
  zhCache.value = { ...zhCache.value, [base]: zh }
  seen.add(base)
  persistZh()
}

/* ---------------------------------------------------------------
 * 海报标题翻译队列（视口懒触发 + 配置/就绪检查 + 失败退避 + 并发合并）
 * --------------------------------------------------------------- */

const MAX_CONCURRENT = 2
const TRANSLATE_CFG_TTL = 30000
const RETRY_BACKOFF_MS = 30000
const MAX_RETRIES = 3

/** cfg 缓存；保存设置后 api.saveTranslateCfg 会派发事件清掉它 */
let cfgCache = null
let cfgPromise = null
/** base → { count, nextAt }：失败后退避，重试有上限，不永久卡死 */
const failures = new Map()
/** base → Promise：同一原文并发调用合并成一次请求 */
const inFlight = new Map()
const queue = []
let active = 0

function resetTranslateState() {
  cfgCache = null
  failures.clear()
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('teaching:translate-cfg-changed', resetTranslateState)
}

function translateCfgReady(cfg) {
  if (!cfg || !cfg.enabled) return false
  const provider = String(cfg.provider || 'mymemory')
  if (provider === 'mymemory') {
    const u = cfg.usage || {}
    if (u.exhausted) return false
    if (u.remaining !== undefined && Number(u.remaining) <= 0) return false
    return true
  }
  if (provider === 'baidu') return !!(cfg.baidu_appid && cfg.has_baidu_secret)
  if (provider === 'llm') return !!(cfg.base_url && cfg.model)
  return false
}

function getTranslateConfig() {
  if (cfgCache && Date.now() - cfgCache.at < TRANSLATE_CFG_TTL) {
    return Promise.resolve(cfgCache.cfg)
  }
  if (!cfgPromise) {
    cfgPromise = api
      .translateCfg()
      .then((d) => {
        cfgCache = { cfg: d || null, at: Date.now() }
        return cfgCache.cfg
      })
      .catch(() => null)
      .finally(() => {
        cfgPromise = null
      })
  }
  return cfgPromise
}

function canAttempt(base) {
  if (zhCache.value[base] || seen.has(base)) return false
  const f = failures.get(base)
  if (f && f.nextAt > Date.now()) return false
  return true
}

function recordFailure(base) {
  const f = failures.get(base) || { count: 0, nextAt: 0 }
  f.count += 1
  f.nextAt = f.count >= MAX_RETRIES ? Infinity : Date.now() + RETRY_BACKOFF_MS * f.count
  failures.set(base, f)
}

function pumpQueue() {
  while (active < MAX_CONCURRENT && queue.length) {
    const job = queue.shift()
    if (job.cancelled) continue
    active += 1
    void runJob(job).finally(() => {
      active -= 1
      pumpQueue()
    })
  }
}

async function runJob(job) {
  const base = job.base
  try {
    const d = await api.translateTitle(base)
    if (job.cancelled) return
    if (d && d.ok && d.zh) {
      zhCache.value = { ...zhCache.value, [base]: d.zh }
      persistZh()
      seen.add(base)
      failures.delete(base)
    } else {
      seen.delete(base)
      recordFailure(base)
    }
  } catch {
    if (!job.cancelled) {
      seen.delete(base)
      recordFailure(base)
    }
  } finally {
    if (inFlight.get(base) === job.promise) inFlight.delete(base)
    job.finish()
  }
}

function enqueueBase(base) {
  if (inFlight.has(base)) return inFlight.get(base)
  seen.add(base)
  let finish
  const promise = new Promise((resolve) => {
    finish = () => resolve(true)
  })
  const job = { base, promise, finish, cancelled: false }
  inFlight.set(base, promise)
  queue.push(job)
  pumpQueue()
  return promise
}

/**
 * 翻译队列里尚未发出的请求按当前页面列表过滤：切页/切筛选时取消已不在列表里的
 * 排队任务（保证不发无谓请求、也不把取消项永久记进 seen）。
 * 不发新请求 —— 是否翻译由 PosterCard 进入视口时单独触发。
 */
export function syncPosterTitleScope(items) {
  const keep = new Set()
  for (const it of items || []) {
    const base = typeof it === 'string' ? normalizeTranslateSource(it) : posterTitleBase(it)
    if (base) keep.add(base)
  }
  for (let i = queue.length - 1; i >= 0; i--) {
    const job = queue[i]
    if (keep.has(job.base)) continue
    queue.splice(i, 1)
    job.cancelled = true
    if (inFlight.get(job.base) === job.promise) inFlight.delete(job.base)
    seen.delete(job.base)
    job.finish()
  }
}

/**
 * 后台把标题翻成中文（2 路并发，翻好一条更新一条，不挡渲染）。
 * 先检查翻译开关与今日额度；关闭或额度用尽时不入队。
 */
export async function ensurePosterTitles(items) {
  const bases = []
  const pending = []
  const queued = new Set()
  for (const it of items || []) {
    const base = typeof it === 'string' ? normalizeTranslateSource(it) : posterTitleBase(it)
    if (!base || !hasKana(base)) continue
    if (inFlight.has(base)) {
      pending.push(inFlight.get(base))
      continue
    }
    if (!canAttempt(base) || queued.has(base)) continue
    queued.add(base)
    bases.push(base)
  }
  if (!bases.length && !pending.length) return Promise.resolve()

  const cfg = await getTranslateConfig()
  if (!translateCfgReady(cfg)) return Promise.resolve()

  const tasks = pending.slice()
  for (const base of bases) {
    if (inFlight.has(base)) {
      tasks.push(inFlight.get(base))
      continue
    }
    if (!canAttempt(base)) continue
    tasks.push(enqueueBase(base))
  }
  if (!tasks.length) return Promise.resolve()
  await Promise.all(tasks)
}

export { zhCache }
