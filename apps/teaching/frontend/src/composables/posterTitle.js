/**
 * 海报标题统一规则 —— 发现 / 广场 / 搜索 / 演员 / 订阅 / 下载 所有海报都走这一份，
 * 以后改规则只改这里，不用各处同步。
 *
 * 规则：
 *   1) 影片条目带 PT 种子描述时：描述不是「分辨率/时长」这类元数据 → 去掉站点水印、
 *      来源、LTX 破解、【初撮り】等杂项后当标题（一般是中文译名）
 *   2) 否则用 title_zh / title / origin_title，去掉重复的番号前缀和【…】标记
 *   3) 结果还是日文原文 → 自动翻成中文（按「番号 + 字段」缓存，同一番号只翻一次；
 *      发现页 / 广场页 / 详情页共用同一个身份键，切换页面不再重复发请求）
 */
import { ref } from 'vue'
import { api } from '../api'
import { POSTER_ZH_KEY } from './storageKeys.js'
import { onSessionCleared } from './sessionCache.js'

/** 原文 → 中文译文（响应式；翻好一条界面自动换一条） */
const STORAGE_KEY = POSTER_ZH_KEY
const MAX_PERSIST = 4000
/** FE-07：批量翻译时的落盘节流（500ms 合并一次，pagehide/hidden 仍同步兜底） */
const PERSIST_THROTTLE_MS = 500
/** FE-04：批量失败回退逐条请求的上限、并发与总超时 */
export const FALLBACK_MAX_JOBS = 8
export const FALLBACK_CONCURRENCY = 2
export const FALLBACK_TOTAL_MS = 15000
/** FE-01：海报卡进入视口后的标题翻译收集窗口 */
export const CARD_TITLE_QUEUE_MS = 50
/** FE-09：配置读取失败后的短退避（指数封顶） */
const CFG_FAIL_BACKOFF_MS = 5000
const CFG_FAIL_BACKOFF_MAX_MS = 30000

export function hasKana(s) {
  // 只认平假名/片假名文字：不含 ・(30FB)、ー(30FC) 这类中文译文里也会出现的符号，
  // 否则已翻好的中文标题只要带了「・」又会被当成日文再翻一遍。
  return /[\u3041-\u3096\u30a1-\u30fa]/.test(String(s || ''))
}

// 与后端 title_translate._REFUSAL_PATTERNS 同口径：只用多字组合，禁止裸词
// （「敏感」「抱歉」「无法」会误伤「敏感な彼女」「抱歉，我爱你」「无法抗拒的诱惑」）。
const REFUSAL_RULES = [
  /(?:系统|内容)(?:检测|审核|安全).{0,20}(?:敏感|违规|不当|不符合)/,
  /(?:输入|内容|请求).{0,20}(?:敏感|违规|不当).{0,12}(?:无法|不能|拒绝)/,
  /(?:抱歉|对不起|很抱歉).{0,20}(?:无法|不能|拒绝).{0,12}(?:翻译|协助|回答|提供|处理|完成)/,
  /(?:无法|不能)(?:为您)?(?:翻译|协助|回答|提供翻译|翻译该|翻译这)/,
  /(?:内容|请求).{0,12}(?:违反|不符合|触犯).{0,12}(?:政策|规定|准则|安全)/,
  /(?:出于|根据).{0,10}(?:安全|内容|政策|合规).{0,10}(?:无法|不能|拒绝)/,
  /作为(?:一个)?(?:AI|人工智能|语言模型).{0,20}(?:无法|不能|不便)/i,
  /(?:拒绝|无法|不能)(?:回答|生成|处理)(?:该|此|此请求|该请求)/,
  /I(?:'m| am) sorry.{0,30}(?:can(?:'t|not)|unable|cannot)/i,
  /I (?:can(?:'t|not)|cannot|am unable to|won't).{0,25}(?:translate|assist|help|comply|provide)/i,
  /(?:content|input|request).{0,25}(?:sensitive|inappropriate|violates?|policy)/i,
  /(?:against|violat(?:e|es|ing)).{0,15}(?:policy|guidelines|terms)/i,
  /as an AI.{0,30}(?:cannot|can't|unable)/i,
  /申し訳(?:ありません|ございません).{0,20}(?:翻訳|お答え|対応).{0,10}(?:でき|致し)/,
  /(?:翻訳|お答え)(?:できません|いたしかねます|することができません)/,
  /(?:センシティブ|不適切|有害).{0,12}(?:内容|入力|表現)/,
  /PLEASE SELECT TWO DISTINCT LANGUAGES/i,
  /NO QUERY SPECIFIED/i,
  /INVALID (?:SOURCE|TARGET) LANGUAGE/i,
  /QUERY LENGTH LIMIT/i,
]

/** 上游内容审核拒答/系统提示文本判定（与后端同口径） */
export function isRefusalTitle(s) {
  const str = String(s || '').trim()
  if (!str) return false
  return REFUSAL_RULES.some((re) => re.test(str))
}

/** 种子/发布名（如「JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam」）不是片名 */
const RELEASE_NAME_RE = /(?:web[- ]?dl|webrip|bdrip|bluray|h\.?26[45]|x26[45]|aac|flac|dts|1080p|2160p|720p|4k|uhd|dmm|mteam|chd|frds|ntb|中字|字幕组|压制|合集)/i
export function isReleaseName(s) {
  let t = String(s || '').trim()
  if (!t) return true
  // 含中文/日文标题文字的都不是纯发布名
  if (/[\u3040-\u30ff\u3400-\u9fff]/.test(t)) return false
  t = t.replace(/^[A-Za-z]{2,6}[- ]?\d{2,7}\b/, '')
  t = t.replace(/\b(?:19|20)\d{2}\b/, '')
  t = t.replace(new RegExp(RELEASE_NAME_RE.source, 'gi'), ' ')
  t = t.replace(/[\s\-_.·|[\]()\/]+/g, '')
  return t.length <= 2
}

function nfkc(s) {
  try {
    return String(s || '').normalize('NFKC')
  } catch {
    return String(s || '')
  }
}

const INVISIBLE_RE = /[\u200b-\u200d\u2060\ufeff]/g

/** 番号归一：NFKC → 去所有非字母数字 → 大写（与后端 normalize_number 同口径） */
export function normalizeNumber(raw) {
  return nfkc(raw)
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, '')
}

/** 身份键：同一番号同一字段共用一份译文；无番号返回空串（回落到原文键） */
export function titleKey(number, field = 'title') {
  const n = normalizeNumber(number)
  return n ? `n:${n}:${field}` : ''
}

// 与后端 title_translate._NUMBER_TOKEN_RE 同一规则：
// 字母数字混合的番号 token（SSIS-334 / FC2-PPV-123），后面必须跟空白或冒号且还有正文。
const NUMBER_TOKEN_RE =
  /^\s*([A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*)[\s:：]+(?=\S)/
const CODE_PREFIX_RE =
  /^\s*(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*[\s:：]+(?=\S)/
const CONTROL_RE = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g

/** 从原文开头提取番号（best-effort，与后端 extract_number 同口径） */
export function extractNumber(text) {
  const s = nfkc(text).trim()
  const m = NUMBER_TOKEN_RE.exec(s)
  if (!m) return ''
  let token = m[1]
  if (!/[A-Za-z]/.test(token)) return ''
  if (!/\d/.test(token)) {
    // 兼容「SSIS 334 标题」这种番号被空格拆开的写法
    const rest = s.slice(m[0].length)
    const m2 = /^(\d{2,7})[\s:：]+(?=\S)/.exec(rest)
    if (!m2) return ''
    token += m2[1]
  }
  return normalizeNumber(token)
}

/** 条目番号：显式字段优先，缺失时从标题开头 best-effort 提取 */
export function itemNumber(item) {
  if (!item || typeof item !== 'object' || item.has_number === false) return ''
  const candidates = [
    item.number,
    item.code,
    item.display_number,
    item.normalized_number,
    item.f && item.f.number,
    item.movie && item.movie.number,
  ]
  for (const raw of candidates) {
    const n = normalizeNumber(raw)
    if (n) return n
  }
  return extractNumber(item.title || item.origin_title || item.title_ja || '')
}

/** 去掉 【初撮り】 【廃版/極秘】 这类方括号标记 */
function stripBrackets(s) {
  return String(s || '')
    .replace(/【[^】]*】/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/**
 * 统一翻译原文：NFKC / 去零宽字符 / 去开头番号前缀 / 去【…】标记 / 压缩连续空白。
 * 与后端 title_translate.clean_source_for_translate 保持一致，
 * 海报 / 详情 / 刮削三处得到同一个后端缓存键。
 */
export function normalizeTranslateSource(text) {
  const raw = nfkc(text).replace(INVISIBLE_RE, '').replace(CONTROL_RE, '').trim()
  if (!raw) return ''
  // 先去【…】再剥番号，与后端 clean_source_for_translate 同序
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
function posterTitleInfo(item) {
  if (!item) return { base: '', field: 'title' }
  const num = String(item.number || item.display_number || '')
  // 已有可用中文标题（不含假名、不是拒答、不是种子发布名）直接用，不再走描述/日文原文触发翻译
  const zhRaw = String(item.title_zh || '').trim()
  if (zhRaw && !hasKana(zhRaw) && !isRefusalTitle(zhRaw) && !isReleaseName(zhRaw)) {
    return { base: normalizeTranslateSource(zhRaw) || zhRaw, field: 'title' }
  }
  const d = String((item.best && item.best.description) || item.description || '').trim()
  if (d && !isMetaDesc(d, num)) {
    const c = normalizeTranslateSource(stripBrackets(cleanDesc(d)))
    if (c && !isRefusalTitle(c) && !isReleaseName(c)) return { base: c, field: 'plot' }
  }
  const raw = [item.title, item.origin_title, item.title_ja, item.title_zh].find(
    (x) => String(x || '').trim() && !isRefusalTitle(x) && !isReleaseName(x),
  )
  const t = String(raw || '').trim()
  if (!t) return { base: '', field: 'title' }
  const stripped = normalizeTranslateSource(stripNumber(t, num))
  return { base: isRefusalTitle(stripped) ? '' : stripped || t, field: 'title' }
}

/** 对外继续只返回标题文本，内部同时记录来源字段。 */
export function posterTitleBase(item) {
  return posterTitleInfo(item).base
}

/* ---------------------------------------------------------------
 * L1 缓存（localStorage）：以身份键（番号 + 字段）为主，无番号用原文
 * --------------------------------------------------------------- */

function loadPersistedZh() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const obj = JSON.parse(raw)
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return {}
    // 加载时剔除旧版本写进去的拒答文本，并回写清理后的结果
    const out = {}
    let cleaned = false
    for (const [k, v] of Object.entries(obj)) {
      if (typeof v === 'string' && isRefusalTitle(v)) {
        cleaned = true
        continue
      }
      out[k] = v
    }
    // 旧版 num|番号 键兼容：读到就按新身份键回填（旧键保留，回退版本也能读）
    let migrated = false
    for (const k of Object.keys(out)) {
      if (!k.startsWith('num|')) continue
      const key = titleKey(k.slice(4), 'title')
      if (key && !out[key]) {
        out[key] = out[k]
        migrated = true
      }
    }
    // 回填/清理后立刻落盘一次，下次启动直接命中新身份键（旧键保留，回退版本仍能读）
    if (migrated || cleaned) {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(out))
      } catch {
        /* 写失败不影响读取 */
      }
    }
    return out
  } catch {
    return {}
  }
}

const zhCache = ref(loadPersistedZh())
// 已译的身份键直接视为见过：刷新页面后不再重复请求翻译，也不再闪回日文
const seen = new Set(Object.keys(zhCache.value))
const recentKeys = new Map(Object.keys(zhCache.value).map((key) => [key, true]))
let persistDirty = false
let persistTimer = null

function touchCachedKey(key) {
  recentKeys.delete(key)
  recentKeys.set(key, true)
}

/** FE-07：节流落盘；多条译文合并一次 JSON 序列化，避免每条 setItem 阻塞主线程。 */
function schedulePersistZh() {
  persistDirty = true
  if (persistTimer) return
  persistTimer = setTimeout(() => {
    persistTimer = null
    if (persistDirty) flushPersistedZh()
  }, PERSIST_THROTTLE_MS)
  if (persistTimer && typeof persistTimer.unref === 'function') persistTimer.unref()
}

export function cancelScheduledPersistZh() {
  if (persistTimer) {
    clearTimeout(persistTimer)
    persistTimer = null
  }
}

/** 同步落盘；L1 不设 TTL，只按最近使用和容量清理。 */
export function flushPersistedZh() {
  cancelScheduledPersistZh()
  persistDirty = false
  const cache = zhCache.value
  const keys = [...recentKeys.keys()].filter((key) => cache[key] &&
    !(key.startsWith('num|') && cache[titleKey(key.slice(4), 'title')]))
  const keep = keys.slice(-MAX_PERSIST)
  if (keys.length > MAX_PERSIST) {
    const retained = new Set(keep)
    for (const key of keys) {
      if (!retained.has(key)) {
        recentKeys.delete(key)
        seen.delete(key)
      }
    }
  }
  const persisted = Object.fromEntries(keep.map((key) => [key, cache[key]]))
  if (Object.keys(cache).length !== keep.length) zhCache.value = persisted
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(persisted))
  } catch {
    // 存储满/禁用不影响中文展示。
  }
}

function persistZh() {
  schedulePersistZh()
}

/** 一条条目的翻译身份：key 为身份键（有番号用番号键，无番号用归一化原文） */
export function posterIdentity(item) {
  if (typeof item === 'string') {
    const base = normalizeTranslateSource(item)
    return { key: base, base, number: '', field: 'title' }
  }
  const { base, field } = posterTitleInfo(item)
  const number = item.has_number === false ? '' : itemNumber(item)
  const key = titleKey(number, field) || base
  return { key, base, number, field }
}

/** 读 L1：身份键 → 旧 num| 键 → 原文键（兼容旧版本按原文存的译文） */
function lookupTitle(ident) {
  if (!ident) return ''
  const cache = zhCache.value
  if (ident.key && cache[ident.key] && !isRefusalTitle(cache[ident.key])) {
    touchCachedKey(ident.key)
    return cache[ident.key]
  }
  if (ident.number && ident.field === 'title') {
    const legacy = cache[`num|${ident.number}`]
    if (legacy && !isRefusalTitle(legacy)) {
      touchCachedKey(`num|${ident.number}`)
      return legacy
    }
  }
  if (ident.base && cache[ident.base] && !isRefusalTitle(cache[ident.base])) {
    touchCachedKey(ident.base)
    return cache[ident.base]
  }
  return ''
}

/** 统一：展示用标题（有中文译文就用中文，否则用清理后的原文） */
export function posterTitle(item) {
  if (!item) return ''
  const base = typeof item === 'string' ? normalizeTranslateSource(item) : posterTitleBase(item)
  if (!base || isRefusalTitle(base)) return ''
  // 已是中文（无假名）直接用，不再查翻译缓存（媒体库中文标题优先）
  if (!hasKana(base)) return base
  const ident =
    typeof item === 'string' ? { key: base, base, number: '', field: 'title' } : posterIdentity(item)
  const zh = lookupTitle(ident)
  return zh && !isRefusalTitle(zh) ? zh : base
}

/** 读列表/详情共享的中文译文缓存（带番号时按「番号 + 字段」身份键查） */
export function getCachedTitle(base, number = '', field = 'title') {
  const num = normalizeNumber(number)
  return lookupTitle({ key: titleKey(num, field) || base, base, number: num, field })
}

/** 写共享译文缓存并持久化，让列表与详情互相复用、少一次上游请求 */
export function setCachedTitle(base, zh, number = '', field = 'title') {
  if (!base || !zh || isRefusalTitle(zh)) return
  const num = normalizeNumber(number)
  storeTitle({ key: titleKey(num, field) || base, base, number: num, field }, zh)
  // 详情页手动翻译等单条写入保持同步落盘（既有调用方立即读取 localStorage）
  flushPersistedZh()
}

/** FE-03：登出/切账号时清掉内存译文缓存（localStorage 由 api.clearToken 移除） */
export function clearPosterTitleCache() {
  cancelScheduledPersistZh()
  zhCache.value = {}
  seen.clear()
  recentKeys.clear()
  persistDirty = false
}
onSessionCleared(clearPosterTitleCache)

/* ---------------------------------------------------------------
 * 海报标题翻译队列（视口懒触发 + 配置/就绪检查 + 失败退避 + 并发合并）
 * 全部状态（seen / inFlight / failures / queue）都按身份键记录，
 * 同一番号在发现页与广场页之间切换不会重复发请求。
 * --------------------------------------------------------------- */

const MAX_CONCURRENT = 2
const TRANSLATE_CFG_TTL = 30000
const RETRY_BACKOFF_MS = 30000
const MAX_RETRIES = 3
const MAX_BACKOFF_MS = 5 * 60000
const BATCH_SIZE = 50

/** cfg 缓存；保存设置后 api.saveTranslateCfg 会派发事件清掉它 */
let cfgCache = null
let cfgPromise = null
/** FE-11：配置代次；切配置后旧在途配置响应/翻译回写一律丢弃 */
let cfgGeneration = 0
/** FE-09：配置读取失败短退避，避免每次视口触发都打翻译配置接口 */
let cfgFailAt = 0
let cfgFailCount = 0
/** 身份键 → { count, nextAt }：失败后退避，重试有上限，不永久卡死 */
const failures = new Map()
/** 身份键 → Promise：同一身份并发调用合并成一次请求 */
const inFlight = new Map()
/** 只读缓存请求独立合并，不阻止稍后开启翻译。 */
const cacheOnlyInFlight = new Map()
const cacheMissAt = new Map()
const CACHE_MISS_TTL = 60000
const queue = []
let active = 0
/** FE-01：PosterCard 视口触发先进入 50ms 收集队列，统一批量触发 ensurePosterTitles */
const titleQueue = new Map()
let titleQueueTimer = null

function resetTranslateState() {
  cfgGeneration += 1
  cfgCache = null
  cfgPromise = null
  cfgFailAt = 0
  cfgFailCount = 0
  failures.clear()
  cacheMissAt.clear()
  cacheOnlyInFlight.clear()
}

/** FE-29：其它标签页更新了译文 L1 → 按条合并进本页内存缓存，不整表覆盖本地新条目 */
function mergeRemotePersistedZh(raw) {
  if (!raw) return
  let obj
  try {
    obj = JSON.parse(raw)
  } catch {
    return
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return
  const merged = { ...zhCache.value }
  let changed = false
  for (const [key, value] of Object.entries(obj)) {
    if (typeof value !== 'string' || !value || isRefusalTitle(value) || merged[key] === value) continue
    merged[key] = value
    seen.add(key)
    touchCachedKey(key)
    changed = true
  }
  if (changed) zhCache.value = merged
}

function onStorageEvent(event) {
  if (!event || event.key !== STORAGE_KEY) return
  if (event.newValue == null) {
    // 其它标签页登出清空，本页同步清内存
    clearPosterTitleCache()
    return
  }
  mergeRemotePersistedZh(event.newValue)
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('teaching:translate-cfg-changed', resetTranslateState)
  window.addEventListener('pagehide', flushPersistedZh)
  window.addEventListener('storage', onStorageEvent)
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushPersistedZh()
  })
}

export function translateCfgReady(cfg) {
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
  if (cfgFailAt) {
    const backoff = Math.min(
      CFG_FAIL_BACKOFF_MS * 2 ** Math.max(0, cfgFailCount - 1),
      CFG_FAIL_BACKOFF_MAX_MS,
    )
    if (Date.now() - cfgFailAt < backoff) return Promise.resolve(null)
  }
  if (!cfgPromise) {
    const gen = cfgGeneration
    const p = api
      .translateCfg()
      .then((d) => {
        // FE-11：配置已切换，旧响应丢弃
        if (gen !== cfgGeneration) return null
        cfgCache = { cfg: d || null, at: Date.now() }
        cfgFailAt = 0
        cfgFailCount = 0
        // 额度快照 TTL 到期且恢复就绪，允许额度类失败立即重试。
        if (translateCfgReady(d)) {
          for (const [key, failure] of failures) {
            if (failure.quota) failures.delete(key)
          }
        }
        return cfgCache.cfg
      })
      .catch(() => {
        // FE-09：失败不加永久负缓存，只做短退避，过期后允许再试
        if (gen === cfgGeneration) {
          cfgFailCount = Math.min(cfgFailCount + 1, 4)
          cfgFailAt = Date.now()
        }
        return null
      })
    cfgPromise = p
    const clear = () => {
      if (cfgPromise === p) cfgPromise = null
    }
    p.then(clear, clear)
  }
  return cfgPromise
}

function canAttempt(ident) {
  if (lookupTitle(ident)) return false
  if (seen.has(ident.key)) return false
  const f = failures.get(ident.key)
  if (f && f.nextAt > Date.now()) return false
  return true
}

function recordFailure(ident, error = '') {
  const key = ident.key
  const f = failures.get(key) || { count: 0, nextAt: 0 }
  f.quota = /额度|上限|quota|limit|exhaust/i.test(String(error || ''))
  if (f.quota) f.nextAt = Date.now() + CACHE_MISS_TTL
  else {
    f.count = Math.min(f.count + 1, MAX_RETRIES)
    // FE-10：退避上限显式截断，避免大计数把等待拉得无限长
    const delay = f.count >= MAX_RETRIES ? MAX_BACKOFF_MS : RETRY_BACKOFF_MS * f.count
    f.nextAt = Date.now() + Math.min(delay, MAX_BACKOFF_MS)
  }
  failures.set(key, f)
}

function storeTitle(ident, zh) {
  if (!ident || !zh || isRefusalTitle(zh)) return
  const key = ident.key || ident.base
  if (!key) return
  zhCache.value = { ...zhCache.value, [key]: zh }
  touchCachedKey(key)
  seen.add(key)
  failures.delete(key)
  cacheMissAt.delete(key)
  persistZh()
}

function failTitle(ident, error = '') {
  seen.delete(ident.key)
  recordFailure(ident, error)
}

async function runSingleRequest(ident, cacheOnly = false) {
  const gen = cfgGeneration
  try {
    const d = await api.translateTitle(ident.base, false, false, ident.number, ident.field, cacheOnly)
    if (gen !== cfgGeneration) {
      // FE-11：配置已切换，旧在途响应不写回、保留可重试资格
      seen.delete(ident.key)
      return
    }
    if (d && d.ok && d.zh && !isRefusalTitle(d.zh)) storeTitle(ident, d.zh)
    else if (cacheOnly) cacheMissAt.set(ident.key, Date.now())
    else failTitle(ident, (d && d.error) || (d && d.zh ? '译文被上游内容审核拦截，未写入缓存' : ''))
  } catch (error) {
    if (gen !== cfgGeneration) {
      seen.delete(ident.key)
      return
    }
    if (cacheOnly) cacheMissAt.set(ident.key, Date.now())
    else failTitle(ident, error && error.message)
  }
}

/**
 * FE-04：批量接口失败/不可用时回退逐条请求，加三条闸：
 * 总数上限 FALLBACK_MAX_JOBS、并发上限 FALLBACK_CONCURRENCY、总超时 FALLBACK_TOTAL_MS。
 * 未轮到或被总超时截断的任务退回 seen，下次进入视口还能重试。
 */
async function runFallbackSingles(jobs, cacheOnly) {
  const limit = Math.min(jobs.length, FALLBACK_MAX_JOBS)
  const started = Date.now()
  let next = 0
  const deadline = started + FALLBACK_TOTAL_MS
  const worker = async () => {
    for (;;) {
      if (next >= limit) return
      const left = deadline - Date.now()
      if (left <= 0) return
      const job = jobs[next++]
      let timer = null
      const timedOut = await Promise.race([
        runSingleRequest(job.ident, cacheOnly).then(() => false),
        new Promise((resolve) => {
          timer = setTimeout(() => resolve(true), left)
          if (timer && typeof timer.unref === 'function') timer.unref()
        }),
      ])
      if (timer) clearTimeout(timer)
      if (timedOut) return
    }
  }
  const n = Math.max(1, Math.min(FALLBACK_CONCURRENCY, limit))
  await Promise.all(Array.from({ length: n }, () => worker()))
  for (let i = next; i < jobs.length; i++) seen.delete(jobs[i].key)
}

async function runBatch(idents, { cacheOnly = false } = {}) {
  const flights = cacheOnly ? cacheOnlyInFlight : inFlight
  const jobs = []
  for (const ident of idents) {
    if (flights.has(ident.key)) continue
    if (!cacheOnly) seen.add(ident.key)
    let finish
    const promise = new Promise((resolve) => {
      finish = () => resolve(true)
    })
    flights.set(ident.key, promise)
    jobs.push({ key: ident.key, ident, promise, finish })
  }
  if (!jobs.length) return

  let results = null
  const gen = cfgGeneration
  try {
    const d = await api.translateBatch(
      jobs.map((job) => ({
        text: job.ident.base,
        number: job.ident.number,
        field: job.ident.field,
        ...(cacheOnly ? { cache_only: true } : {}),
      })),
    )
    if (d && Array.isArray(d.results)) results = d.results
  } catch {
    results = null
  }

  try {
    if (gen !== cfgGeneration) {
      // FE-11：配置切换后丢弃这一批旧配置下的结果
      for (const job of jobs) seen.delete(job.key)
    } else if (results) {
      jobs.forEach((job, i) => {
        const r = results[i]
        if (r && r.ok && r.zh && !isRefusalTitle(r.zh)) storeTitle(job.ident, r.zh)
        else if (cacheOnly) cacheMissAt.set(job.key, Date.now())
        else failTitle(job.ident, (r && r.error) || (r && r.zh ? '译文被上游内容审核拦截，未写入缓存' : ''))
      })
    } else {
      // 批量接口不可用（旧后端）或请求失败 → 回退逐条 translateTitle（受上限/并发/总超时约束）
      await runFallbackSingles(jobs, cacheOnly)
    }
  } finally {
    for (const job of jobs) {
      if (flights.get(job.key) === job.promise) flights.delete(job.key)
      job.finish()
    }
  }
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
  try {
    if (!job.cancelled) await runSingleRequest(job.ident)
  } finally {
    if (inFlight.get(job.key) === job.promise) inFlight.delete(job.key)
    job.finish()
  }
}

function enqueueBase(ident) {
  if (inFlight.has(ident.key)) return inFlight.get(ident.key)
  seen.add(ident.key)
  let finish
  const promise = new Promise((resolve) => {
    finish = () => resolve(true)
  })
  const job = { key: ident.key, ident, promise, finish, cancelled: false }
  inFlight.set(ident.key, promise)
  queue.push(job)
  pumpQueue()
  return promise
}

/**
 * 翻译队列里尚未发出的请求按当前页面列表过滤：切页/切筛选时取消已不在列表里的
 * 排队任务（保证不发无谓请求、也不把取消项永久记进 seen）。
 * keep 集合按身份键（番号 + 字段 / 归一化原文）匹配，不再按原文文本匹配。
 * 不发新请求 —— 是否翻译由 PosterCard 进入视口时单独触发。
 */
export function syncPosterTitleScope(items) {
  const keep = new Set()
  for (const it of items || []) {
    const ident = posterIdentity(it)
    if (ident.key) keep.add(ident.key)
  }
  for (let i = queue.length - 1; i >= 0; i--) {
    const job = queue[i]
    if (keep.has(job.key)) continue
    queue.splice(i, 1)
    job.cancelled = true
    if (inFlight.get(job.key) === job.promise) inFlight.delete(job.key)
    seen.delete(job.key)
    job.finish()
  }
  // FE-01：收集窗内已从列表移出的条目标题也不再发
  for (const key of [...titleQueue.keys()]) {
    if (!keep.has(key)) titleQueue.delete(key)
  }
}

/** FE-01：海报卡进入视口触发 → 50ms 收集窗合并成一批 ensurePosterTitles。 */
export function enqueuePosterTitle(item) {
  if (!item) return
  const ident = posterIdentity(item)
  if (!ident.key) return
  titleQueue.set(ident.key, item)
  if (titleQueueTimer) return
  titleQueueTimer = setTimeout(() => {
    titleQueueTimer = null
    void flushPosterTitleQueue()
  }, CARD_TITLE_QUEUE_MS)
  if (titleQueueTimer && typeof titleQueueTimer.unref === 'function') titleQueueTimer.unref()
}

/** 立即把收集队列里的条目一次性批量触发（强制 flush）。 */
export function flushPosterTitleQueue() {
  if (titleQueueTimer) {
    clearTimeout(titleQueueTimer)
    titleQueueTimer = null
  }
  if (!titleQueue.size) return Promise.resolve()
  const items = [...titleQueue.values()]
  titleQueue.clear()
  return ensurePosterTitles(items)
}

/**
 * 后台把标题翻成中文（批量接口优先，按身份键去重，翻好一条更新一条，不挡渲染）。
 * 先检查翻译开关与今日额度；未就绪时只读后端缓存，不触上游。
 */
export async function ensurePosterTitles(items) {
  const fresh = []
  const seenKeys = new Set()
  for (const it of items || []) {
    const ident = posterIdentity(it)
    if (!ident.base || !ident.key || !hasKana(ident.base)) continue
    if (seenKeys.has(ident.key) || lookupTitle(ident)) continue
    seenKeys.add(ident.key)
    fresh.push(ident)
  }
  if (!fresh.length) return

  const cfg = await getTranslateConfig()
  const cacheOnly = !translateCfgReady(cfg)
  const flights = cacheOnly ? cacheOnlyInFlight : inFlight
  const tasks = []
  const toRun = []
  for (const ident of fresh) {
    if (flights.has(ident.key)) tasks.push(flights.get(ident.key))
    else if (cacheOnly) {
      const missedAt = cacheMissAt.get(ident.key)
      if (!lookupTitle(ident) && (missedAt === undefined || Date.now() - missedAt >= CACHE_MISS_TTL)) {
        toRun.push(ident)
      }
    } else if (canAttempt(ident)) toRun.push(ident)
  }

  const useBatch = typeof api.translateBatch === 'function'
  for (let i = 0; i < toRun.length; i += BATCH_SIZE) {
    const chunk = toRun.slice(i, i + BATCH_SIZE)
    if (useBatch || cacheOnly) tasks.push(runBatch(chunk, { cacheOnly }))
    else for (const ident of chunk) tasks.push(enqueueBase(ident))
  }
  await Promise.all(tasks)
  // 批量触发结束后同步落盘一次（既有「翻完立即可从 localStorage 读到」契约不变）
  if (persistDirty) flushPersistedZh()
}

export { zhCache }
