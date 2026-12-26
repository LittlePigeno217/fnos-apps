/**
 * 全局状态 + Toast。
 */

import { reactive, ref } from 'vue'
import { api, setToken, clearToken } from './api'
import { THEME_KEY } from './composables/storageKeys.js'

/* ---------------- Toast ---------------- */

export const toasts = ref([])
let toastSeq = 0

/**
 * 错误类 toast 判定。
 * 错误需要读屏立即播报（role="alert" + aria-live="assertive"），
 * 普通提示保持 polite，避免打断用户当前朗读。
 */
export function isErrorToast(kind) {
  return kind === 'err' || kind === 'error'
}

export function toast(text, kind = 'info', ms = 2400) {
  if (!text) return
  const id = ++toastSeq
  toasts.value.push({ id, text: String(text), kind, leaving: false })
  // 必须取响应式代理（直接改 push 进去的原始对象不会触发 Vue 更新）
  const item = toasts.value[toasts.value.length - 1]
  // 消失前先切离场态播淡出动画，再摘掉 DOM（不靠 rAF）
  const fadeMs = Math.min(280, Math.max(0, ms - 200))
  const fadeTimer = setTimeout(() => { item.leaving = true }, ms - fadeMs)
  setTimeout(() => {
    clearTimeout(fadeTimer)
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }, ms)
}

/* ---------------- 全局状态 ---------------- */

export const store = reactive({
  // fnOS 内置 WebView 走 X-Teaching-UI 同源头免令牌，所以默认乐观放行，
  // 只有后端明确回 401 才退回令牌登录页（见 bootstrap 的 catch）。
  authed: true,
  booted: false,
  booting: false,
  /** 明确的鉴权失败（401 / unauthorized / auth_expired）才置 true，网络错误不算 */
  authFailed: false,
  version: '',
  rule: {},
  javdb: { available: false, auth: {} },
  stats: { downloads: 0, tasks: 0, queue: 0 },

  // 设置页要显示的摘要状态
  sites: [],
  downloaders: [],
  // ⚠️ 2026-12-10 notify 摘要已移除（通知推送面板整个删掉了）

  actorsCache: null,
  sitesCache: null,
})

export function login(token) {
  setToken(token)
  store.authed = true
}

export function logout() {
  clearToken()
  store.booted = false
  store.authFailed = false
}

/** 鉴权失败判定：只看明确的「未授权」，不把网络错误当登出 */
function isAuthError(e) {
  if (!e) return false
  if (e.status === 401) return true
  if (e.code === 'unauthorized' || e.code === 'auth_expired') return true
  const msg = String(e.message || '')
  return /unauthorized|auth_expired|登录已失效/i.test(msg)
}

export async function bootstrap(force = false) {
  if (store.booting) return
  if (store.booted && !force) return

  store.booting = true
  try {
    const d = await api.bootstrap()
    store.version = d.version || ''
    store.rule = d.rule || {}
    store.javdb = d.javdb || { available: false, auth: {} }
    store.stats = d.stats || { downloads: 0, tasks: 0, queue: 0 }
    store.booted = true
    store.authFailed = false

    // 设置主页要显示摘要，这几个顺手预取（失败不影响首屏）
    loadSettingsSummary()
  } catch (e) {
    if (isAuthError(e)) {
      // 明确的鉴权失败：清掉本地令牌并置失败标记，由 App.vue 提示重新打开应用
      store.authFailed = true
      clearToken()
    } else {
      // 网络错误 / 后端未就绪：保持登录态，只提示，不登出
      toast(e.message, 'err')
    }
  } finally {
    store.booting = false
  }
}

/**
 * 预取设置页摘要数据（站点数 / 下载器 / BT 源）。
 * 单独异步，失败静默 —— 摘要显示「—」比整页报错好。
 *
 * ⚠️ 2026-12-08：媒体库条数已移除（媒体库设置整个删掉了）。
 * ⚠️ 2026-12-10：通知开关已移除（通知推送面板整个删掉了）。
 */
export async function loadSettingsSummary() {
  const tasks = [
    api.sites().then((d) => {
      store.sites = d.sites || []
    }),
    api.downloadersManage().then((d) => {
      store.downloaders = d.downloaders || d.items || []
    }),
  ]
  await Promise.allSettled(tasks)
}

/* ---------------- 演员 ---------------- */

export async function loadActors(force = false) {
  if (!force && store.actorsCache) return store.actorsCache
  const d = await api.actors()
  store.actorsCache = d.actors || []
  return store.actorsCache
}

/* ---------------- 站点 ---------------- */

export async function loadSites(force = false) {
  if (!force && store.sitesCache) return store.sitesCache
  const d = await api.sites()
  store.sitesCache = d.sites || []
  return store.sitesCache
}

/* ---------------- 主题 ---------------- */

/** 当前主题：默认深色（定版预览），用户手动切换后持久化 */
export const theme = ref('dark')

function readStoredTheme() {
  try {
    const v = localStorage.getItem(THEME_KEY)
    return v === 'light' || v === 'dark' ? v : ''
  } catch {
    return ''
  }
}

/** 把主题写到根节点 data-theme（CSS 令牌按此切换），并同步浏览器顶栏颜色 */
export function applyTheme(next) {
  const t = next === 'light' ? 'light' : 'dark'
  theme.value = t
  try {
    document.documentElement.dataset.theme = t
  } catch {}
  try {
    const meta = document.querySelector?.('meta[name="theme-color"]')
    meta?.setAttribute('content', t === 'light' ? '#f5f2ec' : '#0a0a0b')
  } catch {}
}

/** 首次进入：读取偏好；没有偏好时默认深色 */
export function initTheme() {
  applyTheme(readStoredTheme() || 'dark')
}

/** 深/浅切换并记住选择 */
export function toggleTheme() {
  const next = theme.value === 'light' ? 'dark' : 'light'
  applyTheme(next)
  try {
    localStorage.setItem(THEME_KEY, next)
  } catch {}
  return next
}
