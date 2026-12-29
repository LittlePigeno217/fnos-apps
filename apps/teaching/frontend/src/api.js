import { pageVisible } from './composables/riskPolicy.js'
import { updateRisk, riskState } from './composables/riskState.js'
import {
  TOKEN_KEY,
  PAGE_KEY,
  POSTER_ZH_KEY,
  DETAIL_CACHE_KEY,
} from './composables/storageKeys.js'
import { notifySessionCleared } from './composables/sessionCache.js'
/**
 * API 客户端。
 *
 * fnOS 网关以 /app/teaching 前缀转发，后端中间件会剥掉前缀，
 * 所以前端所有请求都必须带这个前缀；站点根的 /api 是别的服务。
 */

/** 应用挂载前缀（与 fnOS 网关、后端 APP_PREFIX 一致）。 */
export const APP_PREFIX = '/app/teaching'

/** 后端要求的同源 UI 标记头，用来免令牌访问（fnOS 内置 WebView）。 */
export const UI_HEADER = 'X-Teaching-UI'

/** 拼出带前缀的接口地址。 */
export function apiUrl(path = '') {
  return APP_PREFIX + '/api' + path
}

/**
 * 图片代理地址（<img> 无法带自定义头，后端 /api/img 是匿名路由）。
 * 必须带应用前缀，否则会打到站点根的 /api/img。
 * 已是本地代理地址（带或不带前缀）时归一化返回，绝不二次包裹。
 */
export function imgProxyUrl(url) {
  const raw = String(url || '')
  if (!raw) return ''
  if (raw.startsWith(APP_PREFIX + '/api/img')) return raw
  if (raw.startsWith('/api/img')) return APP_PREFIX + raw
  return apiUrl('/img') + '?url=' + encodeURIComponent(raw)
}

/**
 * 图片地址统一入口：所有 <img src> 都走这里。
 *
 * 规则：
 * - data: / blob: 本地数据原样返回（不进代理）；
 * - 已带 /app/teaching 前缀的本地地址原样返回（含本地 /api/img 代理，绝不二次包裹）；
 * - 站点根相对 /api/...（后端给的 /api/img?...、/api/actor-img?... 等）补应用前缀；
 * - http(s) 外链统一走本地 /api/img 代理，不再让浏览器直连外链
 *   （读后端缓存、绕开图床防盗链、省移动端流量）；
 * - 协议相对 //host/... 按 https 外链处理；
 * - 其它相对路径原样返回。
 */
export function imgUrl(url) {
  const raw = String(url || '')
  if (!raw) return ''
  if (raw.startsWith('data:') || raw.startsWith('blob:')) return raw
  if (raw.startsWith(APP_PREFIX + '/')) return raw
  if (raw.startsWith('/api/')) return APP_PREFIX + raw
  if (/^https?:\/\//i.test(raw)) return imgProxyUrl(raw)
  if (raw.startsWith('//')) return imgProxyUrl('https:' + raw)
  return raw
}

/**
 * 历史名称：原用于给后端返回的图片地址补前缀。
 * 现有调用点全部是图片地址，统一委托给 imgUrl ——
 * 外链也会走 /api/img 本地代理，不再原样透传。
 * 非图片资源请直接用 apiUrl() 或相对路径，不要借用这里。
 */
export function mediaUrl(url) {
  return imgUrl(url)
}

const storageMemory = new Map()
let storageAvailable = true

function safeStorageGet(key) {
  if (storageAvailable) {
    try {
      const value = localStorage.getItem(key)
      if (value === null) storageMemory.delete(key)
      else storageMemory.set(key, value)
      return value
    } catch { storageAvailable = false }
  }
  return storageMemory.get(key) ?? null
}

function safeStorageSet(key, value) {
  storageMemory.set(key, String(value))
  if (storageAvailable) {
    try { localStorage.setItem(key, String(value)) }
    catch { storageAvailable = false }
  }
}

function safeStorageRemove(key) {
  storageMemory.delete(key)
  if (storageAvailable) {
    try { localStorage.removeItem(key) }
    catch { storageAvailable = false }
  }
}

/** 会话失效或访问被拒绝（401/403）回调：由 App.vue 注册，退回令牌登录页。 */
let _onUnauthorized = null
export function setUnauthorizedHandler(fn) {
  _onUnauthorized = typeof fn === 'function' ? fn : null
}

function _handleUnauthorized() {
  clearToken()
  try {
    _onUnauthorized?.()
  } catch {
    /* 回调异常不影响抛出鉴权错误 */
  }
}

export function getToken() {
  return safeStorageGet(TOKEN_KEY) || ''
}
export function setToken(t) {
  safeStorageSet(TOKEN_KEY, t)
}
export function clearToken() {
  safeStorageRemove(TOKEN_KEY)
  clearPageCache()
  // 登出/切账号隔离（FE-03）：页面缓存之外，详情与海报译文一并清掉
  safeStorageRemove(POSTER_ZH_KEY)
  safeStorageRemove(DETAIL_CACHE_KEY)
  notifySessionCleared()
}
/** 仅清页面缓存，不动令牌：403 同源/权限被拒时避免返回旧账号页面 */
export function clearPageCache() {
  pages.clear()
  flights.clear()
  safeStorageRemove(PAGE_KEY)
}

export class ApiError extends Error {
  constructor(message, status, code = '') {
    super(message)
    this.status = status
    /** 后端错误码（如 unauthorized / auth_expired），用于区分「鉴权失败」与网络错误 */
    this.code = code
  }
}

async function reqOnce(
  path,
  { method = 'GET', body, params, timeout = 90000, signal } = {},
) {
  let url = apiUrl(path)

  if (params) {
    const sp = new URLSearchParams()
    for (const [k, v] of Object.entries(params)) {
      if (Array.isArray(v)) {
        for (const item of v) {
          if (item !== undefined && item !== null && item !== '') sp.append(k, String(item))
        }
        continue
      }
      if (v !== undefined && v !== null && v !== '') sp.append(k, String(v))
    }
    const s = sp.toString()
    if (s) url += '?' + s
  }

  const headers = { Accept: 'application/json', [UI_HEADER]: '1' }
  // 令牌兜底：fnOS 内置 WebView 靠上面的 UI 头免令牌，但保留手动令牌
  // 登录（外部浏览器/调试）能力，逻辑不变。
  const t = getToken()
  if (t) headers.Authorization = `Bearer ${t}`
  if (body) headers['Content-Type'] = 'application/json'

  // 写操作（会真的改状态）才谈得上「操作可能已成功」。
  // GET 是只读的，超时了就是没拿到数据，绝不能让用户以为已经成功。
  const isWrite = method !== 'GET'

  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeout)
  let onExternalAbort = null
  if (signal) {
    if (signal.aborted) ctrl.abort()
    else {
      onExternalAbort = () => ctrl.abort()
      signal.addEventListener('abort', onExternalAbort, { once: true })
    }
  }

  try {
    const r = await fetch(url, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    })

    if (r.status === 401) {
      _handleUnauthorized()
      throw new ApiError('登录已失效', 401, 'unauthorized')
    }
    if (r.status === 403) {
      // 403 是权限/同源被拒（如跨站写请求、非管理员写），不是会话失效：
      // 绝不能走 _handleUnauthorized 清令牌，否则会把普通拒绝升级成真 401。
      clearPageCache()
      let message = '访问被拒绝'
      let code = 'forbidden'
      try {
        const body = JSON.parse(await r.text())
        message = body?.error?.message || body?.message || message
        code = body?.error?.code || code
      } catch {
        /* 非 JSON 响应用默认文案 */
      }
      throw new ApiError(message, 403, code)
    }

    const text = await r.text()
    let d
    try {
      d = text ? JSON.parse(text) : null
    } catch {
      // 走到这里说明响应不是 JSON —— 通常是反向代理吐的 HTML 错误页
      // （502/504 最常见），也可能是后端在返回响应前就挂了。
      //
      // ⚠️ 只有**写操作**才谈得上「可能已成功」。
      //   实测 PT 下载撞上反代超时，用户看到「响应异常 502」，
      //   但 qB 里种子已经在了 —— 写操作必须把这点说清楚，
      //   否则用户会重复点击，白白消耗站点下载额度。
      //
      //   但 GET 请求（打开详情页、刷榜单、查下载列表）是只读的，
      //   超时/502 就是纯粹没拿到数据，不存在「操作可能已成功」。
      //   原来不分读写一律加这句话，导致用户打开详情页失败时
      //   被提示「操作可能已成功，请到下载器确认」—— 完全牛头不对马嘴。
      const hint =
        isWrite && (r.status === 502 || r.status === 504)
          ? '（可能是等待时间过长被反代切断，操作可能已成功，请到下载器确认再重试）'
          : ''
      throw new ApiError(`响应异常 (HTTP ${r.status})${hint}`, r.status)
    }

    if (r.status === 429 || d?.data?.reason) {
      const reason = d?.data?.reason || 'rate_limited'
      const scope = d?.data?.scope || (['warmup', 'serial_busy', 'prefetch_disabled'].includes(reason) ? 'request' : 'site')
      const global = scope === 'site' && ['banned', 'rate_limited', 'quota_min', 'quota_hour', 'quota_day'].includes(reason)
      const local = scope !== 'site'
      if (global || local) updateRisk({ ...d.data, blocked: global,
        reason, scope, reason_text: d.message || 'JavDB 暂停访问',
        left_sec: Number(d?.data?.left_sec) || 0 })
    }
    if (d?.data?.javdb?.budget) updateRisk(d.data.javdb.budget)
    if (path === '/javdb/settings' && d?.data?.risk_mode) riskState.mode = d.data.risk_mode
    if (!d) throw new ApiError('空响应', r.status)
    if (d.success === false) {
      const error = new ApiError(d.message || '请求失败', r.status, d.data?.reason || '')
      error.data = d.data
      throw error
    }
    if (riskState.scope !== 'site' && riskState.reason)
      updateRisk({ blocked: false, reason: '', reason_text: '', left_sec: 0, scope: 'site' })

    // 原生网关/auth 中间件用 {ok:false,error:{code,message}} 报错，
    // 例如未登录时吞掉 UI 头会返回「未登录：请从 fnOS 桌面打开应用」。
    // 直接展示它，不要退化成没信息量的「响应格式异常」。
    if (d.ok === false && d.error && d.error.message) {
      throw new ApiError(
        String(d.error.message).slice(0, 200),
        r.status,
        String(d.error.code || ''),
      )
    }

    // 后端偶发返回 FastAPI 校验错误 {detail:[...]}（没有 success/data）。
    // 过去这里直接 return d.data（undefined），调用方读 d.ok 就炸出
    // “Cannot read properties of undefined”。这里统一转成可读错误。
    if (!Object.prototype.hasOwnProperty.call(d, 'data')) {
      const detail = d.detail
      let msg = '请求失败（响应格式异常）'
      if (typeof detail === 'string' && detail) msg = detail
      else if (Array.isArray(detail) && detail.length) {
        msg = detail.map(x => (x && (x.msg || x.message)) || '参数错误').join('；')
      } else if (detail && typeof detail === 'object' && (detail.msg || detail.message)) {
        msg = detail.msg || detail.message
      }
      throw new ApiError(String(msg).slice(0, 200), r.status)
    }

    // ⚠️ 2026-12-08：把后端 message 一并挂到返回值上（非枚举，不影响既有解构）。
    //   后端会用 message 表达「这次是重新下载」这类语义，
    //   调用方硬编码「已推送」会丢掉这个信息。
    if (d.data && typeof d.data === 'object' && d.message) {
      try {
        Object.defineProperty(d.data, 'message', {
          value: d.message,
          enumerable: false,
          configurable: true,
        })
      } catch {
        /* 冻结对象等极端情况，忽略 */
      }
    }
    return d.data
  } catch (e) {
    if (e.name === 'AbortError') {
      if (signal?.aborted) throw new ApiError('请求已取消', 0, 'aborted')
      throw new ApiError('请求超时', 0)
    }
    throw e
  } finally {
    clearTimeout(timer)
    if (signal && onExternalAbort) signal.removeEventListener('abort', onExternalAbort)
  }
}

// 所有 GET 按路径/参数合并在途请求；写操作不合并。
const flights = new Map()
const pages = new Map()
try {
  for (const [key, row] of JSON.parse(safeStorageGet(PAGE_KEY) || '[]').slice(-20)) {
    if (Date.now() - row.at < 7 * 86400000) pages.set(key, row)
  }
} catch { /* 无痕模式只使用内存 */ }

/** FE-05：GET 遇到 5xx/网络抖动时的有限退避重试（429 已在响应处理里写入 riskState，不在这里空转）。 */
const GET_RETRY_MAX = 2
const GET_RETRY_BASE_MS = 150
function getRetryable(error) {
  if (!error || error.status === 401 || error.status === 403) return false
  if (error.code === 'aborted') return false
  const s = Number(error.status || 0)
  if (s === 0 || s >= 500) return true
  return false
}
async function reqGetWithRetry(path, options) {
  let attempt = 0
  for (;;) {
    try {
      return await reqOnce(path, options)
    } catch (error) {
      if (attempt >= GET_RETRY_MAX || !getRetryable(error)) throw error
      if (options.signal?.aborted) throw error
      await new Promise((resolve) => setTimeout(resolve, GET_RETRY_BASE_MS * (attempt + 1)))
      attempt += 1
    }
  }
}

function req(path, options = {}) {
  if (options.method && options.method !== 'GET') return reqOnce(path, options)
  // 带外部 signal 的 GET（搜索页切词取消）：不合并到共享在途/页面缓存，避免取消影响其他调用方
  if (options.signal) return reqOnce(path, options)
  const key = path + JSON.stringify(options.params || {})
  if (flights.has(key)) return flights.get(key)
  const cachedRoute = ['/discover', '/discover-cli', '/discover-anon', '/rankings', '/search', '/tag-search'].includes(path)
  const row = cachedRoute ? pages.get(key) : null
  // 页面缓存仅作普通错误/暂停时的兜底，不能跳过后端鉴权。
  if (cachedRoute && (riskState.blocked || !pageVisible())) {
    if (row) return Promise.resolve({ ...row.data, stale: true, refresh_deferred: true })
    return Promise.reject(new Error(riskState.reason_text || '页面已暂停，请手动操作'))
  }
  // 有旧页面可兜底时才重试（无缓存的新请求保持单次，错误直接反馈更快）
  const request = () => (row ? reqGetWithRetry(path, options) : reqOnce(path, options))
  const task = request().then(data => {
    if (cachedRoute && data) {
      pages.delete(key)
      pages.set(key, { at: Date.now(), data })
      if (pages.size > 20) pages.delete(pages.keys().next().value)
      try { safeStorageSet(PAGE_KEY, JSON.stringify([...pages])) } catch { /* 序列化失败时只使用内存 */ }
    }
    return data
  }).catch(error => {
    if (error.status === 401 || error.status === 403) throw error
    if (row) return { ...row.data, stale: true, refresh_deferred: true, refresh_failed: true }
    throw error
  }).finally(() => flights.delete(key))
  flights.set(key, task)
  return task
}

export const api = {
  // 首屏
  bootstrap: () => req('/bootstrap'),
  /** 前端包指纹：切回应用 / 切页签时比对，变了就自动刷新拿新前端 */
  uiVersion: () => req('/ui-version'),
  javdbLogin: (username, password) =>
    req('/javdb/login', { method: 'POST', body: { username, password }, timeout: 60000 }),
  // 2026-12-15：javdb-cli 的 App 协议已被服务端封禁（AppVersion 硬编码 1.9.28），
  // 改走官网 Web 会话：①取验证码（无参）②账号密码+验证码提交登录。
  javdbCaptcha: () => req('/javdb/captcha', { method: 'POST', timeout: 60000 }),
  javdbWebLogin: (username, password, captchaKey, code) =>
    req('/javdb/web-login', {
      method: 'POST',
      body: { username, password, captchaKey, code },
      timeout: 90000,
    }),
  // 网页登录成功后顺带登录 CLI 备用通道（本地 OCR，最坏需十几秒到两分钟）
  javdbCliLogin: (username, password) =>
    req('/javdb/cli-login', {
      method: 'POST',
      body: { username, password },
      timeout: 120000,
    }),
  javdbLogout: () => req('/javdb/logout', { method: 'POST' }),
  javdbClearBan: () => req('/javdb/clear-ban', { method: 'POST' }),

  // 榜单 / 演员 / 搜索
  rankings: (period = 'week', kind = 'censored') =>
    req('/rankings', { params: { period, kind } }),
  /**
   * 发现页分类最新（分页）：kind=censored/uncensored/western/fc2/anime，page 从 1 起。
   * filters 全部可选（year/has_magnets/sort/main/order/tag）；
   * main/tag 为数组可重复传参；不传筛选时请求与旧版一致。
   */
  discover: (kind = 'censored', page = 1, filters = {}) => {
    const f = filters || {}
    const params = { kind, page, priority: 'discover' }
    if (f.year) params.year = String(f.year)
    if (f.has_magnets) params.has_magnets = 'true'
    if (f.sort) params.sort = f.sort
    if (Array.isArray(f.main) && f.main.length) params.main = f.main
    if (f.order) params.order = f.order
    if (Array.isArray(f.tag) && f.tag.length) params.tag = f.tag
    return req('/discover', { params })
  },
  actors: (page = 1, kind = 'censored') =>
    req('/actors', { params: { page, kind } }),
  /** 当前用户已授权给本应用的目录（只列已授权，不扫盘）。 */
  accessibleDirs: () => req('/accessible-dirs'),
  favs: () => req('/favs'),
  favAdd: (body) => req('/favs', { method: 'POST', body }),
  favDel: (name) => req(`/favs?name=${encodeURIComponent(name)}`, { method: 'DELETE' }),
  actor: (name, page = 1, limit = 30, tag = '', jid = '') =>
    req('/actor', { params: { name, page, limit, tag, jid } }),
  /**
   * 搜索番号。filters 全部可选（type/zone/cnsub/hd/min_size/sort/page）；
   * 不传筛选时请求与旧版一致。
   */
  search: (keyword, filters = {}, opts = {}) => {
    const f = filters || {}
    const params = { keyword }
    if (f.type) params.type = f.type
    if (f.zone) params.zone = f.zone
    if (f.cnsub) params.cnsub = 'true'
    if (f.hd) params.hd = 'true'
    if (f.min_size) params.min_size = f.min_size
    if (f.sort) params.sort = f.sort
    if (Number(f.page) > 1) params.page = Number(f.page)
    // FE-02：支持外部 signal，切词/离开页面时可取消在途搜索
    return req('/search', { params, ...(opts.signal ? { signal: opts.signal } : {}) })
  },
  /** 影片评论（命令行通道，按需分页）。 */
  comments: (number, page = 1, limit = 20, id = '') =>
    req('/comments', {
      params: id ? { id, page, limit } : { number, page, limit },
    }),
  javdbEntity: (kind, ref, opts = {}) => {
    const o = opts || {}
    const params = { kind, ref }
    if (Number(o.page) > 1) params.page = Number(o.page)
    if (o.limit) params.limit = Number(o.limit)
    if (o.zone) params.zone = o.zone
    if (o.sort) params.sort = o.sort
    if (o.order) params.order = o.order
    if (o.has_magnets) params.has_magnets = 'true'
    return req('/javdb/entity', { params })
  },
  javdbCollections: (kind = 'makers') => req('/javdb/collections', { params: { kind } }),
  javdbTop250: (opts = {}) => {
    const o = opts || {}
    const params = {}
    if (Number(o.page) > 1) params.page = Number(o.page)
    if (o.limit) params.limit = Number(o.limit)
    if (o.zone) params.zone = o.zone
    if (o.year) params.year = o.year
    if (Number(o.start_from) > 1) params.from = Number(o.start_from)
    if (o.ignore_watched) params.ignore_watched = 'true'
    if (o.has_magnets) params.has_magnets = 'true'
    return req('/javdb/top250', { params })
  },
  javdbPersonal: (kind = 'want', hasMagnets = false) =>
    req('/javdb/personal', {
      params: { kind, ...(hasMagnets ? { has_magnets: 'true' } : {}) },
    }),
  javdbLists: (page = 1, limit = 20, sortBy = '') =>
    req('/javdb/lists', {
      params: { page, limit, ...(sortBy ? { sort_by: sortBy } : {}) },
    }),
  javdbListShow: (ref) => req('/javdb/lists/show', { params: { ref } }),
  javdbListsSearch: (keyword, page = 1, limit = 20, zone = 'all') =>
    req('/javdb/lists/search', { params: { keyword, page, limit, zone } }),
  javdbListsRelated: (number, page = 1, limit = 20, useId = false) =>
    req('/javdb/lists/related', {
      params: { number, page, limit, ...(useId ? { use_id: 'true' } : {}) },
    }),
  javdbAssets: (number, type = '', selector = '') =>
    req('/javdb/assets', {
      params: { number, ...(type ? { type } : {}), ...(selector ? { selector } : {}) },
    }),
  javdbImageSearch: (image, filename = '') =>
    req('/javdb/image-search', {
      method: 'POST',
      body: { image, filename },
      timeout: 120000,
    }),
  javdbModels: () => req('/javdb/models'),
  javdbModelInstall: (ref) =>
    req('/javdb/models/install', { method: 'POST', body: { ref }, timeout: 180000 }),
  javdbCliUpdate: () => req('/javdb/cli-update', { timeout: 60000 }),
  javdbAccounts: () => req('/javdb/accounts'),
  /** 类别标签清单（搜索页热门标签入口）。 */
  tags: (refresh = false) => req('/tags', { params: { refresh: refresh ? 1 : 0 } }),
  catalogCli: () => req('/tags-cli'),
  tagsAnon: () => req('/tags-anon'),
  discoverCli: (kind = 'censored', page = 1, filters = {}) =>
    req('/discover-cli', { params: { ...filters, month: undefined, kind, page } }),
  discoverAnon: (kind = 'censored', page = 1, filter = '') =>
    req('/discover-anon', { params: { kind, page, filter } }),
  /** 按类别标签搜影片（叠加 kind 分类）。tag 形如「c2:158」。 */
  tagSearch: (tag, page = 1, kind = 'censored') =>
    req('/tag-search', { params: { tag, page, kind } }),
  detail: (number, mid = '', withMagnets = false, priority = 'user') =>
    req('/detail', {
      params: { number, mid, priority, with_magnets: withMagnets ? 'true' : '' },
      timeout: 45000,
    }),
  /** 分段读取第一段：只读后端内存缓存（已加工成前端契约字段），不触发 javdb 网络请求。 */
  detailQuick: (number, mid = '', withMagnets = false) =>
    req('/detail/quick', {
      params: { number, mid, with_magnets: withMagnets ? 'true' : '' },
      // 纯内存命中应毫秒级返回；超时快速放弃，完整详情请求仍在进行
      timeout: 20000,
    }),

  /**
   * 详情页的 PT 种子补充查询。
   *
   * ⚠️ 2026-12-07 从 /detail 拆出来：缓存没命中时要实时向馒头/Rousi
   * 按番号搜索，实测 Rousi 读超时能卡满 46 秒，把 /detail 拖成 502。
   * 现在详情页先秒开（只带广场缓存命中的种子），这个请求再补齐实时搜索的结果。
   * 后端内部有 12 秒总预算 + 并行，单站卡死不拖累整页。
   */
  detailPt: (number) => req('/detail/pt', { params: { number } }),

  /**
   * 详情页的外部 BT 源补充查询。
   *
   * 单独一个请求，不塞进 /detail —— 外部源（Prowlarr/Jackett）单次检索
   * 要 2-6 秒，放进首屏会把详情页从秒开拖成转圈。
   */
  detailBt: (number) => req('/detail/bt', { params: { number } }),

  /**
   * 长缩略图（剧情长条图）URL —— 只解析不下载。
   *
   * 后端抓 projectjav / javfree 两个源，可能 5~15 秒，所以超时给足 25 秒。
   * force=1 绕过 7 天缓存（前端「重试」按钮用）。
   */
  longImage: (number, force = false) =>
    req('/longimage', { params: force ? { number, force: 1 } : { number }, timeout: 25000 }),

  /** 手动重试一条排队/失败的下载 */
  downloadsRetry: (key) => req('/downloads/retry', { method: 'POST', body: { key } }),
  // 任务操作（2026-12-10 新增）
  downloadsPause: (key) => req('/downloads/pause', { method: 'POST', body: { key } }),
  downloadsResume: (key) => req('/downloads/resume', { method: 'POST', body: { key } }),
  downloadsRemove: (key, deleteFiles = false) =>
    req('/downloads/remove', { method: 'POST', body: { key, delete_files: deleteFiles } }),
  downloadsClearDeleted: () => req('/downloads/clear-deleted', { method: 'POST', body: {} }),

  // PT 广场：跨站浏览最新发布（按番号聚合）
  // 返回字段：items / sites / total / shown / page / has_more / messages / keyword；
  // 传 tag 时追加 tag（规范键，如 role:158）/ tag_name / tag_group（中文组名）/
  // tag_mode（固定 'title_keyword'，题材按标题关键词查找）。
  // 单番号补封面（前端串行队列用，见 composables/coverQueue.js）
  ptSquareCover: (number) =>
    req('/pt-square/cover', { params: { number }, timeout: 30000 }),

  ptSquare: ({
    page = 1, kind = 'all', keyword = '', sites = '', fresh = 0,
    aiOnly = 0, freeOnly = 0, cnsubOnly = 0, res4k = 0, limit = 0, tag = '',
  } = {}) =>
    req('/pt-square', {
      params: {
        page, kind, keyword, sites, fresh,
        ai_only: aiOnly, free_only: freeOnly,
        cnsub_only: cnsubOnly, res4k,
        ...(tag ? { tag } : {}),
        // limit 必须传：后端聚合可能远多于前端要显示的条数
        // （实测搜 SSIS 聚合出 88 组，前端只画 40 张，剩下的静默丢弃且分页错乱）
        ...(limit ? { limit } : {}),
      },
    }),

  magnetDownload: (body) => req('/magnet/download', { method: 'POST', body }),

  ptSquareDownload: (torrent) =>
    req('/pt-square/download', { method: 'POST', body: torrent }),

  // 设置：规则
  rule: () => req('/rule'),
  saveRule: (patch) => req('/rule', { method: 'POST', body: patch }),

  // ⚠️ 2026-12-10 通知推送相关 API 已移除
  // 面板整个删掉了：本服务是独立进程，没有宿主页面的 post_message 通道，
  // 13 个渠道一个都发不出去。后端 /api/notify 接口保留（配置仍可存），
  // 只是前端不再暴露入口。

  // 系统
  check: (refresh = false) => req('/check', { params: { refresh: refresh ? 1 : 0 } }),

  // 任务 / 下载
  tasks: () => req('/tasks'),
  taskDownload: (payload) => req('/tasks/download', { method: 'POST', body: payload }),
  acquire: (keyword) => req('/tasks/acquire', { method: 'POST', body: { keyword } }),
  downloads: (limit = 100, fresh = 0) => req('/downloads', { params: { limit, fresh } }),
  downloadResourceDir: (key) => req('/downloads/resource-dir', { params: { key } }),

  // 台账
  subs: () => req('/subs'),
  memory: () => req('/memory'),

  // 订阅（2026-12-14：持久化 + 半自动定时检查）
  // ⚠️ subs 是列表；下面这些是增删改查，别混用
  logs: (limit = 2000) => req('/logs', { params: { limit } }),
  listSubs: () => req('/subs'),
  // category 为可选；后端按 keyword 去重，返回 data.existed 表示已订阅
  addSub: (keyword, note = '', category = '') => req('/subs/add', { method: 'POST', body: { keyword, note, category } }),
  updateSub: (id, patch) => req('/subs/update', { method: 'POST', body: { id, ...patch } }),
  batchSubs: (ids, action, extra = {}) => req('/subs/batch', { method: 'POST', body: { ids, action, ...extra } }),
  addSubCategory: (name) => req('/subs/category/add', { method: 'POST', body: { name } }),
  renameSubCategory: (name, new_name) => req('/subs/category/rename', { method: 'POST', body: { name, new_name } }),
  delSubCategory: (name) => req('/subs/category/del', { method: 'POST', body: { name } }),
  delSub: (id) => req('/subs/del', { method: 'POST', body: { id } }),
  setSubAuto: (id, auto) => req('/subs/auto', { method: 'POST', body: { id, auto } }),
  markSubRead: (id) => req('/subs/mark-read', { method: 'POST', body: { id } }),
  checkSub: (id, force = false) => req('/subs/check', { method: 'POST', body: { id, force: !!force } }),
  checkSubs: () => req('/subs/check', { method: 'POST', body: {} }),
  subsStatus: () => req('/subs/status'),
  saveSubsConf: (patch) => req('/subs/conf', { method: 'POST', body: patch }),
  // 缓存
  cache: () => req('/cache'),
  saveCache: (maxGb, cacheRoot) =>
      req('/cache', { method: 'POST', body: { max_gb: maxGb, cache_root: cacheRoot } }),
  purgeCache: () => req('/cache/purge', { method: 'POST' }),
  cleanCache: () => req('/cache/clean', { method: 'POST' }),

  // 刮削
  scrape: () => req('/scrape'),
  saveScrape: (conf) => req('/scrape', { method: 'POST', body: { conf } }),
  runScrape: (force = false) => req('/scrape/run', { method: 'POST', body: { force } }),
  testScrape: (number) => req('/scrape/test', { method: 'POST', body: { number } }),
  forgetScrape: (path) => req('/scrape/forget', { method: 'POST', body: { path } }),

  // 媒体库关联（Emby / 飞牛影视 / 网盘媒体库）
  libraryStatus: (numbers, refresh = false) =>
    req('/library/status', {
      params: {
        numbers: Array.isArray(numbers) ? numbers.join(',') : String(numbers || ''),
        ...(refresh ? { refresh: 1 } : {}),
      },
      timeout: 20000,
    }),
  libraryConfig: () => req('/library/config'),
  saveLibraryConfig: (conf) => req('/library/config', { method: 'POST', body: { conf } }),
  libraryTest: (provider = 'emby') =>
    req('/library/test', { params: { provider }, timeout: 20000 }),
  libraryLink: (body) => req('/library/link', { method: 'POST', body }),
  libraryUnlink: (body) => req('/library/unlink', { method: 'POST', body }),
  /** Emby 主图代理地址（匿名接口，浏览器 <img> 可直接加载） */
  libraryImageUrl: (itemId, tag = '') => {
    const p = new URLSearchParams()
    if (itemId) p.set('item_id', String(itemId))
    if (tag) p.set('tag', String(tag))
    const qs = p.toString()
    return apiUrl('/library/image') + (qs ? '?' + qs : '')
  },

  // 配置
  sites: () => req('/sites'),

  // 站点管理（本地配置，不依赖 MP）
  sitesManage: () => req('/sites/manage'),
  siteAdapters: () => req('/sites/adapters'),

  // 全局代理
  proxy: () => req('/proxy'),
  saveProxy: (cfg) => req('/proxy', { method: 'POST', body: cfg }),
  testProxy: (url) => req('/proxy/test', { method: 'POST', body: { url } }),

  // JavDB 运行设置
  javdbSettings: () => req('/javdb/settings'),
  saveJavdbSettings: (cfg) => req('/javdb/settings', { method: 'POST', body: cfg }),

  // 标题翻译（日译中）
  translateCfg: () => req('/translate'),
  saveTranslateCfg: async (cfg) => {
    const d = await req('/translate', { method: 'POST', body: cfg })
    // 通知海报标题翻译队列刷新配置缓存（开关/额度变化后立即生效）
    try {
      window.dispatchEvent(new CustomEvent('teaching:translate-cfg-changed'))
    } catch {
      /* 非浏览器环境忽略 */
    }
    return d
  },
  testTranslate: (cfg) => req('/translate/test', { method: 'POST', body: cfg, timeout: 60000 }),
  /** 翻译单个片名（详情页「译」按钮）。按番号+字段缓存，命中时秒回。
   *  FE-22：参数改 options 对象（{ noCache, force, number, field, cacheOnly }），
   *  同时兼容旧的位置布尔调用（text, noCache, force, number, field, cacheOnly）。 */
  translateTitle: (text, options = {}, forceLegacy, numberLegacy, fieldLegacy, cacheOnlyLegacy) => {
    const opts =
      options && typeof options === 'object'
        ? options
        : {
            noCache: !!options,
            force: !!forceLegacy,
            number: numberLegacy || '',
            field: fieldLegacy || 'title',
            cacheOnly: !!cacheOnlyLegacy,
          }
    const {
      noCache = false,
      force = false,
      number = '',
      field = 'title',
      cacheOnly = false,
    } = opts
    return req('/translate/title', {
      method: 'POST',
      body: {
        text,
        no_cache: !!noCache,
        force: !!force,
        ...(number ? { number } : {}),
        field: field || 'title',
        ...(cacheOnly ? { cache_only: true } : {}),
      },
      timeout: 60000,
    })
  },
  /** 批量翻译（海报标题队列）。按番号+字段去重，同一番号只翻译一次。 */
  translateBatch: (items) =>
    req('/translate/batch', {
      method: 'POST',
      body: { items },
      timeout: 60000,
    }),
  siteCreate: (body) => req('/sites', { method: 'POST', body }),
  siteUpdate: (id, body) => req(`/sites/${id}`, { method: 'PUT', body }),
  siteDelete: (id) => req(`/sites/${id}`, { method: 'DELETE' }),

  // 下载器管理
  downloadersManage: () => req('/downloaders/manage'),
  downloaderCreate: (body) => req('/downloaders', { method: 'POST', body }),
  downloaderUpdate: (id, body) => req(`/downloaders/${id}`, { method: 'PUT', body }),
  downloaderDelete: (id) => req(`/downloaders/${id}`, { method: 'DELETE' }),
  downloaderTest: (id) => req(`/downloaders/${id}/test`, { method: 'POST' }),

  // 配置来源（local / bridge）
  configSource: () => req('/config-source'),
  auth: () => req('/auth'),

  // 功能热更（后端 main.py 路由，返回 {ok,data} 而非 {success,data}，
  // 所以这里单独处理，不走上面的信封解包）
  // check / apply / applied-notes 的新增字段（notes、versions_between、relation、
  // from_version、noop、notes_url 等）由 reqRaw 原样透传。
  updateCheck: () => updateCheckWithRetry(),
  updateApply: (creds = null) =>
    reqRaw('/update/apply', { method: 'POST', body: creds || undefined, timeout: 180000 }),
  updateRestart: (creds = null) =>
    reqRaw('/update/restart', { method: 'POST', body: creds || undefined }),
  /** 本地只读：读取已应用清单里的更新说明（离线可用，不访问网络） */
  updateAppliedNotes: () => reqRaw('/update/applied-notes', { timeout: 15000 }),
  /** 轻量健康检查：安装重启后由前端轮询确认服务已恢复且版本到位 */
  updateHealth: () => reqRaw('/health', { timeout: 6000 }),
}

/**
 * 原始请求：后端历史路由（main.py 里的 /api/health、/api/config、
 * /api/update/*）用的是 {ok,data} 信封，和 compat 层的 {success,data}
 * 不一样。这里统一解包，失败抛 ApiError。
 */
async function reqRaw(path, { method = 'GET', body, timeout = 60000 } = {}) {
  const headers = { Accept: 'application/json', [UI_HEADER]: '1' }
  const t = getToken()
  // 热更接口用同源 UI 标记头即可；带 Bearer 时部分网关会挂起请求，别带令牌。
  if (t && !path.startsWith('/update/')) headers.Authorization = `Bearer ${t}`
  if (body) headers['Content-Type'] = 'application/json'

  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeout)
  try {
    const r = await fetch(apiUrl(path), {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    })
    if (r.status === 401) {
      _handleUnauthorized()
      throw new ApiError('登录已失效', 401, 'unauthorized')
    }
    let d = null
    try {
      d = await r.json()
    } catch {
      throw new ApiError(`响应异常 (HTTP ${r.status})`, r.status)
    }
    if (!d || d.ok === false) {
      throw new ApiError(d?.error?.message || d?.message || '请求失败', r.status, d?.error?.code || '')
    }
    return d.data
  } catch (e) {
    if (e.name === 'AbortError') throw new ApiError('请求超时', 0)
    throw e
  } finally {
    clearTimeout(timer)
  }
}

/** 检查更新时的「临时故障」：网关 502/503/504、网络断开、超时。
 *  这些多数是应用正在自动重启造成的，等一下重试就能成功。
 *  导出给更新卡片复用：重启瞬间请求断开时，用来判断「不是失败，继续轮询」。 */
export function isTransientUpdateError(e) {
  const s = e?.status
  if (s === 0 || s === 502 || s === 503 || s === 504) return true
  const msg = String(e?.message || '')
  if (/HTTP 50\d|响应异常|请求超时|failed to fetch|networkerror/i.test(msg)) return true
  // 后端偶发网络抖动：清单拉取超时 / 检查整体超时。这类重试一次通常就好。
  // 但「清单格式错误」「令牌仅限主源」等确定性错误不重试。
  const code = String(e?.code || '')
  if (
    (code === 'hotfix_failed' || code === 'hotfix_check_timeout') &&
    /拉取.*清单|清单.*失败|timed?\s?out|超时|timeout/i.test(msg)
  ) {
    return true
  }
  return false
}

/** 检查更新专用：遇到临时故障自动退避重试，避免重启瞬间误报失败。 */
async function updateCheckWithRetry(maxAttempts = 3, timeout = 20000) {
  let last = null
  for (let i = 0; i < maxAttempts; i++) {
    try {
      return await reqRaw('/update/check', { timeout })
    } catch (e) {
      last = e
      if (!isTransientUpdateError(e) || i === maxAttempts - 1) throw e
      await new Promise((resolve) => setTimeout(resolve, 1200 * (i + 1)))
    }
  }
  throw last
}
