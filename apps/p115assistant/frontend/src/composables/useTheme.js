import { ref } from 'vue'

export const THEME_KEY = 'p115.theme'
export const THEME_PREFS = ['light', 'dark', 'system']

export const themePref = ref(readThemePref())

function readThemePref() {
  try {
    const v = localStorage.getItem(THEME_KEY)
    return THEME_PREFS.indexOf(v) >= 0 ? v : 'system'
  } catch (e) {
    return 'system'
  }
}

function themeMql() {
  return window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null
}

function resolveTheme(pref) {
  if (pref === 'light' || pref === 'dark') return pref
  const m = themeMql()
  return m && m.matches ? 'light' : 'dark'
}

export function applyTheme(pref) {
  const eff = resolveTheme(pref)
  const root = document.documentElement
  root.setAttribute('data-theme-pref', pref)
  root.setAttribute('data-theme', eff)
  themePref.value = pref
}

export function setThemePref(pref) {
  if (THEME_PREFS.indexOf(pref) < 0) return
  try {
    localStorage.setItem(THEME_KEY, pref)
  } catch (e) {}
  applyTheme(pref)
}

let themeInited = false
export function initTheme() {
  applyTheme(themePref.value)
  if (themeInited) return
  themeInited = true
  const m = themeMql()
  if (m) {
    const onSys = () => {
      if (readThemePref() === 'system') applyTheme('system')
    }
    if (m.addEventListener) m.addEventListener('change', onSys)
    else if (m.addListener) m.addListener(onSys)
  }
}
